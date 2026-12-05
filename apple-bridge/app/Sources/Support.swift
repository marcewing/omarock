import CryptoKit
import Foundation
import Security
import SystemConfiguration

/// ~/Library/Application Support/omarock-bridge: config, secrets and logs. Never in the repo.
/// $OMAROCK_BRIDGE_SUPPORT points a test copy (`--setup`) somewhere else.
enum Paths {
    static let support: URL = {
        if let dir = ProcessInfo.processInfo.environment["OMAROCK_BRIDGE_SUPPORT"], !dir.isEmpty {
            return URL(fileURLWithPath: dir, isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/omarock-bridge")
    }()
    static let config = support.appendingPathComponent("config.json")
    static let token = support.appendingPathComponent("token")
    static let icecastConfig = support.appendingPathComponent("icecast.xml")
    /// Icecast's web root: empty, so it serves no pages.
    static let icecastWeb = support.appendingPathComponent("icecast-web")
    /// The Icecast this bridge started: its pid and start time (Icecast.launched).
    static let icecastLaunch = support.appendingPathComponent("icecast.launch")
    static let sourcePassword = support.appendingPathComponent("source.password")
    static let adminPassword = support.appendingPathComponent("admin.password")
    static let relayPassword = support.appendingPathComponent("relay.password")
    static let logs = support.appendingPathComponent("log")
    /// The control socket: the API for this Mac account's processes, without the token
    /// (apple-bridge/API.md, Transport).
    static let controlSocket = support.appendingPathComponent("api.sock")

    /// Makes the support folder, or makes it private (700) if it's there: it holds the
    /// secrets and the control socket. Only a folder of this account's, not a link to one
    /// (0.16.0): it's made private through the folder it checked.
    static func makeSupportPrivate() throws {
        try FileManager.default.createDirectory(at: support.deletingLastPathComponent(), withIntermediateDirectories: true)
        let fd = try openFolder(support)
        defer { close(fd) }
        guard fchmod(fd, 0o700) == 0 else {
            throw BridgeError("cannot make \(support.path) private: \(String(cString: strerror(errno)))")
        }
    }

    /// Makes a folder in the support folder, unless there's one: only a folder of this
    /// account's, not a link to one, is used (0.16.0).
    static func makeFolder(_ url: URL) throws {
        close(try openFolder(url))
    }

    private static func openFolder(_ url: URL) throws -> Int32 {
        if mkdir(url.path, 0o700) != 0, errno != EEXIST {
            throw BridgeError("cannot make \(url.path): \(String(cString: strerror(errno)))")
        }
        let fd = open(url.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        var info = stat()
        guard fd >= 0, fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFDIR, info.st_uid == getuid() else {
            if fd >= 0 { close(fd) }
            throw BridgeError("\(url.path) isn't a folder of this account's (a link, say); leaving it alone")
        }
        return fd
    }
}

/// The bridge's files (0.16.0): each is checked and then read or written through the one
/// descriptor that was checked, never through a link, and only if it's a regular file of
/// this account's with no other name. A file swapped in after the check is left alone.
enum PrivateFile {
    /// `url` opened read-write, or created (600) if nothing is there.
    static func open(_ url: URL) throws -> (fd: Int32, created: Bool) {
        var created = false
        var fd = Darwin.open(url.path, O_RDWR | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        if fd < 0, errno == ENOENT {
            fd = Darwin.open(url.path, O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0o600)
            created = fd >= 0
        }
        guard fd >= 0 else { throw BridgeError(reason(errno)) }
        try checked(fd, url, own: true)
        return (fd, created)
    }

    /// What `url` holds: a regular file's bytes, read through one descriptor. `link`: a
    /// link is followed, and the file needn't be this account's (the user's icecast.xml).
    static func contents(_ url: URL, followingLinks link: Bool = false) throws -> Data {
        let fd = Darwin.open(url.path, O_RDONLY | O_NONBLOCK | O_CLOEXEC | (link ? 0 : O_NOFOLLOW))
        guard fd >= 0 else { throw BridgeError(reason(errno)) }
        defer { close(fd) }
        try checked(fd, url, own: !link)
        return try read(fd)
    }

    /// Everything in `fd`, from the start.
    static func read(_ fd: Int32) throws -> Data {
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 65536)
        while true {
            let n = pread(fd, &buffer, buffer.count, off_t(data.count))
            if n < 0, errno == EINTR { continue }
            guard n >= 0 else { throw BridgeError(reason(errno)) }
            guard n > 0 else { return data }
            data.append(contentsOf: buffer[0..<n])
            guard data.count <= 1 << 20 else { throw BridgeError("it's over 1 MB") }
        }
    }

    /// Replaces what `fd` holds with `data`, in the file that was checked.
    static func replace(_ fd: Int32, with data: Data) throws {
        guard ftruncate(fd, 0) == 0, write(fd, data, at: 0), fchmod(fd, 0o600) == 0, fsync(fd) == 0 else {
            throw BridgeError(reason(errno))
        }
    }

    /// Writes `data` to `url` as a new file that replaces whatever name is there (a link
    /// itself, never what it points to), so a reader sees the old file or the new.
    static func replaceAtomically(_ url: URL, with data: Data) throws {
        var template = Array("\(url.path).XXXXXX".utf8CString)
        let fd = mkstemp(&template)
        guard fd >= 0 else { throw BridgeError("cannot write \(url.path): \(reason(errno))") }
        let temp = String(cString: template)
        let written = write(fd, data, at: 0) && fsync(fd) == 0
        close(fd)
        guard written, rename(temp, url.path) == 0 else {
            let why = reason(errno)
            unlink(temp)
            throw BridgeError("cannot write \(url.path): \(why)")
        }
    }

    /// A copy of `data` that no name leads to: a file in `folder` (600), unlinked at once,
    /// at its start, for a child's stdin.
    static func unlinkedCopy(_ data: Data, in folder: URL) throws -> Int32 {
        var template = Array(folder.appendingPathComponent(".copy.XXXXXX").path.utf8CString)
        let fd = mkstemp(&template)
        guard fd >= 0 else { throw BridgeError("cannot make a copy in \(folder.path): \(reason(errno))") }
        unlink(String(cString: template))
        guard write(fd, data, at: 0), fsync(fd) == 0, lseek(fd, 0, SEEK_SET) == 0 else {
            let why = reason(errno)
            close(fd)
            throw BridgeError("cannot make a copy in \(folder.path): \(why)")
        }
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        return fd
    }

    /// Appends to `url`, created (600) if nothing is there: for logs. One that's grown past
    /// Log.limit is first renamed NAME.old, replacing the one before (0.17.0).
    static func appending(_ url: URL) throws -> FileHandle {
        let fd = Darwin.open(url.path, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw BridgeError(reason(errno)) }
        try checked(fd, url, own: true)
        var info = stat()
        if fstat(fd, &info) == 0, info.st_size > Log.limit {
            close(fd)
            guard rename(url.path, url.path + ".old") == 0 else { throw BridgeError(reason(errno)) }
            return try appending(url)
        }
        return FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    }

    /// Throws (closing `fd`) unless it's a regular file, of this account's and with one
    /// name if `own`; then makes it blocking again.
    private static func checked(_ fd: Int32, _ url: URL, own: Bool) throws {
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              !own || (info.st_uid == getuid() && info.st_nlink == 1)
        else {
            close(fd)
            throw BridgeError(own ? "\(url.lastPathComponent) isn't a file of this account's alone; leaving it alone"
                                  : "\(url.lastPathComponent) isn't a regular file")
        }
        _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) & ~O_NONBLOCK)
    }

    private static func write(_ fd: Int32, _ data: Data, at offset: Int) -> Bool {
        data.withUnsafeBytes { raw in
            var at = 0
            while at < raw.count {
                let n = pwrite(fd, raw.baseAddress! + at, raw.count - at, off_t(offset + at))
                if n < 0, errno == EINTR { continue }
                guard n > 0 else { return false }
                at += n
            }
            return true
        }
    }

    private static func reason(_ code: Int32) -> String {
        code == ELOOP ? "it's a link" : String(cString: strerror(code))
    }
}

/// config.json. Every field is optional.
struct Config: Decodable {
    /// Tap this pid instead of the bridge's own playback (testing).
    var tapPid: Int32?
    /// Tap this app instead of the bridge's own playback (testing).
    var tapBundle: String?
    /// The one address the API and Icecast listen on (with loopback); nil: every address.
    var listenHost: String?
    var port: UInt16 = 8710
    /// The stream URL /health hands out to token holders; nil: built from the request's Host.
    var streamURL: String?
    var icecast = Config.homebrew("icecast")
    /// Run as a launch agent: started at login, restarted after a crash.
    var startAtLogin = true

    enum CodingKeys: String, CodingKey {
        case tapPid, tapBundle, listenHost, port, streamURL, icecast, startAtLogin
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        tapPid = try c.decodeIfPresent(Int32.self, forKey: .tapPid)
        tapBundle = try c.decodeIfPresent(String.self, forKey: .tapBundle)
        listenHost = try c.decodeIfPresent(String.self, forKey: .listenHost)
        port = try c.decodeIfPresent(UInt16.self, forKey: .port) ?? port
        streamURL = try c.decodeIfPresent(String.self, forKey: .streamURL)
        icecast = try c.decodeIfPresent(String.self, forKey: .icecast) ?? icecast
        startAtLogin = try c.decodeIfPresent(Bool.self, forKey: .startAtLogin) ?? startAtLogin
    }

    static func load() throws -> Config {
        // No file: the defaults. One that can't be read isn't the same: it may set listenHost.
        let data: Data
        do {
            data = try Data(contentsOf: Paths.config)
        } catch CocoaError.fileReadNoSuchFile {
            return Config()
        }
        return try JSONDecoder().decode(Config.self, from: data)
    }

    /// A Homebrew tool, on Apple silicon (/opt/homebrew) or Intel (/usr/local). launchd's
    /// PATH has neither, so look in both.
    static func homebrew(_ tool: String) -> String {
        let candidates = ["/opt/homebrew/bin/\(tool)", "/usr/local/bin/\(tool)"]
        return candidates.first { FileManager.default.isExecutableFile(atPath: $0) } ?? candidates[0]
    }
}

/// The Mac's names on the network.
enum LocalName {
    /// Its Bonjour host name ("my-mac.local"), from the computer's Local Hostname.
    static func bonjour() -> String? {
        guard let name = SCDynamicStoreCopyLocalHostName(nil) as String?, !name.isEmpty else { return nil }
        return name + ".local"
    }
}

enum Secrets {
    /// The API bearer token, created (32 random bytes, hex, mode 600) on first launch.
    static func token() throws -> String {
        try secret(Paths.token, bytes: 32)
    }

    /// Icecast's passwords, created (16 random bytes, hex, mode 600) on first launch.
    static func sourcePassword() throws -> String { try secret(Paths.sourcePassword, bytes: 16) }
    static func adminPassword() throws -> String { try secret(Paths.adminPassword, bytes: 16) }
    static func relayPassword() throws -> String { try secret(Paths.relayPassword, bytes: 16) }

    /// The stream's Icecast mount, /omarock-SECRET.ogg: SECRET is the first 32 hex digits of
    /// HMAC-SHA256(token, "stream"), so only token holders can find it (apple-bridge/API.md).
    static func streamMount() throws -> String {
        let mac = HMAC<SHA256>.authenticationCode(for: Data("stream".utf8), using: SymmetricKey(data: Data(try token().utf8)))
        return "/omarock-" + mac.map { String(format: "%02x", $0) }.joined().prefix(32) + ".ogg"
    }

    /// The secret in `url`, or a new one if it's missing or empty, written to the file that
    /// was found empty (0.16.0). One that can't be read is an error: it isn't replaced.
    private static func secret(_ url: URL, bytes count: Int) throws -> String {
        let fd: Int32
        do {
            fd = try PrivateFile.open(url).fd
        } catch {
            throw BridgeError("cannot read \(url.path): \(error)")
        }
        defer { close(fd) }
        let existing = String(decoding: try PrivateFile.read(fd), as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        if !existing.isEmpty { return existing }
        var bytes = [UInt8](repeating: 0, count: count)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            throw BridgeError("could not generate \(url.lastPathComponent)")
        }
        let secret = bytes.map { String(format: "%02x", $0) }.joined()
        try PrivateFile.replace(fd, with: Data((secret + "\n").utf8))
        Log.info("created \(url.path)")
        return secret
    }
}

struct BridgeError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

/// Appends to log/bridge.log (and stderr, for running from a shell). Past `limit` it starts
/// again, keeping the one before as bridge.log.old (0.17.0).
enum Log {
    /// The size at which the bridge's logs (bridge.log, encoder.log, icecast.stdout) start again.
    static let limit = 10 << 20
    private static let queue = DispatchQueue(label: "omarock-bridge.log")
    /// On `queue`: the file, and how big it is.
    private nonisolated(unsafe) static var handle: FileHandle?
    private nonisolated(unsafe) static var size = 0
    private nonisolated(unsafe) static var opened = false
    private static let formatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
        return f
    }()

    static func info(_ message: String) { write("info", message) }
    static func error(_ message: String) { write("error", message) }

    /// Waits for the lines written so far to reach the file. main.swift calls it at exit,
    /// which would otherwise drop the last ones (a handover's, say).
    static func flush() { queue.sync {} }

    private static func write(_ level: String, _ message: String) {
        let line = Data("\(formatter.string(from: Date())) \(level) \(message)\n".utf8)
        queue.async {
            if !opened || size > limit { open() }
            handle?.write(line)
            size += line.count
            FileHandle.standardError.write(line)
        }
    }

    /// On `queue`: at the first line, and past `limit`. One that can't be opened isn't tried
    /// again for every line.
    private static func open() {
        opened = true
        try? Paths.makeFolder(Paths.logs)
        handle = try? PrivateFile.appending(Paths.logs.appendingPathComponent("bridge.log"))
        size = Int((try? handle?.seekToEnd()) ?? 0)
    }
}

/// Restarts of a child that keeps failing (0.17.0): the first after 1 s, then twice as long
/// each time, up to 5 min; after `limit` failures in a row, none until `reset` (an explicit
/// retry, or a new bridge). A run of a minute or more starts the count again. A failure
/// like the one before isn't logged again: the line that gives up has the count.
struct Backoff {
    static let limit = 12
    static let longest: TimeInterval = 300
    static let stable: TimeInterval = 60
    /// For the log: "icecast", "encoder".
    let name: String
    private(set) var failures = 0
    private var since: Date?
    private var last: String?

    init(_ name: String) { self.name = name }

    /// It started (now).
    mutating func started(at now: Date = Date()) { since = now }

    /// Counts a failure, `why` for the log; the seconds to wait before trying again, or nil:
    /// give up.
    mutating func failed(_ why: String, at now: Date = Date()) -> TimeInterval? {
        if let since, now.timeIntervalSince(since) >= Self.stable { reset() }
        since = nil
        failures += 1
        guard failures < Self.limit else {
            Log.error("\(name): \(why); that's \(failures) failures in a row, so the bridge stopped trying. Fix that, then restart the bridge (or POST /v1/stream/retry)")
            return nil
        }
        let delay = min(Self.longest, pow(2, Double(failures - 1)))
        if why != last {
            Log.error("\(name): \(why); trying again in \(Int(delay)) s, and if it keeps failing, twice as long each time (5 min at most)")
        }
        last = why
        return delay
    }

    mutating func reset() {
        failures = 0
        since = nil
        last = nil
    }
}
