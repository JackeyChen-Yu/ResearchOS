import AppKit
import UniformTypeIdentifiers
import WebKit

private struct EngineSession: Decodable {
    let port: Int
    let token: String

    var url: URL? {
        guard (1...65535).contains(port), token.count >= 32 else { return nil }
        return URL(string: "http://127.0.0.1:\(port)/")
    }
}

@MainActor
private final class Workbench: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKDownloadDelegate, WKUIDelegate {
    private let window = NSWindow(
        contentRect: NSRect(x: 0, y: 0, width: 1200, height: 820),
        styleMask: [.titled, .closable, .miniaturizable, .resizable],
        backing: .buffered, defer: false
    )
    private let status = NSTextField(labelWithString: "正在启动本地研究工作台…")
    private let spinner = NSProgressIndicator()
    private var web: WKWebView?
    private var session: EngineSession?
    private var engine: Process?
    private var control: FileHandle?
    private var startupTimeout: Task<Void, Never>?
    private var magnificationMonitor: Any?
    private var closing = false

    private let data: URL = {
        if let override = ProcessInfo.processInfo.environment["RESEARCHOS_APP_DATA"], !override.isEmpty {
            return URL(fileURLWithPath: override, isDirectory: true)
        }
        return FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("ResearchOS", isDirectory: true)
    }()

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "ResearchOS"
        window.minSize = NSSize(width: 740, height: 510)
        window.isReleasedWhenClosed = false
        window.center()
        window.setFrameAutosaveName("ResearchOS.Workbench")
        window.toolbarStyle = .unifiedCompact
        window.toolbar = NSToolbar(identifier: "ResearchOS.WorkbenchToolbar")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate()
        installMenus()
        magnificationMonitor = NSEvent.addLocalMonitorForEvents(matching: .magnify) { [weak self] event in
            guard let self, event.window === self.window, let view = self.web, self.isLocal(view.url),
                  event.magnification.isFinite else { return event }
            let point = view.convert(event.locationInWindow, from: nil)
            guard view.bounds.contains(point) else { return event }
            let y = view.isFlipped ? point.y : view.bounds.height - point.y
            view.evaluateJavaScript("""
                window.dispatchEvent(new CustomEvent('researchos:pdf-magnify', {
                    detail: { x: \(point.x), y: \(y), delta: \(event.magnification) }
                }))
                """)
            return nil
        }
        showStatus("正在启动本地研究工作台…", waiting: true)
        startEngine()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) {
        closing = true
        startupTimeout?.cancel()
        if let magnificationMonitor { NSEvent.removeMonitor(magnificationMonitor) }
        try? control?.close()
    }

    private func showStatus(_ message: String, waiting: Bool) {
        let host = NSView()
        status.stringValue = message
        status.font = .systemFont(ofSize: 14, weight: .medium)
        status.textColor = .secondaryLabelColor
        status.alignment = .center
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        if waiting { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
        let stack = NSStackView(views: [spinner, status])
        stack.orientation = .vertical
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        host.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: host.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: host.centerYAnchor),
        ])
        window.contentView = host
    }

    private func startEngine() {
        let helper = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Helpers/researchos-engine.app", isDirectory: true)
        guard let resources = Bundle.main.resourceURL,
              let executable = Bundle(url: helper)?.executableURL,
              FileManager.default.isExecutableFile(atPath: executable.path) else {
            showStatus("应用资源不完整，请重新安装 ResearchOS。", waiting: false)
            return
        }
        let process = Process()
        let output = Pipe()
        let input = Pipe()
        let logURL = data.appendingPathComponent("desktop.log")
        do {
            try FileManager.default.createDirectory(
                at: data, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700]
            )
            if !FileManager.default.fileExists(atPath: logURL.path) {
                _ = FileManager.default.createFile(
                    atPath: logURL.path, contents: nil, attributes: [.posixPermissions: 0o600]
                )
            }
            let log = try FileHandle(forWritingTo: logURL)
            try log.truncate(atOffset: 0)
            process.executableURL = executable
            process.arguments = ["--app-data", data.path, "--web-dir", resources.appendingPathComponent("web").path]
            process.standardInput = input
            process.standardOutput = output
            process.standardError = log
            process.terminationHandler = { [weak self] _ in
                Task { @MainActor in self?.engineStopped() }
            }
            try process.run()
            engine = process
            control = input.fileHandleForWriting
        } catch {
            showStatus("无法启动本地服务。请在菜单中打开数据目录查看 desktop.log。", waiting: false)
            return
        }
        startupTimeout = Task { [weak self] in
            try? await Task.sleep(for: .seconds(35))
            guard !Task.isCancelled, let self, self.session == nil else { return }
            try? self.control?.close()
            self.showStatus("本地服务启动超时。请在菜单中打开数据目录查看 desktop.log。", waiting: false)
        }
        Task { [weak self] in
            do {
                for try await line in output.fileHandleForReading.bytes.lines {
                    let session = try JSONDecoder().decode(EngineSession.self, from: Data(line.utf8))
                    guard let url = session.url else { break }
                    self?.openWorkbench(session, url: url)
                    return
                }
            } catch {
                self?.engineStopped()
            }
        }
    }

    private func engineStopped() {
        startupTimeout?.cancel()
        guard !closing else { return }
        session = nil
        showStatus("本地服务已停止。请在菜单中打开数据目录查看 desktop.log。", waiting: false)
    }

    private func openWorkbench(_ session: EngineSession, url: URL) {
        startupTimeout?.cancel()
        self.session = session
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = self
        view.uiDelegate = self
        self.web = view
        window.contentView = view
        var request = URLRequest(url: url)
        request.setValue(session.token, forHTTPHeaderField: "X-ResearchOS-Desktop")
        view.load(request)
    }

    private func isLocal(_ url: URL?) -> Bool {
        guard let url, let expected = session?.url else { return false }
        return url.scheme == expected.scheme && url.host == expected.host && url.port == expected.port
    }

    func webView(
        _ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping @MainActor @Sendable ([URL]?) -> Void
    ) {
        guard frame.isMainFrame, isLocal(frame.request.url) else {
            completionHandler(nil)
            return
        }
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.pdf]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.beginSheetModal(for: window) { result in
            completionHandler(result == .OK ? panel.urls : nil)
        }
    }

    func webView(
        _ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        let url = action.request.url
        if isLocal(url) {
            decisionHandler(action.shouldPerformDownload ? .download : .allow)
        } else {
            if action.navigationType == .linkActivated, let url, url.scheme == "https" {
                NSWorkspace.shared.open(url)
            }
            decisionHandler(.cancel)
        }
    }

    func webView(
        _ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        guard isLocal(response.response.url) else {
            decisionHandler(.cancel)
            return
        }
        let http = response.response as? HTTPURLResponse
        let disposition = http?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        decisionHandler(disposition.lowercased().hasPrefix("attachment") ? .download : .allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(
        _ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
        completionHandler: @escaping (URL?) -> Void
    ) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.beginSheetModal(for: window) { result in
            completionHandler(result == .OK ? panel.url : nil)
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        if let session, let url = session.url { openWorkbench(session, url: url) }
    }

    private func menu(_ title: String, items: [NSMenuItem], within bar: NSMenu) {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        let submenu = NSMenu(title: title)
        items.forEach(submenu.addItem)
        item.submenu = submenu
        bar.addItem(item)
    }

    private func command(_ title: String, _ action: Selector, _ key: String = "") -> NSMenuItem {
        NSMenuItem(title: title, action: action, keyEquivalent: key)
    }

    private func installMenus() {
        let main = NSMenu()
        let settings = command("设置…", #selector(showSettings), ",")
        settings.target = self
        menu("ResearchOS", items: [
            command("关于 ResearchOS", #selector(NSApplication.orderFrontStandardAboutPanel(_:))),
            .separator(),
            settings,
            .separator(),
            command("退出 ResearchOS", #selector(NSApplication.terminate(_:)), "q"),
        ], within: main)
        let new = command("新建研究", #selector(newResearch), "n")
        let folder = command("打开数据目录", #selector(revealData))
        for item in [new, folder] { item.target = self }
        menu("文件", items: [new, .separator(), folder], within: main)
        menu("编辑", items: [
            command("撤销", Selector(("undo:")), "z"),
            command("剪切", #selector(NSText.cut(_:)), "x"),
            command("复制", #selector(NSText.copy(_:)), "c"),
            command("粘贴", #selector(NSText.paste(_:)), "v"),
            command("全选", #selector(NSText.selectAll(_:)), "a"),
        ], within: main)
        let sidebar = command("显示或隐藏边栏", #selector(toggleSidebar), "s")
        sidebar.keyEquivalentModifierMask = [.command, .control]
        sidebar.target = self
        menu("显示", items: [sidebar], within: main)
        menu("窗口", items: [
            command("关闭", #selector(NSWindow.performClose(_:)), "w"),
            command("最小化", #selector(NSWindow.performMiniaturize(_:)), "m"),
            command("缩放", #selector(NSWindow.performZoom(_:))),
        ], within: main)
        NSApp.mainMenu = main
        NSApp.windowsMenu = main.items.last?.submenu
    }

    @objc private func newResearch() {
        web?.evaluateJavaScript("window.dispatchEvent(new Event('researchos:new'))", completionHandler: nil)
    }

    @objc private func toggleSidebar() {
        web?.evaluateJavaScript("window.dispatchEvent(new Event('researchos:sidebar'))", completionHandler: nil)
    }

    @objc private func revealData() { NSWorkspace.shared.open(data) }

    @objc private func showSettings() {
        web?.evaluateJavaScript("window.dispatchEvent(new Event('researchos:settings'))", completionHandler: nil)
    }
}

@main
struct ResearchOS {
    @MainActor
    static func main() {
        let app = NSApplication.shared
        let workbench = Workbench()
        app.setActivationPolicy(.regular)
        app.delegate = workbench
        withExtendedLifetime(workbench) { app.run() }
    }
}
