import Darwin
import Foundation

/// Port 8000 on the network (0.15.0): the stream, from the bridge's Icecast, which listens
/// on 127.0.0.1:8000 only. Icecast has no limits of its own that hold against a peer on the
/// network: a few connections that never finish their headers take all of its `clients`,
/// and then neither a listener nor the bridge's own source gets in. So the network reaches
/// it only through here, an HTTPServer with the API's kind of limits, and only a request
/// for the stream's secret mount is passed on, over a connection Icecast.connect has
/// checked reached this account's Icecast. Anything else gets 404.
///
/// It binds every address but 127.0.0.1 (the dual-stack wildcard: 127.0.0.1:8000, the more
/// specific bind, stays Icecast's), or listenHost.
final class StreamRelay {
    static let limits: HTTPLimits = {
        var limits = HTTPLimits()
        // Listeners (mpd on a machine or two) and those still sending a request.
        limits.connections = 16
        limits.pending = 16
        limits.pendingPerPeer = 4
        limits.header = 8 * 1024
        limits.body = 0
        limits.bodyWithoutToken = 0
        return limits
    }()

    private let server: HTTPServer

    /// `hosts` empty: every address. Icecast is on 127.0.0.1:`port`.
    init(hosts: [String], port: UInt16 = Icecast.port, mount: String, icecast executable: String) {
        server = HTTPServer(hosts: hosts, port: port, label: "stream relay", limits: Self.limits) { request, respond in
            guard request.method == "GET", Self.same(request.path, mount) else {
                return respond(.error(404, "Not found."))
            }
            var response = HTTPResponse(status: 200, body: Data())
            response.takeOver = { client, done in
                Thread.detachNewThread {
                    Self.relay(mount: mount, to: client, from: executable, port: port, agent: request.headers["user-agent"])
                    done()
                }
            }
            respond(response)
        }
    }

    func start() { server.start() }
    func stop() { server.stop() }

    /// Constant time, as the token is compared: the mount is as much a secret.
    private static func same(_ a: String, _ b: String) -> Bool {
        let (x, y) = (Array(a.utf8), Array(b.utf8))
        guard x.count == y.count else { return false }
        return zip(x, y).reduce(0) { $0 | ($1.0 ^ $1.1) } == 0
    }

    /// Asks this account's Icecast for the mount and copies its reply to `client` (blocking)
    /// until either end goes. Without Icecast, a 503.
    private static func relay(mount: String, to client: Int32, from executable: String, port: UInt16, agent: String?) {
        var timeout = timeval(tv_sec: 30, tv_usec: 0)
        // A listener that stops reading for this long is dropped.
        setsockopt(client, SOL_SOCKET, SO_SNDTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
        guard let (icecast, _) = try? Icecast.connect(executable: executable, port: port, caller: "relay join") else {
            let body = #"{"error":"The stream isn't running."}"#
            _ = writeAll(client, Array(("HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json; charset=utf-8\r\n"
                + "Content-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n" + body).utf8))
            return
        }
        defer { close(icecast) }
        // A plain name for Icecast's log, or none.
        let name = agent.flatMap { $0.count <= 128 && $0.allSatisfy { $0.isASCII && !$0.isNewline } ? $0 : nil } ?? "omarock-bridge relay"
        guard writeAll(icecast, Array("GET \(mount) HTTP/1.0\r\nHost: 127.0.0.1:\(port)\r\nUser-Agent: \(name)\r\n\r\n".utf8))
        else { return }
        var buffer = [UInt8](repeating: 0, count: 65536)
        while true {
            let n = read(icecast, &buffer, buffer.count)
            if n < 0, errno == EINTR { continue }
            guard n > 0, writeAll(client, Array(buffer[0..<n])) else { return }
        }
    }
}
