import Foundation
#if canImport(Darwin)
import Darwin
#endif

struct EngineSession: Decodable {
    let port: Int
    let token: String
    private static let tokenCharacters = CharacterSet(
        charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
    )

    var url: URL? {
        guard (1...65535).contains(port), (32...128).contains(token.utf8.count),
              token.unicodeScalars.allSatisfy(Self.tokenCharacters.contains) else { return nil }
        return URL(string: "http://127.0.0.1:\(port)/")
    }

    func contains(_ candidate: URL?) -> Bool {
        guard let candidate, let expected = url else { return false }
        return candidate.scheme == expected.scheme && candidate.host == expected.host &&
            candidate.port == port && candidate.user == nil && candidate.password == nil
    }

    // WK navigation is distinct from fetch(). Only the initial document and
    // explicit exports may navigate the main frame; an API error must never
    // replace the editor with a JSON document.
    func isExport(_ candidate: URL?) -> Bool {
        guard let candidate, contains(candidate),
              let parts = URLComponents(url: candidate, resolvingAgainstBaseURL: false) else { return false }
        let path = parts.percentEncodedPath.split(separator: "/", omittingEmptySubsequences: false)
        if parts.percentEncodedPath == "/api/library/export" { return true }
        if path.count == 6, path[0].isEmpty, path[1] == "api", path[2] == "library",
           path[4] == "structure", path[5] == "export" {
            let hex = Set("0123456789abcdef".utf8)
            let query = parts.queryItems ?? []
            guard query.count == 2, let digest = query.first(where: { $0.name == "sha256" })?.value,
                  let format = query.first(where: { $0.name == "format" })?.value else { return false }
            return path[3].utf8.count == 32 && path[3].utf8.allSatisfy(hex.contains) &&
                digest.utf8.count == 64 && digest.utf8.allSatisfy(hex.contains) &&
                (format == "json" || format == "md")
        }
        guard path.count == 5, path[0].isEmpty, path[1] == "api", !path[3].isEmpty,
              parts.queryItems?.contains(URLQueryItem(name: "download", value: "true")) == true else { return false }
        return (path[2] == "runs" && path[4] == "report") ||
            (path[2] == "library" && path[4] == "pdf")
    }

    func isAttachment(_ candidate: URL?, status: Int, disposition: String?) -> Bool {
        guard status == 200, isExport(candidate), let disposition else { return false }
        return disposition.components(separatedBy: ";")[0]
            .trimmingCharacters(in: .whitespaces).lowercased() == "attachment"
    }
}

enum WorkbenchBridge {
    // WebKit awaits the page's check of all jobs. Only these states may leave
    // the page, even if a future hook throws or returns an unexpected payload.
    static let closeState = """
        try {
            if (typeof window.researchOSCloseState !== 'function') {
                const clean = window.dispatchEvent(new Event('researchos:query-close', {cancelable: true}))
                return clean ? 'unknown' : 'edits'
            }
            const state = await window.researchOSCloseState()
            return ['safe', 'edits', 'active', 'both'].includes(state) ? state : 'unknown'
        } catch {
            return 'unknown'
        }
        """

    static let disconnect = """
        (() => {
            try {
                const policy = document.createElement('meta')
                policy.httpEquiv = 'Content-Security-Policy'
                policy.content = "connect-src 'none'; form-action 'none'"
                document.head.append(policy)
            } finally {
                window.dispatchEvent(new Event('researchos:disconnected'))
            }
        })()
        """
}

enum CloseState: String {
    case safe, edits, active, both, unknown

    var warning: (title: String, detail: String)? {
        switch self {
        case .safe:
            return nil
        case .edits:
            return ("还有未保存的修改", "退出会丢失未保存的内容。请先保存修改，或复制需要保留的文字。")
        case .active:
            return ("请确认操作已完成", "退出可能中断正在执行或排队的研究，也可能打断保存修改、恢复备份等操作。请返回工作台确认进度。")
        case .both:
            return ("请确认操作进度并保存修改", "退出可能中断研究、保存修改或恢复备份等操作，还会丢失未保存的内容。")
        case .unknown:
            return ("无法确认工作台状态", "退出可能中断研究或丢失未保存的内容。请先检查研究进度并保留修改。")
        }
    }

    func exitWarning(pendingWrites: Bool) -> (title: String, detail: String)? {
        guard pendingWrites else { return warning }
        let detail = "退出会中断文件下载，保存的文件可能不完整。请等待导出完成后再退出。"
        guard let other = warning else { return ("文件正在下载", detail) }
        return (other.title, other.detail + "\n" + detail)
    }
}

// Keep the chooser separate from writes that WebKit has actually been allowed
// to start. Retain each writer until its terminal callback, never its file URL.
struct ExportWrites<Transfer: AnyObject, Panel: AnyObject> {
    enum End { case completed, cancelled, failed }

    private var choosing: (transfer: Transfer, panel: Panel)?
    private var writing: [ObjectIdentifier: Transfer] = [:]
    private(set) var failurePending = false

    var hasOpenPanel: Bool { choosing != nil }
    var pendingWrites: Bool { !writing.isEmpty }

    mutating func recordFailure() {
        failurePending = true
    }

    // A save panel or an asynchronous quit check may outlive the failed writer.
    // Consume the notice only when it can be shown, either alone or on quit.
    mutating func takeFailure(checkingExit: Bool, sheetAttached: Bool) -> Bool {
        guard failurePending, !checkingExit, !sheetAttached, !hasOpenPanel else { return false }
        failurePending = false
        return true
    }

    mutating func exitWarning(_ state: CloseState) -> (title: String, detail: String)? {
        let warning = state.exitWarning(pendingWrites: pendingWrites)
        guard failurePending else { return warning }
        failurePending = false
        let detail = "有文件导出失败，已保存的文件可能不完整。请重新导出。"
        guard let other = warning else { return ("文件导出失败", detail) }
        return (other.title, other.detail + "\n" + detail)
    }

    mutating func present(_ panel: Panel, for transfer: Transfer) -> Bool {
        guard choosing == nil, writing[ObjectIdentifier(transfer)] == nil else { return false }
        choosing = (transfer, panel)
        return true
    }

    mutating func select(_ url: URL?, in panel: Panel, for transfer: Transfer) -> URL? {
        guard choosing?.panel === panel, choosing?.transfer === transfer else { return nil }
        choosing = nil
        guard let url, url.isFileURL else { return nil }
        writing[ObjectIdentifier(transfer)] = transfer
        return url
    }

    mutating func finish(_ transfer: Transfer, result: End = .completed) -> Panel? {
        let started = writing.removeValue(forKey: ObjectIdentifier(transfer)) != nil
        // Cancelling the chooser is intentional. After hand-off, even WebKit's
        // cancellation error can mean the network process lost a partial file.
        if result == .failed || (started && result == .cancelled) { recordFailure() }
        guard let current = choosing, current.transfer === transfer else { return nil }
        choosing = nil
        return current.panel
    }

    mutating func reset(quitting: Bool) -> (panel: Panel?, writers: [Transfer]) {
        // The delegate is detached before cancel(), so no later callback can
        // report an interrupted write on engine failure or renderer recovery.
        if pendingWrites && !quitting { recordFailure() }
        let interrupted = (choosing?.panel, Array(writing.values))
        choosing = nil
        writing.removeAll()
        return interrupted
    }
}

#if canImport(Darwin)
private enum DesktopLaunchError: Error {
    case dataInUse
    static let busyExit: Int32 = 75 // researchos.desktop.BUSY_EXIT
    static let busyMessage = "此数据目录已由另一个 ResearchOS 实例使用。请返回已有窗口，或稍后重新启动。"
}

func openDesktopLog(_ url: URL) throws -> FileHandle {
    // Check the open descriptor before truncating. Never follow a redirected
    // log, truncate a hard-linked file, or block on a pipe at launch.
    // Keep this lock on the helper's inherited stderr so a second launcher
    // can't truncate its log before Python checks the data directory lock.
    let fd = url.path.withCString {
        Darwin.open($0, O_WRONLY | O_CREAT | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK | O_EXLOCK, 0o600)
    }
    if fd < 0 && errno == EWOULDBLOCK { throw DesktopLaunchError.dataInUse }
    guard fd >= 0 else { throw CocoaError(.fileWriteNoPermission) }
    let log = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    var info = stat()
    guard fstat(fd, &info) == 0, info.st_mode & mode_t(S_IFMT) == mode_t(S_IFREG),
          info.st_nlink == 1, info.st_uid == geteuid(), fchmod(fd, 0o600) == 0 else {
        try? log.close()
        throw CocoaError(.fileWriteNoPermission)
    }
    try log.truncate(atOffset: 0)
    return log
}
#endif

#if !RESEARCHOS_POLICY_TESTS
import AppKit
import UniformTypeIdentifiers
import WebKit

@MainActor
private final class Workbench: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKDownloadDelegate, WKUIDelegate {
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
    private var handshake: Task<Void, Never>?
    private var initialLoad: WKNavigation?
    private var lastRecovery: TimeInterval?
    private let downloads = NSHashTable<WKDownload>.weakObjects()
    private var exports = ExportWrites<WKDownload, NSSavePanel>()
    private var magnificationMonitor: Any?
    private var closing = false
    private var pendingExit: UUID?
    private var exitTimeout: Task<Void, Never>?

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
        window.delegate = self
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

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        // Both the red close button and Command-W use the same check as Command-Q.
        if closing { return true }
        guard pendingExit == nil, window.attachedSheet == nil, !exports.hasOpenPanel else { return false }
        if web == nil { return true }
        NSApp.terminate(nil)
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !closing else { return .terminateNow }
        guard pendingExit == nil else { return .terminateLater }
        guard window.attachedSheet == nil, !exports.hasOpenPanel else { return .terminateCancel }
        guard let view = web else { return .terminateNow }
        let check = UUID()
        pendingExit = check
        // No notes, questions or keys cross the bridge. A blocked renderer must
        // not prevent quitting, nor may a late callback dismiss the sheet.
        exitTimeout = Task { [weak self] in
            try? await Task.sleep(for: .seconds(3))
            guard !Task.isCancelled else { return }
            self?.resolveExit(check, state: .unknown)
        }
        view.callAsyncJavaScript(WorkbenchBridge.closeState, arguments: [:], in: nil, in: .page) {
            [weak self, weak view] result in
            guard let self else { return }
            guard let view, self.web === view, case .success(let value) = result,
                  let key = value as? String, let state = CloseState(rawValue: key) else {
                self.resolveExit(check, state: .unknown)
                return
            }
            self.resolveExit(check, state: state)
        }
        return .terminateLater
    }

    private func resolveExit(_ check: UUID, state: CloseState) {
        guard pendingExit == check, exitTimeout != nil else { return }
        exitTimeout?.cancel()
        exitTimeout = nil
        confirmExit(check, state: state)
    }

    private func confirmExit(_ check: UUID, state: CloseState) {
        // Check after the asynchronous page probe: a download may have finished meanwhile.
        guard let warning = exports.exitWarning(state) else {
            closing = true
            pendingExit = nil
            NSApp.reply(toApplicationShouldTerminate: true)
            return
        }
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = warning.title
        alert.informativeText = warning.detail
        alert.addButton(withTitle: web == nil ? "取消" : "返回工作台")
        alert.addButton(withTitle: "仍然退出").hasDestructiveAction = true
        alert.beginSheetModal(for: window) { [weak self] response in
            guard let self, self.pendingExit == check, !self.closing else { return }
            let quit = response == .alertSecondButtonReturn
            if quit && self.exports.failurePending {
                // A failure arrived after the previous prompt was already visible.
                self.confirmExit(check, state: state)
                return
            }
            self.closing = quit
            self.pendingExit = nil
            NSApp.reply(toApplicationShouldTerminate: quit)
            if !quit { self.showExportFailureIfReady() }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        closing = true
        exitTimeout?.cancel()
        if let magnificationMonitor { NSEvent.removeMonitor(magnificationMonitor) }
        // Running engines observe stdin EOF and cancel pending jobs on normal quit.
        detachView()
        stopEngine(terminate: session == nil)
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
            let log = try openDesktopLog(logURL)
            defer { try? log.close() }
            process.executableURL = executable
            process.arguments = ["--app-data", data.path, "--web-dir", resources.appendingPathComponent("web").path]
            process.standardInput = input
            process.standardOutput = output
            process.standardError = log
            process.terminationHandler = { [weak self] stopped in
                Task { @MainActor in
                    self?.engineStopped(stopped)
                }
            }
            try process.run()
            engine = process
            control = input.fileHandleForWriting
        } catch DesktopLaunchError.dataInUse {
            showStatus(DesktopLaunchError.busyMessage, waiting: false)
            return
        } catch {
            showStatus("无法启动本地服务。请在菜单中打开数据目录查看 desktop.log。", waiting: false)
            return
        }
        scheduleTimeout(process)
        handshake = Task { [weak self] in
            do {
                for try await line in output.fileHandleForReading.bytes.lines {
                    let session = try JSONDecoder().decode(EngineSession.self, from: Data(line.utf8))
                    guard let url = session.url else { throw CocoaError(.fileReadCorruptFile) }
                    guard !Task.isCancelled, let self, self.engine === process,
                          process.isRunning, !self.closing else { return }
                    self.handshake = nil
                    self.openWorkbench(session, url: url, process: process)
                    return
                }
                // EOF may precede the termination callback. Let it distinguish
                // a busy data directory from a startup error. The timeout remains armed.
            } catch {
                self?.fail(process, "本地服务未能建立连接。请在菜单中打开数据目录查看 desktop.log。")
            }
        }
    }

    private func scheduleTimeout(_ process: Process) {
        startupTimeout?.cancel()
        startupTimeout = Task { [weak self] in
            try? await Task.sleep(for: .seconds(35))
            guard !Task.isCancelled else { return }
            self?.fail(process, "工作台启动超时。请在菜单中打开数据目录查看 desktop.log。")
        }
    }

    private func resetDownloads() {
        downloads.removeAllObjects()
        let interrupted = exports.reset(quitting: closing)
        interrupted.panel?.cancel(nil)
        for download in interrupted.writers {
            download.delegate = nil
            download.cancel { _ in }
        }
        showExportFailureIfReady()
    }

    private func detachView() {
        initialLoad = nil
        resetDownloads()
        web?.navigationDelegate = nil
        web?.uiDelegate = nil
        web?.stopLoading()
        web = nil
    }

    private func stopEngine(terminate: Bool) {
        let process = engine
        engine = nil
        startupTimeout?.cancel()
        startupTimeout = nil
        handshake?.cancel()
        handshake = nil
        session = nil
        try? control?.close()
        control = nil
        if terminate, let process, process.isRunning { process.terminate() }
    }

    private func fail(_ process: Process, _ message: String) {
        guard !closing, engine === process else { return }
        detachView()
        stopEngine(terminate: true)
        showStatus(message, waiting: false)
        if let check = pendingExit { resolveExit(check, state: .unknown) }
    }

    private func engineStopped(_ process: Process) {
        guard !closing, engine === process else { return }
        if session == nil, process.terminationReason == .exit,
           process.terminationStatus == DesktopLaunchError.busyExit {
            fail(process, DesktopLaunchError.busyMessage)
            return
        }
        guard let view = web, initialLoad == nil, session?.contains(view.url) == true else {
            fail(process, "本地服务已停止。请在菜单中打开数据目录查看 desktop.log。")
            return
        }
        // Keep the live renderer and its delegates. With no session, navigation,
        // file pickers and exports are denied. The page can still show local drafts.
        stopEngine(terminate: false)
        resetDownloads()
        window.title = "ResearchOS — 本地服务已停止，请复制未保存的内容"
        view.stopLoading()
        view.configuration.websiteDataStore.removeData(
            ofTypes: [WKWebsiteDataTypeCookies], modifiedSince: .distantPast
        ) {}
        view.evaluateJavaScript(WorkbenchBridge.disconnect, completionHandler: nil)
        if let check = pendingExit { resolveExit(check, state: .unknown) }
    }

    private func openWorkbench(_ session: EngineSession, url: URL, process: Process) {
        detachView()
        scheduleTimeout(process)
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
        initialLoad = view.load(request)
        if initialLoad == nil { loadFailed(view) }
    }

    private func isLocal(_ url: URL?) -> Bool {
        !closing && engine?.isRunning == true && session?.contains(url) == true
    }

    private func loadFailed(_ view: WKWebView) {
        guard view === web, let process = engine else { return }
        fail(process, "无法打开本地工作台。请重新启动 ResearchOS，或查看 desktop.log。")
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView === web, let load = initialLoad, navigation === load else { return }
        initialLoad = nil
        startupTimeout?.cancel()
        startupTimeout = nil
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) {
        if let load = initialLoad, navigation === load { loadFailed(webView) }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        if let load = initialLoad, navigation === load { loadFailed(webView) }
    }

    func webView(
        _ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping @MainActor @Sendable ([URL]?) -> Void
    ) {
        guard webView === web, frame.isMainFrame, isLocal(frame.request.url),
              pendingExit == nil, window.attachedSheet == nil, !exports.hasOpenPanel else {
            completionHandler(nil)
            return
        }
        let panel = NSOpenPanel()
        // WKOpenPanelParameters does not carry the input's accept list.
        // Each local route checks the actual contents again before a write.
        panel.allowedContentTypes = [.pdf, .zip]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.beginSheetModal(for: window) { [weak self, weak webView] result in
            guard let self, let webView, webView === self.web, self.isLocal(webView.url),
                  self.pendingExit == nil, result == .OK else {
                completionHandler(nil)
                return
            }
            completionHandler(panel.urls)
        }
    }

    func webView(
        _ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard webView === web, !closing, let url = action.request.url,
              let session, action.request.httpMethod == "GET" else {
            decisionHandler(.cancel)
            return
        }
        if isLocal(url), action.targetFrame?.isMainFrame == true {
            let bootstrap = url == session.url && (initialLoad != nil || webView.url == nil)
            let export = pendingExit == nil && session.isExport(url) &&
                action.sourceFrame.isMainFrame && isLocal(action.sourceFrame.request.url)
            // Inspect the server response before offering a save panel.
            decisionHandler(bootstrap || export ? .allow : .cancel)
            return
        }
        decisionHandler(.cancel)
        if pendingExit == nil, action.navigationType == .linkActivated,
           action.sourceFrame.isMainFrame, isLocal(action.sourceFrame.request.url),
           url.scheme == "https", url.host?.isEmpty == false,
           url.user == nil, url.password == nil {
            NSWorkspace.shared.open(url)
        }
    }

    func webView(
        _ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        guard webView === web, response.isForMainFrame,
              let http = response.response as? HTTPURLResponse,
              let url = http.url, isLocal(url), let session else {
            decisionHandler(.cancel)
            return
        }
        if url == session.url, initialLoad != nil {
            let ready = http.statusCode == 200 && http.mimeType == "text/html"
            decisionHandler(ready ? .allow : .cancel)
            if !ready { loadFailed(webView) }
            return
        }
        guard session.isExport(url), pendingExit == nil else {
            decisionHandler(.cancel)
            return
        }
        let attachment = isAttachment(http)
        decisionHandler(attachment ? .download : .cancel)
        if !attachment { exportFailed() }
    }

    private func isAttachment(_ response: HTTPURLResponse) -> Bool {
        isLocal(response.url) && session?.isAttachment(
            response.url, status: response.statusCode,
            disposition: response.value(forHTTPHeaderField: "Content-Disposition")
        ) == true
    }

    private func exportFailed() {
        exports.recordFailure()
        showExportFailureIfReady()
    }

    func windowDidEndSheet(_ notification: Notification) {
        // Let AppKit finish detaching the previous sheet before presenting another.
        Task { [weak self] in self?.showExportFailureIfReady() }
    }

    private func showExportFailureIfReady() {
        guard !closing,
              exports.takeFailure(checkingExit: pendingExit != nil,
                                  sheetAttached: window.attachedSheet != nil) else { return }
        let alert = NSAlert()
        alert.messageText = "无法导出文件"
        alert.informativeText = "已保存的文件可能不完整。请确认本地服务正常，检查保存位置和磁盘空间，再重新打开文件或备份预览并导出。"
        alert.addButton(withTitle: "知道了")
        alert.beginSheetModal(for: window) { _ in }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        guard webView === web, !closing else { return }
        downloads.add(download)
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        guard webView === web, !closing else { return }
        downloads.add(download)
        download.delegate = self
    }

    func download(
        _ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
        completionHandler: @escaping (URL?) -> Void
    ) {
        guard let view = web, downloads.contains(download), pendingExit == nil,
              window.attachedSheet == nil, let http = response as? HTTPURLResponse,
              isAttachment(http) else {
            downloads.remove(download)
            completionHandler(nil)
            return
        }
        let panel = NSSavePanel()
        guard exports.present(panel, for: download) else {
            completionHandler(nil)
            return
        }
        panel.nameFieldStringValue = suggestedFilename
        panel.beginSheetModal(for: window) { [weak self, weak view] result in
            guard let self else {
                completionHandler(nil)
                return
            }
            let accepted = result == .OK && self.pendingExit == nil && self.downloads.contains(download) &&
                view === self.web && self.isLocal(view?.url)
            // A cancelled panel or a delayed callback after a renderer restart cannot start a write.
            let url = self.exports.select(accepted ? panel.url : nil, in: panel, for: download)
            if url == nil { self.downloads.remove(download) }
            completionHandler(url)
            self.showExportFailureIfReady()
        }
    }

    private func removeDownload(_ download: WKDownload, result: ExportWrites<WKDownload, NSSavePanel>.End) {
        guard downloads.contains(download) else { return }
        downloads.remove(download)
        let panel = exports.finish(download, result: result)
        panel?.cancel(nil)
        showExportFailureIfReady()
    }

    func downloadDidFinish(_ download: WKDownload) {
        removeDownload(download, result: .completed)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        removeDownload(download, result: (error as? URLError)?.code == .cancelled ? .cancelled : .failed)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        guard webView === web, !closing else { return }
        // Resolve after cleanup so a quit prompt includes newly interrupted downloads.
        defer {
            if let check = pendingExit { resolveExit(check, state: .unknown) }
        }
        guard engine != nil else {
            detachView()
            showStatus("工作台已停止。请重新启动 ResearchOS。", waiting: false)
            return
        }
        guard let process = engine, process.isRunning,
              let session, let url = session.url else { return }
        let now = ProcessInfo.processInfo.systemUptime
        if let lastRecovery, now - lastRecovery < 30 {
            fail(process, "工作台多次意外退出。请重新启动 ResearchOS。")
            return
        }
        lastRecovery = now
        openWorkbench(session, url: url, process: process)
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
        let save = command("保存修改", #selector(saveEdits), "s")
        let folder = command("打开数据目录", #selector(revealData))
        for item in [new, save, folder] { item.target = self }
        menu("文件", items: [new, save, .separator(), folder], within: main)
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

    private func sendCommand(_ event: String) {
        guard let view = web, pendingExit == nil, isLocal(view.url) else { return }
        view.evaluateJavaScript("window.dispatchEvent(new Event('\(event)'))", completionHandler: nil)
    }

    @objc private func newResearch() { sendCommand("researchos:new") }
    @objc private func saveEdits() { sendCommand("researchos:save") }
    @objc private func toggleSidebar() { sendCommand("researchos:sidebar") }
    @objc private func revealData() { NSWorkspace.shared.open(data) }
    @objc private func showSettings() { sendCommand("researchos:settings") }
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
#endif
