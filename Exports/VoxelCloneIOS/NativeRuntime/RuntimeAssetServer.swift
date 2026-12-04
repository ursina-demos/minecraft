import CryptoKit
import Foundation
@preconcurrency import Network

/// A single-purpose HTTP server for the verified WebRuntime bundle and two
/// capability-scoped project-asset generations. All mutable state is confined
/// to `queue`; the type is safe to call from the main actor.
public final class RuntimeAssetServer: @unchecked Sendable {
    public static let maximumAssetFiles = 300
    public static let maximumAssetBytesPerFile = 8 * 1024 * 1024
    public static let maximumAssetBytes = 64 * 1024 * 1024
    public static let maximumManifestBytes = 1024 * 1024

    private static let maximumRequestHeaderBytes = 16 * 1024
    private static let maximumActiveConnections = 32
    private static let listenerStartTimeoutSeconds = 15
    private static let requestHeaderTimeoutSeconds = 10
    private static let responseHeaderTimeoutSeconds = 10
    private static let headerOnlyResponseTimeoutSeconds = 5
    private static let responseBodyMinimumTimeoutSeconds = 30
    private static let responseBodyMaximumTimeoutSeconds = 120
    private static let responseBodyBytesPerAdditionalSecond = 512 * 1024
    private static let peerCloseTimeoutSeconds = 5
    private static let projectAssetPrefix = "__ursina_assets"
    private static let allowedResourceNames = [
        "scene_viewer.html",
        "editor.js",
        "editor.wasm",
        "editor.data",
        "ursina_runtime_overlay.zip",
    ]
    private static let bundleResourceNames: Set<String> = [
        "editor.js",
        "editor.wasm",
        "editor.data",
        "ursina_runtime_overlay.zip",
    ]
    private static let expectedResourceSHA256 = [
        "scene_viewer.html": "338506c8aa6fce6a86f6468045e7de3c062503c806f5b5ede899459b4489b3a0",
        "editor.js": "b1fd6d7d2db683a738ae1de63098d9868214cd2055be66903c43e4d9b980a10f",
        "editor.wasm": "c1e55ffe5161fa04741ce63f8b4395bcc7dd42daedce741064aed316fc940c61",
        "editor.data": "bcd1d6e8a9854ccb45cf06b8e804bda3db0066ae9c52d0e66394883ffe7b2a0e",
        "ursina_runtime_overlay.zip": "b0fff90adf8e62c8a9ac6efee29457e619e573ff716c08d2d1693c357681e11a",
    ]
    private static let contentSecurityPolicy =
        "default-src 'self'; base-uri 'none'; object-src 'none'; frame-src 'none'; " +
        "form-action 'none'; connect-src 'self'; " +
        "script-src 'self' 'nonce-ursina-runtime' 'unsafe-eval' 'wasm-unsafe-eval'; " +
        "style-src 'self' 'nonce-ursina-runtime'; img-src 'self' data: blob:; " +
        "media-src 'self' blob:; font-src 'self' data:; worker-src 'self' blob:; " +
        "child-src 'self' blob:; frame-ancestors 'none'"

    private enum Lifecycle {
        case idle
        case starting
        case ready(URL)
        case failed
        case stopped
    }

    private enum ConnectionPhase: Sendable {
        case receivingRequest
        case sendingHeaders
        case sendingBody
        case waitingForPeerClose
    }

    private struct TrackedConnection: Sendable {
        let connection: NWConnection
        var phase: ConnectionPhase
        var deadlineGeneration: UInt64
        var resourceKind: ResourceKind?
    }

    private struct StartWaiter {
        let ownerGeneration: UInt64?
        let continuation: CheckedContinuation<URL, Error>
    }

    private struct Resource: Sendable {
        let data: Data
        let contentType: String
        let etag: String?
        let kind: ResourceKind
    }

    private enum ResourceKind: Sendable, Equatable {
        case html
        case bundle
        case project
    }

    private struct Request {
        let method: String
        let target: String
        let headers: [String: String]
    }

    private struct Response {
        let status: Int
        let reason: String
        let headers: [(String, String)]
        let body: Data
        let resourceKind: ResourceKind?

        static func error(_ status: Int, _ reason: String, allow: String? = nil) -> Response {
            let body = Data("\(status) \(reason)\n".utf8)
            var headers = [("Content-Type", "text/plain; charset=utf-8")]
            if let allow {
                headers.append(("Allow", allow))
            }
            return Response(
                status: status,
                reason: reason,
                headers: headers,
                body: body,
                resourceKind: nil
            )
        }
    }

    private let queue = DispatchQueue(label: "dev.ursina.editor.runtime-assets", qos: .userInitiated)
    private let resources: [String: Resource]
    private var lifecycle: Lifecycle = .idle
    private var listener: NWListener?
    private var listenerStartGeneration: UInt64 = 0
    private var connections: [ObjectIdentifier: TrackedConnection] = [:]
    private var connectionDeadlineGeneration: UInt64 = 0
    private var startWaiters: [StartWaiter] = []
    private var expectedHost = ""
    private var capability = RuntimeAssetServer.makeCapability()
    private var projectAssets: [String: Data] = [:]
    private var projectAssetGenerations: [Set<String>] = []
    private var revocationEpoch: UInt64 = 0
    private var latestMutationGeneration: UInt64 = 0
#if DEBUG
    private struct StalledProjectResponseForTesting {
        let body: Data
        let connection: NWConnection
        let identifier: ObjectIdentifier
    }

    private var stallNextProjectResponseForTesting = false
    private var stalledProjectResponseForTesting: StalledProjectResponseForTesting?
    private var projectResponseStallWaitersForTesting: [
        UUID: CheckedContinuation<Bool, Never>
    ] = [:]
#endif

    public init(bundle: Bundle = .main) throws {
        var loaded: [String: Resource] = [:]
        for name in Self.allowedResourceNames {
            guard let url = Self.resourceURL(named: name, in: bundle) else {
                throw RuntimeHostError.missingBundleAsset(name)
            }
            let data = try Data(contentsOf: url, options: [.mappedIfSafe])
            guard Self.sha256Hex(data) == Self.expectedResourceSHA256[name] else {
                throw RuntimeHostError.bundleAssetIntegrityFailed(name)
            }
            let kind: ResourceKind = Self.bundleResourceNames.contains(name) ? .bundle : .html
            let etag = kind == .bundle ? Self.weakETag(for: data) : nil
            loaded[name] = Resource(
                data: data,
                contentType: Self.contentType(for: name),
                etag: etag,
                kind: kind
            )
        }
        resources = loaded
    }

    deinit {
        listener?.cancel()
        connections.values.forEach { tracked in
            tracked.connection.stateUpdateHandler = nil
            tracked.connection.cancel()
        }
    }

    /// Starts an ephemeral TCP listener bound only to 127.0.0.1.
    @discardableResult
    public func start(ownerGeneration: UInt64? = nil) async throws -> URL {
        try await withCheckedThrowingContinuation { continuation in
            queue.async { [self] in
                if case .stopped = lifecycle {
                    continuation.resume(throwing: RuntimeHostError.alreadyStopped)
                    return
                }
                guard acceptMutation(ownerGeneration: ownerGeneration) else {
                    continuation.resume(throwing: RuntimeHostError.runtimeUnavailable)
                    return
                }
                switch lifecycle {
                case .ready(let url):
                    continuation.resume(returning: url)
                case .starting:
                    startWaiters.append(
                        StartWaiter(
                            ownerGeneration: ownerGeneration,
                            continuation: continuation
                        )
                    )
                case .stopped:
                    continuation.resume(throwing: RuntimeHostError.alreadyStopped)
                case .idle, .failed:
                    startWaiters.append(
                        StartWaiter(
                            ownerGeneration: ownerGeneration,
                            continuation: continuation
                        )
                    )
                    beginListening()
                }
            }
        }
    }

    /// Replaces a ready listener with a fresh loopback origin. Calls made while
    /// a listener is already starting join that single bounded start attempt.
    /// Restarting also revokes every project asset and rotates its capability,
    /// so a page from the old origin cannot fetch a newer run's publication.
    @discardableResult
    public func restart(ownerGeneration: UInt64? = nil) async throws -> URL {
        try await withCheckedThrowingContinuation { continuation in
            queue.async { [self] in
                if case .stopped = lifecycle {
                    continuation.resume(throwing: RuntimeHostError.alreadyStopped)
                    return
                }
                guard acceptMutation(ownerGeneration: ownerGeneration) else {
                    continuation.resume(throwing: RuntimeHostError.runtimeUnavailable)
                    return
                }
                switch lifecycle {
                case .starting:
                    startWaiters.append(
                        StartWaiter(
                            ownerGeneration: ownerGeneration,
                            continuation: continuation
                        )
                    )
                case .ready:
                    startWaiters.append(
                        StartWaiter(
                            ownerGeneration: ownerGeneration,
                            continuation: continuation
                        )
                    )
                    tearDownCurrentListenerAndAssets()
                    lifecycle = .idle
                    beginListening()
                case .idle, .failed:
                    startWaiters.append(
                        StartWaiter(
                            ownerGeneration: ownerGeneration,
                            continuation: continuation
                        )
                    )
                    beginListening()
                case .stopped:
                    continuation.resume(throwing: RuntimeHostError.alreadyStopped)
                }
            }
        }
    }

    public func stop() async {
        await withCheckedContinuation { continuation in
            queue.async { [self] in
                guard case .stopped = lifecycle else {
                    lifecycle = .stopped
                    tearDownCurrentListenerAndAssets()
                    let waiters = startWaiters
                    startWaiters.removeAll(keepingCapacity: false)
                    waiters.forEach {
                        $0.continuation.resume(throwing: RuntimeHostError.alreadyStopped)
                    }
                    continuation.resume()
                    return
                }
                continuation.resume()
            }
        }
    }

#if DEBUG
    /// Exercises the same cleanup path as an unexpected post-ready Network
    /// failure without depending on platform-specific ways to kill NWListener.
    public func simulateUnexpectedListenerFailureForTesting() async {
        await withCheckedContinuation { continuation in
            queue.async { [self] in
                guard case .ready = lifecycle else {
                    continuation.resume()
                    return
                }
                transitionToFailed(
                    RuntimeHostError.listenerFailed("simulated unexpected listener failure"),
                    listener: listener,
                    generation: listenerStartGeneration
                )
                continuation.resume()
            }
        }
    }

    /// Holds the body of exactly the next project-asset response after its
    /// headers have been accepted by Network. Runtime bundle traffic is never
    /// affected, and production builds contain no stall path.
    public func armNextProjectResponseStallForTesting() async {
        await withCheckedContinuation { continuation in
            queue.async { [self] in
                precondition(
                    !stallNextProjectResponseForTesting
                        && stalledProjectResponseForTesting == nil,
                    "a project response stall is already armed"
                )
                stallNextProjectResponseForTesting = true
                continuation.resume()
            }
        }
    }

    /// Waits until the armed project response is deterministically in-flight
    /// and held before its body send. A timeout keeps a broken test from
    /// suspending forever.
    public func awaitProjectResponseStallForTesting(
        timeoutSeconds: Int = 30
    ) async -> Bool {
        let waiterID = UUID()
        return await withCheckedContinuation { continuation in
            queue.async { [self] in
                if stalledProjectResponseForTesting != nil {
                    continuation.resume(returning: true)
                    return
                }
                projectResponseStallWaitersForTesting[waiterID] = continuation
                queue.asyncAfter(deadline: .now() + .seconds(max(1, timeoutSeconds))) {
                    guard let waiter = self.projectResponseStallWaitersForTesting
                        .removeValue(forKey: waiterID)
                    else { return }
                    waiter.resume(returning: false)
                }
            }
        }
    }

    public func releaseProjectResponseStallForTesting() async {
        await withCheckedContinuation { continuation in
            queue.async { [self] in
                stallNextProjectResponseForTesting = false
                guard let stalled = stalledProjectResponseForTesting else {
                    continuation.resume()
                    return
                }
                stalledProjectResponseForTesting = nil
                sendBody(
                    stalled.body,
                    on: stalled.connection,
                    identifier: stalled.identifier
                )
                continuation.resume()
            }
        }
    }
#endif

    /// Publishes one run generation while retaining the immediately previous
    /// generation for in-flight fetches. The 256-bit capability remains stable
    /// until explicit revocation, matching the desktop runtime contract.
    public func publish(
        assets: [RuntimeAsset],
        sourcePath: String,
        runToken: Int,
        ownerGeneration: UInt64? = nil
    ) async throws -> RuntimeAssetManifest {
        let publicationEpoch: UInt64 = try await withCheckedThrowingContinuation { continuation in
            queue.async { [self] in
                guard case .ready = lifecycle else {
                    continuation.resume(throwing: RuntimeHostError.runtimeUnavailable)
                    return
                }
                if let ownerGeneration {
                    guard ownerGeneration >= latestMutationGeneration else {
                        continuation.resume(throwing: RuntimeHostError.runtimeUnavailable)
                        return
                    }
                    latestMutationGeneration = ownerGeneration
                }
                continuation.resume(returning: revocationEpoch)
            }
        }
        let snapshot = try Self.validateSnapshot(
            assets: assets,
            sourcePath: sourcePath,
            runToken: runToken
        )

        return try await withCheckedThrowingContinuation { continuation in
            queue.async { [self] in
                guard case .ready = lifecycle,
                      revocationEpoch == publicationEpoch,
                      ownerGeneration.map({ latestMutationGeneration == $0 }) ?? true
                else {
                    continuation.resume(throwing: RuntimeHostError.runtimeUnavailable)
                    return
                }
                let manifest = RuntimeAssetManifest(
                    baseURL: "/\(Self.projectAssetPrefix)/\(capability)/",
                    sourcePath: sourcePath,
                    files: snapshot.descriptors,
                    totalBytes: snapshot.totalBytes,
                    runToken: runToken
                )
                do {
                    let encoded = try JSONEncoder().encode(manifest)
                    guard encoded.count <= Self.maximumManifestBytes else {
                        revokeAssetState(cancelConnections: false)
                        cancelProjectAssetConnections()
                        throw RuntimeHostError.manifestTooLarge(limit: Self.maximumManifestBytes)
                    }

                    for (digest, data) in snapshot.blobs {
                        if let existing = projectAssets[digest], existing != data {
                            throw RuntimeHostError.listenerFailed("SHA-256 collision detected")
                        }
                    }
                    var nextGenerations = projectAssetGenerations
                    nextGenerations.insert(Set(snapshot.blobs.keys), at: 0)
                    if nextGenerations.count > 2 {
                        nextGenerations.removeLast(nextGenerations.count - 2)
                    }
                    let retainedDigests = nextGenerations.reduce(into: Set<String>()) {
                        $0.formUnion($1)
                    }
                    var nextAssets: [String: Data] = [:]
                    nextAssets.reserveCapacity(retainedDigests.count)
                    for digest in retainedDigests {
                        if let data = snapshot.blobs[digest] ?? projectAssets[digest] {
                            nextAssets[digest] = data
                        }
                    }
                    projectAssetGenerations = nextGenerations
                    projectAssets = nextAssets
                    continuation.resume(returning: manifest)
                } catch {
                    continuation.resume(throwing: error)
                }
            }
        }
    }

    /// Revokes the current project-asset capability. A coordinator generation
    /// makes the mutation conditional so a cancelled older cleanup cannot
    /// invalidate assets already published by a newer run.
    @discardableResult
    public func revokePublishedAssets(ownerGeneration: UInt64? = nil) async -> Bool {
        await withCheckedContinuation { continuation in
            queue.async { [self] in
                if let ownerGeneration {
                    guard ownerGeneration >= latestMutationGeneration else {
                        continuation.resume(returning: false)
                        return
                    }
                    latestMutationGeneration = ownerGeneration
                }
                revokeAssetState(cancelConnections: false)
                cancelProjectAssetConnections()
                continuation.resume(returning: true)
            }
        }
    }

    public func currentRootURL() async -> URL? {
        await withCheckedContinuation { continuation in
            queue.async { [self] in
                if case .ready(let url) = lifecycle {
                    continuation.resume(returning: url)
                } else {
                    continuation.resume(returning: nil)
                }
            }
        }
    }

    /// Applies the same monotonic ownership rule as publication and revocation.
    /// Equal generations may retry after a transient listener failure, while a
    /// cancelled older coordinator generation cannot replace a newer lease.
    private func acceptMutation(ownerGeneration: UInt64?) -> Bool {
        guard let ownerGeneration else { return true }
        guard ownerGeneration >= latestMutationGeneration else { return false }
        latestMutationGeneration = ownerGeneration
        return true
    }

    private func beginListening() {
        lifecycle = .starting
        listenerStartGeneration &+= 1
        let startGeneration = listenerStartGeneration
        do {
            let parameters = NWParameters.tcp
            parameters.requiredLocalEndpoint = .hostPort(
                host: NWEndpoint.Host("127.0.0.1"),
                port: .any
            )
            parameters.allowLocalEndpointReuse = true
            parameters.includePeerToPeer = false
            let listener = try NWListener(using: parameters, on: .any)
            // This property is a lifetime delivery budget, not a concurrent
            // connection cap: Network decrements a finite value for every
            // accepted request and does not replenish it when that connection
            // closes. The old value of 16 therefore made the server stop
            // accepting forever after 16 WebKit requests. Per-connection phase
            // deadlines and the queue-confined active-connection cap below
            // provide the actual resource bounds we need.
            listener.newConnectionLimit = NWListener.InfiniteConnectionLimit
            self.listener = listener
            listener.newConnectionHandler = { [weak self, weak listener] connection in
                guard let self, let listener else {
                    connection.cancel()
                    return
                }
                self.queue.async {
                    guard self.listener === listener,
                          self.listenerStartGeneration == startGeneration
                    else {
                        connection.cancel()
                        return
                    }
                    self.accept(connection)
                }
            }
            listener.stateUpdateHandler = { [weak self, weak listener] state in
                guard let self, let listener else { return }
                self.queue.async {
                    self.listenerStateChanged(
                        state,
                        listener: listener,
                        generation: startGeneration
                    )
                }
            }
            listener.start(queue: queue)
            queue.asyncAfter(
                deadline: .now() + .seconds(Self.listenerStartTimeoutSeconds)
            ) { [weak self, weak listener] in
                guard let self, let listener,
                      self.listener === listener,
                      self.listenerStartGeneration == startGeneration,
                      case .starting = self.lifecycle
                else { return }
                self.transitionToFailed(
                    RuntimeHostError.listenerFailed(
                        "listener did not become ready within " +
                            "\(Self.listenerStartTimeoutSeconds) seconds"
                    ),
                    listener: listener,
                    generation: startGeneration
                )
            }
        } catch {
            transitionToFailed(error, listener: listener, generation: startGeneration)
        }
    }

    private func listenerStateChanged(
        _ state: NWListener.State,
        listener: NWListener,
        generation: UInt64
    ) {
        guard listener === self.listener,
              generation == listenerStartGeneration
        else { return }
        switch state {
        case .ready:
            guard case .starting = lifecycle else { return }
            guard let port = listener.port,
                  let rootURL = URL(string: "http://127.0.0.1:\(port.rawValue)/scene_viewer.html")
            else {
                transitionToFailed(
                    RuntimeHostError.listenerFailed("the listener did not publish a port"),
                    listener: listener,
                    generation: generation
                )
                return
            }
            expectedHost = "127.0.0.1:\(port.rawValue)"
            lifecycle = .ready(rootURL)
            let waiters = startWaiters
            startWaiters.removeAll(keepingCapacity: false)
            for waiter in waiters {
                if let ownerGeneration = waiter.ownerGeneration,
                   ownerGeneration != latestMutationGeneration {
                    waiter.continuation.resume(throwing: RuntimeHostError.runtimeUnavailable)
                } else {
                    waiter.continuation.resume(returning: rootURL)
                }
            }
        case .failed(let error):
            if case .stopped = lifecycle { return }
            transitionToFailed(error, listener: listener, generation: generation)
        case .cancelled:
            if case .stopped = lifecycle { return }
            transitionToFailed(
                RuntimeHostError.listenerFailed("listener cancelled unexpectedly"),
                listener: listener,
                generation: generation
            )
        case .waiting(let error):
            // Waiting is a normal pre-ready state and remains covered by the
            // 15-second listener-start deadline. Once ready, losing the local
            // path is a failed origin and must be rebuilt on a fresh port.
            if case .ready = lifecycle {
                transitionToFailed(error, listener: listener, generation: generation)
            }
        case .setup:
            break
        @unknown default:
            if case .ready = lifecycle {
                transitionToFailed(
                    RuntimeHostError.listenerFailed("listener entered an unknown state"),
                    listener: listener,
                    generation: generation
                )
            }
        }
    }

    private func transitionToFailed(
        _ error: Error,
        listener expectedListener: NWListener?,
        generation: UInt64
    ) {
        guard generation == listenerStartGeneration,
              expectedListener == nil || listener === expectedListener,
              !isStopped
        else { return }
        lifecycle = .failed
        tearDownCurrentListenerAndAssets()
        let wrapped: Error
        if error is RuntimeHostError {
            wrapped = error
        } else {
            wrapped = RuntimeHostError.listenerFailed(error.localizedDescription)
        }
        let waiters = startWaiters
        startWaiters.removeAll(keepingCapacity: false)
        waiters.forEach { $0.continuation.resume(throwing: wrapped) }
    }

    private var isStopped: Bool {
        if case .stopped = lifecycle { return true }
        return false
    }

    /// Invalidates callbacks before cancellation, then rotates all origin-
    /// scoped state. This method is queue-confined and deliberately does not
    /// choose the next lifecycle state for its caller.
    private func tearDownCurrentListenerAndAssets() {
        let oldListener = listener
        listener = nil
        listenerStartGeneration &+= 1
        expectedHost = ""
#if DEBUG
        clearProjectResponseStallForTesting()
#endif
        revokeAssetState(cancelConnections: true)
        oldListener?.stateUpdateHandler = nil
        oldListener?.newConnectionHandler = nil
        oldListener?.cancel()
    }

    /// Queue-confined revocation primitive. Rotating the epoch prevents a
    /// publication that began hashing before this call from restoring data.
    private func revokeAssetState(cancelConnections: Bool) {
        revocationEpoch &+= 1
        projectAssets.removeAll(keepingCapacity: false)
        projectAssetGenerations.removeAll(keepingCapacity: false)
        capability = Self.makeCapability()
        if cancelConnections {
            let trackedConnections = Array(connections.values)
            connections.removeAll(keepingCapacity: false)
            for tracked in trackedConnections {
                tracked.connection.stateUpdateHandler = nil
                tracked.connection.cancel()
            }
        }
    }

    /// A capability revoke invalidates only project-asset traffic. Immutable
    /// runtime responses belong to the listener origin, not to the project
    /// capability, and interrupting a large editor.wasm/editor.data response
    /// here can strand WebKit during bootstrap. Full listener teardown still
    /// cancels every tracked connection via `cancelConnections: true`.
    private func cancelProjectAssetConnections() {
        let projectConnections = connections.compactMap { identifier, tracked in
            tracked.resourceKind == .project ? (identifier, tracked.connection) : nil
        }
        for (identifier, connection) in projectConnections {
            closeConnection(connection, identifier: identifier)
        }
    }

    private func accept(_ connection: NWConnection) {
        guard case .ready = lifecycle,
              connections.count < Self.maximumActiveConnections
        else {
            connection.cancel()
            return
        }
        let identifier = ObjectIdentifier(connection)
        connections[identifier] = TrackedConnection(
            connection: connection,
            phase: .receivingRequest,
            deadlineGeneration: 0,
            resourceKind: nil
        )
        connection.stateUpdateHandler = { [weak self, weak connection] state in
            guard let self, let connection else { return }
            self.queue.async {
                switch state {
                case .failed:
                    self.closeConnection(
                        connection,
                        identifier: ObjectIdentifier(connection)
                    )
                case .cancelled:
                    self.closeConnection(
                        connection,
                        identifier: ObjectIdentifier(connection),
                        cancel: false
                    )
                default:
                    break
                }
            }
        }
        connection.start(queue: queue)
        armConnectionDeadline(
            for: connection,
            identifier: identifier,
            phase: .receivingRequest,
            timeoutSeconds: Self.requestHeaderTimeoutSeconds
        )
        receiveRequest(on: connection, accumulated: Data())
    }

    private func receiveRequest(on connection: NWConnection, accumulated: Data) {
        connection.receive(
            minimumIncompleteLength: 1,
            maximumLength: Self.maximumRequestHeaderBytes - accumulated.count
        ) { [weak self, weak connection] data, _, isComplete, error in
            guard let self, let connection else { return }
            self.queue.async {
                var buffer = accumulated
                if let data {
                    buffer.append(data)
                }
                if let headerEnd = buffer.range(of: Data("\r\n\r\n".utf8))?.upperBound {
                    guard headerEnd == buffer.endIndex else {
                        self.send(.error(400, "Bad Request"), for: "GET", on: connection)
                        return
                    }
                    let response: Response
                    let method: String
                    do {
                        let request = try Self.parseRequest(buffer)
                        method = request.method
                        response = self.response(for: request)
                    } catch {
                        method = "GET"
                        response = .error(400, "Bad Request")
                    }
                    self.send(response, for: method, on: connection)
                    return
                }
                if error != nil || isComplete || buffer.count >= Self.maximumRequestHeaderBytes {
                    self.send(.error(400, "Bad Request"), for: "GET", on: connection)
                    return
                }
                self.receiveRequest(on: connection, accumulated: buffer)
            }
        }
    }

    private static func parseRequest(_ data: Data) throws -> Request {
        guard data.allSatisfy({ $0 < 0x80 }),
              let text = String(data: data, encoding: .ascii)
        else {
            throw RuntimeHostError.listenerFailed("non-ASCII HTTP request")
        }
        let lines = text.components(separatedBy: "\r\n")
        guard let requestLine = lines.first else {
            throw RuntimeHostError.listenerFailed("missing HTTP request line")
        }
        let requestParts = requestLine.split(separator: " ", omittingEmptySubsequences: false)
        guard requestParts.count == 3,
              requestLine.utf8.allSatisfy({ $0 >= 0x20 && $0 != 0x7F }),
              !requestParts[0].isEmpty,
              !requestParts[1].isEmpty,
              requestParts[2] == "HTTP/1.1"
        else {
            throw RuntimeHostError.listenerFailed("malformed HTTP request line")
        }
        var headers: [String: String] = [:]
        for line in lines.dropFirst() {
            if line.isEmpty { break }
            guard !line.hasPrefix(" "), !line.hasPrefix("\t"),
                  let colon = line.firstIndex(of: ":")
            else {
                throw RuntimeHostError.listenerFailed("malformed HTTP header")
            }
            let name = String(line[..<colon]).lowercased()
            let value = line[line.index(after: colon)...]
                .trimmingCharacters(in: CharacterSet(charactersIn: " \t"))
            guard !name.isEmpty,
                  name.unicodeScalars.allSatisfy({ scalar in
                      CharacterSet.alphanumerics.contains(scalar) || scalar == "-"
                  }),
                  value.utf8.allSatisfy({ byte in byte == 0x09 || (byte >= 0x20 && byte != 0x7F) }),
                  headers[name] == nil
            else {
                throw RuntimeHostError.listenerFailed("duplicate or invalid HTTP header")
            }
            headers[name] = value
        }
        return Request(
            method: String(requestParts[0]),
            target: String(requestParts[1]),
            headers: headers
        )
    }

    private func response(for request: Request) -> Response {
        guard request.headers["host"] == expectedHost else {
            return .error(421, "Misdirected Request")
        }
        guard request.method == "GET" || request.method == "HEAD" else {
            return .error(405, "Method Not Allowed", allow: "GET, HEAD")
        }
        guard let resource = selectResource(for: request.target) else {
            return .error(404, "Not Found")
        }
        if let etag = resource.etag,
           Self.etagMatches(request.headers["if-none-match"] ?? "", expected: etag) {
            let cacheControl: String
            switch resource.kind {
            case .html:
                cacheControl = "no-store"
            case .bundle:
                cacheControl = "private, max-age=0, must-revalidate, no-transform"
            case .project:
                cacheControl = "no-store, no-transform"
            }
            return Response(
                status: 304,
                reason: "Not Modified",
                headers: [("ETag", etag), ("Cache-Control", cacheControl)],
                body: Data(),
                resourceKind: resource.kind
            )
        }
        var headers = [
            ("Content-Type", resource.contentType),
            ("Content-Length", String(resource.data.count)),
        ]
        if let etag = resource.etag {
            headers.append(("ETag", etag))
        }
        switch resource.kind {
        case .html:
            headers.append(("Cache-Control", "no-store"))
            headers.append(("Pragma", "no-cache"))
        case .bundle:
            headers.append(("Cache-Control", "private, max-age=0, must-revalidate, no-transform"))
        case .project:
            // Project data is already retained in native memory and copied into
            // MEMFS by the runtime. Keeping another WebKit HTTP-cache copy can
            // otherwise double the peak for a 24 MiB publication.
            headers.append(("Cache-Control", "no-store, no-transform"))
        }
        return Response(
            status: 200,
            reason: "OK",
            headers: headers,
            body: resource.data,
            resourceKind: resource.kind
        )
    }

    private func selectResource(for target: String) -> Resource? {
        guard target.hasPrefix("/"),
              !target.hasPrefix("//"),
              !target.contains("#")
        else { return nil }
        let components = target.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        let rawPath = String(components[0])
        guard rawPath.removingPercentEncoding == rawPath else { return nil }

        let projectPrefix = "/\(Self.projectAssetPrefix)/"
        if rawPath.hasPrefix(projectPrefix) {
            guard components.count == 1 else { return nil }
            let parts = rawPath.split(separator: "/", omittingEmptySubsequences: false)
            guard parts.count == 4,
                  parts[0].isEmpty,
                  parts[1] == Substring(Self.projectAssetPrefix)
            else { return nil }
            let suppliedCapability = String(parts[2])
            let digest = String(parts[3])
            guard suppliedCapability.count == 43,
                  Self.isBase64URL(suppliedCapability),
                  Self.constantTimeEqual(suppliedCapability, capability),
                  digest.count == 64,
                  digest.utf8.allSatisfy({ byte in
                      (48...57).contains(byte) || (97...102).contains(byte)
                  }),
                  let data = projectAssets[digest]
            else { return nil }
            return Resource(
                data: data,
                contentType: "application/octet-stream",
                etag: "\"sha256-\(digest)\"",
                kind: .project
            )
        }

        guard rawPath.dropFirst().contains("/") == false else { return nil }
        return resources[String(rawPath.dropFirst())]
    }

    private func send(_ response: Response, for method: String, on connection: NWConnection) {
        var headers: [(String, String)] = []
        var headerNames = Set<String>()
        for (name, value) in response.headers {
            let normalizedName = name.lowercased()
            guard headerNames.insert(normalizedName).inserted else { continue }
            headers.append((name, value))
        }
        func appendHeaderIfMissing(_ name: String, _ value: String) {
            guard headerNames.insert(name.lowercased()).inserted else { return }
            headers.append((name, value))
        }
        if !headerNames.contains("cache-control") {
            appendHeaderIfMissing("Cache-Control", "no-store")
            appendHeaderIfMissing("Pragma", "no-cache")
        }
        if response.status != 304,
           !headerNames.contains("content-length") {
            appendHeaderIfMissing("Content-Length", String(response.body.count))
        }
        appendHeaderIfMissing("Content-Security-Policy", Self.contentSecurityPolicy)
        appendHeaderIfMissing("X-Content-Type-Options", "nosniff")
        appendHeaderIfMissing("X-Frame-Options", "DENY")
        appendHeaderIfMissing("Referrer-Policy", "no-referrer")
        appendHeaderIfMissing("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        appendHeaderIfMissing("Cross-Origin-Resource-Policy", "same-origin")
        appendHeaderIfMissing("Connection", "close")

        var wire = "HTTP/1.1 \(response.status) \(response.reason)\r\n"
        for (name, value) in headers {
            wire += "\(name): \(value)\r\n"
        }
        wire += "\r\n"
        let headerData = Data(wire.utf8)
        let body = method != "HEAD" && response.status != 304 && !response.body.isEmpty
            ? response.body
            : nil
        let identifier = ObjectIdentifier(connection)
        guard markResourceKind(
            response.resourceKind,
            for: connection,
            identifier: identifier
        ) else { return }
        guard armConnectionDeadline(
            for: connection,
            identifier: identifier,
            phase: .sendingHeaders,
            timeoutSeconds: body == nil
                ? Self.headerOnlyResponseTimeoutSeconds
                : Self.responseHeaderTimeoutSeconds
        ) else { return }
        connection.send(
            content: headerData,
            // A body, when present, is sent from its existing Data storage in a
            // second operation. This avoids constructing a header+body copy for
            // large WASM and project-asset responses.
            contentContext: body == nil ? .finalMessage : .defaultMessage,
            isComplete: true,
            completion: .contentProcessed { [weak self, weak connection] error in
                guard let self, let connection else { return }
                self.queue.async {
                    guard self.isTracked(connection, identifier: identifier) else { return }
                    if error != nil {
                        self.closeConnection(connection, identifier: identifier)
                        return
                    }
                    if let body {
                        self.sendBody(body, on: connection, identifier: identifier)
                    } else {
                        self.beginWaitingForPeerClose(
                            on: connection,
                            identifier: identifier,
                            timeoutSeconds: Self.peerCloseTimeoutSeconds
                        )
                    }
                }
            }
        )
    }

    private func sendBody(
        _ body: Data,
        on connection: NWConnection,
        identifier: ObjectIdentifier
    ) {
        let bodyTimeoutSeconds = Self.responseBodyTimeoutSeconds(
            forByteCount: body.count
        )
        guard armConnectionDeadline(
            for: connection,
            identifier: identifier,
            phase: .sendingBody,
            timeoutSeconds: bodyTimeoutSeconds
        ) else { return }
#if DEBUG
        if stallNextProjectResponseForTesting,
           stalledProjectResponseForTesting == nil,
           connections[identifier]?.resourceKind == .project {
            stallNextProjectResponseForTesting = false
            stalledProjectResponseForTesting = StalledProjectResponseForTesting(
                body: body,
                connection: connection,
                identifier: identifier
            )
            let waiters = Array(projectResponseStallWaitersForTesting.values)
            projectResponseStallWaitersForTesting.removeAll(keepingCapacity: false)
            waiters.forEach { $0.resume(returning: true) }
            return
        }
#endif
        connection.send(
            content: body,
            // The final context flushes the complete body and gracefully closes
            // the write side, matching the advertised `Connection: close`.
            contentContext: .finalMessage,
            isComplete: true,
            completion: .contentProcessed { [weak self, weak connection] error in
                guard let self, let connection else { return }
                self.queue.async {
                    guard self.isTracked(connection, identifier: identifier) else { return }
                    if error != nil {
                        self.closeConnection(connection, identifier: identifier)
                        return
                    }
                    // `contentProcessed` only means Network accepted the Data;
                    // a backpressured peer may still be draining bytes from the
                    // TCP stack. Keep the body-sized budget during that drain so
                    // a slow but healthy client is not reset after five seconds.
                    self.beginWaitingForPeerClose(
                        on: connection,
                        identifier: identifier,
                        timeoutSeconds: bodyTimeoutSeconds
                    )
                }
            }
        )
    }

    private func beginWaitingForPeerClose(
        on connection: NWConnection,
        identifier: ObjectIdentifier,
        timeoutSeconds: Int
    ) {
        guard armConnectionDeadline(
            for: connection,
            identifier: identifier,
            phase: .waitingForPeerClose,
            timeoutSeconds: timeoutSeconds
        ) else { return }
        waitForPeerClose(on: connection, identifier: identifier)
    }

    /// Content-Length and `Connection: close` let the peer consume the complete
    /// body and close first, avoiding a server-side cancel that becomes a TCP RST.
    private func waitForPeerClose(on connection: NWConnection, identifier: ObjectIdentifier) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 1) {
            [weak self, weak connection] data, _, isComplete, error in
            guard let self, let connection else { return }
            self.queue.async {
                guard self.isTracked(connection, identifier: identifier) else { return }
                if error != nil || isComplete || data?.isEmpty == false {
                    self.closeConnection(connection, identifier: identifier)
                } else {
                    // Network may deliver a spurious empty, nonterminal receive
                    // callback while URLSession is still consuming the body.
                    self.waitForPeerClose(on: connection, identifier: identifier)
                }
            }
        }
    }

    /// Arms a hard deadline for one transport phase. Advancing the generation
    /// makes callbacks from prior phases harmless, while keeping every request
    /// bounded even if Network never invokes a completion handler.
    @discardableResult
    private func armConnectionDeadline(
        for connection: NWConnection,
        identifier: ObjectIdentifier,
        phase: ConnectionPhase,
        timeoutSeconds: Int
    ) -> Bool {
        guard var tracked = connections[identifier], tracked.connection === connection else {
            return false
        }
        connectionDeadlineGeneration &+= 1
        let deadlineGeneration = connectionDeadlineGeneration
        tracked.phase = phase
        tracked.deadlineGeneration = deadlineGeneration
        connections[identifier] = tracked
        queue.asyncAfter(deadline: .now() + .seconds(timeoutSeconds)) {
            [weak self, weak connection] in
            guard let self, let connection,
                  let current = self.connections[identifier],
                  current.connection === connection,
                  current.deadlineGeneration == deadlineGeneration
            else { return }
            self.closeConnection(connection, identifier: identifier)
        }
        return true
    }

    private func isTracked(
        _ connection: NWConnection,
        identifier: ObjectIdentifier
    ) -> Bool {
        connections[identifier]?.connection === connection
    }

    private func markResourceKind(
        _ resourceKind: ResourceKind?,
        for connection: NWConnection,
        identifier: ObjectIdentifier
    ) -> Bool {
        guard var tracked = connections[identifier], tracked.connection === connection else {
            return false
        }
        tracked.resourceKind = resourceKind
        connections[identifier] = tracked
        return true
    }

    private func closeConnection(
        _ connection: NWConnection,
        identifier: ObjectIdentifier,
        cancel: Bool = true
    ) {
        guard let tracked = connections[identifier], tracked.connection === connection else {
            return
        }
        connections.removeValue(forKey: identifier)
#if DEBUG
        if stalledProjectResponseForTesting?.identifier == identifier {
            stalledProjectResponseForTesting = nil
        }
#endif
        connection.stateUpdateHandler = nil
        if cancel {
            connection.cancel()
        }
    }

#if DEBUG
    private func clearProjectResponseStallForTesting() {
        stallNextProjectResponseForTesting = false
        stalledProjectResponseForTesting = nil
        let waiters = Array(projectResponseStallWaitersForTesting.values)
        projectResponseStallWaitersForTesting.removeAll(keepingCapacity: false)
        waiters.forEach { $0.resume(returning: false) }
    }
#endif

    static func responseBodyTimeoutSeconds(forByteCount byteCount: Int) -> Int {
        let safeByteCount = max(0, byteCount)
        let chunk = responseBodyBytesPerAdditionalSecond
        let additionalSeconds = safeByteCount == 0
            ? 0
            : (safeByteCount - 1) / chunk + 1
        let maximumAdditionalSeconds =
            responseBodyMaximumTimeoutSeconds - responseBodyMinimumTimeoutSeconds
        return responseBodyMinimumTimeoutSeconds + min(
            maximumAdditionalSeconds,
            additionalSeconds
        )
    }

    private struct ValidatedSnapshot {
        let descriptors: [RuntimeAssetDescriptor]
        let blobs: [String: Data]
        let totalBytes: Int
    }

    private static func validateSnapshot(
        assets: [RuntimeAsset],
        sourcePath: String,
        runToken: Int
    ) throws -> ValidatedSnapshot {
        guard assets.count <= maximumAssetFiles else {
            throw RuntimeHostError.tooManyAssets(limit: maximumAssetFiles)
        }
        guard sourcePath.count <= 4096, !sourcePath.contains("\0") else {
            throw RuntimeHostError.invalidSourcePath
        }
        guard runToken >= 0, runToken <= 9_007_199_254_740_991 else {
            throw RuntimeHostError.invalidRunToken
        }
        var paths = Set<String>()
        var blobs: [String: Data] = [:]
        var descriptors: [RuntimeAssetDescriptor] = []
        descriptors.reserveCapacity(assets.count)
        var total = 0
        for asset in assets {
            try validateAssetPath(asset.path)
            guard paths.insert(asset.path).inserted else {
                throw RuntimeHostError.duplicateAssetPath(asset.path)
            }
            guard asset.data.count <= maximumAssetBytesPerFile else {
                throw RuntimeHostError.assetTooLarge(path: asset.path, limit: maximumAssetBytesPerFile)
            }
            let (nextTotal, overflow) = total.addingReportingOverflow(asset.data.count)
            guard !overflow, nextTotal <= maximumAssetBytes else {
                throw RuntimeHostError.assetsTooLarge(limit: maximumAssetBytes)
            }
            total = nextTotal
            let digest = SHA256.hash(data: asset.data).map { String(format: "%02x", $0) }.joined()
            if let existing = blobs[digest], existing != asset.data {
                throw RuntimeHostError.listenerFailed("SHA-256 collision detected")
            }
            blobs[digest] = asset.data
            descriptors.append(
                RuntimeAssetDescriptor(path: asset.path, size: asset.data.count, sha256: digest)
            )
        }
        return ValidatedSnapshot(descriptors: descriptors, blobs: blobs, totalBytes: total)
    }

    private static func validateAssetPath(_ value: String) throws {
        guard !value.isEmpty,
              value.count <= 2048,
              !value.contains("\0"),
              !value.contains("\\"),
              !value.hasPrefix("/")
        else {
            throw RuntimeHostError.invalidAssetPath(value)
        }
        let parts = value.split(separator: "/", omittingEmptySubsequences: false)
        guard !parts.isEmpty,
              parts.allSatisfy({ !$0.isEmpty && $0 != "." && $0 != ".." }),
              parts.map(String.init).joined(separator: "/") == value
        else {
            throw RuntimeHostError.invalidAssetPath(value)
        }
    }

    private static func resourceURL(named name: String, in bundle: Bundle) -> URL? {
        let value = name as NSString
        let base = value.deletingPathExtension
        let ext = value.pathExtension
        for subdirectory in ["WebRuntime", "Resources/WebRuntime"] {
            if let url = bundle.url(forResource: base, withExtension: ext, subdirectory: subdirectory) {
                return url
            }
        }
        return bundle.url(forResource: base, withExtension: ext)
    }

    private static func contentType(for name: String) -> String {
        switch (name as NSString).pathExtension.lowercased() {
        case "html": "text/html; charset=utf-8"
        case "js": "text/javascript; charset=utf-8"
        case "wasm": "application/wasm"
        case "zip": "application/zip"
        case "data": "application/octet-stream"
        default: "application/octet-stream"
        }
    }

    private static func weakETag(for data: Data) -> String {
        let digest = String(sha256Hex(data).prefix(16))
        return "W/\"\(data.count)-\(digest)\""
    }

    private static func sha256Hex(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    private static func etagMatches(_ supplied: String, expected: String) -> Bool {
        guard !supplied.isEmpty else { return false }
        let normalizedExpected = expected.hasPrefix("W/") ? String(expected.dropFirst(2)) : expected
        return supplied.split(separator: ",").contains { rawCandidate in
            let candidate = rawCandidate.trimmingCharacters(in: .whitespaces)
            if candidate == "*" { return true }
            let normalized = candidate.hasPrefix("W/") ? String(candidate.dropFirst(2)) : candidate
            return normalized == normalizedExpected
        }
    }

    private static func makeCapability() -> String {
        var bytes = [UInt8]()
        bytes.reserveCapacity(32)
        for _ in 0..<32 {
            bytes.append(UInt8.random(in: .min ... .max))
        }
        return Data(bytes).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    private static func isBase64URL(_ value: String) -> Bool {
        value.utf8.allSatisfy { byte in
            (48...57).contains(byte) ||
                (65...90).contains(byte) ||
                (97...122).contains(byte) ||
                byte == 45 || byte == 95
        }
    }

    private static func constantTimeEqual(_ lhs: String, _ rhs: String) -> Bool {
        let left = Array(lhs.utf8)
        let right = Array(rhs.utf8)
        guard left.count == right.count, !left.isEmpty else { return false }
        var difference: UInt8 = 0
        for index in left.indices {
            difference |= left[index] ^ right[index]
        }
        return difference == 0
    }
}
