import Darwin
import Foundation

struct HTTPRequest {
    let method: String
    let path: String
    let query: [String: String]
    /// Lowercased names.
    let headers: [String: String]
    let body: Data
    /// How the client reached the bridge, "host:port": its Host header, or else the address
    /// it connected to. URLs the bridge hands out are built from it (apple-bridge/API.md).
    let authority: String
    /// Whether the connection comes from this Mac's loopback (by its address, not by Host),
    /// or over the control socket.
    let fromLoopback: Bool
    /// Whether it came over the control socket, from a process of the Mac account the
    /// bridge runs as (by the socket's peer credentials).
    let fromOwner: Bool

    /// The authority's host, with an IPv6 address's brackets.
    var host: String {
        if authority.hasPrefix("["), let close = authority.firstIndex(of: "]") { return String(authority[...close]) }
        return authority.split(separator: ":", maxSplits: 1).first.map(String.init) ?? authority
    }
}

struct HTTPResponse {
    var status: Int
    var body: Data
    var contentType = "application/json; charset=utf-8"
    var cacheControl = "no-store"
    /// Instead of a reply: the connection's descriptor (blocking) for this to write to as
    /// it likes, off the main queue, then `done` (from any queue) to close it.
    var takeOver: ((Int32, @escaping () -> Void) -> Void)?

    static func json(_ status: Int, _ object: Any) -> HTTPResponse {
        let body = (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys, .withoutEscapingSlashes])) ?? Data()
        return HTTPResponse(status: status, body: body)
    }

    static func error(_ status: Int, _ message: String) -> HTTPResponse {
        json(status, ["error": message])
    }
}

/// What network connections may hold (apple-bridge/API.md, Limits). Anyone who can reach
/// the port gets this far before a token is checked, so these bound what they can make the
/// bridge keep: connections, bytes and time. The control socket isn't limited: only this
/// Mac account reaches it.
struct HTTPLimits {
    /// Open at once, long polls included: well under the descriptors the bridge has, so
    /// MusicKit, the encoder and Icecast's pipes always get theirs. Over it, a new one is
    /// refused (503).
    var connections = 128
    /// Still sending their request, in all and from one address. Over either, a new one
    /// takes the place of the oldest that has had `grace` to send its request: its own
    /// address's, or else one from the address with the most. With none that old, the new
    /// one is refused (503), unless the address with the most has at least two more than
    /// the new one's: then its oldest goes anyway. A client that sends its request at once
    /// gets through, however many connections others hold open, unless it shares their
    /// address or they come from as many addresses as there are places.
    var pending = 32
    var pendingPerPeer = 8
    var grace: TimeInterval = 1
    /// Bytes held for requests still being sent, across all connections.
    var buffered = 4 * 1024 * 1024
    var header = 16 * 1024
    /// A request's body, with a valid token (or over the control socket) and without one
    /// (/v1/pair's code is the largest).
    var body = 1024 * 1024
    var bodyWithoutToken = 4 * 1024
    /// To send the whole request.
    var deadline: TimeInterval = 10
}

/// A minimal HTTP/1.1 server: one request per connection (Connection: close), bodies by
/// Content-Length only. Enough for omarock and curl. It listens on every address, IPv4 and
/// IPv6, through one dual-stack socket, or on just the addresses it's given, and on a unix
/// socket (the control socket) that only this Mac account's processes may use.
///
/// A body is read only once its headers are in, and only up to the limit for what they
/// carry: `authorize` says whether they hold a valid token.
///
/// Plain BSD sockets and GCD rather than NWListener: on macOS 27 an NWListener with a
/// required local endpoint on the Tailscale interface accepts each flow and then fails
/// to attach it ("connectx ... Address already in use"), so no request ever arrives.
final class HTTPServer {
    typealias Handler = (HTTPRequest, @escaping (HTTPResponse) -> Void) -> Void
    /// Whether the (lowercased) headers carry a valid token.
    typealias Authorize = ([String: String]) -> Bool

    /// Empty: every address.
    private let hosts: [String]
    private let port: UInt16
    private let socketPath: String?
    private let queue: DispatchQueue
    private let handler: Handler
    private let authorize: Authorize
    /// What it serves, for the log.
    private let label: String
    let limits: HTTPLimits
    private var acceptSources: [DispatchSourceRead] = []
    private var socketSource: DispatchSourceRead?
    private var stopped = false
    /// Accept sources waiting out a lack of descriptors.
    private var paused: Set<ObjectIdentifier> = []
    /// Network connections: open, still sending their request (oldest first), and the bytes
    /// those hold.
    private var open = 0
    private var pending: [HTTPConnection] = []
    private var buffered = 0
    private var refused = 0
    private var dropped = 0
    private var lastNotice = Date.distantPast

    init(hosts: [String], port: UInt16, socketPath: String? = nil, queue: DispatchQueue = .main, label: String = "API",
         limits: HTTPLimits = HTTPLimits(), authorize: @escaping Authorize = { _ in false }, handler: @escaping Handler) {
        self.label = label
        self.hosts = hosts
        self.port = port
        self.socketPath = socketPath
        self.queue = queue
        self.limits = limits
        self.authorize = authorize
        self.handler = handler
    }

    private var addresses: String {
        hosts.isEmpty ? "every address, port \(port)" : hosts.map { "\($0.contains(":") ? "[\($0)]" : $0):\(port)" }.joined(separator: " and ")
    }

    func start() {
        stopped = false
        startSocket()
        var fds: [Int32] = []
        do {
            for host in hosts.isEmpty ? [nil] : hosts.map(Optional.some) { fds.append(try bindAndListen(host)) }
        } catch {
            // The port in use (a bridge that hasn't quite quit), or listenHost not up yet.
            fds.forEach { close($0) }
            Log.error("\(label): cannot listen on \(addresses): \(error); retrying in 5 s")
            queue.asyncAfter(deadline: .now() + 5) { [weak self] in
                guard let self, !stopped else { return }
                start()
            }
            return
        }
        for fd in fds { acceptSources.append(acceptSource(fd, owner: false)) }
        Log.info("\(label) listening on \(addresses)")
    }

    func stop() {
        stopped = true
        for source in acceptSources + [socketSource].compactMap({ $0 }) {
            source.cancel()
            // A suspended source runs its cancel handler (which closes it) only once resumed.
            if paused.remove(ObjectIdentifier(source)) != nil { source.resume() }
        }
        acceptSources = []
        socketSource = nil
    }

    private func acceptSource(_ fd: Int32, owner: Bool) -> DispatchSourceRead {
        let source = DispatchSource.makeReadSource(fileDescriptor: fd, queue: queue)
        source.setEventHandler { [weak self, weak source] in
            guard let self, let source else { return }
            acceptPending(fd, source: source, owner: owner)
        }
        source.setCancelHandler { close(fd) }
        source.resume()
        return source
    }

    /// The control socket, once. Not retried: what stops it (a path too long, something
    /// else at the path) doesn't go away by itself.
    private func startSocket() {
        guard let socketPath, socketSource == nil else { return }
        do {
            socketSource = acceptSource(try Self.bindSocket(socketPath), owner: true)
            Log.info("API listening on \(socketPath) for this account")
        } catch {
            Log.error("cannot listen on \(socketPath): \(error)")
        }
    }

    /// A unix socket at `path`, mode 600, in the support folder (700). A socket of this
    /// account's already there (a bridge that stopped) is replaced; anything else is left
    /// alone. From 0.16.0 what's there is first moved aside, to a name only this call knows,
    /// and checked there, so what's removed is what was checked; bind never replaces a
    /// file, and lchmod never follows a link.
    private static func bindSocket(_ path: String) throws -> Int32 {
        var address = sockaddr_un()
        let bytes = Array(path.utf8)
        let room = MemoryLayout.size(ofValue: address.sun_path)
        guard bytes.count < room else {
            throw BridgeError("the path is \(bytes.count) bytes, and a socket's can be \(room - 1) at most")
        }
        let aside = "\(path).\(UInt64.random(in: 0...UInt64.max))"
        if renamex_np(path, aside, UInt32(RENAME_EXCL)) == 0 {
            var info = stat()
            guard lstat(aside, &info) == 0, info.st_mode & S_IFMT == S_IFSOCK, info.st_uid == getuid() else {
                _ = renamex_np(aside, path, UInt32(RENAME_EXCL))
                throw BridgeError("something that isn't this account's socket is there; leaving it alone")
            }
            guard unlink(aside) == 0 else { throw BridgeError("cannot remove the old socket: \(String(cString: strerror(errno)))") }
        } else if errno != ENOENT {
            throw BridgeError(String(cString: strerror(errno)))
        }
        address.sun_family = sa_family_t(AF_UNIX)
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        withUnsafeMutableBytes(of: &address.sun_path) { raw in
            raw.copyBytes(from: bytes)
            raw[bytes.count] = 0
        }
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw BridgeError("socket: \(String(cString: strerror(errno)))") }
        let bound = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard bound == 0, lchmod(path, 0o600) == 0, listen(fd, 16) == 0 else {
            let message = String(cString: strerror(errno))
            close(fd)
            throw BridgeError(message)
        }
        _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        return fd
    }

    /// `host` nil: IPv6's any address, with IPV6_V6ONLY off, so IPv4 too.
    private func bindAndListen(_ host: String?) throws -> Int32 {
        var hints = addrinfo()
        hints.ai_flags = AI_PASSIVE | AI_NUMERICHOST | AI_NUMERICSERV
        hints.ai_family = host == nil ? AF_INET6 : AF_UNSPEC
        hints.ai_socktype = SOCK_STREAM
        var info: UnsafeMutablePointer<addrinfo>?
        let numeric = host.map { $0.hasPrefix("[") && $0.hasSuffix("]") ? String($0.dropFirst().dropLast()) : $0 }
        let status = getaddrinfo(numeric, String(port), &hints, &info)
        guard status == 0, let address = info?.pointee else {
            throw BridgeError("\(host ?? "::") is not an IP address (\(String(cString: gai_strerror(status))))")
        }
        defer { freeaddrinfo(info) }

        let fd = socket(address.ai_family, SOCK_STREAM, 0)
        guard fd >= 0 else { throw BridgeError("socket: \(String(cString: strerror(errno)))") }
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, socklen_t(MemoryLayout<Int32>.size))
        if address.ai_family == AF_INET6 {
            var v6only: Int32 = host == nil ? 0 : 1
            setsockopt(fd, IPPROTO_IPV6, IPV6_V6ONLY, &v6only, socklen_t(MemoryLayout<Int32>.size))
        }
        guard bind(fd, address.ai_addr, address.ai_addrlen) == 0, listen(fd, 64) == 0 else {
            let message = String(cString: strerror(errno))
            close(fd)
            throw BridgeError(message)
        }
        _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        return fd
    }

    /// `owner`: the control socket, where only this account's processes are served.
    private func acceptPending(_ listenFD: Int32, source: DispatchSourceRead, owner: Bool) {
        while true {
            let fd = accept(listenFD, nil, nil)
            if fd < 0 {
                switch errno {
                case EINTR, ECONNABORTED: continue
                case EMFILE, ENFILE, ENOBUFS, ENOMEM: pauseAccepting(source, errno)
                default: break  // EAGAIN: nothing more to accept
                }
                return
            }
            if owner {
                var uid = uid_t.max, gid = gid_t.max
                guard getpeereid(fd, &uid, &gid) == 0, uid == getuid() else {
                    Log.error("control socket: refused a connection from uid \(uid == uid_t.max ? "?" : String(uid))")
                    close(fd)
                    continue
                }
            }
            var on: Int32 = 1
            setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
            _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)
            _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
            var peer: String?
            if !owner {
                let address = Self.peerAddress(fd)
                guard open < limits.connections else {
                    refuse(fd, "\(open) open, the most there may be")
                    continue
                }
                guard makeRoom(for: address) else {
                    refuse(fd, "\(pending.count) still sending a request, none for more than \(limits.grace) s")
                    continue
                }
                open += 1
                peer = address
            }
            let connection = HTTPConnection(fd: fd, local: owner ? "localhost" : Self.localAuthority(fd),
                                            fromLoopback: owner || Self.peerIsLoopback(fd), fromOwner: owner, peer: peer,
                                            server: self, queue: queue, handler: handler)
            if peer != nil { pending.append(connection) }
            connection.start()
        }
    }

    /// Out of descriptors: it waits a moment rather than try again at once, and drops the
    /// oldest connection still sending a request (past its grace), so that whoever holds
    /// those can't keep the last descriptors from clients.
    private func pauseAccepting(_ source: DispatchSourceRead, _ error: Int32) {
        let id = ObjectIdentifier(source)
        guard paused.insert(id).inserted else { return }
        source.suspend()
        pending.first { $0.age >= limits.grace }?.drop()
        notice("\(label): can't accept connections: \(String(cString: strerror(error))); trying again in 0.5 s")
        queue.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            guard let self, paused.remove(id) != nil else { return }
            source.resume()
        }
    }

    /// Room for a new connection from `address` among those still sending a request (see
    /// HTTPLimits.pending): false if there's none to be made.
    private func makeRoom(for address: String) -> Bool {
        let mine = pending.filter { $0.peer == address }
        let crowd: [HTTPConnection]
        if mine.count >= limits.pendingPerPeer {
            crowd = mine
        } else if pending.count >= limits.pending {
            // The busiest address's first, each address's oldest first.
            let counts = Dictionary(pending.map { ($0.peer ?? "", 1) }, uniquingKeysWith: +)
            crowd = pending.enumerated().sorted {
                let (a, b) = (counts[$0.element.peer ?? "", default: 0], counts[$1.element.peer ?? "", default: 0])
                return a != b ? a > b : $0.offset < $1.offset
            }.map(\.element)
            // Its fair share: the busiest address's oldest, however young.
            if let busiest = crowd.first, counts[busiest.peer ?? "", default: 0] >= mine.count + 2 {
                return evict(busiest)
            }
        } else {
            return true
        }
        guard let oldest = crowd.first(where: { $0.age >= limits.grace }) else { return false }
        return evict(oldest)
    }

    private func evict(_ connection: HTTPConnection) -> Bool {
        connection.drop()
        dropped += 1
        notice("\(label): dropped \(dropped) connection(s) still sending a request, for newer ones (\(pending.count) waiting)")
        return true
    }

    /// Over a limit: a 503 if it fits in the socket's buffer as it is, and closed.
    private func refuse(_ fd: Int32, _ why: String) {
        let body = #"{"error":"The bridge is busy: try again."}"#
        let reply = "HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json; charset=utf-8\r\n"
            + "Content-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n" + body
        _ = reply.withCString { write(fd, $0, strlen($0)) }
        close(fd)
        refused += 1
        notice("\(label): refused \(refused) connection(s) (\(why))")
    }

    /// At most one log line a minute about limits, so a flood doesn't fill the log.
    private func notice(_ message: String) {
        guard Date().timeIntervalSince(lastNotice) >= 60 else { return }
        lastNotice = Date()
        Log.error(message)
        refused = 0
        dropped = 0
    }

    // What connections report, on `queue`.

    /// Whether the headers carry a valid token (the body limit depends on it).
    fileprivate func authorized(_ headers: [String: String]) -> Bool { authorize(headers) }

    /// Room for `bytes` more of a request still being sent, taken if there is.
    fileprivate func take(_ bytes: Int) -> Bool {
        guard buffered + bytes <= limits.buffered else { return false }
        buffered += bytes
        return true
    }

    /// A connection that was still sending its request is done with that (it sent it, or
    /// it's gone), and gives back what it held.
    fileprivate func delivered(_ connection: HTTPConnection, holding bytes: Int) {
        buffered -= bytes
        pending.removeAll { $0 === connection }
    }

    fileprivate func closed() { open -= 1 }

    /// The other end's address, without its port: what the per-address limit counts.
    private static func peerAddress(_ fd: Int32) -> String {
        var storage = sockaddr_storage()
        var length = socklen_t(MemoryLayout<sockaddr_storage>.size)
        var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
        let found = withUnsafeMutablePointer(to: &storage) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { address in
                getpeername(fd, address, &length) == 0
                    && getnameinfo(address, length, &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0
            }
        }
        return found ? String(cString: host) : "?"
    }

    /// "address:port" of the connection's end on this Mac: IPv4 as itself (not IPv4-mapped),
    /// IPv6 in brackets, with any zone as %25.
    private static func localAuthority(_ fd: Int32) -> String {
        var storage = sockaddr_storage()
        var length = socklen_t(MemoryLayout<sockaddr_storage>.size)
        var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
        var service = [CChar](repeating: 0, count: Int(NI_MAXSERV))
        let found = withUnsafeMutablePointer(to: &storage) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { address in
                getsockname(fd, address, &length) == 0
                    && getnameinfo(address, length, &host, socklen_t(host.count), &service, socklen_t(service.count),
                                   NI_NUMERICHOST | NI_NUMERICSERV) == 0
            }
        }
        guard found else { return "127.0.0.1" }
        var address = String(cString: host)
        if address.hasPrefix("::ffff:"), address.contains(".") { address.removeFirst("::ffff:".count) }
        if address.contains(":") { address = "[\(address.replacingOccurrences(of: "%", with: "%25"))]" }
        return "\(address):\(String(cString: service))"
    }

    /// Whether the connection's other end is 127.0.0.0/8 or ::1 (or 127.x as IPv4-mapped).
    private static func peerIsLoopback(_ fd: Int32) -> Bool {
        var storage = sockaddr_storage()
        var length = socklen_t(MemoryLayout<sockaddr_storage>.size)
        let found = withUnsafeMutablePointer(to: &storage) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { getpeername(fd, $0, &length) == 0 }
        }
        guard found else { return false }
        switch Int32(storage.ss_family) {
        case AF_INET:
            let address = withUnsafeBytes(of: &storage) { $0.load(as: sockaddr_in.self) }
            return UInt32(bigEndian: address.sin_addr.s_addr) >> 24 == 127
        case AF_INET6:
            let address = withUnsafeBytes(of: &storage) { $0.load(as: sockaddr_in6.self) }
            let bytes = withUnsafeBytes(of: address.sin6_addr) { Array($0) }
            if bytes == [UInt8](repeating: 0, count: 15) + [1] { return true }
            return bytes[0..<10].allSatisfy { $0 == 0 } && bytes[10] == 0xff && bytes[11] == 0xff && bytes[12] == 127
        default:
            return false
        }
    }
}

/// One connection, on `queue`: it reads one request, hands it over and writes the reply.
/// Its descriptor is closed only by its read source's cancel handler, once GCD has let go
/// of it, so a new connection can't get the same number while the old source still has it.
private final class HTTPConnection {
    private let fd: Int32
    private let local: String
    private let fromLoopback: Bool
    private let fromOwner: Bool
    /// The network address the limits count it under; nil over the control socket.
    let peer: String?
    private let accepted = ProcessInfo.processInfo.systemUptime
    var age: TimeInterval { ProcessInfo.processInfo.systemUptime - accepted }
    private weak var server: HTTPServer?
    private let limits: HTTPLimits
    private let queue: DispatchQueue
    private let handler: HTTPServer.Handler
    private var readSource: DispatchSourceRead?
    private var suspended = false
    private var deadline: DispatchWorkItem?
    private var buffer = Data()
    /// Bytes of `buffer` taken from the server's budget.
    private var holding = 0
    private var head: Head?
    private var stage = Stage.reading

    private enum Stage { case reading, handling, done }

    /// The request line and headers, once they're all in.
    private struct Head {
        let method: String
        let target: String
        let headers: [String: String]
        let bodyStart: Int
        let length: Int
    }

    init(fd: Int32, local: String, fromLoopback: Bool, fromOwner: Bool, peer: String?, server: HTTPServer,
         queue: DispatchQueue, handler: @escaping HTTPServer.Handler) {
        self.fd = fd
        self.local = local
        self.fromLoopback = fromLoopback
        self.fromOwner = fromOwner
        self.peer = peer
        self.server = server
        limits = server.limits
        self.queue = queue
        self.handler = handler
    }

    func start() {
        let source = DispatchSource.makeReadSource(fileDescriptor: fd, queue: queue)
        // The source holds the connection alive until it's cancelled.
        source.setEventHandler { [self] in readAvailable() }
        let fd = self.fd
        source.setCancelHandler { close(fd) }
        source.resume()
        readSource = source
        // Drop clients that don't send a whole request in time (long polls are already received).
        let expire = DispatchWorkItem { [weak self] in self?.finish() }
        deadline = expire
        queue.asyncAfter(deadline: .now() + limits.deadline, execute: expire)
    }

    private func readAvailable() {
        guard stage == .reading else { return }
        // Only what the request can still use: the rest of the headers, or of the body
        // their Content-Length gives. Anything past that stays unread.
        let want = head.map { $0.bodyStart + $0.length - buffer.count } ?? limits.header + 4 - buffer.count
        var chunk = [UInt8](repeating: 0, count: max(1, min(want, 65536)))
        let n = read(fd, &chunk, chunk.count)
        if n < 0 {
            if errno == EAGAIN || errno == EINTR { return }
            return finish()
        }
        if n == 0 { return finish() }  // client closed before a full request
        if peer != nil {
            guard server?.take(n) == true else { return finish() }
            holding += n
        }
        buffer.append(contentsOf: chunk[0..<n])

        switch parse() {
        case .incomplete:
            return
        case .bad(let message):
            send(.error(400, message))
        case .tooLarge:
            send(.error(413, "The request is too large."))
        case .request(let request):
            // Stop reading; the reply (maybe after a long poll) closes the connection.
            stage = .handling
            settle()
            suspend()
            handler(request) { [self] response in send(response) }
        }
    }

    private enum Parse {
        case incomplete, bad(String), tooLarge, request(HTTPRequest)
    }

    private func parse() -> Parse {
        if head == nil {
            guard let end = buffer.range(of: Data("\r\n\r\n".utf8)) else {
                return buffer.count > limits.header ? .tooLarge : .incomplete
            }
            guard end.lowerBound <= limits.header else { return .tooLarge }
            guard let text = String(data: buffer[..<end.lowerBound], encoding: .utf8) else { return .bad("The request isn't UTF-8.") }
            var lines = text.components(separatedBy: "\r\n")
            let parts = lines.removeFirst().split(separator: " ")
            guard parts.count == 3, parts[2].hasPrefix("HTTP/1.") else { return .bad("Malformed request line.") }

            var headers: [String: String] = [:]
            for line in lines {
                guard let colon = line.firstIndex(of: ":") else { return .bad("Malformed header.") }
                headers[line[..<colon].trimmingCharacters(in: .whitespaces).lowercased()] =
                    line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            }

            let length = Int(headers["content-length"] ?? "0") ?? -1
            guard length >= 0 else { return .bad("Bad Content-Length.") }
            // A body as large as a token holder's only with the token.
            let room = fromOwner || server?.authorized(headers) == true ? limits.body : limits.bodyWithoutToken
            guard length <= room else { return .tooLarge }
            head = Head(method: String(parts[0]), target: String(parts[1]), headers: headers,
                        bodyStart: end.upperBound, length: length)
        }
        guard let head else { return .incomplete }
        guard buffer.count >= head.bodyStart + head.length else { return .incomplete }

        let components = URLComponents(string: head.target)
        var query: [String: String] = [:]
        for item in components?.queryItems ?? [] { query[item.name] = item.value ?? "" }
        let body = buffer.subdata(in: head.bodyStart..<head.bodyStart + head.length)
        return .request(HTTPRequest(method: head.method, path: components?.percentEncodedPath ?? head.target,
                                    query: query, headers: head.headers, body: body,
                                    authority: Self.authority(head.headers["host"], local: local), fromLoopback: fromLoopback,
                                    fromOwner: fromOwner))
    }

    /// The Host header if it's a plain name or address (it ends up in JSON and URLs), else `local`.
    private static func authority(_ host: String?, local: String) -> String {
        guard let host, !host.isEmpty, host.count <= 255,
              host.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || ".-:[]%".contains($0)) })
        else { return local }
        return host
    }

    private func send(_ response: HTTPResponse) {
        guard stage != .done else { return }
        stage = .done
        settle()
        suspend()
        if let takeOver = response.takeOver {
            _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) & ~O_NONBLOCK)
            return takeOver(fd) { [self] in queue.async { self.teardown() } }
        }
        let reason = HTTPURLResponse.localizedString(forStatusCode: response.status).capitalized
        var head = "HTTP/1.1 \(response.status) \(reason)\r\n"
        head += "Content-Type: \(response.contentType)\r\n"
        head += "Content-Length: \(response.body.count)\r\n"
        head += "Cache-Control: \(response.cacheControl)\r\n"
        head += "Connection: close\r\n\r\n"
        let data = Data(head.utf8) + response.body

        // Replies are small; write them blocking, off the main queue, then close.
        let fd = self.fd
        DispatchQueue.global().async { [self] in
            _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) & ~O_NONBLOCK)
            var timeout = timeval(tv_sec: 10, tv_usec: 0)
            setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
            data.withUnsafeBytes { raw in
                var offset = 0
                while offset < raw.count {
                    let n = write(fd, raw.baseAddress! + offset, raw.count - offset)
                    if n < 0 { if errno == EINTR { continue } else { break } }
                    offset += n
                }
            }
            queue.async { [self] in teardown() }
        }
    }

    /// Closed for a newer connection (HTTPLimits.pending).
    func drop() { finish() }

    private func finish() {
        guard stage != .done else { return }
        stage = .done
        settle()
        teardown()
    }

    /// Done sending a request (or giving up on it): the timer, the buffer and what the
    /// limits counted go.
    private func settle() {
        deadline?.cancel()
        deadline = nil
        buffer = Data()
        head = nil
        if peer != nil, holding >= 0 {
            server?.delivered(self, holding: holding)
            holding = -1
        }
    }

    private func suspend() {
        guard let readSource, !suspended else { return }
        readSource.suspend()
        suspended = true
    }

    /// Cancels the read source, whose cancel handler closes the descriptor.
    private func teardown() {
        guard let source = readSource else { return }
        readSource = nil
        source.cancel()
        if suspended {
            suspended = false
            source.resume()
        }
        if peer != nil { server?.closed() }
    }
}
