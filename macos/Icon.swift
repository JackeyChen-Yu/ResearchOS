import AppKit

let target = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)

func color(_ red: Double, _ green: Double, _ blue: Double) -> NSColor {
    NSColor(srgbRed: red, green: green, blue: blue, alpha: 1)
}

func drawIcon(pixels: Int) -> Data? {
    guard let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8,
        samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
        bytesPerRow: 0, bitsPerPixel: 0
    ), let graphics = NSGraphicsContext(bitmapImageRep: bitmap) else { return nil }
    NSGraphicsContext.saveGraphicsState()
    defer { NSGraphicsContext.restoreGraphicsState() }
    NSGraphicsContext.current = graphics
    let scale = CGFloat(pixels) / 1024
    let transform = AffineTransform(scaleByX: scale, byY: scale)
    (transform as NSAffineTransform).concat()

    let tile = NSBezierPath(
        roundedRect: NSRect(x: 74, y: 74, width: 876, height: 876), xRadius: 198, yRadius: 198
    )
    NSGradient(starting: color(0.11, 0.26, 0.65), ending: color(0.31, 0.52, 0.98))?
        .draw(in: tile, angle: 75)
    let nodes = [NSPoint(x: 283, y: 377), NSPoint(x: 495, y: 651), NSPoint(x: 738, y: 478)]
    let trace = NSBezierPath()
    trace.move(to: nodes[0])
    for node in nodes.dropFirst() { trace.line(to: node) }
    trace.lineWidth = 44
    trace.lineCapStyle = .round
    trace.lineJoinStyle = .round
    color(0.75, 0.88, 1).setStroke()
    trace.stroke()
    for node in nodes {
        NSColor.white.setFill()
        NSBezierPath(ovalIn: NSRect(x: node.x - 65, y: node.y - 65, width: 130, height: 130)).fill()
    }
    return bitmap.representation(using: .png, properties: [:])
}

for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let suffix = scale == 1 ? "" : "@2x"
        let file = target.appendingPathComponent("icon_\(size)x\(size)\(suffix).png")
        guard let png = drawIcon(pixels: size * scale) else { exit(1) }
        try png.write(to: file)
    }
}
