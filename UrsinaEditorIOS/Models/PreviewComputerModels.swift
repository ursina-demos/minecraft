import Foundation

enum PreviewComputerSurface: String, Codable, Equatable, Hashable, Sendable {
    case python
    case svg
    case browser
    case image
    case video
}

enum PreviewComputerActionKind: String, Codable, CaseIterable, Sendable {
    case start
    case screenshot
    case move
    case click
    case doubleClick = "double_click"
    case drag
    case scroll
    case type
    case keypress
    case wait
}

enum PreviewComputerMouseButton: String, Codable, Sendable {
    case left
    case middle
    case right
}

struct PreviewComputerAction: Codable, Equatable, Sendable {
    let kind: PreviewComputerActionKind
    let x: Double?
    let y: Double?
    let endX: Double?
    let endY: Double?
    let button: PreviewComputerMouseButton
    let deltaX: Double?
    let deltaY: Double?
    let text: String?
    let keys: [String]
    let durationMilliseconds: Int?

    init(
        kind: PreviewComputerActionKind,
        x: Double? = nil,
        y: Double? = nil,
        endX: Double? = nil,
        endY: Double? = nil,
        button: PreviewComputerMouseButton = .left,
        deltaX: Double? = nil,
        deltaY: Double? = nil,
        text: String? = nil,
        keys: [String] = [],
        durationMilliseconds: Int? = nil
    ) {
        self.kind = kind
        self.x = x
        self.y = y
        self.endX = endX
        self.endY = endY
        self.button = button
        self.deltaX = deltaX
        self.deltaY = deltaY
        self.text = text
        self.keys = keys
        self.durationMilliseconds = durationMilliseconds
    }

    func validated() throws -> Self {
        func validateCoordinate(_ value: Double?, name: String) throws {
            guard let value, value.isFinite, (0 ... 1).contains(value) else {
                throw PreviewComputerError.invalidCoordinate(name)
            }
        }
        func validatePoint(_ x: Double?, _ y: Double?, prefix: String = "") throws {
            try validateCoordinate(x, name: "\(prefix)x")
            try validateCoordinate(y, name: "\(prefix)y")
        }
        func validateDuration(default defaultValue: Int = 0) throws {
            let value = durationMilliseconds ?? defaultValue
            guard (0 ... PreviewComputerLimits.maximumActionDurationMilliseconds).contains(value) else {
                throw PreviewComputerError.invalidDuration
            }
        }

        switch kind {
        case .start, .screenshot:
            break
        case .move, .click, .doubleClick:
            try validatePoint(x, y)
        case .drag:
            try validatePoint(x, y)
            try validatePoint(endX, endY, prefix: "end_")
            try validateDuration(default: 320)
        case .scroll:
            if x != nil || y != nil {
                try validatePoint(x, y)
            }
            let dx = deltaX ?? 0
            let dy = deltaY ?? 0
            guard dx.isFinite, dy.isFinite,
                  (-1 ... 1).contains(dx), (-1 ... 1).contains(dy),
                  dx != 0 || dy != 0
            else {
                throw PreviewComputerError.invalidScrollDelta
            }
        case .type:
            guard let text,
                  !text.isEmpty,
                  text.unicodeScalars.count <= PreviewComputerLimits.maximumTextCharacters,
                  text.utf8.count <= PreviewComputerLimits.maximumTextBytes,
                  !text.unicodeScalars.contains(where: { $0.value == 0 })
            else {
                throw PreviewComputerError.invalidText
            }
        case .keypress:
            guard !keys.isEmpty, keys.count <= PreviewComputerLimits.maximumKeys else {
                throw PreviewComputerError.invalidKeys
            }
            guard keys.allSatisfy({
                !$0.isEmpty
                    && $0.unicodeScalars.count <= PreviewComputerLimits.maximumKeyCharacters
                    && !$0.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains)
                    && PreviewComputerLimits.allowedKeyNames.contains($0.lowercased())
            }) else {
                throw PreviewComputerError.invalidKeys
            }
            try validateDuration(default: 80)
        case .wait:
            try validateDuration()
        }
        return self
    }

    var boundedDelayMilliseconds: Int {
        switch kind {
        case .wait:
            durationMilliseconds ?? 0
        case .keypress:
            durationMilliseconds ?? 80
        case .drag:
            durationMilliseconds ?? 320
        default:
            0
        }
    }

    var isObservationFree: Bool {
        kind == .start || kind == .screenshot
    }
}

struct PreviewComputerRequest: Equatable, Sendable {
    let actions: [PreviewComputerAction]
    let observationID: UUID?

    init(actions: [PreviewComputerAction], observationID: UUID? = nil) {
        self.actions = actions
        self.observationID = observationID
    }
}

struct PreviewComputerFrame: Equatable, Sendable {
    let id: UUID
    let jpegData: Data
    let mimeType: String
    let pixelWidth: Int
    let pixelHeight: Int
    let runtimeStatus: String
    let runtimeRunning: Bool
    let capturedAt: Date
    let runtimeGeneration: UInt64
    let previewSurface: PreviewComputerSurface
    let supportsInput: Bool

    init(
        id: UUID,
        jpegData: Data,
        mimeType: String,
        pixelWidth: Int,
        pixelHeight: Int,
        runtimeStatus: String,
        runtimeRunning: Bool,
        capturedAt: Date,
        runtimeGeneration: UInt64 = 0,
        previewSurface: PreviewComputerSurface = .python,
        supportsInput: Bool = true
    ) {
        self.id = id
        self.jpegData = jpegData
        self.mimeType = mimeType
        self.pixelWidth = pixelWidth
        self.pixelHeight = pixelHeight
        self.runtimeStatus = runtimeStatus
        self.runtimeRunning = runtimeRunning
        self.capturedAt = capturedAt
        self.runtimeGeneration = runtimeGeneration
        self.previewSurface = previewSurface
        self.supportsInput = supportsInput
    }
}

struct PreviewComputerResult: Equatable, Sendable {
    let frame: PreviewComputerFrame
    let actionsExecuted: Int
    let errorMessage: String?

    var succeeded: Bool { errorMessage == nil }
}

@MainActor
protocol PreviewComputerControlling: AnyObject {
    func perform(_ request: PreviewComputerRequest) async throws -> PreviewComputerResult
    func invalidate()
}

extension PreviewComputerControlling {
    func invalidate() {}
}

enum PreviewComputerLimits {
    static let maximumActions = 8
    static let maximumObservationAgeSeconds: TimeInterval = 60
    static let maximumTextCharacters = 4_096
    static let maximumTextBytes = 8 * 1_024
    static let maximumKeys = 8
    static let maximumKeyCharacters = 32
    static let maximumActionDurationMilliseconds = 2_000
    static let maximumTotalDelayMilliseconds = 4_000
    static let maximumScreenshotDimension = 768
    static let maximumJPEGBytes = 180 * 1_024
    static let allowedKeyNames: Set<String> = Set(
        ["shift", "control", "alt", "meta", "enter", "escape", "tab", "backspace",
         "delete", "space", "arrow_up", "arrow_down", "arrow_left", "arrow_right",
         "home", "end", "page_up", "page_down"]
            + Array("abcdefghijklmnopqrstuvwxyz0123456789").map(String.init)
    )
}

enum PreviewComputerError: LocalizedError, Equatable, Sendable {
    case emptyBatch
    case tooManyActions(limit: Int)
    case mixedObservationModes
    case unexpectedObservationID
    case missingObservationID
    case staleObservation
    case invalidCoordinate(String)
    case invalidScrollDelta
    case invalidText
    case invalidKeys
    case invalidDuration
    case totalDelayTooLong
    case operationInProgress
    case startUnavailable
    case appUnavailable
    case runtimeUnavailable(String)
    case viewportUnavailable
    case bridgeRejected
    case screenshotFailed(String)

    var errorDescription: String? {
        switch self {
        case .emptyBatch:
            "preview_computer requires at least one action."
        case .tooManyActions(let limit):
            "preview_computer accepts at most \(limit) actions per call."
        case .mixedObservationModes:
            "start/screenshot cannot be mixed with interactive actions."
        case .unexpectedObservationID:
            "start and screenshot require observation_id to be omitted."
        case .missingObservationID:
            "Interactive preview actions require the latest observation_id."
        case .staleObservation:
            "The preview observation is stale. Request a new screenshot and retry."
        case .invalidCoordinate(let name):
            "\(name) must be a finite normalized coordinate from 0 through 1."
        case .invalidScrollDelta:
            "Scroll deltas must be normalized values from -1 through 1 and cannot both be zero."
        case .invalidText:
            "Typed text must be non-empty and fit the 4096-character/8-KiB limit."
        case .invalidKeys:
            "keypress requires between one and eight short key names."
        case .invalidDuration:
            "Action duration must be between 0 and 2000 milliseconds."
        case .totalDelayTooLong:
            "The action batch waits too long."
        case .operationInProgress:
            "Another preview_computer operation is already in progress."
        case .startUnavailable:
            "The editor did not provide a Preview start handler."
        case .appUnavailable:
            "The editor is unavailable or shutting down."
        case .runtimeUnavailable(let detail):
            "The Preview is unavailable: \(detail)"
        case .viewportUnavailable:
            "The Preview is not mounted in a visible viewport."
        case .bridgeRejected:
            "The Preview rejected the input action."
        case .screenshotFailed(let detail):
            "Unable to capture the Preview: \(detail)"
        }
    }
}
