import Combine
import CoreFoundation
import Foundation
import UIKit
import WebKit

@MainActor
private final class WeakRuntimeScriptMessageHandler: NSObject, WKScriptMessageHandler {
    weak var delegate: (any WKScriptMessageHandler)?

    init(delegate: any WKScriptMessageHandler) {
        self.delegate = delegate
        super.init()
    }

    func userContentController(
        _ userContentController: WKUserContentController,
        didReceive message: WKScriptMessage
    ) {
        delegate?.userContentController(userContentController, didReceive: message)
    }
}

/// Bridges WebKit's completion-handler APIs into async code without relying on
/// WebKit to eventually invoke the callback. Completion, timeout and task
/// cancellation all converge on this main-actor one-shot.
@MainActor
private final class WebKitIPCOneShot {
    private var continuation: CheckedContinuation<Any?, Error>?
    private var timeoutTask: Task<Void, Never>?

    init(continuation: CheckedContinuation<Any?, Error>) {
        self.continuation = continuation
    }

    func arm(timeout: Duration, operation: String) {
        timeoutTask = Task { [weak self] in
            do {
                try await Task.sleep(for: timeout)
            } catch {
                return
            }
            self?.resolve(.failure(RuntimeHostError.webKitIPCTimedOut(operation: operation)))
        }
    }

    func resolve(_ result: Result<Any?, Error>) {
        guard let continuation else { return }
        self.continuation = nil
        timeoutTask?.cancel()
        timeoutTask = nil
        continuation.resume(with: result)
    }
}

@MainActor
private final class WebKitIPCCancellationRelay {
    private var oneShot: WebKitIPCOneShot?
    private var isCancelled = false

    func install(_ oneShot: WebKitIPCOneShot) -> Bool {
        guard !isCancelled else {
            oneShot.resolve(.failure(CancellationError()))
            return false
        }
        self.oneShot = oneShot
        return true
    }

    func cancel() {
        isCancelled = true
        oneShot?.resolve(.failure(CancellationError()))
        oneShot = nil
    }
}

struct ProcessRecoveryBudget {
    private(set) var consecutiveAttempts = 0
    private var recentAttemptInstants: [ContinuousClock.Instant] = []

    mutating func reserve(
        at now: ContinuousClock.Instant,
        maximumAttempts: Int,
        rollingWindow: Duration
    ) -> Int? {
        recentAttemptInstants.removeAll {
            $0.advanced(by: rollingWindow) <= now
        }
        guard consecutiveAttempts < maximumAttempts,
              recentAttemptInstants.count < maximumAttempts
        else { return nil }
        consecutiveAttempts += 1
        recentAttemptInstants.append(now)
        return consecutiveAttempts
    }

    mutating func markRuntimeReady() {
        consecutiveAttempts = 0
    }

    mutating func reset() {
        consecutiveAttempts = 0
        recentAttemptInstants.removeAll(keepingCapacity: true)
    }
}

/// Owns the private WKWebView session and enforces the native/WebAssembly run
/// protocol used by the verified iOS scene_viewer.html runtime.
@MainActor
public final class RuntimeCoordinator: NSObject, ObservableObject {
    public static let maximumCodeCharacters = 4 * 1024 * 1024
    static let maximumConsecutiveProcessRecoveries = 3
    private static let processRecoveryBackoffSeconds = [1, 3, 8]
    private static let processRecoveryWindow: Duration = .seconds(60)
    private static let recoveryStabilityPeriod: Duration = .seconds(10)
    private static let runtimeInitializationTimeout: Duration = .seconds(60)
    private static let runRecoveryTimeout: Duration = .seconds(90)
    private static let runHandshakeTimeout: Duration = .seconds(30)
    private static let webKitIPCResponseTimeout: Duration = .seconds(15)

    private struct RestorableRun {
        let id: UInt64
        let code: String
        let assets: [RuntimeAsset]
        let sourcePath: String
        let deadline: ContinuousClock.Instant
    }

    private struct ProcessRecoveryAttempt {
        let id: UInt64
        let generation: UInt64
        let number: Int
    }

    /// Distinguishes a failure while establishing the loopback substrate from
    /// an identically-shaped error raised later by scene validation. In
    /// particular, RuntimeAssetServer also uses `listenerFailed` for an
    /// impossible digest collision; that must remain a terminal run error
    /// instead of being mistaken for a restartable listener outage.
    private struct RuntimeSubstrateFailure: Error {
        let underlying: Error
    }

    private enum RuntimeHealth {
        case waiting
        case ready
        case fatal(RuntimeFatalEvent)
        case invalid
    }

    @Published public private(set) var status = "Starting runtime"
    @Published public private(set) var logs: [RuntimeLog] = []
    @Published public private(set) var running = false
    @Published public private(set) var ready = false
    @Published public private(set) var webView: WKWebView?

    private let assetServer: RuntimeAssetServer?
    private let initializationError: Error?
    private let websiteDataStore: WKWebsiteDataStore
    private var rootURL: URL?
    private var contentController: WKUserContentController?
    private var messageProxy: WeakRuntimeScriptMessageHandler?
    private var generation: UInt64 = 0
    private var previewComputerAuthorizationToken = UUID().uuidString.lowercased()
    private var nextRunToken = 0
    private var currentRequest: RuntimeRunRequest?
    private var runStates: [Int: RuntimeRunState] = [:]
    private var terminalTokens: Set<Int> = []
    private var sceneContextDirty = false
    private var navigationLoaded = false
    private var needsWebViewRebuild = false
    private var nextRestorableRunID: UInt64 = 0
    private var restorableRun: RestorableRun?
    private var stableSceneWasRunning = false
    private var backgroundRestoreDeadlinePausedAt: ContinuousClock.Instant?
    private var resumeRunAfterForeground = false
    private var nextRecoveryAttemptID: UInt64 = 0
    private var activeRecoveryAttempt: ProcessRecoveryAttempt?
    private var pendingRecoveryRun: RestorableRun?
    private var processRecoveryBudget = ProcessRecoveryBudget()
    private var automaticRecoverySuspended = false
    private var isShutDown = false
    private var statusWhenReady = "Ready"
    private var runTask: Task<Void, Never>?
    private var controlTask: Task<Void, Never>?
    private var readinessTask: Task<Void, Never>?
    private var readinessDeadlineTask: Task<Void, Never>?
    private var runRecoveryDeadlineTask: Task<Void, Never>?
    private var runHandshakeDeadlineTask: Task<Void, Never>?
    private var recoveryStabilityTask: Task<Void, Never>?
    private var themePayload: [String: String]
    private var lifecycleCancellables: Set<AnyCancellable> = []
    private var appIsInBackground = false
    /// Export host may persist the scene before its replaceable page is released.
    public var prepareForBackgroundDisposal: (@MainActor () async -> Void)?
    private var backgroundCheckpointTask: Task<Void, Never>?
    private var backgroundCheckpointTimeoutTask: Task<Void, Never>?
    private var backgroundCheckpointToken = UUID()
    private var backgroundCheckpointAssertion: UIBackgroundTaskIdentifier = .invalid

    private weak var expectedNavigationWebView: WKWebView?
    private var expectedNavigationStarted = false

    public override convenience init() {
        self.init(bundle: .main)
    }

    public init(bundle: Bundle) {
        websiteDataStore = .nonPersistent()
        do {
            assetServer = try RuntimeAssetServer(bundle: bundle)
            initializationError = nil
        } catch {
            assetServer = nil
            initializationError = error
        }
        themePayload = Self.previewThemePayload(for: .ionGrid)
        super.init()
        installApplicationLifecycleObservers()
        if let initializationError {
            status = "Failed"
            appendLog(initializationError.localizedDescription, level: .error)
        }
    }

    public init(assetServer: RuntimeAssetServer) {
        self.assetServer = assetServer
        initializationError = nil
        websiteDataStore = .nonPersistent()
        themePayload = Self.previewThemePayload(for: .ionGrid)
        super.init()
        installApplicationLifecycleObservers()
    }

    /// Starts the loopback server and loads a fresh non-persistent WebKit page.
    public func start() async {
        await resumeIfNeeded()
    }

    /// Re-establishes a missing or stale WebKit page whenever the app or the
    /// preview becomes active again. This intentionally remains idempotent.
    public func resumeIfNeeded() async {
        // An owned recovery already has the immutable run snapshot and is the
        // only task allowed to replace its dead page. Letting a concurrent
        // scene-phase callback rebuild here could consume that page change
        // without replaying the snapshot.
        guard !isShutDown, !appIsInBackground, activeRecoveryAttempt == nil else { return }
        let startGeneration = generation
        do {
            _ = try await ensureRuntimeStarted(expectedGeneration: startGeneration)
            guard generation == startGeneration, !isShutDown, !appIsInBackground else { return }

            if resumeRunAfterForeground, let snapshot = restorableRun {
                resumeRunAfterForeground = false
                restartRun(
                    snapshot,
                    status: "Restoring WebKit scene",
                    logMessage: "Restoring the last WebKit scene after the app became active.",
                    cancelControlTask: true
                )
                return
            }

            guard ready, let capturedWebView = webView else { return }
            do {
                let value = try await evaluateJavaScriptWithDeadline(
                    Self.runtimeHealthScript,
                    in: capturedWebView,
                    operation: "the foreground runtime health check"
                )
                guard callbackIsCurrent(startGeneration, webView: capturedWebView) else { return }
                switch Self.runtimeHealth(from: value) {
                case .ready:
                    break
                case .fatal(let event):
                    handleRuntimeFatal(event, from: capturedWebView)
                case .waiting, .invalid:
                    scheduleProcessRecovery(
                        for: capturedWebView,
                        detail: "the active runtime failed its readiness check"
                    )
                }
            } catch let error as WKError where error.code == .webContentProcessTerminated {
                scheduleProcessRecovery(for: capturedWebView, detail: error.localizedDescription)
            } catch {
                guard callbackIsCurrent(startGeneration, webView: capturedWebView) else { return }
                scheduleProcessRecovery(
                    for: capturedWebView,
                    detail: "the active runtime stopped responding: \(error.localizedDescription)"
                )
            }
        } catch is CancellationError {
            return
        } catch let error as RuntimeHostError
            where Self.isLoopbackAvailabilityFailure(error) {
            guard !isShutDown, generation == startGeneration else { return }
            failLoopbackSubstrate(
                error,
                generation: startGeneration,
                context: "resuming WebKit"
            )
        } catch {
            guard !isShutDown, generation == startGeneration else { return }
            status = "Failed"
            appendLog(error.localizedDescription, level: .error)
        }
    }

    /// Queues code and immutable project assets for the WebAssembly runtime.
    /// Repeated runs get a fresh WebKit JavaScript context.
    public func run(code: String, assets: [RuntimeAsset], sourcePath: String) {
        guard !isShutDown else {
            status = "Failed"
            appendLog("Cannot run code after the runtime host has shut down.", level: .error)
            return
        }
        guard !appIsInBackground else {
            status = "Paused"
            appendLog("Bring the app to the foreground before running the scene.", level: .warning)
            return
        }
        nextRestorableRunID &+= 1
        if nextRestorableRunID == 0 { nextRestorableRunID = 1 }
        let snapshot = RestorableRun(
            id: nextRestorableRunID,
            code: code,
            assets: assets,
            sourcePath: sourcePath,
            deadline: ContinuousClock().now.advanced(by: Self.runRecoveryTimeout)
        )
        restorableRun = snapshot
        stableSceneWasRunning = false
        backgroundRestoreDeadlinePausedAt = nil
        resumeRunAfterForeground = false
        resetProcessRecoveryLimits()
        let runGeneration = advanceGeneration()
        logs.removeAll(keepingCapacity: true)
        status = "Preparing WebKit run"
        running = false
        currentRequest = nil
        runTask = Task { [weak self] in
            await self?.performRun(
                code: code,
                assets: assets,
                sourcePath: sourcePath,
                generation: runGeneration,
                deadline: snapshot.deadline
            )
        }
    }

    public func run(code: String, assets: [RuntimeAsset] = []) {
        run(code: code, assets: assets, sourcePath: "")
    }

    /// Calls the page's stop bridge, tombstones the run, revokes assets, then
    /// replaces the complete WKWebView context.
    public func stop() {
        guard !isShutDown else { return }
        restorableRun = nil
        stableSceneWasRunning = false
        backgroundRestoreDeadlinePausedAt = nil
        resumeRunAfterForeground = false
        resetProcessRecoveryLimits()
        let stoppedToken = currentRequest?.token
        let stoppedWebView = webView
        let stopGeneration = advanceGeneration()
        currentRequest = nil
        running = false
        ready = false
        status = "Stopping WebKit runtime"
        statusWhenReady = "Stopped"
        controlTask = Task { [weak self, weak stoppedWebView] in
            guard let self else { return }
            if let stoppedWebView {
                do {
                    _ = try await self.callAsyncJavaScriptWithDeadline(
                        """
                        if (typeof window.stopCodeFromNative !== 'function') { return false; }
                        return !!window.stopCodeFromNative(token);
                        """,
                        arguments: ["token": stoppedToken ?? NSNull()],
                        in: stoppedWebView,
                        operation: "the Stop bridge"
                    )
                } catch is CancellationError {
                    return
                } catch {
                    self.appendLog(
                        "WebKit did not acknowledge Stop; replacing its runtime context anyway: \(error.localizedDescription)",
                        level: .warning
                    )
                }
            }
            guard self.callbackIsCurrent(stopGeneration, webView: stoppedWebView) else { return }
            if let server = self.assetServer {
                guard await server.revokePublishedAssets(ownerGeneration: stopGeneration) else { return }
            }
            guard self.callbackIsCurrent(stopGeneration, webView: stoppedWebView) else { return }
            self.sceneContextDirty = false
            self.replaceWebView(statusWhenReady: "Stopped")
            self.status = "Stopped"
            self.appendLog("Stopped the WebKit scene with a fresh runtime context.")
        }
    }

    /// Calls the page's reset bridge before replacing the complete context.
    public func reset() {
        guard !isShutDown else { return }
        restorableRun = nil
        stableSceneWasRunning = false
        backgroundRestoreDeadlinePausedAt = nil
        resumeRunAfterForeground = false
        resetProcessRecoveryLimits()
        let resetWebView = webView
        let resetGeneration = advanceGeneration()
        currentRequest = nil
        running = false
        ready = false
        logs.removeAll(keepingCapacity: true)
        status = "Resetting WebKit runtime"
        statusWhenReady = "Ready"
        controlTask = Task { [weak self, weak resetWebView] in
            guard let self else { return }
            if let resetWebView {
                do {
                    _ = try await self.callAsyncJavaScriptWithDeadline(
                        """
                        if (typeof window.resetCodeFromNative !== 'function') { return false; }
                        return !!window.resetCodeFromNative();
                        """,
                        arguments: [:],
                        in: resetWebView,
                        operation: "the Reset bridge"
                    )
                } catch is CancellationError {
                    return
                } catch {
                    self.appendLog(
                        "WebKit did not acknowledge Reset; replacing its runtime context anyway: \(error.localizedDescription)",
                        level: .warning
                    )
                }
            }
            guard self.callbackIsCurrent(resetGeneration, webView: resetWebView) else { return }
            if let server = self.assetServer {
                guard await server.revokePublishedAssets(ownerGeneration: resetGeneration) else { return }
            }
            guard self.callbackIsCurrent(resetGeneration, webView: resetWebView) else { return }
            self.sceneContextDirty = false
            self.replaceWebView(statusWhenReady: "Ready")
            self.appendLog("Reset the WebKit scene runtime.")
        }
    }

    public func applyTheme(_ theme: EditorTheme) {
        applyThemePayload(Self.previewThemePayload(for: theme))
    }

    /// Applies the CSS custom-property payload understood by scene_viewer.html.
    public func applyThemePayload(_ payload: [String: String]) {
        let filtered = payload.filter { key, value in
            key.hasPrefix("--ursina-editor-") && key.count <= 96 && value.count <= 128 && !value.contains("\0")
        }
        themePayload = filtered
        guard let capturedWebView = webView, !isShutDown else { return }
        let capturedGeneration = generation
        Task { [weak self, weak capturedWebView] in
            guard let self, let capturedWebView else { return }
            _ = try? await self.callAsyncJavaScriptWithDeadline(
                """
                window.__ursinaEditorThemePending = theme;
                if (typeof window.__ursinaApplyEditorTheme === 'function') {
                    window.__ursinaApplyEditorTheme(window.__ursinaEditorThemePending);
                }
                return true;
                """,
                arguments: ["theme": filtered],
                in: capturedWebView,
                operation: "the theme bridge"
            )
            guard self.callbackIsCurrent(capturedGeneration, webView: capturedWebView) else { return }
        }
    }

    public func clearLogs() {
        logs.removeAll(keepingCapacity: true)
    }

    func waitForPreviewComputerScene(timeout: Duration = .seconds(90)) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: timeout)
        while clock.now < deadline {
            try Task.checkCancellation()
            guard !isShutDown, !appIsInBackground else {
                throw PreviewComputerError.runtimeUnavailable(
                    isShutDown ? "the runtime has shut down" : "the app is in the background"
                )
            }
            if ready, running, navigationLoaded, webView != nil {
                return
            }
            if ["Failed", "Completed", "Stopped"].contains(status) {
                throw PreviewComputerError.runtimeUnavailable(status)
            }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw PreviewComputerError.runtimeUnavailable("timed out while the scene was starting")
    }

    func validatePreviewComputerObservation(generation expectedGeneration: UInt64) throws {
        let (_, currentGeneration) = try previewComputerWebView(requireRunning: true)
        guard currentGeneration == expectedGeneration else {
            throw PreviewComputerError.staleObservation
        }
    }

    func beginPreviewComputerAuthorization(
        expectedGeneration: UInt64
    ) async throws -> String {
        let (capturedWebView, capturedGeneration) = try previewComputerWebView(requireRunning: true)
        guard capturedGeneration == expectedGeneration else {
            throw PreviewComputerError.staleObservation
        }
        let token = UUID().uuidString.lowercased()
        previewComputerAuthorizationToken = token
        let value = try await callAsyncJavaScriptWithDeadline(
            Self.previewComputerAuthorizationScript,
            arguments: ["token": token],
            in: capturedWebView,
            operation: "preview computer authorization",
            timeout: .seconds(5)
        )
        guard callbackIsCurrent(capturedGeneration, webView: capturedWebView),
              previewComputerAuthorizationToken == token
        else {
            throw PreviewComputerError.staleObservation
        }
        guard Self.javascriptBoolean(value) else {
            throw PreviewComputerError.bridgeRejected
        }
        return token
    }

    func invalidatePreviewComputerAuthorization() {
        let token = UUID().uuidString.lowercased()
        previewComputerAuthorizationToken = token
        guard let capturedWebView = webView else { return }
        capturedWebView.callAsyncJavaScript(
            Self.previewComputerAuthorizationScript,
            arguments: ["token": token],
            in: nil,
            in: .page
        ) { _ in }
    }

    func performPreviewComputerAction(
        _ action: PreviewComputerAction,
        expectedGeneration: UInt64,
        authorizationToken: String
    ) async throws {
        let action = try action.validated()
        let (capturedWebView, capturedGeneration) = try previewComputerWebView(requireRunning: true)
        guard capturedGeneration == expectedGeneration,
              previewComputerAuthorizationToken == authorizationToken
        else {
            throw PreviewComputerError.staleObservation
        }
        let value = try await callAsyncJavaScriptWithDeadline(
            Self.previewComputerActionScript,
            arguments: [
                "action": previewComputerJavaScriptObject(
                    action,
                    authorizationToken: authorizationToken
                ),
            ],
            in: capturedWebView,
            operation: "preview computer input",
            timeout: .seconds(5)
        )
        guard callbackIsCurrent(capturedGeneration, webView: capturedWebView),
              previewComputerAuthorizationToken == authorizationToken
        else {
            throw PreviewComputerError.staleObservation
        }
        guard let result = value as? [String: Any] else {
            throw PreviewComputerError.bridgeRejected
        }
        if Self.javascriptBoolean(result["cancelled"]) {
            throw PreviewComputerError.staleObservation
        }
        guard Self.javascriptBoolean(result["ok"]) else {
            throw PreviewComputerError.bridgeRejected
        }
    }

    func previewComputerScreenshot() async throws -> PreviewComputerFrame {
        let (capturedWebView, capturedGeneration) = try previewComputerWebView(requireRunning: false)
        try await waitForPreviewComputerViewport(
            capturedWebView,
            generation: capturedGeneration
        )

        let bounds = capturedWebView.bounds.integral
        let configuration = WKSnapshotConfiguration()
        configuration.rect = bounds
        configuration.snapshotWidth = NSNumber(
            value: Double(min(bounds.width, CGFloat(PreviewComputerLimits.maximumScreenshotDimension)))
        )
        configuration.afterScreenUpdates = true
        let value = try await Self.awaitWebKitIPC(
            operation: "preview screenshot",
            timeout: .seconds(15)
        ) { completion in
            capturedWebView.takeSnapshot(with: configuration) { image, error in
                if let error {
                    completion(.failure(error))
                } else if let image {
                    completion(.success(image))
                } else {
                    completion(.failure(
                        PreviewComputerError.screenshotFailed("WebKit returned no image.")
                    ))
                }
            }
        }
        guard callbackIsCurrent(capturedGeneration, webView: capturedWebView) else {
            throw PreviewComputerError.staleObservation
        }
        guard let image = value as? UIImage else {
            throw PreviewComputerError.screenshotFailed("WebKit returned an invalid image.")
        }
        let encoded = try Self.encodePreviewComputerJPEG(image)
        return PreviewComputerFrame(
            id: UUID(),
            jpegData: encoded.data,
            mimeType: "image/jpeg",
            pixelWidth: encoded.width,
            pixelHeight: encoded.height,
            runtimeStatus: status,
            runtimeRunning: running,
            capturedAt: Date(),
            runtimeGeneration: capturedGeneration
        )
    }

    public func shutdown() async {
        cancelBackgroundCheckpoint()
        guard !isShutDown else { return }
        isShutDown = true
        restorableRun = nil
        stableSceneWasRunning = false
        backgroundRestoreDeadlinePausedAt = nil
        resumeRunAfterForeground = false
        resetProcessRecoveryLimits()
        lifecycleCancellables.removeAll()
        _ = advanceGeneration(cancelControlTask: true)
        disposeCurrentWebView()
        await assetServer?.stop()
        rootURL = nil
        currentRequest = nil
        running = false
        ready = false
        status = "Stopped"
    }

    private func installApplicationLifecycleObservers() {
        appIsInBackground = UIApplication.shared.applicationState == .background
        NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)
            .sink { [weak self] _ in
                Task { @MainActor [weak self] in
                    self?.applicationDidEnterBackground()
                }
            }
            .store(in: &lifecycleCancellables)
        NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)
            .merge(with: NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification))
            .sink { [weak self] _ in
                Task { @MainActor [weak self] in
                    self?.applicationWillEnterForeground()
                }
            }
            .store(in: &lifecycleCancellables)
    }

#if DEBUG
    /// Deterministic unit-test seams that avoid broadcasting lifecycle
    /// notifications to the separate app-host coordinator used by XCTest.
    func applicationDidEnterBackgroundForTesting() {
        applicationDidEnterBackground()
    }

    func applicationWillEnterForegroundForTesting() {
        applicationWillEnterForeground()
    }

    func suspendAutomaticRecoveryForTesting() {
        automaticRecoverySuspended = true
    }

    var hasRestorableRunForTesting: Bool {
        restorableRun != nil
    }

    var restorableRunDeadlineForTesting: ContinuousClock.Instant? {
        restorableRun?.deadline
    }

    var stableSceneWasRunningForTesting: Bool {
        stableSceneWasRunning
    }
#endif

    private func cancelBackgroundCheckpoint() {
        backgroundCheckpointToken = UUID()
        backgroundCheckpointTask?.cancel()
        backgroundCheckpointTask = nil
        backgroundCheckpointTimeoutTask?.cancel()
        backgroundCheckpointTimeoutTask = nil
        if backgroundCheckpointAssertion != .invalid {
            UIApplication.shared.endBackgroundTask(backgroundCheckpointAssertion)
            backgroundCheckpointAssertion = .invalid
        }
    }

    private func completeBackgroundCheckpoint(
        token: UUID,
        expectedGeneration: UInt64,
        expectedWebView: WKWebView?
    ) {
        guard token == backgroundCheckpointToken else { return }
        let shouldSuspend = !isShutDown && !appIsInBackground
            && UIApplication.shared.applicationState == .background
        let checkpointContextIsCurrent = expectedWebView != nil
            && generation == expectedGeneration && webView === expectedWebView
        cancelBackgroundCheckpoint()
        guard shouldSuspend else { return }
        if !checkpointContextIsCurrent {
            // Recovery may have replaced the page while the OS was entering
            // background. This token still owns that lifecycle event, so pause
            // the current context instead of leaving background state unset.
            appendLog("The runtime changed during the background checkpoint; pausing its current scene.")
        }
        finishApplicationDidEnterBackground()
    }

    private func applicationDidEnterBackground() {
        guard !isShutDown, !appIsInBackground else { return }
        guard running, let page = webView, let checkpoint = prepareForBackgroundDisposal else {
            finishApplicationDidEnterBackground()
            return
        }
        cancelBackgroundCheckpoint()
        let token = UUID()
        backgroundCheckpointToken = token
        let expectedGeneration = generation
        backgroundCheckpointAssertion = UIApplication.shared.beginBackgroundTask(withName: "Voxel checkpoint") { [weak self, weak page] in
            Task { @MainActor [weak self, weak page] in
                guard let self else { return }
                self.completeBackgroundCheckpoint(token: token, expectedGeneration: expectedGeneration, expectedWebView: page)
            }
        }
        backgroundCheckpointTask = Task { @MainActor [weak self, weak page] in
            await checkpoint()
            guard let self, !Task.isCancelled else { return }
            self.completeBackgroundCheckpoint(token: token, expectedGeneration: expectedGeneration, expectedWebView: page)
        }
        // Independent deadline: a nonresponsive WebContent process cannot keep
        // its page, native assertion or checkpoint continuation alive forever.
        backgroundCheckpointTimeoutTask = Task { @MainActor [weak self, weak page] in
            do { try await Task.sleep(for: .milliseconds(700)) } catch { return }
            guard let self else { return }
            self.completeBackgroundCheckpoint(token: token, expectedGeneration: expectedGeneration, expectedWebView: page)
        }
    }

    private func finishApplicationDidEnterBackground() {
        guard !isShutDown, !appIsInBackground else { return }
        appIsInBackground = true
        let backgroundedStableScene = stableSceneWasRunning && restorableRun != nil
        beginAutomaticRestoreWindowForStableScene()
        if backgroundedStableScene {
            backgroundRestoreDeadlinePausedAt = ContinuousClock().now
        }
        resumeRunAfterForeground = restorableRun != nil && !automaticRecoverySuspended
        let invalidatedToken = currentRequest?.token
        let backgroundGeneration = advanceGeneration(cancelControlTask: true)
        if let invalidatedToken {
            terminalTokens.insert(invalidatedToken)
            runStates[invalidatedToken] = .stopped
        }
        currentRequest = nil
        running = false
        ready = false
        sceneContextDirty = false
        needsWebViewRebuild = true
        statusWhenReady = "Ready"
        status = "Paused"
        if resumeRunAfterForeground {
            appendLog("Paused the WebKit scene; it will be restored when the app becomes active.")
        }
        disposeCurrentWebView()
        controlTask = Task { [weak self] in
            guard let self else { return }
            guard !Task.isCancelled,
                  self.callbackIsCurrent(backgroundGeneration, webView: nil),
                  self.appIsInBackground
            else { return }
            if let server = self.assetServer {
                guard await server.revokePublishedAssets(ownerGeneration: backgroundGeneration) else { return }
            }
            guard !Task.isCancelled,
                  self.callbackIsCurrent(backgroundGeneration, webView: nil),
                  self.appIsInBackground
            else { return }
        }
    }

    private func applicationWillEnterForeground() {
        cancelBackgroundCheckpoint()
        guard !isShutDown, appIsInBackground else { return }
        appIsInBackground = false
        resumeAutomaticRestoreDeadlineAfterBackground()
        let foregroundGeneration = advanceGeneration(cancelControlTask: true)
        status = "Loading WebKit runtime"
        controlTask = Task { [weak self] in
            guard let self else { return }
            guard !Task.isCancelled,
                  self.callbackIsCurrent(foregroundGeneration, webView: nil),
                  !self.appIsInBackground
            else { return }
            do {
                let server = try self.requiredAssetServer()
                // iOS may suspend the process while Network.framework still
                // reports an old listener as ready. A disposed foreground page
                // therefore always gets a newly bound loopback origin.
                let reboundURL = try await server.restart(ownerGeneration: foregroundGeneration)
                try Task.checkCancellation()
                guard self.generation == foregroundGeneration,
                      !self.isShutDown,
                      !self.appIsInBackground
                else { return }
                self.acceptRuntimeRootURL(
                    reboundURL,
                    expectedGeneration: foregroundGeneration
                )
                self.status = "Loading WebKit runtime"
                self.replaceWebView(statusWhenReady: "Ready")
                if self.resumeRunAfterForeground, let snapshot = self.restorableRun {
                    self.resumeRunAfterForeground = false
                    self.restartRun(
                        snapshot,
                        status: "Restoring WebKit scene",
                        logMessage: "Restoring the last WebKit scene after returning to the foreground.",
                        cancelControlTask: false
                    )
                }
            } catch is CancellationError {
                return
            } catch {
                guard self.generation == foregroundGeneration, !self.isShutDown else { return }
                self.failLoopbackSubstrate(
                    error,
                    generation: foregroundGeneration,
                    context: "returning to the foreground"
                )
            }
        }
    }

    private func restartRun(
        _ snapshot: RestorableRun,
        status recoveryStatus: String,
        logMessage: String,
        cancelControlTask: Bool
    ) {
        guard !isShutDown,
              !appIsInBackground,
              restorableRun?.id == snapshot.id
        else {
            if appIsInBackground, restorableRun?.id == snapshot.id {
                resumeRunAfterForeground = true
            }
            return
        }
        guard ContinuousClock().now < snapshot.deadline else {
            automaticRecoverySuspended = true
            resumeRunAfterForeground = false
            pendingRecoveryRun = nil
            status = ready ? "Ready" : status
            appendLog(
                "The 90-second scene start/recovery deadline expired. Press Run to start a new attempt.",
                level: .error
            )
            return
        }

        let runGeneration = advanceGeneration(cancelControlTask: cancelControlTask)
        currentRequest = nil
        running = false
        ready = false
        sceneContextDirty = false
        status = recoveryStatus
        appendLog(logMessage, level: .warning)
        runTask = Task { [weak self] in
            await self?.performRun(
                code: snapshot.code,
                assets: snapshot.assets,
                sourcePath: snapshot.sourcePath,
                generation: runGeneration,
                deadline: snapshot.deadline
            )
        }
    }

    /// A healthy scene may run indefinitely. Its first later teardown gets a
    /// fresh 90-second restore window; retries inside that same restore chain
    /// keep the original absolute deadline and cannot extend it repeatedly.
    private func beginAutomaticRestoreWindowForStableScene() {
        guard stableSceneWasRunning,
              !automaticRecoverySuspended,
              let snapshot = restorableRun
        else { return }
        restorableRun = RestorableRun(
            id: snapshot.id,
            code: snapshot.code,
            assets: snapshot.assets,
            sourcePath: snapshot.sourcePath,
            deadline: ContinuousClock().now.advanced(by: Self.runRecoveryTimeout)
        )
        stableSceneWasRunning = false
    }

    private func resumeAutomaticRestoreDeadlineAfterBackground() {
        guard let pausedAt = backgroundRestoreDeadlinePausedAt else { return }
        backgroundRestoreDeadlinePausedAt = nil
        guard !automaticRecoverySuspended, let snapshot = restorableRun else { return }
        let suspendedDuration = pausedAt.duration(to: ContinuousClock().now)
        restorableRun = RestorableRun(
            id: snapshot.id,
            code: snapshot.code,
            assets: snapshot.assets,
            sourcePath: snapshot.sourcePath,
            deadline: snapshot.deadline.advanced(by: suspendedDuration)
        )
    }

    private func performRun(
        code: String,
        assets: [RuntimeAsset],
        sourcePath: String,
        generation runGeneration: UInt64,
        deadline runDeadline: ContinuousClock.Instant
    ) async {
        armRunRecoveryDeadline(generation: runGeneration, deadline: runDeadline)
        do {
            try Self.checkRunDeadline(runDeadline)
            guard code.count <= Self.maximumCodeCharacters else {
                throw RuntimeHostError.codeTooLarge(limit: Self.maximumCodeCharacters)
            }
            let server = try requiredAssetServer()
            do {
                _ = try await ensureRuntimeStarted(expectedGeneration: runGeneration)
            } catch let error as RuntimeHostError
                where Self.isLoopbackAvailabilityFailure(error) {
                throw RuntimeSubstrateFailure(underlying: error)
            }
            try Self.checkRunDeadline(runDeadline)
            try Task.checkCancellation()
            guard generation == runGeneration, !isShutDown else { return }

            if sceneContextDirty || needsWebViewRebuild {
                status = "Restarting WebKit runtime"
                appendLog("Restarting WebKit scene runtime.")
                guard await server.revokePublishedAssets(ownerGeneration: runGeneration) else {
                    throw CancellationError()
                }
                try Task.checkCancellation()
                guard generation == runGeneration, !isShutDown else { return }
                replaceWebView(statusWhenReady: "Ready")
            }

            guard nextRunToken < 9_007_199_254_740_991 else {
                throw RuntimeHostError.invalidRunToken
            }
            nextRunToken += 1
            let token = nextRunToken
            status = "Publishing runtime assets"
            let manifest = try await server.publish(
                assets: assets,
                sourcePath: sourcePath,
                runToken: token,
                ownerGeneration: runGeneration
            )
            try Self.checkRunDeadline(runDeadline)
            try Task.checkCancellation()
            guard generation == runGeneration, !isShutDown else { return }
            let request = RuntimeRunRequest(
                token: token,
                generation: runGeneration,
                code: code,
                manifest: manifest,
                queuedAt: .now,
                deadline: runDeadline
            )
            currentRequest = request
            sceneContextDirty = true
            status = "Waiting for WebKit runtime"
            appendLog("Runtime assets queued: \(manifest.files.count) (\(manifest.totalBytes) bytes).")

            let capturedWebView = try await waitForRuntimeReady(request: request)
            try Task.checkCancellation()
            guard requestIsCurrent(request, webView: capturedWebView) else { return }
            status = "Starting in WebKit"
            armRunHandshakeDeadline(for: request, in: capturedWebView)
            try await send(request: request, to: capturedWebView)
            try Task.checkCancellation()
            guard requestIsCurrent(request, webView: capturedWebView) else { return }
            await pollRunState(for: request, in: capturedWebView)
        } catch is CancellationError {
            return
        } catch let error as WKError where Self.isRecoverableWebKitTransportError(error) {
            guard generation == runGeneration, !isShutDown, let capturedWebView = webView else { return }
            scheduleProcessRecovery(for: capturedWebView, detail: error.localizedDescription)
        } catch RuntimeHostError.runtimeTimedOut {
            guard generation == runGeneration, !isShutDown else { return }
            if let capturedWebView = webView {
                scheduleProcessRecovery(
                    for: capturedWebView,
                    detail: "the WebKit runtime stopped responding while a scene was starting"
                )
            } else {
                await failAndRecover(RuntimeHostError.runtimeTimedOut, generation: runGeneration)
            }
        } catch RuntimeHostError.webKitIPCTimedOut(let operation) {
            guard generation == runGeneration, !isShutDown else { return }
            if let capturedWebView = webView {
                scheduleProcessRecovery(
                    for: capturedWebView,
                    detail: "WebKit stopped responding during \(operation)"
                )
            } else {
                await failAndRecover(
                    RuntimeHostError.webKitIPCTimedOut(operation: operation),
                    generation: runGeneration
                )
            }
        } catch let failure as RuntimeSubstrateFailure {
            guard generation == runGeneration, !isShutDown else { return }
            if let capturedWebView = webView {
                scheduleProcessRecovery(
                    for: capturedWebView,
                    detail: failure.underlying.localizedDescription
                )
            } else {
                failLoopbackSubstrate(
                    failure.underlying,
                    generation: runGeneration,
                    context: "starting the scene"
                )
            }
        } catch RuntimeHostError.runtimeUnavailable {
            // `publish` only returns runtimeUnavailable when the listener or
            // its generation ceased to be current. Preserve the immutable run
            // snapshot and heal the substrate instead of treating user code as
            // the cause and discarding its only automatic-recovery payload.
            guard generation == runGeneration, !isShutDown else { return }
            if let capturedWebView = webView {
                scheduleProcessRecovery(
                    for: capturedWebView,
                    detail: RuntimeHostError.runtimeUnavailable.localizedDescription
                )
            } else {
                failLoopbackSubstrate(
                    RuntimeHostError.runtimeUnavailable,
                    generation: runGeneration,
                    context: "publishing scene assets"
                )
            }
        } catch {
            guard generation == runGeneration, !isShutDown else { return }
            await failAndRecover(error, generation: runGeneration)
        }
    }

    private func armRunRecoveryDeadline(
        generation runGeneration: UInt64,
        deadline: ContinuousClock.Instant
    ) {
        runRecoveryDeadlineTask?.cancel()
        let timeout = ContinuousClock().now.duration(to: deadline)
        runRecoveryDeadlineTask = Task { [weak self] in
            if timeout > .zero {
                do {
                    try await Task.sleep(for: timeout)
                } catch {
                    return
                }
            }
            guard !Task.isCancelled,
                  let self,
                  self.generation == runGeneration,
                  !self.isShutDown,
                  !self.running
            else { return }
            if let capturedWebView = self.webView {
                self.scheduleProcessRecovery(
                    for: capturedWebView,
                    detail: "the 90-second scene start/recovery deadline expired"
                )
            } else {
                await self.failAndRecover(RuntimeHostError.runtimeTimedOut, generation: runGeneration)
            }
        }
    }

    private func ensureRuntimeStarted(expectedGeneration: UInt64) async throws -> URL {
        if let initializationError { throw initializationError }
        let server = try requiredAssetServer()
        let url = try await server.start(ownerGeneration: expectedGeneration)
        try Task.checkCancellation()
        guard generation == expectedGeneration, !isShutDown, !appIsInBackground else {
            throw CancellationError()
        }
        acceptRuntimeRootURL(url, expectedGeneration: expectedGeneration)
        if webView == nil || needsWebViewRebuild {
            status = "Loading WebKit runtime"
            replaceWebView(statusWhenReady: "Ready")
        }
        return url
    }

    /// Commits a newly bound loopback origin only after its owning coordinator
    /// generation is still current. A port change necessarily invalidates the
    /// old page's origin and therefore forces a complete WKWebView replacement.
    private func acceptRuntimeRootURL(
        _ url: URL,
        expectedGeneration: UInt64
    ) {
        guard generation == expectedGeneration, !isShutDown, !appIsInBackground else { return }
        if rootURL != url {
            rootURL = url
            needsWebViewRebuild = true
        }
    }

    private func requiredAssetServer() throws -> RuntimeAssetServer {
        guard let assetServer else {
            throw initializationError ?? RuntimeHostError.runtimeUnavailable
        }
        return assetServer
    }

    static func awaitWebKitIPC(
        operation: String,
        timeout: Duration,
        start: (@escaping @MainActor @Sendable (Result<Any, Error>) -> Void) -> Void
    ) async throws -> Any? {
        let cancellationRelay = WebKitIPCCancellationRelay()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                let oneShot = WebKitIPCOneShot(continuation: continuation)
                guard cancellationRelay.install(oneShot) else { return }
                oneShot.arm(timeout: timeout, operation: operation)
                start { result in
                    oneShot.resolve(result.map { Optional($0) })
                }
            }
        } onCancel: {
            Task { @MainActor in
                cancellationRelay.cancel()
            }
        }
    }

    private static func checkRunDeadline(_ deadline: ContinuousClock.Instant) throws {
        guard ContinuousClock().now < deadline else {
            throw RuntimeHostError.runtimeTimedOut
        }
    }

    private static func ipcTimeout(until deadline: ContinuousClock.Instant) throws -> Duration {
        let remaining = ContinuousClock().now.duration(to: deadline)
        guard remaining > .zero else { throw RuntimeHostError.runtimeTimedOut }
        return min(remaining, webKitIPCResponseTimeout)
    }

    private func evaluateJavaScriptWithDeadline(
        _ source: String,
        in capturedWebView: WKWebView,
        operation: String,
        timeout: Duration = .seconds(15)
    ) async throws -> Any? {
        try await Self.awaitWebKitIPC(operation: operation, timeout: timeout) { completion in
            capturedWebView.evaluateJavaScript(
                source,
                in: nil,
                in: .page,
                completionHandler: completion
            )
        }
    }

    private func callAsyncJavaScriptWithDeadline(
        _ source: String,
        arguments: [String: Any],
        in capturedWebView: WKWebView,
        operation: String,
        timeout: Duration = .seconds(15)
    ) async throws -> Any? {
        try await Self.awaitWebKitIPC(operation: operation, timeout: timeout) { completion in
            capturedWebView.callAsyncJavaScript(
                source,
                arguments: arguments,
                in: nil,
                in: .page,
                completionHandler: completion
            )
        }
    }

#if DEBUG
    static func awaitWebKitIPCForTesting(
        timeout: Duration,
        start: (@escaping @MainActor @Sendable (Result<Any, Error>) -> Void) -> Void
    ) async throws -> Any? {
        try await awaitWebKitIPC(operation: "test IPC", timeout: timeout, start: start)
    }
#endif

    private func replaceWebView(statusWhenReady: String) {
        guard let rootURL, !isShutDown, !appIsInBackground else {
            needsWebViewRebuild = true
            return
        }
        disposeCurrentWebView()
        self.statusWhenReady = statusWhenReady
        navigationLoaded = false
        ready = false
        needsWebViewRebuild = false

        let controller = WKUserContentController()
        controller.addUserScript(
            WKUserScript(
                source: Self.mobileInputBootstrapScript,
                injectionTime: .atDocumentStart,
                forMainFrameOnly: true,
                in: .page
            )
        )
        let bootstrap = Self.bootstrapThemeScript(themePayload)
        controller.addUserScript(
            WKUserScript(
                source: bootstrap,
                injectionTime: .atDocumentStart,
                forMainFrameOnly: true,
                in: .page
            )
        )
        let proxy = WeakRuntimeScriptMessageHandler(delegate: self)
        controller.add(proxy, contentWorld: .page, name: "ursinaRunner")

        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = websiteDataStore
        configuration.userContentController = controller
        configuration.preferences.inactiveSchedulingPolicy = .none
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        configuration.allowsInlineMediaPlayback = true
        configuration.mediaTypesRequiringUserActionForPlayback = []

        let replacement = WKWebView(frame: .zero, configuration: configuration)
        replacement.navigationDelegate = self
        replacement.allowsBackForwardNavigationGestures = false
        replacement.scrollView.contentInsetAdjustmentBehavior = .never
        replacement.isOpaque = false
        replacement.backgroundColor = .clear
        replacement.scrollView.backgroundColor = .clear

        contentController = controller
        messageProxy = proxy
        webView = replacement
        expectedNavigationWebView = replacement
        expectedNavigationStarted = false
        replacement.load(URLRequest(url: rootURL, cachePolicy: .useProtocolCachePolicy))
        // Start the watchdog with navigation itself. Waiting for didFinish
        // would leave a newly created but wedged WebContent process in a
        // permanent "Loading"/"Recovering" state with no callback to heal it.
        beginReadinessProbe(for: replacement)
    }

    private func disposeCurrentWebView() {
        readinessTask?.cancel()
        readinessTask = nil
        readinessDeadlineTask?.cancel()
        readinessDeadlineTask = nil
        if let contentController {
            contentController.removeScriptMessageHandler(forName: "ursinaRunner", contentWorld: .page)
            contentController.removeAllUserScripts()
        }
        if let webView {
            webView.navigationDelegate = nil
            webView.stopLoading()
            webView.removeFromSuperview()
        }
        contentController = nil
        messageProxy = nil
        webView = nil
        expectedNavigationWebView = nil
        expectedNavigationStarted = false
        navigationLoaded = false
        ready = false
    }

    private func waitForRuntimeReady(request: RuntimeRunRequest) async throws -> WKWebView {
        guard let capturedWebView = webView else {
            throw RuntimeHostError.runtimeUnavailable
        }
        let clock = ContinuousClock()
        let initializationDeadline = clock.now.advanced(by: Self.runtimeInitializationTimeout)
        let deadline = initializationDeadline < request.deadline ? initializationDeadline : request.deadline
        let timeout = clock.now.duration(to: deadline)
        guard timeout > .zero else { throw RuntimeHostError.runtimeTimedOut }
        let timeoutTask = Task { [weak self, weak capturedWebView] in
            do {
                try await Task.sleep(for: timeout)
            } catch {
                return
            }
            guard !Task.isCancelled,
                  let self, let capturedWebView,
                  self.requestIsCurrent(request, webView: capturedWebView)
            else { return }
            self.scheduleProcessRecovery(
                for: capturedWebView,
                detail: "the WebKit runtime stopped responding while a scene was starting"
            )
        }
        defer { timeoutTask.cancel() }
        while clock.now < deadline {
            try Task.checkCancellation()
            guard requestIsCurrent(request, webView: capturedWebView) else {
                throw CancellationError()
            }
            do {
                let value = try await evaluateJavaScriptWithDeadline(
                    Self.runtimeHealthScript,
                    in: capturedWebView,
                    operation: "runtime readiness",
                    timeout: try Self.ipcTimeout(until: deadline)
                )
                guard requestIsCurrent(request, webView: capturedWebView) else {
                    throw CancellationError()
                }
                switch Self.runtimeHealth(from: value) {
                case .ready:
                    ready = true
                    return capturedWebView
                case .fatal(let event):
                    handleRuntimeFatal(event, from: capturedWebView)
                    throw CancellationError()
                case .waiting:
                    break
                case .invalid:
                    throw RuntimeHostError.bridgeRejected
                }
            } catch let error as WKError where Self.isRecoverableWebKitTransportError(error) {
                throw error
            } catch is CancellationError {
                throw CancellationError()
            } catch let error as RuntimeHostError {
                switch error {
                case .webKitIPCTimedOut, .runtimeTimedOut, .bridgeRejected:
                    throw error
                default:
                    break
                }
            } catch {
                // Navigation and WASM initialization are expected to make the
                // early probes fail. The exact callback identity is rechecked
                // before every retry.
            }
            try await Task.sleep(for: .milliseconds(250))
        }
        throw RuntimeHostError.runtimeTimedOut
    }

    private func send(request: RuntimeRunRequest, to capturedWebView: WKWebView) async throws {
        let manifestData = try JSONEncoder().encode(request.manifest)
        guard manifestData.count <= RuntimeAssetServer.maximumManifestBytes else {
            throw RuntimeHostError.manifestTooLarge(limit: RuntimeAssetServer.maximumManifestBytes)
        }
        let manifestObject = try JSONSerialization.jsonObject(with: manifestData)
        let value = try await callAsyncJavaScriptWithDeadline(
            """
            window.__nativeUrsinaRunnerNativeReloadPayload = {
                token: token,
                code: code,
                assetManifest: manifest
            };
            if (typeof window.runCodeAfterNativeReload !== 'function') {
                return {accepted: false, event: null, fatal: window.__ursinaRuntimeFatal || null};
            }
            const accepted = !!window.runCodeAfterNativeReload(token, code, manifest);
            const event = typeof window.getNativeRunState === 'function'
                ? window.getNativeRunState(token)
                : window.__nativeUrsinaRunnerLastEvent;
            return {
                accepted: accepted,
                event: event || null,
                fatal: window.__ursinaRuntimeFatal || null
            };
            """,
            arguments: [
                "token": request.token,
                "code": request.code,
                "manifest": manifestObject,
            ],
            in: capturedWebView,
            operation: "the scene-start bridge",
            timeout: try Self.ipcTimeout(until: request.deadline)
        )
        guard requestIsCurrent(request, webView: capturedWebView) else {
            throw CancellationError()
        }
        guard let result = value as? [String: Any] else {
            throw RuntimeHostError.bridgeRejected
        }
        if let fatalValue = result["fatal"], !(fatalValue is NSNull) {
            guard let fatal = Self.validatedRuntimeFatal(fatalValue) else {
                throw RuntimeHostError.bridgeRejected
            }
            handleRuntimeFatal(fatal, from: capturedWebView)
            throw CancellationError()
        }
        if let eventValue = result["event"], !(eventValue is NSNull) {
            applyRunEventObject(eventValue)
        }
        guard Self.javascriptBoolean(result["accepted"]) else {
            throw RuntimeHostError.bridgeRejected
        }
        if runStates[request.token] == nil {
            applyRunEvent(
                RuntimeRunEvent(
                    state: .accepted,
                    token: request.token,
                    detail: "accepted by native transport",
                    timestamp: Date().timeIntervalSince1970 * 1000
                )
            )
        }
    }

    private func armRunHandshakeDeadline(
        for request: RuntimeRunRequest,
        in capturedWebView: WKWebView
    ) {
        runHandshakeDeadlineTask?.cancel()
        let remaining = ContinuousClock().now.duration(to: request.deadline)
        let timeout = min(Self.runHandshakeTimeout, remaining)
        runHandshakeDeadlineTask = Task { [weak self, weak capturedWebView] in
            guard timeout > .zero else {
                guard let self, let capturedWebView,
                      self.requestIsCurrent(request, webView: capturedWebView)
                else { return }
                self.scheduleProcessRecovery(
                    for: capturedWebView,
                    detail: "the scene start/recovery deadline expired before WebKit acknowledged it"
                )
                return
            }
            do {
                try await Task.sleep(for: timeout)
            } catch {
                return
            }
            guard !Task.isCancelled,
                  let self, let capturedWebView,
                  self.requestIsCurrent(request, webView: capturedWebView),
                  !self.running
            else { return }
            self.scheduleProcessRecovery(
                for: capturedWebView,
                detail: "the replacement WebKit runtime did not acknowledge the scene start"
            )
        }
    }

    private func pollRunState(for request: RuntimeRunRequest, in capturedWebView: WKWebView) async {
        var consecutiveFailures = 0
        while requestIsCurrent(request, webView: capturedWebView),
              !terminalTokens.contains(request.token),
              !Task.isCancelled {
            do {
                try await Task.sleep(for: .seconds(1))
                guard requestIsCurrent(request, webView: capturedWebView),
                      !terminalTokens.contains(request.token)
                else { return }
                let value = try await callAsyncJavaScriptWithDeadline(
                    """
                    const fatal = window.__ursinaRuntimeFatal || null;
                    if (typeof window.getNativeRunState === 'function') {
                        return {event: window.getNativeRunState(token), fatal: fatal};
                    }
                    const event = window.__nativeUrsinaRunnerLastEvent;
                    return {
                        event: event && event.token === token ? event : null,
                        fatal: fatal
                    };
                    """,
                    arguments: ["token": request.token],
                    in: capturedWebView,
                    operation: "the active-scene health check"
                )
                guard requestIsCurrent(request, webView: capturedWebView) else { return }
                consecutiveFailures = 0
                guard let result = value as? [String: Any] else {
                    throw RuntimeHostError.bridgeRejected
                }
                if let fatalValue = result["fatal"], !(fatalValue is NSNull) {
                    guard let fatal = Self.validatedRuntimeFatal(fatalValue) else {
                        throw RuntimeHostError.bridgeRejected
                    }
                    handleRuntimeFatal(fatal, from: capturedWebView)
                    return
                }
                if let eventValue = result["event"], !(eventValue is NSNull) {
                    applyRunEventObject(eventValue)
                }
            } catch is CancellationError {
                return
            } catch RuntimeHostError.webKitIPCTimedOut {
                guard requestIsCurrent(request, webView: capturedWebView) else { return }
                scheduleProcessRecovery(
                    for: capturedWebView,
                    detail: "the active scene stopped responding during a WebKit health check"
                )
                return
            } catch let error as WKError where Self.isRecoverableWebKitTransportError(error) {
                scheduleProcessRecovery(for: capturedWebView, detail: error.localizedDescription)
                return
            } catch {
                guard requestIsCurrent(request, webView: capturedWebView) else { return }
                consecutiveFailures += 1
                appendLog("WebKit run-state poll failed: \(error.localizedDescription)", level: .warning)
                if consecutiveFailures >= 3 {
                    scheduleProcessRecovery(
                        for: capturedWebView,
                        detail: "the active scene stopped responding to three consecutive health checks"
                    )
                    return
                }
            }
        }
    }

    private func applyRunEventObject(_ value: Any) {
        guard let event = Self.validatedRunEvent(value) else { return }
        applyRunEvent(event)
    }

    private func handleAssetTransportFailure(
        _ event: RuntimeAssetTransportFailureEvent,
        from capturedWebView: WKWebView
    ) {
        guard webView === capturedWebView,
              !isShutDown,
              let request = currentRequest,
              request.generation == generation,
              request.token == event.token,
              !terminalTokens.contains(event.token)
        else { return }

        let statusSuffix = event.httpStatus.map { " (HTTP \($0))" } ?? ""
        appendLog(
            "Project asset transport failed [\(event.code.rawValue)]\(statusSuffix): \(event.detail)",
            level: .warning
        )
        scheduleProcessRecovery(
            for: capturedWebView,
            detail: "the loopback project-asset transport became unavailable"
        )
    }

    private func handleRuntimeFatal(_ event: RuntimeFatalEvent, from capturedWebView: WKWebView) {
        guard webView === capturedWebView, !isShutDown else { return }
        ready = false
        running = false
        if event.oom {
            // Replaying the same scene after it exhausted the bounded WASM
            // memory budget is deterministic and only creates an OOM/recovery
            // loop. Release the large immutable transport snapshot and open
            // the automatic replay circuit; the editor still owns the source
            // and can create a fresh snapshot when the user presses Run.
            automaticRecoverySuspended = true
            pendingRecoveryRun = nil
            resumeRunAfterForeground = false
            restorableRun = nil
            stableSceneWasRunning = false
            backgroundRestoreDeadlinePausedAt = nil
            appendLog(
                "The WebAssembly runtime ran out of memory. The same scene will not be restored automatically; press Run to retry it explicitly. Detail: \(event.detail)",
                level: .error
            )
        } else {
            appendLog("The WebAssembly runtime aborted: \(event.detail)", level: .error)
        }
        scheduleProcessRecovery(
            for: capturedWebView,
            detail: event.oom ? "the WebAssembly runtime exhausted its memory" : event.detail
        )
    }

    private func applyRunEvent(_ event: RuntimeRunEvent) {
        guard let request = currentRequest,
              request.generation == generation,
              event.token == request.token,
              !terminalTokens.contains(event.token)
        else { return }

        let previous = runStates[event.token]
        if previous == event.state || (previous == .started && event.state == .accepted) {
            return
        }
        runStates[event.token] = event.state
        switch event.state {
        case .accepted:
            running = false
            status = "Starting in WebKit"
        case .started:
            runRecoveryDeadlineTask?.cancel()
            runRecoveryDeadlineTask = nil
            runHandshakeDeadlineTask?.cancel()
            runHandshakeDeadlineTask = nil
            running = true
            // An initial scene is stable as soon as Python acknowledges it.
            // A replay remains provisional for ten seconds: setting this flag
            // sooner would let another crash mint a fresh 90-second deadline.
            stableSceneWasRunning = processRecoveryBudget.consecutiveAttempts == 0
            status = "Running in WebKit"
            armRecoveryStabilityPeriod(for: request)
        case .completed:
            terminalTokens.insert(event.token)
            running = false
            stableSceneWasRunning = false
            status = "Completed"
            restorableRun = nil
            backgroundRestoreDeadlinePausedAt = nil
            resumeRunAfterForeground = false
        case .failed:
            terminalTokens.insert(event.token)
            running = false
            stableSceneWasRunning = false
            status = "Failed"
            restorableRun = nil
            backgroundRestoreDeadlinePausedAt = nil
            resumeRunAfterForeground = false
            appendLog(
                event.detail.map { "WebKit scene failed: \($0)" } ?? "WebKit scene failed.",
                level: .error
            )
        case .stopped:
            terminalTokens.insert(event.token)
            running = false
            status = "Stopped"
            // pagehide is a transport teardown, not an explicit user stop.
            // Its message can arrive before WebKit's navigation/termination
            // delegate callback. Preserve the immutable scene snapshot so the
            // following process recovery can still replay it. Native Stop and
            // Reset clear the snapshot before asking the page to shut down.
            if event.detail != "runtime page unloaded" {
                restorableRun = nil
                stableSceneWasRunning = false
                backgroundRestoreDeadlinePausedAt = nil
                resumeRunAfterForeground = false
            }
        }
        if event.state.isTerminal {
            recoveryStabilityTask?.cancel()
            recoveryStabilityTask = nil
            runRecoveryDeadlineTask?.cancel()
            runRecoveryDeadlineTask = nil
            runHandshakeDeadlineTask?.cancel()
            runHandshakeDeadlineTask = nil
            currentRequest = nil
            runTask = nil
        }
        if terminalTokens.count > 128 {
            terminalTokens = [event.token]
            runStates = [event.token: event.state]
        }
    }

    private func armRecoveryStabilityPeriod(for request: RuntimeRunRequest) {
        recoveryStabilityTask?.cancel()
        recoveryStabilityTask = nil
        guard processRecoveryBudget.consecutiveAttempts > 0,
              let capturedWebView = webView
        else { return }
        recoveryStabilityTask = Task { [weak self, weak capturedWebView] in
            do {
                try await Task.sleep(for: Self.recoveryStabilityPeriod)
            } catch {
                return
            }
            guard !Task.isCancelled,
                  let self,
                  let capturedWebView,
                  self.requestIsCurrent(request, webView: capturedWebView),
                  self.running,
                  self.runStates[request.token] == .started
            else { return }
            self.processRecoveryBudget.markRuntimeReady()
            self.stableSceneWasRunning = true
            self.recoveryStabilityTask = nil
        }
    }

    private func failAndRecover(_ error: Error, generation failedGeneration: UInt64) async {
        guard generation == failedGeneration, !isShutDown else { return }
        let failedRequest = currentRequest
        if let token = failedRequest?.token {
            terminalTokens.insert(token)
            runStates[token] = .failed
        }
        currentRequest = nil
        running = false
        ready = false
        sceneContextDirty = false
        needsWebViewRebuild = true
        restorableRun = nil
        stableSceneWasRunning = false
        backgroundRestoreDeadlinePausedAt = nil
        resumeRunAfterForeground = false
        if case RuntimeHostError.runtimeTimedOut = error {
            status = "Timed out"
        } else {
            status = "Failed"
        }
        appendLog(error.localizedDescription, level: .error)

        let recoveryGeneration = advanceGeneration(cancelControlTask: true)
        if let assetServer {
            guard await assetServer.revokePublishedAssets(ownerGeneration: recoveryGeneration) else { return }
        }
        guard generation == recoveryGeneration, !isShutDown else { return }
        replaceWebView(statusWhenReady: status)
    }

    /// Fails closed when the native loopback origin itself cannot be rebound.
    /// Unlike a user-code failure, this deliberately retains `restorableRun`:
    /// an explicit Run may safely retry the same editor snapshot after the
    /// transient Network.framework failure has cleared. No page is left loaded
    /// against the known-dead origin.
    private func failLoopbackSubstrate(
        _ error: Error,
        generation failedGeneration: UInt64,
        context: String
    ) {
        guard generation == failedGeneration, !isShutDown else { return }
        if let token = currentRequest?.token {
            terminalTokens.insert(token)
            runStates[token] = .failed
        }
        currentRequest = nil
        running = false
        ready = false
        sceneContextDirty = false
        needsWebViewRebuild = true
        stableSceneWasRunning = false
        backgroundRestoreDeadlinePausedAt = nil
        resumeRunAfterForeground = false
        pendingRecoveryRun = nil
        activeRecoveryAttempt = nil
        automaticRecoverySuspended = true
        runRecoveryDeadlineTask?.cancel()
        runRecoveryDeadlineTask = nil
        runHandshakeDeadlineTask?.cancel()
        runHandshakeDeadlineTask = nil
        recoveryStabilityTask?.cancel()
        recoveryStabilityTask = nil
        rootURL = nil
        disposeCurrentWebView()
        status = "Failed"
        appendLog(
            "The loopback runtime server could not be recovered while \(context): " +
                "\(error.localizedDescription) Press Run to retry.",
            level: .error
        )
    }

    private func scheduleProcessRecovery(for terminatedWebView: WKWebView, detail: String) {
        guard webView === terminatedWebView, !isShutDown else { return }

        beginAutomaticRestoreWindowForStableScene()

        // Opening the circuit intentionally keeps the user's immutable scene
        // available for an explicit Run, but no later lifecycle event or
        // expired rolling window may replay it automatically.
        var snapshot = automaticRecoverySuspended ? nil : restorableRun
        if let candidate = snapshot, ContinuousClock().now >= candidate.deadline {
            snapshot = nil
            automaticRecoverySuspended = true
            resumeRunAfterForeground = false
            appendLog(
                "The 90-second scene start/recovery deadline expired. Automatic replay was paused; press Run to start a new attempt.",
                level: .error
            )
        }
        guard let attemptNumber = reserveProcessRecoveryAttempt() else {
            let failedGeneration = advanceGeneration(cancelControlTask: true)
            if let token = currentRequest?.token {
                terminalTokens.insert(token)
                runStates[token] = .failed
            }
            currentRequest = nil
            resumeRunAfterForeground = false
            automaticRecoverySuspended = true
            running = false
            ready = false
            sceneContextDirty = false
            needsWebViewRebuild = true
            status = "Failed"
            appendLog(
                "WebKit stopped repeatedly. Automatic scene recovery was paused after " +
                    "\(Self.maximumConsecutiveProcessRecoveries) recent or consecutive attempts. Press Run to retry.",
                level: .error
            )
            disposeCurrentWebView()
            controlTask = Task { [weak self] in
                guard let self else { return }
                guard !Task.isCancelled,
                      self.callbackIsCurrent(failedGeneration, webView: nil)
                else { return }
                if let server = self.assetServer {
                    guard await server.revokePublishedAssets(ownerGeneration: failedGeneration) else { return }
                }
                guard !Task.isCancelled,
                      self.callbackIsCurrent(failedGeneration, webView: nil)
                else { return }
            }
            return
        }

        let recoveryGeneration = advanceGeneration(cancelControlTask: true)
        nextRecoveryAttemptID &+= 1
        if nextRecoveryAttemptID == 0 { nextRecoveryAttemptID = 1 }
        let attempt = ProcessRecoveryAttempt(
            id: nextRecoveryAttemptID,
            generation: recoveryGeneration,
            number: attemptNumber
        )
        activeRecoveryAttempt = attempt
        pendingRecoveryRun = snapshot
        if let token = currentRequest?.token {
            terminalTokens.insert(token)
            runStates[token] = .failed
        }
        currentRequest = nil
        running = false
        ready = false
        sceneContextDirty = false
        needsWebViewRebuild = true
        if appIsInBackground, snapshot != nil {
            resumeRunAfterForeground = true
        }
        status = snapshot == nil ? "Recovering WebKit runtime" : "Recovering WebKit scene"
        appendLog("The WebKit runtime became unavailable: \(detail)", level: .warning)
        let backoffSeconds = Self.processRecoveryBackoffSeconds[attempt.number - 1]
        appendLog(
            "WebKit recovery attempt \(attemptNumber)/\(Self.maximumConsecutiveProcessRecoveries) " +
                "will start in \(backoffSeconds) s."
        )
        // A genuinely terminated WebContent process may still be unwinding
        // BrowserEngineKit/XPC state. Drop the dead page immediately instead
        // of keeping it installed while its replacement is prepared.
        disposeCurrentWebView()
        controlTask = Task { [weak self] in
            guard let self else { return }
            guard !Task.isCancelled,
                  self.recoveryAttemptIsCurrent(attempt)
            else { return }
            if let server = self.assetServer {
                guard await server.revokePublishedAssets(ownerGeneration: attempt.generation) else { return }
            }
            guard !Task.isCancelled,
                  self.recoveryAttemptIsCurrent(attempt)
            else { return }
            if self.appIsInBackground {
                self.resumeRunAfterForeground = snapshot != nil
                self.pendingRecoveryRun = nil
                self.finishRecoveryAttempt(attempt.id)
                return
            }

            do {
                try await Task.sleep(for: .seconds(backoffSeconds))
            } catch {
                return
            }
            guard !Task.isCancelled,
                  self.recoveryAttemptIsCurrent(attempt),
                  !self.appIsInBackground
            else { return }

            let reboundURL: URL
            do {
                let server = try self.requiredAssetServer()
                reboundURL = try await server.restart(ownerGeneration: attempt.generation)
            } catch is CancellationError {
                return
            } catch {
                guard !Task.isCancelled,
                      self.recoveryAttemptIsCurrent(attempt),
                      !self.appIsInBackground
                else { return }
                self.failLoopbackSubstrate(
                    error,
                    generation: attempt.generation,
                    context: "recovering WebKit"
                )
                return
            }
            guard !Task.isCancelled,
                  self.recoveryAttemptIsCurrent(attempt),
                  !self.appIsInBackground
            else { return }
            self.acceptRuntimeRootURL(
                reboundURL,
                expectedGeneration: attempt.generation
            )

            var statusAfterReplacement = snapshot == nil ? "Ready" : "Restoring WebKit scene"
            if let snapshot, ContinuousClock().now >= snapshot.deadline {
                self.automaticRecoverySuspended = true
                self.pendingRecoveryRun = nil
                self.resumeRunAfterForeground = false
                statusAfterReplacement = "Ready"
                self.appendLog(
                    "The 90-second scene start/recovery deadline expired during WebKit recovery. Press Run to retry.",
                    level: .error
                )
            }

            self.appendLog("Starting a fresh WebKit runtime after process recovery.")
            self.replaceWebView(statusWhenReady: statusAfterReplacement)
            // The attempt deliberately stays active. beginReadinessProbe only
            // replays the snapshot after the replacement HTML/JS/WASM host has
            // proved that it is ready.
        }
    }

    private func reserveProcessRecoveryAttempt() -> Int? {
        processRecoveryBudget.reserve(
            at: ContinuousClock().now,
            maximumAttempts: Self.maximumConsecutiveProcessRecoveries,
            rollingWindow: Self.processRecoveryWindow
        )
    }

    private func resetProcessRecoveryLimits() {
        processRecoveryBudget.reset()
        automaticRecoverySuspended = false
    }

    private func recoveryAttemptIsCurrent(_ attempt: ProcessRecoveryAttempt) -> Bool {
        guard activeRecoveryAttempt?.id == attempt.id,
              generation == attempt.generation,
              !isShutDown
        else { return false }
        return true
    }

    private func finishRecoveryAttempt(_ id: UInt64) {
        if activeRecoveryAttempt?.id == id {
            activeRecoveryAttempt = nil
        }
    }

    private func beginReadinessProbe(for capturedWebView: WKWebView) {
        readinessTask?.cancel()
        readinessDeadlineTask?.cancel()
        let capturedGeneration = generation
        let desiredStatus = statusWhenReady
        let clock = ContinuousClock()
        let initializationDeadline = clock.now.advanced(by: Self.runtimeInitializationTimeout)
        let absoluteDeadline: ContinuousClock.Instant
        if let recoveryDeadline = pendingRecoveryRun?.deadline,
           recoveryDeadline < initializationDeadline {
            absoluteDeadline = recoveryDeadline
        } else {
            absoluteDeadline = initializationDeadline
        }
        let initializationTimeout = max(.zero, clock.now.duration(to: absoluteDeadline))
        readinessDeadlineTask = Task { [weak self, weak capturedWebView] in
            do {
                try await Task.sleep(for: initializationTimeout)
            } catch {
                return
            }
            guard !Task.isCancelled,
                  let self, let capturedWebView,
                  self.callbackIsCurrent(capturedGeneration, webView: capturedWebView),
                  self.currentRequest == nil
            else { return }
            self.scheduleProcessRecovery(
                for: capturedWebView,
                detail: "the WebKit runtime timed out during initialization"
            )
        }
        readinessTask = Task { [weak self, weak capturedWebView] in
            guard let self, let capturedWebView else { return }
            while clock.now < absoluteDeadline, !Task.isCancelled {
                guard self.callbackIsCurrent(capturedGeneration, webView: capturedWebView) else { return }
                do {
                    let value = try await self.evaluateJavaScriptWithDeadline(
                        Self.runtimeHealthScript,
                        in: capturedWebView,
                        operation: "runtime initialization",
                        timeout: try Self.ipcTimeout(until: absoluteDeadline)
                    )
                    guard self.callbackIsCurrent(capturedGeneration, webView: capturedWebView) else { return }
                    switch Self.runtimeHealth(from: value) {
                    case .ready:
                        self.readinessDeadlineTask?.cancel()
                        self.readinessDeadlineTask = nil
                        self.ready = true
                        if let attempt = self.activeRecoveryAttempt,
                           attempt.generation == capturedGeneration {
                            let snapshot = self.pendingRecoveryRun
                            self.pendingRecoveryRun = nil
                            self.finishRecoveryAttempt(attempt.id)
                            if let snapshot,
                               self.restorableRun?.id == snapshot.id {
                                self.appendLog("The replacement WebKit runtime is ready; restoring the last scene.")
                                self.restartRun(
                                    snapshot,
                                    status: "Restoring WebKit scene",
                                    logMessage: "Restarting the last scene after WebKit recovery.",
                                    cancelControlTask: false
                                )
                            } else {
                                self.processRecoveryBudget.markRuntimeReady()
                                if self.currentRequest == nil {
                                    self.status = desiredStatus
                                }
                                self.appendLog("WebKit runtime recovered successfully.")
                            }
                            return
                        }
                        if self.currentRequest == nil {
                            self.status = desiredStatus
                            self.processRecoveryBudget.markRuntimeReady()
                        }
                        return
                    case .fatal(let event):
                        self.handleRuntimeFatal(event, from: capturedWebView)
                        return
                    case .waiting:
                        break
                    case .invalid:
                        self.scheduleProcessRecovery(
                            for: capturedWebView,
                            detail: "the WebKit runtime returned an invalid health marker"
                        )
                        return
                    }
                } catch RuntimeHostError.webKitIPCTimedOut {
                    self.scheduleProcessRecovery(
                        for: capturedWebView,
                        detail: "the WebKit runtime stopped responding during initialization"
                    )
                    return
                } catch RuntimeHostError.runtimeTimedOut {
                    self.scheduleProcessRecovery(
                        for: capturedWebView,
                        detail: "the WebKit runtime reached its absolute initialization/recovery deadline"
                    )
                    return
                } catch let error as WKError where Self.isRecoverableWebKitTransportError(error) {
                    self.scheduleProcessRecovery(for: capturedWebView, detail: error.localizedDescription)
                    return
                } catch {
                    // Keep probing until the fixed readiness deadline.
                }
                try? await Task.sleep(for: .milliseconds(250))
            }
            guard self.callbackIsCurrent(capturedGeneration, webView: capturedWebView), self.currentRequest == nil else {
                return
            }
            self.scheduleProcessRecovery(
                for: capturedWebView,
                detail: "the WebKit runtime timed out during initialization"
            )
        }
    }

    @discardableResult
    private func advanceGeneration(cancelControlTask: Bool = true) -> UInt64 {
        invalidatePreviewComputerAuthorization()
        generation &+= 1
        runTask?.cancel()
        runTask = nil
        readinessTask?.cancel()
        readinessTask = nil
        readinessDeadlineTask?.cancel()
        readinessDeadlineTask = nil
        runRecoveryDeadlineTask?.cancel()
        runRecoveryDeadlineTask = nil
        runHandshakeDeadlineTask?.cancel()
        runHandshakeDeadlineTask = nil
        recoveryStabilityTask?.cancel()
        recoveryStabilityTask = nil
        if cancelControlTask {
            controlTask?.cancel()
            controlTask = nil
        }
        activeRecoveryAttempt = nil
        pendingRecoveryRun = nil
        return generation
    }

    private func callbackIsCurrent(_ capturedGeneration: UInt64, webView capturedWebView: WKWebView?) -> Bool {
        guard generation == capturedGeneration, !isShutDown else { return false }
        if let capturedWebView {
            return webView === capturedWebView
        }
        return webView == nil
    }

    private func previewComputerWebView(
        requireRunning: Bool
    ) throws -> (WKWebView, UInt64) {
        guard !isShutDown else {
            throw PreviewComputerError.runtimeUnavailable("the runtime has shut down")
        }
        guard !appIsInBackground else {
            throw PreviewComputerError.runtimeUnavailable("the app is in the background")
        }
        guard navigationLoaded, let capturedWebView = webView else {
            throw PreviewComputerError.runtimeUnavailable("the WebKit page is not loaded")
        }
        if requireRunning {
            guard ready, running else {
                throw PreviewComputerError.runtimeUnavailable("no Python/Ursina scene is running")
            }
        }
        return (capturedWebView, generation)
    }

    private func waitForPreviewComputerViewport(
        _ capturedWebView: WKWebView,
        generation capturedGeneration: UInt64
    ) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: .seconds(2))
        while clock.now < deadline {
            try Task.checkCancellation()
            guard callbackIsCurrent(capturedGeneration, webView: capturedWebView) else {
                throw PreviewComputerError.staleObservation
            }
            let bounds = capturedWebView.bounds
            if bounds.width > 1, bounds.height > 1, capturedWebView.window != nil {
                return
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        throw PreviewComputerError.viewportUnavailable
    }

    private func previewComputerJavaScriptObject(
        _ action: PreviewComputerAction,
        authorizationToken: String
    ) -> [String: Any] {
        var value: [String: Any] = [
            "kind": action.kind.rawValue,
            "button": action.button.rawValue,
            "keys": action.keys,
            "authorizationToken": authorizationToken,
        ]
        if let x = action.x { value["x"] = x }
        if let y = action.y { value["y"] = y }
        if let endX = action.endX { value["endX"] = endX }
        if let endY = action.endY { value["endY"] = endY }
        if let deltaX = action.deltaX { value["deltaX"] = deltaX }
        if let deltaY = action.deltaY { value["deltaY"] = deltaY }
        if let text = action.text { value["text"] = text }
        if let duration = action.durationMilliseconds {
            value["durationMilliseconds"] = duration
        }
        return value
    }

    static func encodePreviewComputerJPEG(
        _ source: UIImage
    ) throws -> (data: Data, width: Int, height: Int) {
        var image = normalizedPreviewComputerImage(
            source,
            maximumDimension: PreviewComputerLimits.maximumScreenshotDimension
        )
        for attempt in 0 ..< 5 {
            var lower = 0.12
            var upper = 0.88
            var best: Data?
            for _ in 0 ..< 8 {
                let quality = (lower + upper) / 2
                guard let candidate = image.jpegData(compressionQuality: quality) else {
                    throw PreviewComputerError.screenshotFailed("JPEG encoding failed.")
                }
                if candidate.count <= PreviewComputerLimits.maximumJPEGBytes {
                    best = candidate
                    lower = quality
                } else {
                    upper = quality
                }
            }
            if let best {
                let width = image.cgImage?.width
                    ?? max(1, Int((image.size.width * image.scale).rounded()))
                let height = image.cgImage?.height
                    ?? max(1, Int((image.size.height * image.scale).rounded()))
                return (best, width, height)
            }
            guard attempt < 4 else { break }
            let currentLongest = max(
                image.cgImage?.width ?? Int(image.size.width.rounded()),
                image.cgImage?.height ?? Int(image.size.height.rounded())
            )
            image = normalizedPreviewComputerImage(
                image,
                maximumDimension: max(160, Int(Double(currentLongest) * 0.72))
            )
        }
        throw PreviewComputerError.screenshotFailed("The JPEG exceeds the 180-KiB limit.")
    }

    private static func normalizedPreviewComputerImage(
        _ source: UIImage,
        maximumDimension: Int
    ) -> UIImage {
        let sourceWidth = max(
            1,
            source.cgImage?.width
                ?? Int((source.size.width * source.scale).rounded())
        )
        let sourceHeight = max(
            1,
            source.cgImage?.height
                ?? Int((source.size.height * source.scale).rounded())
        )
        let scale = min(
            1,
            Double(maximumDimension) / Double(max(sourceWidth, sourceHeight))
        )
        let width = max(1, Int((Double(sourceWidth) * scale).rounded()))
        let height = max(1, Int((Double(sourceHeight) * scale).rounded()))
        let rect = CGRect(x: 0, y: 0, width: width, height: height)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        return UIGraphicsImageRenderer(size: rect.size, format: format).image { context in
            context.cgContext.setFillColor(UIColor.black.cgColor)
            context.cgContext.fill(rect)
            source.draw(in: rect)
        }
    }

    private func requestIsCurrent(_ request: RuntimeRunRequest, webView capturedWebView: WKWebView) -> Bool {
        guard generation == request.generation,
              webView === capturedWebView,
              let currentRequest
        else { return false }
        return currentRequest.token == request.token && currentRequest.generation == request.generation
    }

    private func appendLog(_ message: String, level: RuntimeLogLevel = .info) {
        logs.append(RuntimeLog(level: level, message: message))
        if logs.count > 1_000 {
            logs.removeFirst(logs.count - 1_000)
        }
    }

    private static func isRecoverableWebKitTransportError(_ error: WKError) -> Bool {
        switch error.code {
        case .webContentProcessTerminated, .webViewInvalidated:
            true
        default:
            false
        }
    }

    private static func isLoopbackAvailabilityFailure(_ error: RuntimeHostError) -> Bool {
        switch error {
        case .alreadyStopped, .listenerFailed, .runtimeUnavailable:
            true
        default:
            false
        }
    }

    /// Internal pure seam for validating Foundation bridge values in tests.
    static func validatedRunEventForTesting(_ value: Any) -> RuntimeRunEvent? {
        validatedRunEvent(value)
    }

    /// Internal pure seam for the strictly versioned host-fatal bridge.
    static func validatedRuntimeFatalForTesting(_ value: Any) -> RuntimeFatalEvent? {
        validatedRuntimeFatal(value)
    }

    /// Internal pure seam for the strictly versioned asset-transport bridge.
    static func validatedAssetTransportFailureForTesting(
        _ value: Any
    ) -> RuntimeAssetTransportFailureEvent? {
        validatedAssetTransportFailure(value)
    }

    private static let runtimeHealthScript = #"""
    (() => {
        const fatal = window.__ursinaRuntimeFatal || null;
        return {
            ready: !!(!fatal &&
                window.__nativeUrsinaRunner &&
                window.__nativeUrsinaRunner.ready &&
                window.Module && window.Module.cwrap &&
                window.runCodeAfterNativeReload),
            fatal: fatal
        };
    })()
    """#

    private static func runtimeHealth(from value: Any?) -> RuntimeHealth {
        guard let object = value as? [String: Any],
              Set(object.keys) == ["ready", "fatal"],
              let ready = exactBoolean(object["ready"])
        else { return .invalid }
        if let fatalValue = object["fatal"], !(fatalValue is NSNull) {
            guard let fatal = validatedRuntimeFatal(fatalValue) else { return .invalid }
            return .fatal(fatal)
        }
        return ready ? .ready : .waiting
    }

    private static func validatedRuntimeFatal(_ value: Any) -> RuntimeFatalEvent? {
        guard let object = value as? [String: Any],
              Set(object.keys) == ["version", "type", "detail", "oom", "timestamp"],
              JSONSerialization.isValidJSONObject(object),
              let version = exactInteger(object["version"]), version == 1,
              object["type"] as? String == "runtime-fatal",
              let detail = object["detail"] as? String,
              detail.unicodeScalars.count <= 2048,
              let oom = exactBoolean(object["oom"]),
              let timestamp = finiteDouble(object["timestamp"]),
              let encodedCharacterCount = asciiJSONCharacterCount(of: object),
              encodedCharacterCount <= 8 * 1024
        else { return nil }
        return RuntimeFatalEvent(
            version: version,
            type: "runtime-fatal",
            detail: detail,
            oom: oom,
            timestamp: timestamp
        )
    }

    private static func validatedRunEvent(_ value: Any) -> RuntimeRunEvent? {
        guard let object = value as? [String: Any],
              Set(object.keys).isSubset(of: ["version", "type", "state", "token", "detail", "timestamp"]),
              JSONSerialization.isValidJSONObject(object),
              let version = exactInteger(object["version"]), version == 1,
              object["type"] as? String == "run-state",
              let stateValue = object["state"] as? String,
              let state = RuntimeRunState(rawValue: stateValue),
              let token = exactInteger(object["token"]),
              token >= 0, token <= 9_007_199_254_740_991,
              let timestamp = finiteDouble(object["timestamp"])
        else { return nil }
        let detail: String?
        if object["detail"] == nil || object["detail"] is NSNull {
            detail = nil
        } else if let value = object["detail"] as? String, value.unicodeScalars.count <= 2048 {
            detail = value
        } else {
            return nil
        }
        guard let encodedCharacterCount = asciiJSONCharacterCount(of: object),
              encodedCharacterCount <= 8 * 1024
        else { return nil }
        return RuntimeRunEvent(
            state: state,
            token: token,
            detail: detail,
            timestamp: timestamp
        )
    }

    private static func validatedAssetTransportFailure(
        _ value: Any
    ) -> RuntimeAssetTransportFailureEvent? {
        guard let object = value as? [String: Any],
              Set(object.keys) == [
                  "version", "type", "token", "code", "httpStatus", "detail", "timestamp",
              ],
              JSONSerialization.isValidJSONObject(object),
              let version = exactInteger(object["version"]), version == 1,
              object["type"] as? String == "asset-transport-failure",
              let token = exactInteger(object["token"]),
              token >= 0, token <= 9_007_199_254_740_991,
              let codeValue = object["code"] as? String,
              let code = RuntimeAssetTransportFailureCode(rawValue: codeValue),
              let detail = object["detail"] as? String,
              detail.unicodeScalars.count <= 2048,
              let timestamp = finiteDouble(object["timestamp"])
        else { return nil }

        let httpStatus: Int?
        if object["httpStatus"] is NSNull {
            httpStatus = nil
        } else if let value = exactInteger(object["httpStatus"]), (100...599).contains(value) {
            httpStatus = value
        } else {
            return nil
        }
        guard (code == .httpStatus) == (httpStatus != nil),
              let encodedCharacterCount = asciiJSONCharacterCount(of: object),
              encodedCharacterCount <= 8 * 1024
        else { return nil }
        return RuntimeAssetTransportFailureEvent(
            version: version,
            type: "asset-transport-failure",
            token: token,
            code: code,
            httpStatus: httpStatus,
            detail: detail,
            timestamp: timestamp
        )
    }

    private static func exactInteger(_ value: Any?) -> Int? {
        guard let number = value as? NSNumber,
              CFGetTypeID(number) != CFBooleanGetTypeID()
        else { return nil }
        let double = number.doubleValue
        guard double.isFinite,
              double.rounded(.towardZero) == double,
              double >= Double(Int.min),
              double <= Double(Int.max)
        else { return nil }
        return Int(double)
    }

    private static func exactBoolean(_ value: Any?) -> Bool? {
        guard let number = value as? NSNumber,
              CFGetTypeID(number) == CFBooleanGetTypeID()
        else { return nil }
        return number.boolValue
    }

    private static func finiteDouble(_ value: Any?) -> Double? {
        guard let number = value as? NSNumber,
              CFGetTypeID(number) != CFBooleanGetTypeID()
        else { return nil }
        let double = number.doubleValue
        return double.isFinite ? double : nil
    }

    /// Character count of Python's compact `json.dumps(..., ensure_ascii=True)`
    /// representation for the deliberately flat run-event schema.
    private static func asciiJSONCharacterCount(of object: [String: Any]) -> Int? {
        var total = 2 // opening and closing braces
        var first = true
        for (key, value) in object {
            guard let valueCount = asciiJSONValueCharacterCount(value) else { return nil }
            if first {
                first = false
            } else {
                total += 1 // comma
            }
            total += asciiJSONStringCharacterCount(key) + 1 + valueCount // key, colon, value
        }
        return total
    }

    private static func asciiJSONValueCharacterCount(_ value: Any) -> Int? {
        if let string = value as? String {
            return asciiJSONStringCharacterCount(string)
        }
        if value is NSNull {
            return 4
        }
        if let boolean = exactBoolean(value) {
            return boolean ? 4 : 5
        }
        guard let number = value as? NSNumber,
              CFGetTypeID(number) != CFBooleanGetTypeID(),
              let encoded = try? JSONSerialization.data(withJSONObject: number, options: [.fragmentsAllowed])
        else { return nil }
        return encoded.count
    }

    private static func asciiJSONStringCharacterCount(_ value: String) -> Int {
        var count = 2 // quotes
        for scalar in value.unicodeScalars {
            switch scalar.value {
            case 0x22, 0x5C, 0x08, 0x09, 0x0A, 0x0C, 0x0D:
                count += 2
            case 0x00 ... 0x1F:
                count += 6
            case 0x20 ... 0x7E:
                count += 1
            case 0x7F ... 0xFFFF:
                count += 6
            default:
                count += 12
            }
        }
        return count
    }

    private static func javascriptBoolean(_ value: Any?) -> Bool {
        if let bool = value as? Bool { return bool }
        if let number = value as? NSNumber { return number.boolValue }
        return false
    }

    static let previewComputerAuthorizationScript = #"""
    "use strict";
    window.__ursinaPreviewComputerAuthorizationToken = String(token);
    return true;
    """#

    static let previewComputerActionScript = #"""
    "use strict";
    const canvas = document.getElementById("canvas");
    if (!canvas) return {ok: false};

    const authorizationToken = String(action.authorizationToken || "");
    const isAuthorized = () => (
        authorizationToken.length > 0
        && window.__ursinaPreviewComputerAuthorizationToken === authorizationToken
    );
    if (!isAuthorized()) return {ok: false, cancelled: true};

    const clamp = value => Math.max(0, Math.min(1, Number(value)));
    const delay = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
    const point = (x, y) => ({
        x: Math.min(Math.max(0, window.innerWidth - 0.5), clamp(x) * window.innerWidth),
        y: Math.min(Math.max(0, window.innerHeight - 0.5), clamp(y) * window.innerHeight)
    });
    const targetAt = p => document.elementFromPoint(p.x, p.y);
    const pointerState = window.__ursinaPreviewComputerPointer || {x: 0, y: 0};
    window.__ursinaPreviewComputerPointer = pointerState;

    function mouseButton(name) {
        if (name === "middle") return {button: 1, buttons: 4};
        if (name === "right") return {button: 2, buttons: 2};
        return {button: 0, buttons: 1};
    }

    function emitMouse(target, type, p, button, buttons, detail) {
        const event = new MouseEvent(type, {
            bubbles: true,
            cancelable: true,
            view: window,
            clientX: p.x,
            clientY: p.y,
            screenX: p.x,
            screenY: p.y,
            button: button,
            buttons: buttons,
            detail: detail || 0
        });
        for (const [name, value] of [
            ["movementX", p.x - pointerState.x],
            ["movementY", p.y - pointerState.y]
        ]) {
            try { Object.defineProperty(event, name, {value: value}); } catch (_) {}
        }
        pointerState.x = p.x;
        pointerState.y = p.y;
        target.dispatchEvent(event);
    }

    function focusTarget(target) {
        const nextTarget = target && typeof target.focus === "function" ? target : canvas;
        if (typeof nextTarget.focus === "function") {
            nextTarget.focus({preventScroll: true});
        }
    }

    function focusCanvas() {
        focusTarget(canvas);
    }

    function descriptor(rawValue) {
        const raw = String(rawValue || "").toLowerCase();
        const named = {
            shift: ["Shift", "ShiftLeft", 16],
            control: ["Control", "ControlLeft", 17],
            alt: ["Alt", "AltLeft", 18],
            meta: ["Meta", "MetaLeft", 91],
            enter: ["Enter", "Enter", 13],
            escape: ["Escape", "Escape", 27],
            tab: ["Tab", "Tab", 9],
            backspace: ["Backspace", "Backspace", 8],
            delete: ["Delete", "Delete", 46],
            space: [" ", "Space", 32],
            arrow_up: ["ArrowUp", "ArrowUp", 38],
            arrow_down: ["ArrowDown", "ArrowDown", 40],
            arrow_left: ["ArrowLeft", "ArrowLeft", 37],
            arrow_right: ["ArrowRight", "ArrowRight", 39],
            home: ["Home", "Home", 36],
            end: ["End", "End", 35],
            page_up: ["PageUp", "PageUp", 33],
            page_down: ["PageDown", "PageDown", 34]
        };
        if (named[raw]) {
            return {raw: raw, key: named[raw][0], code: named[raw][1], keyCode: named[raw][2]};
        }
        if (/^[a-z]$/.test(raw)) {
            return {raw: raw, key: raw, code: "Key" + raw.toUpperCase(), keyCode: raw.toUpperCase().charCodeAt(0)};
        }
        if (/^[0-9]$/.test(raw)) {
            return {raw: raw, key: raw, code: "Digit" + raw, keyCode: raw.charCodeAt(0)};
        }
        return null;
    }

    function emitKey(target, type, key, modifiers, charCode) {
        const event = new KeyboardEvent(type, {
            bubbles: true,
            cancelable: true,
            key: key.key,
            code: key.code,
            location: 0,
            ctrlKey: modifiers.control,
            shiftKey: modifiers.shift,
            altKey: modifiers.alt,
            metaKey: modifiers.meta,
            repeat: false
        });
        for (const [name, value] of [
            ["keyCode", key.keyCode],
            ["which", key.keyCode],
            ["charCode", charCode || 0]
        ]) {
            try { Object.defineProperty(event, name, {value: value}); } catch (_) {}
        }
        target.dispatchEvent(event);
    }

    const kind = String(action.kind || "");
    if (kind === "move" || kind === "click" || kind === "double_click") {
        const p = point(action.x, action.y);
        const target = targetAt(p);
        if (!target) return {ok: false};
        const mouse = mouseButton(action.button);
        emitMouse(target, "mousemove", p, mouse.button, 0, 0);
        if (kind !== "move") {
            focusTarget(target);
            const count = kind === "double_click" ? 2 : 1;
            for (let index = 1; index <= count; index += 1) {
                emitMouse(target, "mousedown", p, mouse.button, mouse.buttons, index);
                emitMouse(target, "mouseup", p, mouse.button, 0, index);
                emitMouse(target, "click", p, mouse.button, 0, index);
            }
            if (kind === "double_click") emitMouse(target, "dblclick", p, mouse.button, 0, 2);
            if (action.button === "right") emitMouse(target, "contextmenu", p, 2, 0, 1);
        }
        return {ok: true};
    }

    if (kind === "drag") {
        const start = point(action.x, action.y);
        const end = point(action.endX, action.endY);
        const target = targetAt(start);
        if (!target || !targetAt(end)) return {ok: false};
        const mouse = mouseButton(action.button);
        focusTarget(target);
        emitMouse(target, "mousemove", start, mouse.button, 0, 0);
        emitMouse(target, "mousedown", start, mouse.button, mouse.buttons, 1);
        const steps = 8;
        const duration = Number.isInteger(action.durationMilliseconds)
            ? action.durationMilliseconds : 320;
        for (let index = 1; index <= steps; index += 1) {
            if (!isAuthorized()) {
                emitMouse(target, "mouseup", pointerState, mouse.button, 0, 1);
                return {ok: false, cancelled: true};
            }
            const p = {
                x: start.x + (end.x - start.x) * index / steps,
                y: start.y + (end.y - start.y) * index / steps
            };
            emitMouse(target, "mousemove", p, mouse.button, mouse.buttons, 0);
            if (duration > 0) await delay(duration / steps);
            if (!isAuthorized()) {
                emitMouse(target, "mouseup", p, mouse.button, 0, 1);
                return {ok: false, cancelled: true};
            }
        }
        emitMouse(target, "mouseup", end, mouse.button, 0, 1);
        return {ok: true};
    }

    if (kind === "scroll") {
        const p = action.x === undefined ? point(0.5, 0.5) : point(action.x, action.y);
        const target = targetAt(p);
        if (!target) return {ok: false};
        const deltaX = Number(action.deltaX || 0) * window.innerWidth;
        const deltaY = Number(action.deltaY || 0) * window.innerHeight;
        target.dispatchEvent(new WheelEvent("wheel", {
            bubbles: true,
            cancelable: true,
            clientX: p.x,
            clientY: p.y,
            deltaX: deltaX,
            deltaY: deltaY,
            deltaMode: WheelEvent.DOM_DELTA_PIXEL
        }));
        return {ok: true};
    }

    if (kind === "type") {
        focusCanvas();
        const modifiers = {shift: false, control: false, alt: false, meta: false};
        const characters = Array.from(String(action.text || ""));
        for (let index = 0; index < characters.length; index += 1) {
            if (index > 0 && index % 32 === 0) {
                await delay(0);
            }
            if (!isAuthorized()) return {ok: false, cancelled: true};
            const character = characters[index];
            let key;
            if (character === "\n" || character === "\r") {
                key = descriptor("enter");
            } else if (character === "\t") {
                key = descriptor("tab");
            } else if (character === " ") {
                key = descriptor("space");
            } else {
                const lower = character.toLowerCase();
                key = descriptor(lower) || {
                    raw: character,
                    key: character,
                    code: "",
                    keyCode: character.length === 1 ? character.toUpperCase().charCodeAt(0) : 0
                };
                modifiers.shift = character !== lower;
            }
            emitKey(canvas, "keydown", key, modifiers, 0);
            emitKey(canvas, "keypress", key, modifiers, key.key.length === 1 ? key.keyCode : 0);
            emitKey(canvas, "keyup", key, modifiers, 0);
            modifiers.shift = false;
        }
        return {ok: true};
    }

    if (kind === "keypress") {
        focusCanvas();
        const descriptors = (action.keys || []).map(descriptor);
        if (descriptors.some(value => !value)) return {ok: false};
        descriptors.sort((left, right) => {
            const modifiers = new Set(["shift", "control", "alt", "meta"]);
            return Number(modifiers.has(right.raw)) - Number(modifiers.has(left.raw));
        });
        const modifiers = {
            shift: descriptors.some(value => value.raw === "shift"),
            control: descriptors.some(value => value.raw === "control"),
            alt: descriptors.some(value => value.raw === "alt"),
            meta: descriptors.some(value => value.raw === "meta")
        };
        for (const key of descriptors) emitKey(canvas, "keydown", key, modifiers, 0);
        await delay(Number.isInteger(action.durationMilliseconds) ? action.durationMilliseconds : 80);
        for (const key of descriptors.slice().reverse()) emitKey(canvas, "keyup", key, modifiers, 0);
        if (!isAuthorized()) return {ok: false, cancelled: true};
        return {ok: true};
    }

    return {ok: false};
    """#

#if DEBUG
    static var previewComputerActionScriptForTesting: String {
        previewComputerActionScript
    }
#endif

    static let mobileInputBootstrapScript = #"""
    (function () {
        "use strict";

        function ensureViewport() {
            var viewport = document.querySelector('meta[name="viewport"]');
            if (!viewport) {
                var viewportParent = document.head || document.documentElement;
                if (!viewportParent) return;
                viewport = document.createElement("meta");
                viewport.name = "viewport";
                viewportParent.appendChild(viewport);
            }
            viewport.content = "width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover";
            if (document.head && viewport.parentNode !== document.head) {
                document.head.appendChild(viewport);
            }
        }

        function installTouchBridge() {
            ensureViewport();
            if (window.__ursinaIOSTouchBridgeInstalled) return;
            var canvas = document.getElementById("canvas");
            if (!canvas) return;
            window.__ursinaIOSTouchBridgeInstalled = true;

            var style = document.getElementById("ursina-ios-touch-style");
            if (!style) {
                style = document.createElement("style");
                style.id = "ursina-ios-touch-style";
                style.setAttribute("nonce", "ursina-runtime");
                style.textContent = "html,body,#canvasHost,#canvas{touch-action:none;-webkit-user-select:none;user-select:none;-webkit-touch-callout:none;}";
                (document.head || document.documentElement).appendChild(style);
            }

            var activeIdentifier = null;
            var lastTouch = null;
            var startX = 0;
            var startY = 0;

            function findTouch(list, identifier) {
                for (var index = 0; index < list.length; index += 1) {
                    if (list[index].identifier === identifier) return list[index];
                }
                return null;
            }

            function insideCanvas(touch) {
                var rect = canvas.getBoundingClientRect();
                return touch.clientX >= rect.left && touch.clientX <= rect.right
                    && touch.clientY >= rect.top && touch.clientY <= rect.bottom;
            }

            function targetsRuntimeControl(event) {
                var target = event && event.target;
                return !!(target
                    && typeof target.closest === "function"
                    && target.closest("[data-ursina-runtime-control]"));
            }

            function emitMouse(type, touch, buttons, detail) {
                if (!touch) return;
                var mouseEvent = new MouseEvent(type, {
                    bubbles: true,
                    cancelable: true,
                    view: window,
                    detail: detail || 0,
                    screenX: touch.screenX || 0,
                    screenY: touch.screenY || 0,
                    clientX: touch.clientX,
                    clientY: touch.clientY,
                    button: 0,
                    buttons: buttons
                });
                canvas.dispatchEvent(mouseEvent);
            }

            function consume(event) {
                if (event.cancelable) event.preventDefault();
                event.stopImmediatePropagation();
            }

            window.addEventListener("touchstart", function (event) {
                if (activeIdentifier !== null) return;
                if (targetsRuntimeControl(event)) return;
                var touch = event.changedTouches.length ? event.changedTouches[0] : null;
                if (!touch || !insideCanvas(touch)) return;
                activeIdentifier = touch.identifier;
                lastTouch = touch;
                startX = touch.clientX;
                startY = touch.clientY;
                consume(event);
                canvas.focus();
                emitMouse("mousemove", touch, 0, 0);
                emitMouse("mousedown", touch, 1, 1);
            }, {capture: true, passive: false});

            window.addEventListener("touchmove", function (event) {
                if (activeIdentifier === null) return;
                var touch = findTouch(event.touches, activeIdentifier)
                    || findTouch(event.changedTouches, activeIdentifier);
                if (!touch) return;
                lastTouch = touch;
                consume(event);
                emitMouse("mousemove", touch, 1, 0);
            }, {capture: true, passive: false});

            function finishTouch(event, cancelled) {
                if (activeIdentifier === null) return;
                var touch = findTouch(event.changedTouches, activeIdentifier);
                if (!touch) return;
                consume(event);
                emitMouse("mouseup", touch, 0, 1);
                if (!cancelled && touch
                    && Math.hypot(touch.clientX - startX, touch.clientY - startY) <= 10) {
                    emitMouse("click", touch, 0, 1);
                }
                activeIdentifier = null;
                lastTouch = null;
            }

            window.addEventListener("touchend", function (event) {
                finishTouch(event, false);
            }, {capture: true, passive: false});
            window.addEventListener("touchcancel", function (event) {
                finishTouch(event, true);
            }, {capture: true, passive: false});
        }

        ensureViewport();
        if (document.readyState === "loading") {
            document.addEventListener("DOMContentLoaded", installTouchBridge, {once: true});
        } else {
            installTouchBridge();
        }
    }());
    """#

    private static func bootstrapThemeScript(_ payload: [String: String]) -> String {
        let data = (try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys])) ?? Data("{}".utf8)
        let json = String(data: data, encoding: .utf8) ?? "{}"
        return """
        try { sessionStorage.removeItem('nativeUrsinaRunner.pendingCode'); } catch (error) {}
        try {
            window.__ursinaEditorThemePending = \(json);
            if (typeof window.__ursinaApplyEditorTheme === 'function') {
                window.__ursinaApplyEditorTheme(window.__ursinaEditorThemePending);
            }
        } catch (error) {}
        """
    }

    private static func previewThemePayload(for theme: EditorTheme) -> [String: String] {
        [
            "--ursina-editor-preview-bg": theme.colors["preview"] ?? "#04070C",
            "--ursina-editor-status-bg": color(theme.colors["panel"] ?? "#061018", alpha: 0.92),
            "--ursina-editor-status-text": theme.colors["text_soft"] ?? "#A9CBD3",
            "--ursina-editor-status-border": color(theme.colors["accent"] ?? "#19D9FF", alpha: 0.42),
            "--ursina-editor-status-glow": color(theme.colors["accent"] ?? "#19D9FF", alpha: 0.14),
            "--ursina-editor-console-bg": color(theme.colors["console"] ?? "#030A0F", alpha: 0.94),
            "--ursina-editor-console-text": theme.colors["text"] ?? "#DCF8FF",
            "--ursina-editor-scroll-track": theme.colors["scroll_track"] ?? "#1638446B",
            "--ursina-editor-scroll-thumb": theme.colors["scroll_thumb"] ?? "#2EA3B89E",
        ]
    }

    private static func color(_ value: String, alpha: Double) -> String {
        var token = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if token.hasPrefix("#") { token.removeFirst() }
        guard token.count == 6 || token.count == 8,
              let packed = UInt64(token, radix: 16)
        else { return value }
        let red: UInt64
        let green: UInt64
        let blue: UInt64
        let sourceAlpha: UInt64
        if token.count == 8 {
            red = (packed >> 24) & 0xFF
            green = (packed >> 16) & 0xFF
            blue = (packed >> 8) & 0xFF
            sourceAlpha = packed & 0xFF
        } else {
            red = (packed >> 16) & 0xFF
            green = (packed >> 8) & 0xFF
            blue = packed & 0xFF
            sourceAlpha = 0xFF
        }
        let combined = UInt64((Double(sourceAlpha) * min(max(alpha, 0), 1)).rounded())
        return String(format: "#%02llX%02llX%02llX%02llX", red, green, blue, combined)
    }
}

extension RuntimeCoordinator: WKScriptMessageHandler {
    public func userContentController(
        _ userContentController: WKUserContentController,
        didReceive message: WKScriptMessage
    ) {
        guard message.name == "ursinaRunner",
              message.world == .page,
              message.webView === webView,
              message.frameInfo.isMainFrame,
              message.frameInfo.webView === webView,
              let url = message.frameInfo.request.url,
              isAllowedRuntimeURL(url),
              message.frameInfo.securityOrigin.protocol == "http",
              message.frameInfo.securityOrigin.host == "127.0.0.1",
              message.frameInfo.securityOrigin.port == rootURL?.port
        else { return }
        if let fatal = Self.validatedRuntimeFatal(message.body), let currentWebView = webView {
            handleRuntimeFatal(fatal, from: currentWebView)
            return
        }
        if let failure = Self.validatedAssetTransportFailure(message.body),
           let currentWebView = webView {
            handleAssetTransportFailure(failure, from: currentWebView)
            return
        }
        applyRunEventObject(message.body)
    }
}

extension RuntimeCoordinator: WKNavigationDelegate {
    public func webView(
        _ candidate: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction
    ) async -> WKNavigationActionPolicy {
        guard candidate === webView,
              navigationAction.targetFrame?.isMainFrame == true,
              navigationAction.request.httpMethod == "GET",
              navigationAction.request.httpBody == nil,
              let url = navigationAction.request.url,
              isAllowedRuntimeURL(url)
        else {
            if candidate === webView, let url = navigationAction.request.url {
                appendLog("Blocked WebKit navigation outside the scene runtime: \(url.absoluteString)", level: .warning)
            }
            return .cancel
        }
        return .allow
    }

    public func webView(_ candidate: WKWebView, didStartProvisionalNavigation navigation: WKNavigation?) {
        guard candidate === webView else { return }
        navigationLoaded = false
        ready = false
        if expectedNavigationWebView === candidate, !expectedNavigationStarted {
            expectedNavigationStarted = true
            return
        }
        scheduleProcessRecovery(for: candidate, detail: "unexpected main-frame navigation")
    }

    public func webView(_ candidate: WKWebView, didFinish navigation: WKNavigation?) {
        guard candidate === webView,
              let url = candidate.url,
              isAllowedRuntimeURL(url)
        else { return }
        expectedNavigationWebView = nil
        expectedNavigationStarted = false
        navigationLoaded = true
    }

    public func webView(
        _ candidate: WKWebView,
        didFailProvisionalNavigation navigation: WKNavigation?,
        withError error: Error
    ) {
        navigationFailed(candidate, error: error)
    }

    public func webView(
        _ candidate: WKWebView,
        didFail navigation: WKNavigation?,
        withError error: Error
    ) {
        navigationFailed(candidate, error: error)
    }

    public func webViewWebContentProcessDidTerminate(_ candidate: WKWebView) {
        guard candidate === webView else { return }
        scheduleProcessRecovery(for: candidate, detail: "the WebKit content process exited")
    }

    private func navigationFailed(_ candidate: WKWebView, error: Error) {
        guard candidate === webView else { return }
        let nsError = error as NSError
        if nsError.domain == NSURLErrorDomain, nsError.code == NSURLErrorCancelled {
            return
        }
        scheduleProcessRecovery(for: candidate, detail: error.localizedDescription)
    }

    private func isAllowedRuntimeURL(_ url: URL) -> Bool {
        guard let rootURL,
              let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme == "http",
              components.host == "127.0.0.1",
              components.port == rootURL.port,
              components.user == nil,
              components.password == nil,
              components.percentEncodedPath == "/scene_viewer.html",
              components.fragment == nil
        else { return false }
        return true
    }
}
