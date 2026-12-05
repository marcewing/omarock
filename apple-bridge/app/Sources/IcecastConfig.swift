import Foundation

/// The Icecast config the bridge runs its Icecast with: the stream on 127.0.0.1 only (from
/// 0.15.0; the network reaches it through StreamRelay), at a mount only token holders can
/// name, near-live limits, and passwords made on first launch. Its web root is an empty
/// folder, so it serves the mount and nothing else (the admin pages need the admin password).
///
/// It's rewritten at every launch, so it follows the token and listenHost, unless someone
/// took the marker line out to keep their own edits. Then it must listen on loopback only,
/// or the bridge doesn't start Icecast with it (`check`). Either way Icecast runs with the
/// bytes that were checked, not the file (Icecast.launch, 0.16.0).
enum IcecastConfig {
    static let marker = "<!-- Written by the omarock bridge at each launch. Delete this line to keep your own edits. -->"

    /// Writes icecast.xml (and the passwords it needs), unless it's the user's own, and
    /// returns `check`'s verdict on the bytes Icecast is to run with. An unchanged file is
    /// left alone, so its date says when it last changed (StreamService restarts an Icecast
    /// older than that). It writes only where there's no file, or over a regular file of
    /// this account's that's empty or has the marker in its bytes: anything it can't read,
    /// in any encoding, is left as it is (0.15.2). From 0.16.0 the file is checked and
    /// written through one descriptor, never through a link, so a file swapped in
    /// meanwhile is left alone too.
    @discardableResult
    static func prepare(listenHost: String?, icecast: String) throws -> Verdict {
        let source = try Secrets.sourcePassword()
        let admin = try Secrets.adminPassword()
        let relay = try Secrets.relayPassword()
        let mount = try Secrets.streamMount()
        try Paths.makeFolder(Paths.logs)
        try Paths.makeFolder(Paths.icecastWeb)
        // Not one the bridge may write: the user's, read as it is.
        guard let (fd, created) = try? PrivateFile.open(Paths.icecastConfig) else { return check() }
        defer { close(fd) }
        var existing: Data?
        if !created {
            // Empty: nothing to keep (a first write that didn't finish, say).
            guard let data = try? PrivateFile.read(fd), data.isEmpty || data.range(of: Data(marker.utf8)) != nil else { return check() }
            existing = data
        }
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
        let bytes = Data(xml.utf8)
        if bytes != existing { try PrivateFile.replace(fd, with: bytes) }
        return check(bytes)
    }

    // MARK: The user's own icecast.xml

    enum Verdict: Equatable {
        /// Every listener icecast.xml declares is on loopback: the only answer that lets
        /// Icecast run, and with these bytes, the ones checked (0.16.0).
        case loopbackOnly(Data)
        /// One isn't; why, and what to change.
        case exposed(String)
        /// The bridge couldn't tell (0.15.2): the file can't be read, isn't UTF-8, doesn't
        /// parse, or has a DOCTYPE. Why, and what to change.
        case unchecked(String)
    }

    /// Whether Icecast may run with icecast.xml (0.15.1). An icecast.xml without the marker
    /// is the user's own and isn't rewritten, so one from before 0.15.0 can still listen on
    /// the network, beside the relay (a specific address) or instead of it (every address,
    /// which takes port 8000 from it): either way, with none of the relay's limits. The
    /// bridge doesn't change the file; it says what to change.
    static func check() -> Verdict {
        do {
            // The user's own may be a link (to their dotfiles, say): what it reads is what's checked and run.
            return check(try PrivateFile.contents(Paths.icecastConfig, followingLinks: true))
        } catch {
            return .unchecked("icecast.xml can't be read (\(error)): fix that, or delete icecast.xml and the bridge writes its own")
        }
    }

    /// The listeners as Icecast 2.4's cfgfile.c reads them: each `<listen-socket>` (here,
    /// anywhere in the file; Icecast reads those under `<icecast>`), and, when `<icecast>`
    /// has none, the old root-level `<port>` and `<bind-address>`. No
    /// `<bind-address>` is every address. A `<shoutcast-mount>` in a listen-socket opens
    /// port + 1 on the same address, so it's covered by the same check. A bind-address
    /// passes only as a literal 127.x.x.x or ::1, with nothing but text in the element: a
    /// hostname, or an entity or element Icecast would read differently, doesn't.
    /// Only UTF-8 is checked (with no NUL bytes, which libxml2 would take for UTF-16 or
    /// UCS-4, and no other encoding declared), so the text checked here is the text
    /// Icecast reads.
    static func check(_ xml: Data) -> Verdict {
        let fix = "or delete icecast.xml and the bridge writes its own"
        guard let text = String(data: xml, encoding: .utf8), !xml.contains(0), declaresUTF8(text) else {
            return .unchecked("icecast.xml isn't UTF-8, so the bridge can't check where Icecast listens: save it as UTF-8, \(fix)")
        }
        // Entities could make a bind-address read differently here and in Icecast.
        guard !text.contains("<!DOCTYPE") else {
            return .unchecked("icecast.xml has a DOCTYPE, so the bridge can't check where Icecast listens: take it out, \(fix)")
        }
        guard let document = try? XMLDocument(data: xml, options: []), document.dtd == nil,
              let root = document.rootElement(), root.localName == "icecast"
        else { return .unchecked("icecast.xml isn't an Icecast config the bridge can read: fix it, \(fix)") }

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
        guard let first = problems.first else { return .loopbackOnly(xml) }
        return .exposed("\(first): give it <bind-address>127.0.0.1</bind-address> (the network gets the stream through the bridge), \(fix)")
    }

    /// Whether the XML declaration, if there is one, names no encoding or UTF-8.
    private static func declaresUTF8(_ text: String) -> Bool {
        let start = text.drop { $0 == "\u{FEFF}" }
        guard start.hasPrefix("<?xml"), let end = start.range(of: "?>") else { return true }
        let declaration = String(start[..<end.lowerBound])
        guard let pattern = try? NSRegularExpression(pattern: #"encoding\s*=\s*["']([^"']*)["']"#) else { return false }
        let range = NSRange(declaration.startIndex..., in: declaration)
        guard let match = pattern.firstMatch(in: declaration, range: range) else {
            return !declaration.contains("encoding")
        }
        let name = (declaration as NSString).substring(with: match.range(at: 1)).lowercased()
        return name == "utf-8" || name == "utf8"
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
