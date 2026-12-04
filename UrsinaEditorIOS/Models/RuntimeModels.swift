import Foundation

/// An immutable project file made available to the in-page Ursina runtime.
public struct RuntimeAsset: Identifiable, Hashable, Sendable {
    public let path: String
    public let data: Data

    public var id: String { path }
    public var size: Int { data.count }

    public init(path: String, data: Data) {
        self.path = path
        self.data = data
    }
}

public struct RuntimeAssetDescriptor: Codable, Hashable, Sendable {
    public let path: String
    public let size: Int
    public let sha256: String

    public init(path: String, size: Int, sha256: String) {
        self.path = path
        self.size = size
        self.sha256 = sha256
    }
}

/// Manifest schema consumed by the verified iOS scene_viewer.html bridge.
public struct RuntimeAssetManifest: Codable, Hashable, Sendable {
    public let version: Int
    public let transport: String
    public let baseURL: String
    public let sourcePath: String
    public let files: [RuntimeAssetDescriptor]
    public let skipped: Int
    public let totalBytes: Int
    public let runToken: Int

    enum CodingKeys: String, CodingKey {
        case version
        case transport
        case baseURL = "baseUrl"
        case sourcePath
        case files
        case skipped
        case totalBytes
        case runToken
    }

    public init(
        version: Int = 2,
        transport: String = "http-sha256-v1",
        baseURL: String,
        sourcePath: String,
        files: [RuntimeAssetDescriptor],
        skipped: Int = 0,
        totalBytes: Int,
        runToken: Int
    ) {
        self.version = version
        self.transport = transport
        self.baseURL = baseURL
        self.sourcePath = sourcePath
        self.files = files
        self.skipped = skipped
        self.totalBytes = totalBytes
        self.runToken = runToken
    }
}

public enum RuntimeRunState: String, Codable, CaseIterable, Sendable {
    case accepted
    case started
    case completed
    case failed
    case stopped

    public var isTerminal: Bool {
        switch self {
        case .completed, .failed, .stopped:
            true
        case .accepted, .started:
            false
        }
    }
}

/// Strict version-1 event posted by scene_viewer.html through `ursinaRunner`.
public struct RuntimeRunEvent: Codable, Hashable, Sendable {
    public let version: Int
    public let type: String
    public let state: RuntimeRunState
    public let token: Int
    public let detail: String?
    public let timestamp: Double

    public init(
        version: Int = 1,
        type: String = "run-state",
        state: RuntimeRunState,
        token: Int,
        detail: String? = nil,
        timestamp: Double
    ) {
        self.version = version
        self.type = type
        self.state = state
        self.token = token
        self.detail = detail
        self.timestamp = timestamp
    }
}

/// A terminal failure of the JavaScript/WebAssembly host itself. Unlike a
/// Python scene failure, this means the current WebKit page can no longer be
/// trusted to accept bridge calls.
struct RuntimeFatalEvent: Hashable, Sendable {
    let version: Int
    let type: String
    let detail: String
    let oom: Bool
    let timestamp: Double
}

/// A narrowly classified failure of the loopback HTTP transfer used while the
/// page is installing immutable project assets. Integrity, manifest, MIME and
/// Python failures deliberately cannot be represented by this event.
enum RuntimeAssetTransportFailureCode: String, CaseIterable, Sendable {
    case requestFailed = "request-failed"
    case requestTimeout = "request-timeout"
    case httpStatus = "http-status"
    case bodyReadFailed = "body-read-failed"
    case bodyTruncated = "body-truncated"
}

struct RuntimeAssetTransportFailureEvent: Hashable, Sendable {
    let version: Int
    let type: String
    let token: Int
    let code: RuntimeAssetTransportFailureCode
    let httpStatus: Int?
    let detail: String
    let timestamp: Double
}

public enum RuntimeLogLevel: String, Codable, Sendable {
    case info
    case warning
    case error
}

public struct RuntimeLog: Identifiable, Hashable, Sendable {
    public let id: UUID
    public let timestamp: Date
    public let level: RuntimeLogLevel
    public let message: String

    public init(
        id: UUID = UUID(),
        timestamp: Date = Date(),
        level: RuntimeLogLevel = .info,
        message: String
    ) {
        self.id = id
        self.timestamp = timestamp
        self.level = level
        self.message = message
    }
}

public enum RuntimeHostError: LocalizedError, Sendable {
    case alreadyStopped
    case listenerFailed(String)
    case missingBundleAsset(String)
    case bundleAssetIntegrityFailed(String)
    case invalidAssetPath(String)
    case duplicateAssetPath(String)
    case tooManyAssets(limit: Int)
    case assetTooLarge(path: String, limit: Int)
    case assetsTooLarge(limit: Int)
    case invalidSourcePath
    case invalidRunToken
    case codeTooLarge(limit: Int)
    case manifestTooLarge(limit: Int)
    case runtimeUnavailable
    case runtimeTimedOut
    case webKitIPCTimedOut(operation: String)
    case bridgeRejected

    public var errorDescription: String? {
        switch self {
        case .alreadyStopped:
            "The runtime asset server has already stopped."
        case .listenerFailed(let detail):
            "The loopback runtime server failed: \(detail)"
        case .missingBundleAsset(let name):
            "The required WebRuntime resource is missing: \(name)"
        case .bundleAssetIntegrityFailed(let name):
            "The bundled WebRuntime resource failed its SHA-256 integrity check: \(name)"
        case .invalidAssetPath(let path):
            "Runtime asset path is not a canonical relative POSIX path: \(path)"
        case .duplicateAssetPath(let path):
            "Runtime asset path is duplicated: \(path)"
        case .tooManyAssets(let limit):
            "Runtime asset snapshot exceeds the \(limit)-file limit."
        case .assetTooLarge(let path, let limit):
            "Runtime asset \(path) exceeds the \(limit)-byte per-file limit."
        case .assetsTooLarge(let limit):
            "Runtime asset snapshot exceeds the \(limit)-byte total limit."
        case .invalidSourcePath:
            "Runtime source path is invalid."
        case .invalidRunToken:
            "Runtime run token is outside JavaScript's safe integer range."
        case .codeTooLarge(let limit):
            "Code exceeds the \(limit)-character WebKit bridge limit."
        case .manifestTooLarge(let limit):
            "Serialized WebKit asset manifest exceeds the \(limit)-byte limit."
        case .runtimeUnavailable:
            "The WebKit runtime is unavailable."
        case .runtimeTimedOut:
            "Timed out waiting for the WebKit scene runtime."
        case .webKitIPCTimedOut(let operation):
            "Timed out waiting for WebKit during \(operation)."
        case .bridgeRejected:
            "The WebKit scene runtime rejected the run payload."
        }
    }
}

struct RuntimeRunRequest: Sendable {
    let token: Int
    let generation: UInt64
    let code: String
    let manifest: RuntimeAssetManifest
    let queuedAt: ContinuousClock.Instant
    let deadline: ContinuousClock.Instant
}
