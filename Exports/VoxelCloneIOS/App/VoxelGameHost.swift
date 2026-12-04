import AVFAudio
import Combine
import Foundation
import UIKit
import WebKit

/// The exported game uses the editor's real coordinator and Panda3D/Ursina
/// runtime, while owning its touch controls, packed project and durable saves.
@MainActor
final class VoxelGameHost: NSObject, ObservableObject, WKScriptMessageHandler {
    let runtime = RuntimeCoordinator(bundle: .main)
    @Published private(set) var status = "Loading game"
    @Published private(set) var isRunning = false
    @Published private(set) var errorMessage: String?
    @Published private(set) var runtimeOutput = ""
    private var observations = Set<AnyCancellable>()
    private var didStart = false
    private var isStarting = false
    private let saveStore = VoxelSaveStore()
    private weak var currentWebView: WKWebView?
    private var checkpointRequestID: String?
    private weak var checkpointPage: WKWebView?
    private var checkpointOutcome: String?
    private var checkpointContinuations: [CheckedContinuation<Void, Never>] = []
    private var checkpointDeadlineTask: Task<Void, Never>?
    private var lastCheckpointQueuedAt = Date.distantPast
    private var lastDurableSaveRevision: Int?
    private var lastDurableSaveAt: Date?
    private var lastCheckpointResult = "none"
    private var lastCheckpointRequestID: String?
    private var lastCheckpointRevision: Int?
    private var lastCheckpointStartedAt: Date?
    private var audioSessionError = ""
    private var audioDiagnostics: [String: Any] = [:]

    override init() {
        super.init()
        runtime.prepareForBackgroundDisposal = { [weak self] in
            await self?.checkpointBeforeBackground()
        }
        NotificationCenter.default.publisher(for: UIApplication.willResignActiveNotification)
            .sink { [weak self] _ in self?.checkpointForInactivity() }
            .store(in: &observations)
        NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)
            .merge(with: NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification))
            .sink { [weak self] _ in
                self?.clearLifecycleCheckpoint(result: "cancelled")
                self?.activateAudioSession()
            }
            .store(in: &observations)
        NotificationCenter.default.publisher(for: AVAudioSession.interruptionNotification)
            .sink { [weak self] notification in
                guard let type = notification.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                      type == AVAudioSession.InterruptionType.ended.rawValue,
                      UIApplication.shared.applicationState == .active else { return }
                self?.activateAudioSession()
                self?.currentWebView?.evaluateJavaScript("window.voxelIOSResumeAudio && window.voxelIOSResumeAudio();")
            }.store(in: &observations)
        runtime.$webView.sink { [weak self] webView in
            self?.configure(webView)
        }.store(in: &observations)
        runtime.$status.sink { [weak self] in self?.status = $0 }
            .store(in: &observations)
        runtime.$running.sink { [weak self] in self?.isRunning = $0 }
            .store(in: &observations)
        runtime.$logs.sink { [weak self] logs in
            if let failure = logs.last(where: { $0.level == .error }) {
                self?.errorMessage = failure.message
            }
        }.store(in: &observations)
        Publishers.CombineLatest3(runtime.$status, runtime.$running, runtime.$logs)
            .debounce(for: .milliseconds(350), scheduler: RunLoop.main)
            .sink { [weak self] _ in self?.writeDiagnostics() }
            .store(in: &observations)
    }

    func start() async {
        guard !didStart, !isStarting else { return }
        guard UIApplication.shared.applicationState == .active else {
            status = "Waiting for app to become active"
            return
        }
        isStarting = true
        defer { isStarting = false }
        do {
            activateAudioSession()
            await runtime.start()
            let deadline = Date().addingTimeInterval(70)
            while !runtime.ready {
                guard UIApplication.shared.applicationState == .active else {
                    status = "Waiting for app to become active"
                    return
                }
                guard Date() < deadline, runtime.status != "Failed" else {
                    throw GameExportError.runtimeNotReady(runtime.status)
                }
                try await Task.sleep(for: .milliseconds(100))
            }
            guard UIApplication.shared.applicationState == .active else { return }
            let assets = try loadPackedProject()
            runtime.run(
                code: "# Ursina( is constructed by the imported game's main entry.\nimport ios_bootstrap\nios_bootstrap.start()\n",
                assets: assets,
                sourcePath: "main.py"
            )
            didStart = runtime.status != "Paused"
        } catch {
            errorMessage = error.localizedDescription
            status = "Could not load game"
            writeDiagnostics()
        }
    }

    func restart() async {
        checkpointNow()
        didStart = false
        errorMessage = nil
        await start()
    }

    func checkpointNow() {
        guard currentWebView != nil, Date().timeIntervalSince(lastCheckpointQueuedAt) > 0.25 else { return }
        lastCheckpointQueuedAt = Date()
        currentWebView?.evaluateJavaScript("window.voxelIOSQueueAction && window.voxelIOSQueueAction('__voxel_save__'); window.voxelIOSCheckpointNow && window.voxelIOSCheckpointNow();")
    }

    /// Start before the last active Python frame. UIKit may pause animation
    /// frames before didEnterBackground, so that later event must reuse this
    /// request and its acknowledgment rather than establish a newer baseline.
    func checkpointForInactivity() {
        guard let page = currentWebView, runtime.running else { return }
        if checkpointRequestID != nil, checkpointPage === page { return }
        clearLifecycleCheckpoint(result: "superseded")
        let requestID = UUID().uuidString
        checkpointRequestID = requestID
        checkpointPage = page
        checkpointOutcome = nil
        lastCheckpointResult = "waiting"
        lastCheckpointRequestID = requestID
        lastCheckpointRevision = nil
        lastCheckpointStartedAt = Date()
        // The same bounded request spans resign-active and background. Its
        // completed result remains available until foreground or page change.
        checkpointDeadlineTask = Task { @MainActor [weak self] in
            do { try await Task.sleep(for: .milliseconds(650)) } catch { return }
            self?.finishCheckpoint(requestID: requestID, result: "timed_out")
        }
        page.evaluateJavaScript("window.voxelIOSRequestCheckpoint && window.voxelIOSRequestCheckpoint('\(requestID)');") { [weak self] _, error in
            guard error != nil else { return }
            Task { @MainActor [weak self] in
                self?.finishCheckpoint(requestID: requestID, result: "unavailable")
            }
        }
        writeDiagnostics()
    }

    private func checkpointBeforeBackground() async {
        checkpointForInactivity()
        guard let requestID = checkpointRequestID, checkpointPage === currentWebView,
              checkpointOutcome == nil else { return }
        await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                guard checkpointRequestID == requestID, checkpointOutcome == nil else {
                    continuation.resume()
                    return
                }
                checkpointContinuations.append(continuation)
            }
        } onCancel: {
            Task { @MainActor [weak self] in
                self?.finishCheckpoint(requestID: requestID, result: "cancelled")
            }
        }
    }

    private func finishCheckpoint(requestID: String, result: String) {
        guard checkpointRequestID == requestID, checkpointOutcome == nil else { return }
        checkpointDeadlineTask?.cancel()
        checkpointDeadlineTask = nil
        checkpointPage?.evaluateJavaScript("window.voxelIOSCancelCheckpoint && window.voxelIOSCancelCheckpoint('\(requestID)');")
        checkpointOutcome = result
        let continuations = checkpointContinuations
        checkpointContinuations.removeAll()
        lastCheckpointResult = result
        writeDiagnostics()
        continuations.forEach { $0.resume() }
    }

    private func clearLifecycleCheckpoint(result: String) {
        if let requestID = checkpointRequestID {
            finishCheckpoint(requestID: requestID, result: result)
        }
        checkpointRequestID = nil
        checkpointPage = nil
        checkpointOutcome = nil
    }

    private func configure(_ webView: WKWebView?) {
        guard let webView else {
            clearLifecycleCheckpoint(result: "page_changed")
            currentWebView = nil
            return
        }
        guard currentWebView !== webView else { return }
        clearLifecycleCheckpoint(result: "page_changed")
        currentWebView = webView
        let controller = webView.configuration.userContentController
        controller.add(self, name: "voxelSave")
        controller.add(self, name: "voxelDiagnostics")
        controller.add(self, name: "voxelFocus")
        let savedJSON = saveStore.restoreJSON()
        let source = "window.__voxelNativeSavedFiles = \(savedJSON);\n" + Self.audioBridgeScript + "\n" + Self.saveBridgeScript + "\n" + MobileControls.script
        controller.addUserScript(WKUserScript(source: source, injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    private func activateAudioSession() {
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default, options: [.mixWithOthers])
            try session.setActive(true)
            audioSessionError = ""
        } catch {
            audioSessionError = error.localizedDescription
        }
    }

    private func loadPackedProject() throws -> [RuntimeAsset] {
        guard let root = Bundle.main.url(forResource: "GamePayload", withExtension: nil) else {
            throw GameExportError.missingResource("GamePayload")
        }
        let manifestURL = root.appendingPathComponent("payload_manifest.json")
        let manifest = try JSONDecoder().decode(GamePayloadManifest.self, from: Data(contentsOf: manifestURL))
        var assets = [RuntimeAsset(path: "ios_bootstrap.py", data: try Data(contentsOf: root.appendingPathComponent("ios_bootstrap.py")))]
        assets.append(RuntimeAsset(path: "__voxel_archives/payload_manifest.json", data: try Data(contentsOf: manifestURL)))
        for name in manifest.archives {
            guard name == (name as NSString).lastPathComponent, !name.contains(".."), !name.isEmpty else {
                throw GameExportError.invalidArchive(name)
            }
            let bytes = try Data(contentsOf: root.appendingPathComponent(name), options: .mappedIfSafe)
            guard bytes.count <= 7 * 1_024 * 1_024 else { throw GameExportError.invalidArchive(name) }
            assets.append(RuntimeAsset(path: "__voxel_archives/\(name)", data: bytes))
        }
        return assets
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame,
              message.webView === currentWebView else { return }
        if message.name == "voxelFocus" {
            // Only accepted gameplay gestures request native keyboard focus.
            // A native Info button or an editable DOM field is never targeted.
            guard UIApplication.shared.applicationState == .active else { return }
            currentWebView?.becomeFirstResponder()
            return
        }
        if message.name == "voxelDiagnostics" {
            guard let payload = message.body as? [String: Any],
                  let output = payload["console"] as? String,
                  output.utf8.count <= 512 * 1_024 else { return }
            runtimeOutput = output
            if let audio = payload["audio"] as? [String: Any] { audioDiagnostics = audio }
            writeDiagnostics()
            return
        }
        guard message.name == "voxelSave" else { return }
        do {
            try saveStore.persist(message.body)
            let payload = message.body as? [String: Any]
            lastDurableSaveRevision = payload?["revision"] as? Int
            lastDurableSaveAt = Date()
            if let revision = lastDurableSaveRevision {
                let acknowledgedID = payload?["checkpointRequestID"] as? String
                let arguments: [Any] = [revision, acknowledgedID.map { $0 as Any } ?? NSNull()]
                if let data = try? JSONSerialization.data(withJSONObject: arguments),
                   let json = String(data: data, encoding: .utf8) {
                    currentWebView?.evaluateJavaScript("window.voxelIOSNativeSaveAck && window.voxelIOSNativeSaveAck.apply(null, \(json));")
                }
                if let acknowledgedID, acknowledgedID == checkpointRequestID,
                   checkpointPage === message.webView, checkpointOutcome == nil {
                    lastCheckpointRevision = revision
                    finishCheckpoint(requestID: acknowledgedID, result: "saved")
                }
            }
        }
        catch { errorMessage = "Save failed: \(error.localizedDescription)" }
        writeDiagnostics()
    }

    private func writeDiagnostics() {
        let payload: [String: Any] = [
            "version": 1,
            "updatedAt": ISO8601DateFormatter().string(from: Date()),
            "status": status,
            "running": runtime.running,
            "ready": runtime.ready,
            "nativeError": errorMessage ?? "",
            "runtimeConsole": runtimeOutput,
            "audio": audioDiagnostics,
            "audioSessionError": audioSessionError,
            "audioSessionCategory": AVAudioSession.sharedInstance().category.rawValue,
            "audioOutputVolume": AVAudioSession.sharedInstance().outputVolume,
            "audioOutputRoutes": AVAudioSession.sharedInstance().currentRoute.outputs.map { $0.portType.rawValue },
            "lastDurableSaveRevision": lastDurableSaveRevision.map { $0 as Any } ?? NSNull(),
            "lastDurableSaveAt": lastDurableSaveAt.map { ISO8601DateFormatter().string(from: $0) as Any } ?? NSNull(),
            "lastCheckpointResult": lastCheckpointResult,
            "lastCheckpointRequestID": lastCheckpointRequestID.map { $0 as Any } ?? NSNull(),
            "lastCheckpointRevision": lastCheckpointRevision.map { $0 as Any } ?? NSNull(),
            "lastCheckpointStartedAt": lastCheckpointStartedAt.map { ISO8601DateFormatter().string(from: $0) as Any } ?? NSNull(),
            "logs": runtime.logs.map { ["level": $0.level.rawValue, "message": $0.message] },
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: [.prettyPrinted, .sortedKeys]) else { return }
        let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        try? data.write(to: documents.appendingPathComponent("VoxelCloneDiagnostics.json"), options: .atomic)
    }

    private static let audioBridgeScript = #"""
    (function () {
      'use strict';
      try { if (navigator.audioSession) navigator.audioSession.type = 'playback'; } catch (_) {}
      const taps = new WeakMap();
      function contexts() {
        return typeof AL === 'undefined' ? [] : Object.values(AL.contexts || {}).filter(Boolean);
      }
      window.voxelIOSResumeAudio = function () {
        if (document.visibilityState === 'hidden') return;
        contexts().forEach(function (c) {
          if (c.audioCtx && c.audioCtx.state !== 'running' && c.audioCtx.state !== 'closed') c.audioCtx.resume().catch(function () {});
        });
      };
      // Capture runs before the controls consume joystick/button touches.
      document.addEventListener('touchstart', window.voxelIOSResumeAudio, {capture: true, passive: true});
      document.addEventListener('pointerdown', window.voxelIOSResumeAudio, {capture: true, passive: true});
      document.addEventListener('visibilitychange', function () {
        if (document.visibilityState !== 'hidden') window.voxelIOSResumeAudio();
        else contexts().forEach(function (c) { if (c.audioCtx) c.audioCtx.suspend().catch(function () {}); });
      });
      window.voxelIOSAudioDiagnostics = function () {
        return {
          available: typeof AL !== 'undefined',
          visibility: document.visibilityState,
          sessionType: navigator.audioSession ? navigator.audioSession.type : null,
          contexts: contexts().map(function (c) {
            let tap = taps.get(c.audioCtx);
            if (!tap) {
              const analyser = c.audioCtx.createAnalyser();
              analyser.fftSize = 2048;
              c.gain.connect(analyser);
              tap = {analyser: analyser, samples: new Float32Array(analyser.fftSize)};
              taps.set(c.audioCtx, tap);
            }
            tap.analyser.getFloatTimeDomainData(tap.samples);
            let squares = 0, peak = 0;
            for (const sample of tap.samples) { squares += sample * sample; peak = Math.max(peak, Math.abs(sample)); }
            return {
              id: c.id, state: c.audioCtx.state, currentTime: c.audioCtx.currentTime,
              sampleRate: c.audioCtx.sampleRate, gain: c.gain.gain.value,
              rms: Math.sqrt(squares / tap.samples.length), peak: peak,
              sources: Object.values(c.sources || {}).filter(Boolean).slice(0, 32).map(function (s) {
                return {id: s.id, state: s.state, looping: s.looping,
                  gain: s.gain.gain.value, offset: s.bufOffset, queued: s.audioQueue.length,
                  buffers: s.bufQueue.slice(0, 8).map(function (b) {
                    return {id: b.id, frames: b.length, seconds: b.audioBuf ? b.audioBuf.duration : 0};
                  })};
              })
            };
          })
        };
      };
    }());
    """#

    private static let saveBridgeScript = #"""
    (function () {
      'use strict';
      let lastRevision = null;
      let pendingCheckpoint = null;
      function readSnapshot() {
        const fs = typeof FS !== 'undefined' ? FS : (window.Module && Module.FS ? Module.FS : window.FS);
        if (!fs || typeof fs.readFile !== 'function') return null;
        return JSON.parse(fs.readFile('/src/__voxel_mobile_saves.json', {encoding: 'utf8'}));
      }
      function post(payload) {
        if (typeof payload === 'string') payload = JSON.parse(payload);
        if (Array.isArray(payload)) payload = {version: 1, files: payload};
        if (!payload || payload.version !== 1 || !Array.isArray(payload.files)) return;
        const outgoing = Object.assign({}, payload);
        if (pendingCheckpoint && Number.isSafeInteger(payload.revision) && payload.revision > pendingCheckpoint.baseline) {
          outgoing.checkpointRequestID = pendingCheckpoint.id;
        }
        window.webkit.messageHandlers.voxelSave.postMessage(outgoing);
      }
      window.voxelIOSSaveFiles = post;
      window.voxelIOSCheckpointNow = function () {
        try {
          const payload = readSnapshot();
          if (!payload) return;
          if (payload.revision === lastRevision) return;
          post(payload);
        } catch (_) {}
      };
      window.voxelIOSCancelCheckpoint = function (id) {
        if (!pendingCheckpoint || pendingCheckpoint.id !== id) return;
        window.clearInterval(pendingCheckpoint.interval);
        pendingCheckpoint = null;
      };
      window.voxelIOSNativeSaveAck = function (revision, id) {
        if (Number.isSafeInteger(revision)) lastRevision = revision;
        window.__voxelLastDurableRevision = revision;
        if (pendingCheckpoint && pendingCheckpoint.id === id) window.voxelIOSCancelCheckpoint(id);
      };
      window.voxelIOSRequestCheckpoint = function (id) {
        if (pendingCheckpoint) window.voxelIOSCancelCheckpoint(pendingCheckpoint.id);
        let baseline = -1;
        try { const existing = readSnapshot(); if (existing && Number.isSafeInteger(existing.revision)) baseline = existing.revision; } catch (_) {}
        pendingCheckpoint = {id: id, baseline: baseline, interval: null};
        pendingCheckpoint.interval = window.setInterval(function () {
          try { const snapshot = readSnapshot(); if (snapshot && snapshot.revision > baseline) post(snapshot); } catch (_) {}
        }, 10);
        if (typeof window.voxelIOSQueueAction === 'function') window.voxelIOSQueueAction('__voxel_save__');
      };
      window.setInterval(window.voxelIOSCheckpointNow, 1000);
      window.addEventListener('pagehide', window.voxelIOSCheckpointNow);
      document.addEventListener('visibilitychange', window.voxelIOSCheckpointNow);
      let lastConsole = null;
      let lastAudioCapture = 0;
      function captureDiagnostics() {
        try {
          const runner = window.__nativeUrsinaRunner;
          const element = document.getElementById('console');
          const text = (runner && Array.isArray(runner.consoleLines)
            ? runner.consoleLines.join('\n') : (element ? element.textContent : '')).slice(-262144);
          const now = Date.now();
          if (text === lastConsole && now - lastAudioCapture < 5000) return;
          let audio = {};
          try {
            if (typeof window.voxelIOSResumeAudio === 'function') window.voxelIOSResumeAudio();
            if (typeof window.voxelIOSAudioDiagnostics === 'function') audio = window.voxelIOSAudioDiagnostics();
          } catch (error) { audio = {error: String(error)}; }
          window.webkit.messageHandlers.voxelDiagnostics.postMessage({console: text, audio: audio});
          lastConsole = text;
          lastAudioCapture = now;
        } catch (_) {}
      }
      window.setInterval(captureDiagnostics, 1000);
      window.addEventListener('pagehide', captureDiagnostics);
      function hideEditorOverlays() {
        const style = document.createElement('style');
        style.setAttribute('nonce', 'ursina-runtime');
        style.textContent = '#status,#runtime-console-panel,#stop-button{display:none!important;}';
        (document.head || document.documentElement).appendChild(style);
      }
      if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', hideEditorOverlays, {once: true});
      else hideEditorOverlays();
    }());
    """#
}

private struct GamePayloadManifest: Decodable { let archives: [String] }

private enum GameExportError: LocalizedError {
    case missingResource(String)
    case invalidArchive(String)
    case runtimeNotReady(String)
    var errorDescription: String? {
        switch self {
        case .missingResource(let path): return "Missing bundled game resource: \(path). Run scripts/export_voxel_clone_ios.py."
        case .invalidArchive(let path): return "Invalid game archive: \(path)."
        case .runtimeNotReady(let status): return "The game runtime could not start: \(status)."
        }
    }
}

/// Save messages never receive arbitrary filesystem access. Only the game's
/// root-level save extensions are accepted, bounded and written atomically.
private final class VoxelSaveStore {
    private let allowedExtensions: Set<String> = ["vxe", "vxf", "vxs", "vxp"]
    private let maximumFileBytes = 8 * 1_024 * 1_024
    private let maximumSnapshotBytes = 32 * 1_024 * 1_024
    private var directory: URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("VoxelCloneSaves", isDirectory: true)
    }

    func restoreJSON() -> String {
        guard let urls = try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil) else { return "[]" }
        var files: [[String: String]] = []
        var total = 0
        for url in urls.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            guard validPath(url.lastPathComponent), let bytes = try? Data(contentsOf: url), bytes.count <= maximumFileBytes else { continue }
            total += bytes.count
            guard total <= maximumSnapshotBytes else { break }
            files.append(["path": url.lastPathComponent, "data": bytes.base64EncodedString()])
        }
        guard let data = try? JSONSerialization.data(withJSONObject: files), let json = String(data: data, encoding: .utf8) else { return "[]" }
        return json
    }

    func persist(_ body: Any) throws {
        guard let payload = body as? [String: Any], payload["version"] as? Int == 1,
              let files = payload["files"] as? [[String: Any]], files.count <= 32 else {
            throw CocoaError(.fileReadCorruptFile)
        }
        var decoded: [(String, Data)] = []
        var total = 0
        var seen = Set<String>()
        for file in files {
            guard let path = file["path"] as? String, validPath(path), seen.insert(path).inserted,
                  let encoded = file["data"] as? String, encoded.utf8.count <= maximumFileBytes * 4 / 3 + 4,
                  let bytes = Data(base64Encoded: encoded), bytes.count <= maximumFileBytes else {
                throw CocoaError(.fileReadCorruptFile)
            }
            total += bytes.count
            guard total <= maximumSnapshotBytes else { throw CocoaError(.fileReadTooLarge) }
            decoded.append((path, bytes))
        }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        for (path, bytes) in decoded {
            try bytes.write(to: directory.appendingPathComponent(path), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        }
    }

    private func validPath(_ path: String) -> Bool {
        path == (path as NSString).lastPathComponent && !path.hasPrefix(".")
            && !path.contains("/") && !path.contains("\\") && !path.contains("\0")
            && allowedExtensions.contains((path as NSString).pathExtension.lowercased())
    }
}
