// Test-only tail concatenated with ChatDigest.swift BEFORE its AppKit entry point.
// Never packaged. It creates only synthetic views: no Keychain, AX, chat or API.
private func smokeFail(_ message: String) -> Never {
    fputs("NATIVE SMOKE FAILED: \(message)\n", stderr)
    exit(1)
}
private extension AppDelegate {
    func smokeForm(_ destination: URL) {
        makeMenus(); makeMainWindow(); checkingKey = false; hasKey = false; updateControls()
        mainWindow.contentView?.layoutSubtreeIfNeeded()
        guard startDate.dateValue < endDate.dateValue, startButton.isEnabled,
              !cancelButton.isEnabled, !reportButton.isEnabled else { smokeFail("initial form state") }
        guard let content = mainWindow.contentView,
              let bitmap = content.bitmapImageRepForCachingDisplay(in: content.bounds) else { smokeFail("form bitmap") }
        content.cacheDisplay(in: content.bounds, to: bitmap)
        let image = NSImage(size: content.bounds.size)
        image.lockFocus()
        NSColor.windowBackgroundColor.setFill(); content.bounds.fill()
        NSImage(size: content.bounds.size, flipped: false) { rect in bitmap.draw(in: rect); return true }.draw(in: content.bounds)
        image.unlockFocus()
        guard let tiff = image.tiffRepresentation, let composed = NSBitmapImageRep(data: tiff),
              let png = composed.representation(using: .png, properties: [:]) else { smokeFail("form PNG") }
        do { try png.write(to: destination) } catch { smokeFail("form PNG save") }
    }
}
private extension ReportWindow {
    func smokeEvaluate(_ js: String, _ completion: @escaping ([String: Any]) -> Void) {
        webView.evaluateJavaScript(js) { result, error in
            if error != nil { smokeFail("WebKit JavaScript evaluation") }
            guard let value = result as? [String: Any] else { smokeFail("WebKit result type") }
            completion(value)
        }
    }
}
private final class SmokeDelegate: NSObject, NSApplicationDelegate {
    private var form: AppDelegate?
    private var report: ReportWindow?
    private var process: WorkerProcess?
    private var attempts = 0
    private var browserPassed = false, bridgePassed = false
    private let output = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
    func applicationDidFinishLaunching(_ notification: Notification) {
        let form = AppDelegate(); self.form = form
        form.smokeForm(output.appendingPathComponent("native-form.png"))
        for invalid in ["http://example.invalid", "https://u:p@example.invalid", "https://example.invalid/?key=fictional", "https://example.invalid/#fragment"] {
            if (try? APISettings(baseURL: invalid, model: "fictional").validated()) != nil { smokeFail("API settings validation") }
        }
        guard (try? APISettings().validated()) != nil,
              (try? APISettings(baseURL: "http://127.0.0.1:1234/v1", model: "fictional").validated()) != nil else { smokeFail("valid API settings") }
        report = ReportWindow(reportURL: URL(fileURLWithPath: CommandLine.arguments[1]))
        report?.window?.title = "功能自检 · 仅虚构内容 · 不调用 API"
        report?.window?.orderFrontRegardless() // Visible WebKit is necessary for requestAnimationFrame.
        let script = URL(fileURLWithPath: CommandLine.arguments[3])
        let runner = WorkerProcess(executable: URL(fileURLWithPath: CommandLine.arguments[4]), script: script,
                                   progress: { _ in smokeFail("unexpected progress") }, completion: { [weak self] result in
            guard result.status == 1, result.failure == nil, !result.cancelled,
                  result.result?["ok"] as? Bool == false,
                  result.result?["error"] as? String == "未知应用操作。" else { smokeFail("isolated JSON worker bridge") }
            self?.bridgePassed = true; self?.finish()
        })
        process = runner
        runner.start(input: Data("{\"operation\":\"invalid-native-smoke\"}\n".utf8))
        inspectReady()
        DispatchQueue.main.asyncAfter(deadline: .now() + 25) { smokeFail("timeout") }
    }
    private func inspectReady() {
        attempts += 1
        guard attempts < 40, let report = report else { smokeFail("report did not load") }
        report.smokeEvaluate("({ready:document.readyState, count:document.querySelectorAll('a.citation').length})") { [weak self] value in
            guard let self = self else { return }
            if value["ready"] as? String != "complete" || value["count"] as? Int != 3 {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self.inspectReady() }; return
            }
            self.testHoverAndSearch()
        }
    }
    private func testHoverAndSearch() {
        report?.smokeEvaluate("""
        (()=>{const a=document.querySelector('a.citation');a.scrollIntoView();a.dispatchEvent(new PointerEvent('pointerenter',{pointerType:'mouse'}));
        const t=document.getElementById('citation-tooltip'),s=document.getElementById('source-search');
        const hover=!t.hidden && t.querySelector('.tooltip-text').textContent.includes('虚构');
        const jsEnabled=!s.disabled && !a.hasAttribute('title');
        s.value='NO_SYNTHETIC_MATCH_123';s.dispatchEvent(new Event('input'));
        const search=[...document.querySelectorAll('.source-card')].every(c=>c.hidden);
        document.querySelectorAll('a.citation')[2].click();
        return {hover: hover,jsEnabled:jsEnabled,search:search};})()
        """) { [weak self] value in
            guard value["hover"] as? Bool == true, value["jsEnabled"] as? Bool == true,
                  value["search"] as? Bool == true else { smokeFail("CSP/hover/search") }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { self?.testClickAndBack() }
        }
    }
    private func testClickAndBack() {
        report?.smokeEvaluate("""
        (()=>{const a=document.querySelectorAll('a.citation')[2],c=document.getElementById(a.dataset.source),b=c.querySelector('a.source-back');
        const v={hash:location.hash==='#'+c.id,highlight:c.classList.contains('is-active'),visible:!c.hidden,
        back:b.getAttribute('href')==='#'+a.id,cleared:document.getElementById('source-search').value===''};b.click();return v;})()
        """) { [weak self] value in
            for flag in ["hash", "highlight", "visible", "back", "cleared"] {
                guard value[flag] as? Bool == true else { smokeFail("citation click/back: " + flag) }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) {
                self?.report?.smokeEvaluate("({returned:location.hash==='#'+document.querySelectorAll('a.citation')[2].id,highlightCleared:!document.querySelector('.source-card.is-active')})") { value in
                    guard value["returned"] as? Bool == true, value["highlightCleared"] as? Bool == true else { smokeFail("return to exact citation: " + String(describing: value)) }
                    self?.browserPassed = true; self?.finish()
                }
            }
        }
    }
    private func finish() {
        guard browserPassed, bridgePassed else { return }
        print("Native form, API URL validation, isolated worker bridge, WebKit CSP/hover/search/click/exact return: PASS")
        exit(0)
    }
}
signal(SIGPIPE, SIG_IGN)
private let smokeApplication = NSApplication.shared
private let smokeDelegate = SmokeDelegate()
smokeApplication.setActivationPolicy(.prohibited)
smokeApplication.delegate = smokeDelegate
smokeApplication.run()
