import AppKit
import Cocoa
import WebKit
import Security
import ApplicationServices
import Darwin

// No credentials are cached here. Only the summarize action reads a Keychain value.
private struct APISettings: Codable {
    var baseURL = "https://api.deepseek.com/v1"
    var model = "deepseek-chat"
    enum CodingKeys: String, CodingKey { case baseURL = "base_url", model }

    func validated() throws -> APISettings {
        let base = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let name = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !base.contains("\\"), !base.unicodeScalars.contains(where: { CharacterSet.whitespacesAndNewlines.contains($0) || CharacterSet.controlCharacters.contains($0) }),
              let parts = URLComponents(string: base), let url = parts.url,
              let scheme = parts.scheme?.lowercased(), let host = parts.host?.lowercased(), !host.isEmpty,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              url.host != nil, ["https", "http"].contains(scheme) else {
            throw SafeError("API 地址必须是有效的 HTTPS URL，且不能包含用户名、密码、查询、片段或反斜线。")
        }
        let loopback = ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host)
        guard scheme == "https" || loopback else { throw SafeError("远程 API 只允许 HTTPS；仅 localhost / 回环地址可以使用 HTTP。") }
        guard !name.isEmpty, name.count <= 200, !name.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else {
            throw SafeError("请填写有效的模型名称（不超过 200 个字符）。")
        }
        return APISettings(baseURL: base, model: name)
    }

    var hostDescription: String { URLComponents(string: baseURL)?.host ?? "未配置" }

    static var directory: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/微信聊天整理", isDirectory: true)
    }
    static var file: URL { directory.appendingPathComponent("settings.json") }

    static func load() throws -> APISettings {
        guard FileManager.default.fileExists(atPath: file.path) else { return APISettings() }
        return try JSONDecoder().decode(APISettings.self, from: Data(contentsOf: file)).validated()
    }

    func save() throws {
        let fm = FileManager.default
        try fm.createDirectory(at: Self.directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let temporary = Self.directory.appendingPathComponent(".settings-\(UUID().uuidString).tmp")
        let fd = Darwin.open(temporary.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, mode_t(0o600))
        guard fd >= 0 else { throw SafeError("无法创建私有配置文件。") }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        var renamed = false
        defer {
            try? handle.close()
            // This exact, locally-created temporary file is the only cleanup target.
            if !renamed { try? fm.removeItem(at: temporary) }
        }
        let data = try JSONEncoder().encode(self)
        try handle.write(contentsOf: data)
        try handle.synchronize()
        guard fchmod(fd, mode_t(0o600)) == 0 else { throw SafeError("无法设置配置文件的私有权限。") }
        try handle.close()
        guard Darwin.rename(temporary.path, Self.file.path) == 0 else { throw SafeError("无法原子保存 API 配置。") }
        renamed = true
    }
}

private struct SafeError: Error { let message: String; init(_ message: String) { self.message = message } }

private enum LoginKeychain {
    static let service = "local.wechat-log.desktop.api"
    static let account = "default"

    // Explicitly use the user's login keychain, not a cloud/data-protection keychain.
    private static func login() throws -> SecKeychain {
        var result: SecKeychain?
        let path = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Keychains/login.keychain-db").path
        let status = SecKeychainOpen(path, &result)
        guard status == errSecSuccess, let keychain = result else { throw failure(status) }
        return keychain
    }
    private static func query(_ keychain: SecKeychain) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service, kSecAttrAccount as String: account,
         kSecMatchSearchList as String: [keychain]]
    }
    static func exists() throws -> Bool {
        let keychain = try login()
        var q = query(keychain)
        q[kSecReturnAttributes as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var attributes: CFTypeRef?
        let status = SecItemCopyMatching(q as CFDictionary, &attributes)
        if status == errSecItemNotFound { return false }
        guard status == errSecSuccess else { throw failure(status) }
        return true
    }
    static func store(_ value: String) throws {
        guard !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, value.utf8.count <= 8192,
              !value.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else {
            throw SafeError("API 密钥不能为空、超过 8192 字节或包含换行等控制字符。")
        }
        let keychain = try login()
        let q = query(keychain)
        let data = Data(value.utf8)
        let status = SecItemUpdate(q as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecItemNotFound {
            var add = q
            add.removeValue(forKey: kSecMatchSearchList as String)
            add[kSecUseKeychain as String] = keychain
            add[kSecValueData as String] = data
            add[kSecAttrLabel as String] = "微信聊天整理 API"
            let added = SecItemAdd(add as CFDictionary, nil)
            guard added == errSecSuccess else { throw failure(added) }
        } else if status != errSecSuccess { throw failure(status) }
        guard try exists() else { throw SafeError("钥匙串未确认密钥已保存，请重试。") }
    }
    static func delete() throws {
        let status = SecItemDelete(try query(login()) as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw failure(status) }
        guard try !exists() else { throw SafeError("钥匙串未确认密钥已删除，请重试。") }
    }
    static func readForSummary() throws -> String {
        var q = try query(login())
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(q as CFDictionary, &result)
        guard status == errSecSuccess else { throw failure(status) }
        guard let data = result as? Data, let value = String(data: data, encoding: .utf8), !value.isEmpty else {
            throw SafeError("钥匙串中的 API 密钥无效，请重新设置。")
        }
        return value
    }
    private static func failure(_ status: OSStatus) -> SafeError {
        switch status {
        case errSecUserCanceled: return SafeError("已取消钥匙串授权；密钥状态请以登录钥匙串为准。")
        case errSecAuthFailed: return SafeError("钥匙串授权失败，请解锁登录钥匙串后重试。")
        case errSecInteractionNotAllowed: return SafeError("钥匙串当前不允许交互，请解锁登录钥匙串后重试。")
        case errSecItemNotFound: return SafeError("未找到 API 密钥，请先在 API 设置中保存。")
        default: return SafeError("钥匙串操作未成功（状态 \(status)），请在“钥匙串访问”中检查登录钥匙串。")
        }
    }
}

// A one-request, one-process bridge. All I/O, waiting, and termination happen off main.
private final class WorkerProcess {
    struct Outcome {
        let result: [String: Any]?
        let status: Int32?
        let failure: String?
        let cancelled: Bool
    }
    private let queue = DispatchQueue(label: "local.wechat-log.desktop.process")
    private let writer = DispatchQueue(label: "local.wechat-log.desktop.stdin")
    private var process: Process?
    private let inputPipe = Pipe(), outputPipe = Pipe(), errorPipe = Pipe()
    private var buffer = Data()
    private var finalResult: [String: Any]?
    private var failure: String?
    private var exited = false, outputEnded = false, errorEnded = false, inputEnded = false
    private var cancelled = false, finished = false
    private var exitStatus: Int32?
    private var completion: ((Outcome) -> Void)?
    private let progress: (String) -> Void
    private let executable: URL
    private let script: URL

    init(executable: URL, script: URL, progress: @escaping (String) -> Void, completion: @escaping (Outcome) -> Void) {
        self.executable = executable; self.script = script; self.progress = progress; self.completion = completion
    }
    func start(input: Data) {
        queue.async { [self] in
            guard !cancelled else { exited = true; outputEnded = true; errorEnded = true; inputEnded = true; finishIfReady(); return }
            let child = Process()
            child.executableURL = executable
            child.arguments = ["-I", "-B", script.path] // Fixed isolation flags only; no request data, credentials, or shell in argv.
            child.standardInput = inputPipe
            child.standardOutput = outputPipe
            child.standardError = errorPipe
            process = child
            installReader(outputPipe.fileHandleForReading, stdout: true)
            installReader(errorPipe.fileHandleForReading, stdout: false)
            child.terminationHandler = { [weak self] process in
                guard let self = self else { return }
                self.queue.async {
                    self.exited = true; self.exitStatus = process.terminationStatus
                    self.finishIfReady()
                    self.queue.asyncAfter(deadline: .now() + 3) { [weak self] in
                        guard let self = self, !self.finished else { return }
                        // Avoid hanging forever if a descendant inherited an open pipe.
                        self.failure = self.failure ?? "读取进程的输出未能正常结束。"
                        self.closeHandles()
                        self.outputEnded = true; self.errorEnded = true; self.inputEnded = true
                        self.finishIfReady()
                    }
                }
            }
            do {
                try child.run()
                writer.async { [self] in
                    var writeFailed = false
                    do { try inputPipe.fileHandleForWriting.write(contentsOf: input) } catch { writeFailed = true }
                    try? inputPipe.fileHandleForWriting.close()
                    let failed = writeFailed
                    queue.async { [self] in
                        inputEnded = true
                        if failed && !cancelled && !exited { failure = "无法向读取进程传递请求。"; terminateChild() }
                        finishIfReady()
                    }
                }
            } catch {
                failure = "无法启动内置 Python 工作进程，请检查应用打包。"
                exited = true; inputEnded = true; outputEnded = true; errorEnded = true
                closeHandles(); finishIfReady()
            }
        }
    }
    func cancel() {
        queue.async { [self] in
            guard !finished else { return }
            cancelled = true
            terminateChild()
        }
    }
    private func terminateChild() {
        guard let child = process, child.isRunning else { return }
        child.terminate()
        queue.asyncAfter(deadline: .now() + 3) { [weak self, weak child] in
            guard let self = self, !self.finished, let child = child, child.isRunning else { return }
            Darwin.kill(child.processIdentifier, SIGKILL)
        }
    }
    private func installReader(_ handle: FileHandle, stdout: Bool) {
        handle.readabilityHandler = { [weak self] file in
            guard let self = self else { return }
            do {
                let data = try file.read(upToCount: 65_536) ?? Data()
                if data.isEmpty { file.readabilityHandler = nil }
                self.queue.async { self.receive(data, stdout: stdout) }
            } catch {
                file.readabilityHandler = nil
                self.queue.async {
                    if !self.cancelled { self.failure = self.failure ?? "工作进程输出读取失败。" }
                    self.receive(Data(), stdout: stdout)
                }
            }
        }
    }
    private func receive(_ data: Data, stdout: Bool) {
        guard !finished else { return }
        if data.isEmpty {
            if stdout {
                if !buffer.isEmpty { parseLine(buffer); buffer.removeAll() }
                outputEnded = true
            } else { errorEnded = true }
            finishIfReady(); return
        }
        guard stdout else { return } // Drain stderr, never display or log its raw contents.
        guard failure == nil else { return }
        buffer.append(data)
        while let newline = buffer.firstIndex(of: 10) {
            let line = Data(buffer[..<newline])
            buffer.removeSubrange(...newline)
            parseLine(line)
        }
        if buffer.count > 1_048_576 { protocolFailure() }
    }
    private func parseLine(_ line: Data) {
        guard failure == nil else { return }
        if line.isEmpty || line == Data([13]) { return }
        guard line.count <= 1_048_576, let item = try? JSONSerialization.jsonObject(with: line) as? [String: Any], let type = item["type"] as? String else {
            protocolFailure(); return
        }
        if type == "progress", finalResult == nil, let message = item["message"] as? String {
            let safe = safeText(message, limit: 240)
            if !safe.isEmpty { DispatchQueue.main.async { [progress] in progress(safe) } }
        } else if type == "result", finalResult == nil, let ok = item["ok"] as? NSNumber, CFGetTypeID(ok) == CFBooleanGetTypeID() {
            finalResult = item
        } else { protocolFailure() }
    }
    private func protocolFailure() {
        failure = "工作进程返回了无效的数据协议；未显示原始错误。"
        buffer.removeAll(); terminateChild()
    }
    private func closeHandles() {
        outputPipe.fileHandleForReading.readabilityHandler = nil
        errorPipe.fileHandleForReading.readabilityHandler = nil
        try? outputPipe.fileHandleForReading.close()
        try? errorPipe.fileHandleForReading.close()
        try? inputPipe.fileHandleForWriting.close()
    }
    private func finishIfReady() {
        guard !finished, exited, outputEnded, errorEnded, inputEnded else { return }
        finished = true
        closeHandles()
        process?.terminationHandler = nil
        process = nil
        let outcome = Outcome(result: finalResult, status: exitStatus, failure: failure, cancelled: cancelled)
        finalResult = nil; buffer.removeAll()
        let callback = completion; completion = nil
        DispatchQueue.main.async { callback?(outcome) }
    }
}

private func safeText(_ text: String, limit: Int = 500) -> String {
    String(String.UnicodeScalarView(text.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) || $0 == "\n" })).prefix(limit).description
}

private func label(_ text: String, size: CGFloat = 13, secondary: Bool = false) -> NSTextField {
    let field = NSTextField(wrappingLabelWithString: text)
    field.font = .systemFont(ofSize: size)
    field.textColor = secondary ? .secondaryLabelColor : .labelColor
    field.setContentCompressionResistancePriority(.required, for: .vertical)
    return field
}

private final class FlippedDocumentView: NSView {
    override var isFlipped: Bool { true }
}

private final class SettingsPanel: NSObject, NSWindowDelegate {
    let panel: NSPanel
    let base = NSTextField(), model = NSTextField(), key = NSSecureTextField()
    let status = label(""), save = NSButton(), delete = NSButton(), close = NSButton()
    var onSave: ((APISettings, String) -> Void)?
    var onDelete: (() -> Void)?
    var onClose: (() -> Void)?
    var busy = false { didSet {
        [base, model, key].forEach { $0.isEnabled = !busy }
        [save, delete, close].forEach { $0.isEnabled = !busy }
    } }
    init(settings: APISettings, hasKey: Bool) {
        panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 660, height: 540), styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        super.init()
        panel.title = "API 设置"; panel.delegate = self; panel.minSize = NSSize(width: 660, height: 540)
        base.stringValue = settings.baseURL; model.stringValue = settings.model
        key.placeholderString = "留空保留已有密钥；输入新值可更换"
        key.maximumNumberOfLines = 1
        status.stringValue = hasKey ? "登录钥匙串：已保存密钥（不会回显）。" : "登录钥匙串：未确认有可用密钥。输入新值可保存；留空不会删除已有密钥。"
        save.title = "保存"; save.bezelStyle = .rounded; save.target = self; save.action = #selector(saveAction)
        delete.title = "删除密钥…"; delete.bezelStyle = .rounded; delete.target = self; delete.action = #selector(deleteAction)
        close.title = "关闭 / 取消"; close.bezelStyle = .rounded; close.target = self; close.action = #selector(closeAction)
        let stack = NSStackView(views: [label("密钥仅保存在 macOS 登录钥匙串中，不写入配置、日志或命令行。", secondary: true), label("API 地址"), base, label("模型名称"), model, label("API Key（安全输入）"), key, status, label("地址与模型保存到本机私有配置。只有确认发送后才读取密钥。删除密钥不会删除本地聊天/报告，记录保存在 ~/Library/Application Support/微信聊天整理/jobs。", secondary: true), NSStackView(views: [delete, close, save])])
        stack.orientation = .vertical; stack.alignment = .leading; stack.spacing = 10
        for view in stack.arrangedSubviews {
            view.widthAnchor.constraint(lessThanOrEqualTo: stack.widthAnchor).isActive = true
            if let field = view as? NSTextField, !field.isEditable { field.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true }
        }
        let content = NSView(); panel.contentView = content
        content.addSubview(stack); stack.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 22), stack.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -22), stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 22), stack.bottomAnchor.constraint(lessThanOrEqualTo: content.bottomAnchor, constant: -22), base.widthAnchor.constraint(equalTo: stack.widthAnchor), model.widthAnchor.constraint(equalTo: stack.widthAnchor), key.widthAnchor.constraint(equalTo: stack.widthAnchor), status.widthAnchor.constraint(equalTo: stack.widthAnchor)])
    }
    @objc private func saveAction() {
        do {
            let settings = try APISettings(baseURL: base.stringValue, model: model.stringValue).validated()
            let value = key.stringValue; key.stringValue = ""
            onSave?(settings, value)
        } catch { status.stringValue = (error as? SafeError)?.message ?? "API 设置无效。" }
    }
    @objc private func deleteAction() { onDelete?() }
    @objc private func closeAction() { guard !busy else { return }; key.stringValue = ""; onClose?() }
    func windowShouldClose(_ sender: NSWindow) -> Bool { if !busy { closeAction() }; return false }
}

private final class ReportWindow: NSWindowController, WKNavigationDelegate, NSWindowDelegate {
    private let reportURL: URL
    private let webView: WKWebView
    var onClose: (() -> Void)?
    init(reportURL: URL) {
        self.reportURL = reportURL.standardizedFileURL.resolvingSymlinksInPath()
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        // The bundled report has a restrictive, hash-based CSP. Its local citation
        // interactions need JavaScript; no API credentials or native bridge enter it.
        if #available(macOS 11.0, *) { configuration.defaultWebpagePreferences.allowsContentJavaScript = true }
        else { configuration.preferences.javaScriptEnabled = true }
        webView = WKWebView(frame: .zero, configuration: configuration)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1000, height: 780), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        super.init(window: window)
        window.title = "本次聊天总结 · 仅本地预览"; window.contentView = webView
        window.minSize = NSSize(width: 650, height: 480); window.delegate = self
        window.isReleasedWhenClosed = false
        webView.navigationDelegate = self
        // No script-message handlers or native JavaScript bridge are installed.
        // Block remote subresources as well as refusing all external navigations.
        let rules = """
        [{"trigger":{"url-filter":"^[a-zA-Z][a-zA-Z0-9+.-]*:"},"action":{"type":"block"}},{"trigger":{"url-filter":"^file:"},"action":{"type":"ignore-previous-rules"}}]
        """
        WKContentRuleListStore.default().compileContentRuleList(forIdentifier: "ChatDigestLocalReportOnly", encodedContentRuleList: rules) { [weak self] list, _ in
            DispatchQueue.main.async {
                guard let self = self else { return }
                guard let list = list else {
                    let alert = NSAlert(); alert.messageText = "无法启用本地报告保护"; alert.informativeText = "为避免外部内容请求，本次未加载报告。"; alert.beginSheetModal(for: window)
                    return
                }
                self.webView.configuration.userContentController.add(list)
                self.webView.loadFileURL(self.reportURL, allowingReadAccessTo: self.reportURL.deletingLastPathComponent())
            }
        }
        window.center()
    }
    required init?(coder: NSCoder) { nil }
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard navigationAction.targetFrame?.isMainFrame == true, let url = navigationAction.request.url,
              url.isFileURL, url.query == nil, url.user == nil, url.password == nil, url.host == reportURL.host,
              url.standardizedFileURL.resolvingSymlinksInPath().path == reportURL.path else {
            decisionHandler(.cancel); return
        }
        decisionHandler(.allow) // Only the same HTML document, including its own anchors.
    }
    func windowWillClose(_ notification: Notification) { webView.stopLoading(); onClose?() }
}

private final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private var mainWindow: NSWindow!
    private let conversation = NSTextField(string: "文件传输助手")
    private let startDate = NSDatePicker(), endDate = NSDatePicker()
    private let confirmed = NSButton(checkboxWithTitle: "已在微信打开并核对目标会话（同名需本人确认）", target: nil, action: nil)
    private let startButton = NSButton(), cancelButton = NSButton(), settingsButton = NSButton(), reportButton = NSButton(), recordsButton = NSButton()
    private let statusLabel = label("正在检查 API 配置…"), apiLabel = label("", secondary: true)
    private let progress = NSProgressIndicator()
    private var settings = APISettings()
    private var settingsPanel: SettingsPanel?
    private let securityQueue = DispatchQueue(label: "local.wechat-log.desktop.keychain", qos: .userInitiated)
    private var hasKey = false, checkingKey = true, settingsIO = false
    private var workflowID: UUID?
    private var runner: WorkerProcess?
    private var cancelRequested = false, summaryMayBeSent = false, quitting = false
    private var consentAlert: NSAlert?
    private var lastReport: URL?
    private var lastReportJob: String?
    private var reports: [ReportWindow] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        makeMenus(); makeMainWindow()
        var configurationWarning: String?
        do { settings = try APISettings.load() }
        catch { configurationWarning = "原有 API 配置无效或无法读取，已使用安全默认值；请重新保存设置。" }
        updateControls()
        mainWindow.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true)
        let warning = configurationWarning
        securityQueue.async { [weak self] in
            let result = Result { try LoginKeychain.exists() }
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.checkingKey = false
                switch result {
                case .success(let exists):
                    self.hasKey = exists
                    self.statusLabel.stringValue = warning ?? (exists ? "就绪。请先在微信手动打开并核对目标会话。" : "请先配置 API；取消设置后不会读取聊天。")
                case .failure(let error):
                    self.hasKey = false
                    self.statusLabel.stringValue = (error as? SafeError)?.message ?? "无法检查登录钥匙串，请在 API 设置中重试。"
                }
                self.updateControls()
                if !self.hasKey { self.openSettings() }
            }
        }
    }

    private func makeMenus() {
        let menu = NSMenu(), appMenu = NSMenu(), editMenu = NSMenu()
        let appItem = NSMenuItem(); appItem.submenu = appMenu; menu.addItem(appItem)
        let about = NSMenuItem(title: "关于微信聊天整理", action: #selector(showAbout), keyEquivalent: ""); about.target = self; appMenu.addItem(about)
        appMenu.addItem(.separator())
        appMenu.addItem(NSMenuItem(title: "退出微信聊天整理", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))
        let editItem = NSMenuItem(title: "编辑", action: nil, keyEquivalent: ""); editItem.submenu = editMenu; menu.addItem(editItem)
        for (title, action, key) in [("撤销", Selector(("undo:")), "z"), ("重做", Selector(("redo:")), "Z"), ("剪切", #selector(NSText.cut(_:)), "x"), ("复制", #selector(NSText.copy(_:)), "c"), ("粘贴", #selector(NSText.paste(_:)), "v"), ("全选", #selector(NSText.selectAll(_:)), "a")] {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: key.lowercased())
            if title == "重做" { item.keyEquivalentModifierMask = [.command, .shift] }
            editMenu.addItem(item)
        }
        NSApp.mainMenu = menu
    }
    @objc private func showAbout() {
        NSApp.orderFrontStandardAboutPanel(options: [.applicationName: "微信聊天整理", .applicationVersion: "安全手动会话版", .credits: NSAttributedString(string: "仅通过辅助功能读取已手动打开的微信会话。无自动搜索、键盘发送、数据库读取或截屏。\n本应用依赖打包时配置的本机 Python 3.10+；不自动安装依赖。")])
    }
    private func makeMainWindow() {
        mainWindow = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 820, height: 790), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        mainWindow.title = "微信聊天整理"; mainWindow.minSize = NSSize(width: 730, height: 620)
        mainWindow.delegate = self; mainWindow.isReleasedWhenClosed = false; mainWindow.center()
        let content = NSView(); mainWindow.contentView = content
        let scroll = NSScrollView(); scroll.hasVerticalScroller = true; scroll.autohidesScrollers = true; scroll.drawsBackground = false
        content.addSubview(scroll); scroll.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([scroll.leadingAnchor.constraint(equalTo: content.leadingAnchor), scroll.trailingAnchor.constraint(equalTo: content.trailingAnchor), scroll.topAnchor.constraint(equalTo: content.topAnchor), scroll.bottomAnchor.constraint(equalTo: content.bottomAnchor)])
        let stack = NSStackView(); stack.orientation = .vertical; stack.alignment = .leading; stack.spacing = 14
        let document = FlippedDocumentView(); scroll.documentView = document
        document.translatesAutoresizingMaskIntoConstraints = false
        document.addSubview(stack); stack.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([document.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor), stack.leadingAnchor.constraint(equalTo: document.leadingAnchor, constant: 26), stack.trailingAnchor.constraint(equalTo: document.trailingAnchor, constant: -26), stack.topAnchor.constraint(equalTo: document.topAnchor, constant: 24), stack.bottomAnchor.constraint(equalTo: document.bottomAnchor, constant: -26)])
        let title = label("微信聊天整理", size: 25); title.font = .boldSystemFont(ofSize: 25)
        stack.addArrangedSubview(title)
        stack.addArrangedSubview(label("安全第一版 · 手动选择会话 → 本地读取 → 确认发送 → 生成总结", size: 15))
        stack.addArrangedSubview(label("请先在微信中手动打开目标会话。本应用会核对可读取的会话名称，并自动加载所选时间范围；同名联系人或群聊必须由你本人确认。不会自动搜索、发送按键、读取数据库或截屏。", secondary: true))
        stack.addArrangedSubview(label("聊天名称（应与微信当前会话显示名称一致）"))
        conversation.placeholderString = "例如：文件传输助手"; stack.addArrangedSubview(conversation)
        conversation.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        let now = Date()
        for picker in [startDate, endDate] {
            picker.datePickerStyle = .textFieldAndStepper; picker.datePickerElements = [.yearMonthDay, .hourMinuteSecond]
            picker.locale = Locale(identifier: "zh_CN"); picker.timeZone = .current; picker.calendar = .current
            picker.setContentCompressionResistancePriority(.required, for: .horizontal)
        }
        startDate.dateValue = Calendar.current.date(byAdding: .day, value: -7, to: now) ?? now.addingTimeInterval(-604800)
        endDate.dateValue = now
        let dates = NSStackView(views: [label("开始"), startDate, label("结束"), endDate]); dates.spacing = 10
        stack.addArrangedSubview(dates)
        stack.addArrangedSubview(label("本地时区：\(TimeZone.current.identifier)；默认最近 7 天。界面时间仅近似筛选；图片和附件正文不读取。范围过长或文字量过大时会安全拒绝，不调用 API。", secondary: true))
        confirmed.setButtonType(.switch); stack.addArrangedSubview(confirmed)
        stack.addArrangedSubview(label("辅助功能：首次开始读取时，macOS 会请求权限。若未授权，请到“系统设置 → 隐私与安全性 → 辅助功能”允许本应用，然后重试。", secondary: true))
        settingsButton.title = "API 设置…"; settingsButton.target = self; settingsButton.action = #selector(openSettings)
        startButton.title = "开始读取会话"; startButton.target = self; startButton.action = #selector(beginCapture)
        cancelButton.title = "取消任务"; cancelButton.target = self; cancelButton.action = #selector(cancelTask)
        reportButton.title = "查看本次已生成的总结"; reportButton.target = self; reportButton.action = #selector(reopenReport)
        recordsButton.title = "本地记录…"; recordsButton.target = self; recordsButton.action = #selector(openLocalRecords)
        [settingsButton, startButton, cancelButton, reportButton, recordsButton].forEach { $0.bezelStyle = .rounded }
        let actions = NSStackView(views: [settingsButton, startButton, cancelButton]); actions.spacing = 12
        stack.addArrangedSubview(actions); stack.addArrangedSubview(apiLabel)
        let progressRow = NSStackView(views: [progress, statusLabel]); progressRow.alignment = .centerY; progressRow.spacing = 12
        progress.style = .spinning; progress.isIndeterminate = true; progress.isDisplayedWhenStopped = false
        progress.setContentHuggingPriority(.required, for: .horizontal)
        progress.widthAnchor.constraint(equalToConstant: 20).isActive = true
        stack.addArrangedSubview(progressRow); progressRow.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        let reportsRow = NSStackView(views: [reportButton, recordsButton]); reportsRow.spacing = 12
        stack.addArrangedSubview(reportsRow)
        stack.addArrangedSubview(label("隐私提示：读取阶段不发送 API。提取完成后会再次列出会话、时间范围和文字量；只有你点击“发送并总结”，才把全部已提取文字（包括对方内容）发送给所配置的 API，可能产生费用。取消已发出的 API 请求不保证停止计费。", secondary: true))
        for view in stack.arrangedSubviews {
            view.widthAnchor.constraint(lessThanOrEqualTo: stack.widthAnchor).isActive = true
            if let field = view as? NSTextField, !field.isEditable { field.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true }
        }
    }

    private func updateControls() {
        let active = workflowID != nil
        let locked = active || checkingKey || settingsIO || settingsPanel != nil
        startButton.isEnabled = !locked; settingsButton.isEnabled = !locked
        cancelButton.isEnabled = active && !cancelRequested && consentAlert == nil
        [conversation].forEach { $0.isEnabled = !locked }
        startDate.isEnabled = !locked; endDate.isEnabled = !locked; confirmed.isEnabled = !locked
        reportButton.isEnabled = lastReport != nil
        apiLabel.stringValue = "API：\(settings.hostDescription)  ·  模型：\(settings.model)  ·  \(checkingKey ? "正在检查钥匙串" : (hasKey ? "密钥已保存" : "未确认密钥可用"))"
        if active || checkingKey || settingsIO { progress.startAnimation(nil) } else { progress.stopAnimation(nil) }
    }
    @objc private func openSettings() {
        guard workflowID == nil, !checkingKey, !settingsIO, settingsPanel == nil else { return }
        let panel = SettingsPanel(settings: settings, hasKey: hasKey)
        settingsPanel = panel
        panel.onClose = { [weak self, weak panel] in
            guard let self = self, let panel = panel, !panel.busy else { return }
            self.mainWindow.endSheet(panel.panel); self.settingsPanel = nil; self.updateControls()
        }
        panel.onSave = { [weak self] settings, key in self?.saveSettings(settings, newKey: key) }
        panel.onDelete = { [weak self] in self?.deleteKey() }
        updateControls(); mainWindow.beginSheet(panel.panel)
    }
    private func saveSettings(_ newSettings: APISettings, newKey: String) {
        guard let panel = settingsPanel, !settingsIO, workflowID == nil else { return }
        settingsIO = true; panel.busy = true; panel.status.stringValue = "正在安全保存；系统可能请求钥匙串授权…"; updateControls()
        securityQueue.async { [weak self] in
            var keyState: Bool?
            var saved = false
            var message = ""
            do {
                if !newKey.isEmpty { try LoginKeychain.store(newKey) }
                keyState = try LoginKeychain.exists()
                try newSettings.save(); saved = true
                message = keyState == true ? "配置已保存；密钥已确认保存在登录钥匙串中。" : "配置已保存；尚无 API 密钥，请输入后保存。"
            } catch {
                keyState = try? LoginKeychain.exists()
                message = ((error as? SafeError)?.message ?? "配置保存失败，请检查应用支持目录权限。") + " 密钥状态以登录钥匙串为准；留空不会删除密钥。"
            }
            let state = keyState, didSave = saved, feedback = message
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.settingsIO = false; panel.busy = false
                self.hasKey = state ?? false
                if didSave { self.settings = newSettings }
                panel.status.stringValue = feedback; self.statusLabel.stringValue = feedback
                self.updateControls()
            }
        }
    }
    private func deleteKey() {
        guard let panel = settingsPanel, !settingsIO, workflowID == nil else { return }
        let alert = NSAlert(); alert.messageText = "删除 API 密钥？"; alert.informativeText = "仅删除本应用在登录钥匙串中的密钥；地址与模型保持不变。不会删除已保存在 ~/Library/Application Support/微信聊天整理/jobs 的本地聊天与报告。"; alert.addButton(withTitle: "删除密钥"); alert.addButton(withTitle: "取消")
        alert.beginSheetModal(for: panel.panel) { [weak self, weak panel] response in
            guard response == .alertFirstButtonReturn, let self = self, let panel = panel else { return }
            self.settingsIO = true; panel.busy = true; panel.key.stringValue = ""; panel.status.stringValue = "正在删除并检查钥匙串…"; self.updateControls()
            self.securityQueue.async {
                let result = Result { try LoginKeychain.delete() }
                let state = try? LoginKeychain.exists()
                DispatchQueue.main.async {
                    self.settingsIO = false; panel.busy = false; self.hasKey = state ?? false
                    switch result {
                    case .success: panel.status.stringValue = "密钥已删除，并已检查登录钥匙串。"
                    case .failure(let error): panel.status.stringValue = (error as? SafeError)?.message ?? "密钥删除失败。"
                    }
                    self.statusLabel.stringValue = panel.status.stringValue; self.updateControls()
                }
            }
        }
    }

    @objc private func beginCapture() {
        guard workflowID == nil, !checkingKey, !settingsIO, settingsPanel == nil else { return }
        guard hasKey else { statusLabel.stringValue = "请先配置并保存 API 密钥；尚未读取聊天。"; openSettings(); return }
        let name = conversation.stringValue // Preserve significant leading/trailing spaces for exact matching.
        guard !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, name.count <= 200, !name.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else { showError("请填写有效的聊天名称。"); return }
        guard confirmed.state == .on else { showError("请先在微信打开并核对目标会话，并明确勾选确认。遇到同名会话，请由你本人核对。 "); return }
        guard startDate.dateValue < endDate.dateValue else { showError("开始时间必须早于结束时间。"); return }
        guard endDate.dateValue.timeIntervalSince(startDate.dateValue) <= 366 * 86_400 else { showError("为安全读取，时间范围不能超过 366 天；请缩小范围。"); return }
        guard endDate.dateValue <= Date().addingTimeInterval(120) else { showError("结束时间不能晚于当前时间（允许 2 分钟时钟误差）。"); return }
        // This is intentionally the only Accessibility permission prompt in the app.
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        guard AXIsProcessTrustedWithOptions(options) else { statusLabel.stringValue = "尚未获得辅助功能权限。请在系统设置中授权本应用后，重新点击开始读取。"; return }
        let id = UUID(); workflowID = id; cancelRequested = false; summaryMayBeSent = false
        let timezone = TimeZone.current
        let formatter = DateFormatter(); formatter.locale = Locale(identifier: "en_US_POSIX"); formatter.timeZone = timezone; formatter.dateFormat = "yyyy-MM-dd'T'HH:mm:ssxxx"
        let request: [String: Any] = ["operation": "capture", "conversation": name,
                                      "start": formatter.string(from: startDate.dateValue), "end": formatter.string(from: endDate.dateValue),
                                      "timezone": timezone.identifier, "confirmed_chat": true]
        statusLabel.stringValue = "正在核对当前会话并自动加载所选时间范围（尚未发送 API）…"; updateControls()
        launch(request: request, id: id) { [weak self] outcome in self?.captureFinished(outcome, id: id, expectedConversation: name) }
    }
    private func launch(request: [String: Any], id: UUID, completion: @escaping (WorkerProcess.Outcome) -> Void) {
        do { var data = try JSONSerialization.data(withJSONObject: request); data.append(10); launch(data: data, id: id, completion: completion) }
        catch { finishWorkflow("无法构建工作请求；未调用 API。", id: id) }
    }
    private func launch(data: Data, id: UUID, completion: @escaping (WorkerProcess.Outcome) -> Void) {
        guard workflowID == id, !cancelRequested else { finishWorkflow("任务已取消。", id: id); return }
        guard let python = Bundle.main.object(forInfoDictionaryKey: "ChatDigestPython") as? String, python.hasPrefix("/"),
              FileManager.default.isExecutableFile(atPath: python), let resources = Bundle.main.resourceURL else {
            finishWorkflow("应用未配置可执行的 Python 路径（ChatDigestPython），请重新打包。", id: id); return
        }
        let script = resources.appendingPathComponent("runtime/desktop/worker.py")
        guard FileManager.default.fileExists(atPath: script.path) else { finishWorkflow("内置 worker.py 缺失，请重新打包。", id: id); return }
        let process = WorkerProcess(executable: URL(fileURLWithPath: python), script: script, progress: { [weak self] message in
            guard let self = self, self.workflowID == id, !self.cancelRequested else { return }
            self.statusLabel.stringValue = message
        }, completion: { [weak self] outcome in
            guard let self = self, self.workflowID == id else { return }
            self.runner = nil
            if self.quitting { self.workflowID = nil; NSApp.reply(toApplicationShouldTerminate: true); return }
            completion(outcome)
        })
        runner = process; process.start(input: data)
    }
    private func checkedResult(_ outcome: WorkerProcess.Outcome, id: UUID) -> [String: Any]? {
        guard workflowID == id else { return nil }
        if cancelRequested || outcome.cancelled { finishWorkflow(summaryMayBeSent ? "任务已取消；已发送的 API 请求仍可能计费。" : "读取已取消；未发送 API。", id: id); return nil }
        if let failure = outcome.failure { finishWorkflow(failure, id: id); return nil }
        guard let result = outcome.result else { finishWorkflow("工作进程已结束，但未返回合法的最终 JSON。未显示原始输出。", id: id); return nil }
        guard result["ok"] as? Bool == true else {
            let message = (result["error"] as? String).map { safeText($0) } ?? "工作进程未能完成；未显示原始错误。"
            finishWorkflow(message.isEmpty ? "任务未完成。" : message, id: id); return nil
        }
        guard outcome.status == 0 else { finishWorkflow("工作进程异常退出，未接受其结果。", id: id); return nil }
        return result
    }
    private func integer(_ value: Any?) -> Int? {
        guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
              number.doubleValue.isFinite, number.doubleValue >= 0, number.doubleValue < Double(Int.max),
              number.doubleValue.rounded(.towardZero) == number.doubleValue else { return nil }
        return number.intValue
    }
    private func captureFinished(_ outcome: WorkerProcess.Outcome, id: UUID, expectedConversation: String) {
        guard let result = checkedResult(outcome, id: id) else { return }
        guard result["stage"] as? String == "captured", let job = result["job_id"] as? String, UUID(uuidString: job) != nil,
              let rows = integer(result["rows"]), let characters = integer(result["characters"]),
              let name = result["conversation"] as? String, name == expectedConversation,
              let begin = result["window_start"] as? String, let end = result["window_end"] as? String,
              !begin.isEmpty, !end.isEmpty, let limitations = result["limitations"] as? [String] else {
            finishWorkflow("读取结果缺少安全确认字段，或核对的会话名称不一致；未发送 API。", id: id); return
        }
        let alert = NSAlert(); alert.alertStyle = .warning; alert.messageText = "确认发送提取文字并总结？"
        let notes = limitations.isEmpty ? "无额外说明" : limitations.map { "• " + safeText($0, limit: 300) }.prefix(12).joined(separator: "\n")
        alert.informativeText = "会话：\(safeText(name))\n时间：\(safeText(begin)) 至 \(safeText(end))\n消息：\(rows) 条；待发送约 \(characters) 字符（含提示与元数据）\nAPI 主机：\(settings.hostDescription)\n模型：\(settings.model)\n\n将发送全部已提取文字，包括对方内容。API 可能计费；即使之后取消，也不保证停止计费。请确认你有权处理这些内容。\n\n读取限制：\n\(notes)"
        alert.addButton(withTitle: "发送并总结"); alert.addButton(withTitle: "取消")
        alert.buttons.first?.keyEquivalent = ""; alert.buttons.last?.keyEquivalent = "\r"
        consentAlert = alert; statusLabel.stringValue = "读取完成，等待你确认是否向 API 发送全部提取文字…"; updateControls()
        alert.beginSheetModal(for: mainWindow) { [weak self] response in
            guard let self = self, self.workflowID == id else { return }
            self.consentAlert = nil
            guard response == .alertFirstButtonReturn, !self.cancelRequested else { self.finishWorkflow("已取消发送；未读取密钥、未调用 API。", id: id); return }
            self.prepareSummary(job: job, id: id)
        }
    }
    private func prepareSummary(job: String, id: UUID) {
        statusLabel.stringValue = "已确认发送，正在从登录钥匙串读取密钥…"; updateControls()
        let config = settings
        securityQueue.async { [weak self] in
            // Deliberately scoped to this action: no property, disk, log, argv, env, or WebView receives the key.
            let payload = Result { () throws -> Data in
                let key = try LoginKeychain.readForSummary()
                var data = try JSONSerialization.data(withJSONObject: ["operation": "summarize", "job_id": job, "base_url": config.baseURL, "model": config.model, "api_key": key, "consent": true])
                data.append(10); return data
            }
            DispatchQueue.main.async {
                guard let self = self, self.workflowID == id else { return }
                if self.cancelRequested { self.finishWorkflow("已取消发送。", id: id); return }
                switch payload {
                case .failure(let error):
                    self.finishWorkflow((error as? SafeError)?.message ?? "无法安全读取 API 密钥；未调用 API。", id: id)
                case .success(let data):
                    self.summaryMayBeSent = true
                    self.statusLabel.stringValue = "正在发送并总结；取消后已发送的请求仍可能计费…"
                    self.launch(data: data, id: id) { [weak self] outcome in self?.summaryFinished(outcome, id: id, job: job) }
                }
            }
        }
    }
    private func summaryFinished(_ outcome: WorkerProcess.Outcome, id: UUID, job: String) {
        guard let result = checkedResult(outcome, id: id) else { return }
        guard result["stage"] as? String == "complete", let path = result["report_path"] as? String,
              let rows = integer(result["rows"]), let citations = integer(result["citations"]) else {
            finishWorkflow("总结进程未返回有效的报告信息。", id: id); return
        }
        guard let url = validatedReport(path: path, job: job) else {
            finishWorkflow("报告不存在，或不在当前任务的私有 HTML 目录内；未打开其他路径。", id: id); return
        }
        lastReport = url; lastReportJob = job
        finishWorkflow("总结完成：\(rows) 条消息，\(citations) 条原文获引用。报告仅在本机预览。", id: id)
        showReport(url, job: job)
    }
    private func validatedReport(path: String, job: String) -> URL? {
        guard path.hasPrefix("/"), let jobUUID = UUID(uuidString: job) else { return nil }
        let root = APISettings.directory.appendingPathComponent("jobs", isDirectory: true).standardizedFileURL.resolvingSymlinksInPath()
        let url = URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath()
        let folder = url.deletingLastPathComponent()
        guard folder.deletingLastPathComponent().path == root.path,
              UUID(uuidString: folder.lastPathComponent) == jobUUID,
              url.lastPathComponent.range(of: "^review-[0-9a-f]{32}\\.html$", options: .regularExpression) != nil,
              let values = try? url.resourceValues(forKeys: [.isRegularFileKey]), values.isRegularFile == true else { return nil }
        return url
    }
    private func finishWorkflow(_ message: String, id: UUID) {
        guard workflowID == id else { return }
        workflowID = nil; cancelRequested = false; consentAlert = nil; runner = nil
        statusLabel.stringValue = message; updateControls()
    }
    @objc private func cancelTask() {
        guard workflowID != nil, !cancelRequested else { return }
        cancelRequested = true
        statusLabel.stringValue = summaryMayBeSent ? "正在终止任务；已发送的 API 请求仍可能计费…" : "正在取消，等待当前安全操作结束…"
        runner?.cancel(); updateControls()
    }
    @objc private func openLocalRecords() {
        let directory = APISettings.directory.appendingPathComponent("jobs", isDirectory: true)
        do {
            let values = try? directory.resourceValues(forKeys: [.isSymbolicLinkKey])
            guard values?.isSymbolicLink != true else { throw SafeError("本地记录目录是符号链接，已拒绝打开。") }
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: directory.path)
            guard NSWorkspace.shared.open(directory) else { throw SafeError("无法在 Finder 打开本地记录目录。") }
        } catch { showError((error as? SafeError)?.message ?? "无法打开本地记录目录，请检查资料库目录权限。") }
    }
    @objc private func reopenReport() { if let url = lastReport, let job = lastReportJob { showReport(url, job: job) } }
    private func showReport(_ url: URL, job: String) {
        guard let checked = validatedReport(path: url.path, job: job) else { showError("本次报告已移除或路径已变化，未重新打开。"); return }
        let report = ReportWindow(reportURL: checked)
        reports.append(report)
        report.onClose = { [weak self, weak report] in self?.reports.removeAll { $0 === report } }
        report.showWindow(nil); report.window?.makeKeyAndOrderFront(nil)
    }
    private func showError(_ message: String) {
        let alert = NSAlert(); alert.messageText = "请检查后重试"; alert.informativeText = message; alert.addButton(withTitle: "好"); alert.beginSheetModal(for: mainWindow)
    }
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if sender === mainWindow { NSApp.terminate(nil); return false }
        return true
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if quitting { return .terminateLater }
        if workflowID != nil || settingsIO || checkingKey {
            let alert = NSAlert(); alert.alertStyle = .warning; alert.messageText = "任务尚未结束，确定退出？"
            alert.informativeText = "退出会终止活动工作进程。已发送的 API 请求仍可能继续处理并产生费用。"
            alert.addButton(withTitle: "终止并退出"); alert.addButton(withTitle: "继续等待")
            guard alert.runModal() == .alertFirstButtonReturn else { return .terminateCancel }
        }
        if let runner = runner {
            quitting = true; cancelRequested = true; runner.cancel(); updateControls()
            return .terminateLater
        }
        return .terminateNow
    }
    func applicationWillTerminate(_ notification: Notification) { runner?.cancel() }
}

// A top-level AppKit entry point, intentionally not @main, for swiftc -swift-version 5.
signal(SIGPIPE, SIG_IGN)
let application = NSApplication.shared
private let applicationDelegate = AppDelegate()
application.setActivationPolicy(.regular)
application.delegate = applicationDelegate
application.run()
