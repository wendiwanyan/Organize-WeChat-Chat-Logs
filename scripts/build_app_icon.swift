#!/usr/bin/env swift
// Rebuild the original 微信聊天整理 icon with macOS system tools only:
//   swift scripts/build_app_icon.swift
// AppKit draws the master; sips supplies all ten standard iconset representations;
// iconutil packages them. Intermediates are retained in a unique build directory.
// No fonts, external artwork, network, packages, or WeChat branding are used.

import AppKit
import Foundation

let fm = FileManager.default
let root = URL(fileURLWithPath: #filePath).standardizedFileURL
    .deletingLastPathComponent().deletingLastPathComponent()
let assets = root.appendingPathComponent("assets", isDirectory: true)
let scratch = root.appendingPathComponent("build/app-icon-\(UUID().uuidString)", isDirectory: true)
let iconset = scratch.appendingPathComponent("AppIcon.iconset", isDirectory: true)

func publish(_ data: Data, to url: URL) throws {
    // Inspect an existing destination before replacing it; identical outputs stay untouched.
    if fm.fileExists(atPath: url.path), try Data(contentsOf: url) == data { return }
    try data.write(to: url, options: .atomic)
}

func run(_ executable: String, _ arguments: [String]) throws {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: executable)
    process.arguments = arguments
    let output = Pipe()
    process.standardOutput = output
    process.standardError = output
    try process.run()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    guard process.terminationStatus == 0 else {
        let detail = String(data: data, encoding: .utf8) ?? "No diagnostic output"
        throw NSError(domain: "AppIcon", code: Int(process.terminationStatus),
                      userInfo: [NSLocalizedDescriptionKey: "\(executable) failed: \(detail)"])
    }
}

func color(_ hex: UInt32, _ alpha: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat((hex >> 16) & 255) / 255,
            green: CGFloat((hex >> 8) & 255) / 255,
            blue: CGFloat(hex & 255) / 255, alpha: alpha)
}

func rounded(_ x: CGFloat, _ y: CGFloat, _ width: CGFloat, _ height: CGFloat,
             _ radius: CGFloat) -> CGPath {
    CGPath(roundedRect: CGRect(x: x, y: y, width: width, height: height),
           cornerWidth: radius, cornerHeight: radius, transform: nil)
}

func fill(_ context: CGContext, _ path: CGPath, _ value: CGColor) {
    context.addPath(path)
    context.setFillColor(value)
    context.fillPath()
}

func linear(_ context: CGContext, _ path: CGPath, _ colors: [CGColor],
            from start: CGPoint, to end: CGPoint) {
    context.saveGState()
    context.addPath(path)
    context.clip()
    let gradient = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB)!,
                              colors: colors as CFArray, locations: nil)!
    context.drawLinearGradient(gradient, start: start, end: end,
                               options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
    context.restoreGState()
}

func renderMaster() throws -> Data {
    guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 1024,
                                        pixelsHigh: 1024, bitsPerSample: 8,
                                        samplesPerPixel: 4, hasAlpha: true,
                                        isPlanar: false, colorSpaceName: .deviceRGB,
                                        bytesPerRow: 0, bitsPerPixel: 0),
          let graphics = NSGraphicsContext(bitmapImageRep: bitmap) else {
        throw NSError(domain: "AppIcon", code: 1,
                      userInfo: [NSLocalizedDescriptionKey: "Cannot allocate AppKit drawing surface"])
    }
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = graphics
    defer { NSGraphicsContext.restoreGraphicsState() }
    let context = graphics.cgContext
    context.setAllowsAntialiasing(true)
    context.setShouldAntialias(true)
    // Top-left coordinates match the SVG exactly.
    context.translateBy(x: 0, y: 1024)
    context.scaleBy(x: 1, y: -1)

    // Spacious macOS rounded-square silhouette, with a restrained bottom lift.
    // CoreGraphics shadow offsets remain in unflipped device coordinates, so a
    // negative native Y matches the SVG's positive/downward shadow offset.
    let tile = rounded(64, 64, 896, 896, 202)
    context.saveGState()
    context.setShadow(offset: CGSize(width: 0, height: -13), blur: 23, color: color(0x003B34, 0.19))
    fill(context, tile, color(0x087E6B))
    context.restoreGState()
    linear(context, tile, [color(0x25B48D), color(0x0A8873), color(0x075A53)],
           from: CGPoint(x: 145, y: 90), to: CGPoint(x: 870, y: 965))

    // A soft upper-left glow stays inside the tile.
    context.saveGState()
    context.addPath(tile)
    context.clip()
    let glow = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB)!,
                          colors: [color(0xA1FFE0, 0.21), color(0xA1FFE0, 0)] as CFArray,
                          locations: [0, 1])!
    context.drawRadialGradient(glow, startCenter: CGPoint(x: 232, y: 172), startRadius: 0,
                               endCenter: CGPoint(x: 232, y: 172), endRadius: 640,
                               options: .drawsAfterEndLocation)
    context.restoreGState()
    context.saveGState()
    context.addPath(rounded(66, 66, 892, 892, 200))
    context.setStrokeColor(color(0xD2FFEF, 0.18))
    context.setLineWidth(3)
    context.strokePath()
    context.restoreGState()

    // One abstract conversation ribbon, not the paired WeChat speech-balloon mark.
    let bubble = CGMutablePath()
    bubble.move(to: CGPoint(x: 302, y: 308))
    bubble.addLine(to: CGPoint(x: 596, y: 308))
    bubble.addCurve(to: CGPoint(x: 690, y: 402), control1: CGPoint(x: 648, y: 308), control2: CGPoint(x: 690, y: 350))
    bubble.addLine(to: CGPoint(x: 690, y: 560))
    bubble.addCurve(to: CGPoint(x: 596, y: 654), control1: CGPoint(x: 690, y: 612), control2: CGPoint(x: 648, y: 654))
    bubble.addLine(to: CGPoint(x: 352, y: 654))
    bubble.addCurve(to: CGPoint(x: 244, y: 722), control1: CGPoint(x: 317, y: 686), control2: CGPoint(x: 279, y: 711))
    bubble.addCurve(to: CGPoint(x: 231, y: 706), control1: CGPoint(x: 232, y: 726), control2: CGPoint(x: 225, y: 717))
    bubble.addCurve(to: CGPoint(x: 252, y: 636), control1: CGPoint(x: 246, y: 675), control2: CGPoint(x: 251, y: 654))
    bubble.addCurve(to: CGPoint(x: 208, y: 560), control1: CGPoint(x: 224, y: 619), control2: CGPoint(x: 208, y: 592))
    bubble.addLine(to: CGPoint(x: 208, y: 402))
    bubble.addCurve(to: CGPoint(x: 302, y: 308), control1: CGPoint(x: 208, y: 350), control2: CGPoint(x: 250, y: 308))
    bubble.closeSubpath()
    context.saveGState()
    context.setShadow(offset: CGSize(width: 0, height: -14), blur: 23, color: color(0x003F37, 0.18))
    fill(context, bubble, color(0xA7F0D7))
    context.restoreGState()
    linear(context, bubble, [color(0xC7FAE6), color(0x7EDDBE)],
           from: CGPoint(x: 235, y: 310), to: CGPoint(x: 600, y: 720))

    // Folded summary page: large, simple shapes remain readable at 32px.
    let page = CGMutablePath()
    page.move(to: CGPoint(x: 435, y: 236))
    page.addLine(to: CGPoint(x: 662, y: 236))
    page.addCurve(to: CGPoint(x: 682, y: 244), control1: CGPoint(x: 670, y: 236), control2: CGPoint(x: 677, y: 239))
    page.addLine(to: CGPoint(x: 764, y: 326))
    page.addCurve(to: CGPoint(x: 772, y: 346), control1: CGPoint(x: 769, y: 331), control2: CGPoint(x: 772, y: 338))
    page.addLine(to: CGPoint(x: 772, y: 722))
    page.addCurve(to: CGPoint(x: 720, y: 774), control1: CGPoint(x: 772, y: 751), control2: CGPoint(x: 749, y: 774))
    page.addLine(to: CGPoint(x: 435, y: 774))
    page.addCurve(to: CGPoint(x: 383, y: 722), control1: CGPoint(x: 406, y: 774), control2: CGPoint(x: 383, y: 751))
    page.addLine(to: CGPoint(x: 383, y: 288))
    page.addCurve(to: CGPoint(x: 435, y: 236), control1: CGPoint(x: 383, y: 259), control2: CGPoint(x: 406, y: 236))
    page.closeSubpath()
    context.saveGState()
    context.setShadow(offset: CGSize(width: 0, height: -18), blur: 30, color: color(0x003F38, 0.25))
    fill(context, page, color(0xFAFFFC))
    context.restoreGState()
    linear(context, page, [color(0xFFFFFF), color(0xECF8F1)],
           from: CGPoint(x: 420, y: 260), to: CGPoint(x: 755, y: 774))

    let fold = CGMutablePath()
    fold.move(to: CGPoint(x: 665, y: 238))
    fold.addLine(to: CGPoint(x: 770, y: 343))
    fold.addLine(to: CGPoint(x: 693, y: 343))
    fold.addCurve(to: CGPoint(x: 665, y: 315), control1: CGPoint(x: 678, y: 343), control2: CGPoint(x: 665, y: 330))
    fold.closeSubpath()
    fill(context, fold, color(0xD0EBDE))

    fill(context, rounded(438, 365, 104, 22, 11), color(0x26967C))
    fill(context, rounded(438, 440, 264, 24, 12), color(0x176E60))
    fill(context, rounded(438, 506, 224, 24, 12), color(0x176E60))
    fill(context, rounded(438, 572, 184, 24, 12), color(0x176E60))
    fill(context, rounded(438, 674, 116, 17, 8.5), color(0xB3D6C8))

    // A warm source/citation seal, deliberately secondary to the page.
    let badge = rounded(668, 641, 142, 142, 43)
    context.saveGState()
    context.setShadow(offset: CGSize(width: 0, height: -9), blur: 15, color: color(0x78520E, 0.23))
    fill(context, badge, color(0xF5B73E))
    context.restoreGState()
    linear(context, badge, [color(0xFFDC79), color(0xF4AD32)],
           from: CGPoint(x: 689, y: 648), to: CGPoint(x: 788, y: 785))
    // Two crisp quotation marks; no text rendering or font dependence.
    for x: CGFloat in [701, 747] {
        let quote = CGMutablePath()
        quote.move(to: CGPoint(x: x + 3, y: 683))
        quote.addLine(to: CGPoint(x: x + 27, y: 683))
        quote.addCurve(to: CGPoint(x: x + 30, y: 686), control1: CGPoint(x: x + 29, y: 683), control2: CGPoint(x: x + 30, y: 684))
        quote.addLine(to: CGPoint(x: x + 30, y: 713))
        quote.addCurve(to: CGPoint(x: x + 7, y: 742), control1: CGPoint(x: x + 30, y: 728), control2: CGPoint(x: x + 21, y: 739))
        quote.addLine(to: CGPoint(x: x + 3, y: 733))
        quote.addCurve(to: CGPoint(x: x + 15, y: 715), control1: CGPoint(x: x + 12, y: 729), control2: CGPoint(x: x + 15, y: 723))
        quote.addLine(to: CGPoint(x: x + 3, y: 715))
        quote.addCurve(to: CGPoint(x: x, y: 712), control1: CGPoint(x: x + 1, y: 715), control2: CGPoint(x: x, y: 714))
        quote.addLine(to: CGPoint(x: x, y: 686))
        quote.addCurve(to: CGPoint(x: x + 3, y: 683), control1: CGPoint(x: x, y: 684), control2: CGPoint(x: x + 1, y: 683))
        quote.closeSubpath()
        fill(context, quote, color(0x805019))
    }

    context.flush()
    guard let png = bitmap.representation(using: .png, properties: [:]) else {
        throw NSError(domain: "AppIcon", code: 2,
                      userInfo: [NSLocalizedDescriptionKey: "AppKit could not encode PNG"])
    }
    return png
}

// This is the same composition and geometry as the native renderer above.
// SVG filters approximate CoreGraphics' native shadow softness.
let svg = #"""
<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024" fill="none">
  <title>微信聊天整理 — conversation, digest, citations</title>
  <desc>Original jade macOS tile with a mint conversation ribbon, white folded summary page, and amber quotation seal. No official WeChat logo or external artwork.</desc>
  <defs>
    <linearGradient id="jade" x1="145" y1="90" x2="870" y2="965" gradientUnits="userSpaceOnUse"><stop stop-color="#25B48D"/><stop offset=".5" stop-color="#0A8873"/><stop offset="1" stop-color="#075A53"/></linearGradient>
    <radialGradient id="glow" cx="232" cy="172" r="640" gradientUnits="userSpaceOnUse"><stop stop-color="#A1FFE0" stop-opacity=".21"/><stop offset="1" stop-color="#A1FFE0" stop-opacity="0"/></radialGradient>
    <linearGradient id="mint" x1="235" y1="310" x2="600" y2="720" gradientUnits="userSpaceOnUse"><stop stop-color="#C7FAE6"/><stop offset="1" stop-color="#7EDDBE"/></linearGradient>
    <linearGradient id="paper" x1="420" y1="260" x2="755" y2="774" gradientUnits="userSpaceOnUse"><stop stop-color="white"/><stop offset="1" stop-color="#ECF8F1"/></linearGradient>
    <linearGradient id="amber" x1="689" y1="648" x2="788" y2="785" gradientUnits="userSpaceOnUse"><stop stop-color="#FFDC79"/><stop offset="1" stop-color="#F4AD32"/></linearGradient>
    <filter id="tileShadow" x="0" y="0" width="1024" height="1024" filterUnits="userSpaceOnUse"><feDropShadow dx="0" dy="13" stdDeviation="11.5" flood-color="#003B34" flood-opacity=".19"/></filter>
    <filter id="bubbleShadow" x="145" y="260" width="620" height="530" filterUnits="userSpaceOnUse"><feDropShadow dx="0" dy="14" stdDeviation="11.5" flood-color="#003F37" flood-opacity=".18"/></filter>
    <filter id="pageShadow" x="320" y="190" width="520" height="660" filterUnits="userSpaceOnUse"><feDropShadow dx="0" dy="18" stdDeviation="15" flood-color="#003F38" flood-opacity=".25"/></filter>
    <filter id="badgeShadow" x="630" y="610" width="220" height="220" filterUnits="userSpaceOnUse"><feDropShadow dx="0" dy="9" stdDeviation="7.5" flood-color="#78520E" flood-opacity=".23"/></filter>
  </defs>
  <rect x="64" y="64" width="896" height="896" rx="202" fill="url(#jade)" filter="url(#tileShadow)"/>
  <rect x="64" y="64" width="896" height="896" rx="202" fill="url(#glow)"/>
  <rect x="66" y="66" width="892" height="892" rx="200" stroke="#D2FFEF" stroke-opacity=".18" stroke-width="3"/>
  <path d="M302 308H596C648 308 690 350 690 402V560C690 612 648 654 596 654H352C317 686 279 711 244 722C232 726 225 717 231 706C246 675 251 654 252 636C224 619 208 592 208 560V402C208 350 250 308 302 308Z" fill="url(#mint)" filter="url(#bubbleShadow)"/>
  <path d="M435 236H662C670 236 677 239 682 244L764 326C769 331 772 338 772 346V722C772 751 749 774 720 774H435C406 774 383 751 383 722V288C383 259 406 236 435 236Z" fill="url(#paper)" filter="url(#pageShadow)"/>
  <path d="M665 238L770 343H693C678 343 665 330 665 315Z" fill="#D0EBDE"/>
  <rect x="438" y="365" width="104" height="22" rx="11" fill="#26967C"/>
  <g fill="#176E60"><rect x="438" y="440" width="264" height="24" rx="12"/><rect x="438" y="506" width="224" height="24" rx="12"/><rect x="438" y="572" width="184" height="24" rx="12"/></g>
  <rect x="438" y="674" width="116" height="17" rx="8.5" fill="#B3D6C8"/>
  <rect x="668" y="641" width="142" height="142" rx="43" fill="url(#amber)" filter="url(#badgeShadow)"/>
  <g fill="#805019"><path id="quote" d="M704 683H728C730 683 731 684 731 686V713C731 728 722 739 708 742L704 733C713 729 716 723 716 715H704C702 715 701 714 701 712V686C701 684 702 683 704 683Z"/><use href="#quote" transform="translate(46)"/></g>
</svg>
"""#

do {
    try fm.createDirectory(at: assets, withIntermediateDirectories: true)
    try fm.createDirectory(at: iconset, withIntermediateDirectories: true)
    let master = assets.appendingPathComponent("app-icon.png")
    try publish(renderMaster(), to: master)
    try publish(Data((svg + "\n").utf8), to: assets.appendingPathComponent("app-icon.svg"))
    let representations: [(String, Int)] = [
        ("icon_16x16.png", 16), ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32), ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128), ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256), ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512), ("icon_512x512@2x.png", 1024)
    ]
    for (name, pixels) in representations {
        try run("/usr/bin/sips", ["--resampleHeightWidth", String(pixels), String(pixels),
                                  master.path, "--out", iconset.appendingPathComponent(name).path])
    }
    let packed = scratch.appendingPathComponent("AppIcon.icns")
    try run("/usr/bin/iconutil", ["--convert", "icns", "--output", packed.path, iconset.path])
    try publish(Data(contentsOf: packed), to: assets.appendingPathComponent("AppIcon.icns"))
    print("Built assets/app-icon.svg, assets/app-icon.png (1024×1024), assets/AppIcon.icns")
    print("Retained iconset for inspection: \(iconset.path)")
} catch {
    fputs("Icon build failed: \(error.localizedDescription)\n", stderr)
    exit(1)
}
