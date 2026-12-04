import Foundation

/// The Icecast config the bridge runs its Icecast with: the stream on 127.0.0.1 only (from
/// 0.15.0; the network reaches it through StreamRelay), at a mount only token holders can
/// name, near-live limits, and passwords made on first launch. Its web root is an empty
/// folder, so it serves the mount and nothing else (the admin pages need the admin password).
///
/// It's rewritten at every launch, so it follows the token and listenHost, unless someone
/// took the marker line out to keep their own edits. Then it must listen on loopback only,
/// or the bridge doesn't start Icecast with it (`exposure`).
enum IcecastConfig {
    static let marker = "<!-- Written by the omarock bridge at each launch. Delete this line to keep your own edits. -->"

    /// Writes icecast.xml (and the passwords it needs), unless it's the user's own. An
    /// unchanged file is left alone, so its date says when it last changed (StreamService
    /// restarts an Icecast older than that).
    static func prepare(listenHost: String?, icecast: String) throws {
        let source = try Secrets.sourcePassword()
        let admin = try Secrets.adminPassword()
        let relay = try Secrets.relayPassword()
        let mount = try Secrets.streamMount()
        let existing = try? String(contentsOf: Paths.icecastConfig, encoding: .utf8)
        if let existing, !existing.contains(marker) { return }
        try FileManager.default.createDirectory(at: Paths.logs, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: Paths.icecastWeb, withIntermediateDirectories: true)
        // Homebrew's admin pages: {prefix}/bin/icecast → {prefix}/share/icecast.
        let share = URL(fileURLWithPath: icecast).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("share/icecast").path
        // Loopback only: StreamRelay has the port on every other address.
        let sockets = """
                <listen-socket>
                    <port>\(Icecast.port)</port>
                    <bind-address>127.0.0.1</bind-address>
                </listen-socket>
            """
        let xml = """
        <icecast>
            \(marker)
            <location>omarock bridge</location>
            <admin>omarock bridge</admin>
            <hostname>\(escape(listenHost ?? LocalName.bonjour() ?? "localhost"))</hostname>

            <limits>
                <!-- the source, StreamRelay's listeners (16 at most) and the bridge's own checks -->
                <clients>32</clients>
                <sources>2</sources>
                <!-- ~4 s of FLAC: enough slack for a hiccup, small enough to stay near-live -->
                <queue-size>524288</queue-size>
                <client-timeout>30</client-timeout>
                <header-timeout>15</header-timeout>
                <source-timeout>10</source-timeout>
                <burst-on-connect>1</burst-on-connect>
                <!-- no burst: a byte-sized burst of near-silent FLAC can be tens of seconds of lag -->
                <burst-size>0</burst-size>
            </limits>

            <authentication>
                <source-password>\(source)</source-password>
                <relay-password>\(relay)</relay-password>
                <admin-user>admin</admin-user>
                <admin-password>\(admin)</admin-password>
            </authentication>

            <!-- 127.0.0.1 only: the network gets the stream through the bridge (StreamRelay). -->
        \(sockets)

            <mount type="normal">
                <mount-name>\(mount)</mount-name>
                <hidden>1</hidden>
                <public>0</public>
                <burst-size>0</burst-size>
                <stream-name>omarock</stream-name>
            </mount>

            <fileserve>1</fileserve>

            <paths>
                <basedir>\(escape(Paths.support.path))</basedir>
                <logdir>\(escape(Paths.logs.path))</logdir>
                <webroot>\(escape(Paths.icecastWeb.path))</webroot>
                <adminroot>\(escape(share))/admin</adminroot>
                <pidfile>\(escape(Paths.icecastPid.path))</pidfile>
            </paths>

            <logging>
                <accesslog>access.log</accesslog>
                <errorlog>error.log</errorlog>
                <loglevel>3</loglevel>
                <logsize>10000</logsize>
                <logarchive>0</logarchive>
            </logging>

            <security>
                <chroot>0</chroot>
            </security>
        </icecast>

        """
        guard xml != existing else { return }
        try Secrets.writePrivate(xml, to: Paths.icecastConfig)
    }

    // MARK: The user's own icecast.xml

    /// Why Icecast mustn't run with icecast.xml, or nil if every listener it declares is on
    /// loopback (0.15.1). An icecast.xml without the marker is the user's own and isn't
    /// rewritten, so one from before 0.15.0 can still listen on the network, beside the
    /// relay (a specific address) or instead of it (every address, which takes port 8000
    /// from it): either way, with none of the relay's limits. The bridge doesn't change the
    /// file; it says what to change. No file: nil, Icecast can't start without one.
    static func exposure() -> String? {
        guard let xml = try? Data(contentsOf: Paths.icecastConfig) else { return nil }
        return exposure(xml)
    }

    /// The listeners as Icecast 2.4's cfgfile.c reads them: each `<listen-socket>` (here,
    /// anywhere in the file; Icecast reads those under `<icecast>`), and, when `<icecast>`
    /// has none, the old root-level `<port>` and `<bind-address>`. No
    /// `<bind-address>` is every address. A `<shoutcast-mount>` in a listen-socket opens
    /// port + 1 on the same address, so it's covered by the same check. A bind-address
    /// passes only as a literal 127.x.x.x or ::1, with nothing but text in the element: a
    /// hostname, or an entity or element Icecast would read differently, doesn't.
    static func exposure(_ xml: Data) -> String? {
        let fix = "or delete icecast.xml and the bridge writes its own"
        // The bytes as Icecast's libxml2 gets them, in whatever encoding they declare.
        guard let document = try? XMLDocument(data: xml, options: []), let root = document.rootElement(),
              root.localName == "icecast"
        else { return "icecast.xml isn't an Icecast config the bridge can read: fix it, \(fix)" }
        // Entities could make a bind-address read differently here and in Icecast.
        guard document.dtd == nil, !(String(data: xml, encoding: .utf8)?.contains("<!DOCTYPE") ?? false) else {
            return "icecast.xml has a DOCTYPE, so the bridge can't check where Icecast listens: take it out, \(fix)"
        }

        func children(_ element: XMLElement, _ name: String) -> [XMLElement] {
            (element.children ?? []).compactMap { $0 as? XMLElement }.filter { $0.localName == name }
        }
        func descendants(_ element: XMLElement, _ name: String) -> [XMLElement] {
            (element.children ?? []).compactMap { $0 as? XMLElement }.flatMap { child in
                (child.localName == name ? [child] : []) + descendants(child, name)
            }
        }
        /// What's wrong with `element`'s listener, or nil if it's on loopback only.
        func problem(_ element: XMLElement, _ what: String) -> String? {
            let port = children(element, "port").last?.stringValue.map(printable) ?? "8000"
            let addresses = children(element, "bind-address")
            guard !addresses.isEmpty else {
                return "icecast.xml's \(what) on port \(port) listens on every address"
            }
            for address in addresses {
                let plain = (address.children ?? []).allSatisfy { $0.kind == .text }
                let value = address.stringValue ?? ""
                if !plain || !isLoopback(value) {
                    return "icecast.xml's \(what) on port \(port) listens on \(plain ? printable(value) : "an address the bridge can't read")"
                }
            }
            return nil
        }

        // Icecast drops the root-level listener when <icecast> has a listen-socket of its own.
        var problems = descendants(root, "listen-socket").compactMap { problem($0, "listen-socket") }
        if children(root, "listen-socket").isEmpty, let listener = problem(root, "root-level listener") { problems.append(listener) }
        guard let first = problems.first else { return nil }
        return "\(first): give it <bind-address>127.0.0.1</bind-address> (the network gets the stream through the bridge), \(fix)"
    }

    /// 127.0.0.0/8 or ::1, written as an address.
    static func isLoopback(_ address: String) -> Bool {
        var v4 = in_addr()
        if inet_pton(AF_INET, address, &v4) == 1 { return UInt32(bigEndian: v4.s_addr) >> 24 == 127 }
        var v6 = in6_addr()
        guard inet_pton(AF_INET6, address, &v6) == 1 else { return false }
        return withUnsafeBytes(of: &v6) { $0.prefix(15).allSatisfy { $0 == 0 } && $0[15] == 1 }
    }

    /// For the log: the user's text, short and printable.
    private static func printable(_ s: String) -> String {
        let kept = s.unicodeScalars.filter { $0.isASCII && $0.value >= 0x20 && $0.value < 0x7F }
        let text = String(String.UnicodeScalarView(kept.prefix(64)))
        return text.isEmpty ? "\"\"" : text
    }

    private static func escape(_ s: String) -> String {
        s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
    }
}
