import Foundation

/// artwork-cache (0.17.0): ArtworkServer's JPEGs, at a few sizes only and within a budget.
/// A request's w and h aren't under its key (k signs the item, not the size), so each is
/// rounded up to one of `sizes`: one artwork URL makes 25 files at most, whatever sizes are
/// asked for. The folder is kept to `budget` bytes, and a file unused for `maxAge` goes,
/// least recently used first: at start, and after writes (at most every 10 s).
final class ArtworkCache: @unchecked Sendable {
    /// omarock asks for 36, 44, 160 and 360 px, times the screen's scale.
    static let sizes = [64, 128, 256, 512, 1024]

    let folder: URL
    let budget: Int
    let maxAge: TimeInterval
    private let queue = DispatchQueue(label: "omarock-bridge.artwork-cache", qos: .utility)
    /// On `queue`.
    private var pruned = Date.distantPast

    init(folder: URL, budget: Int = 200 << 20, maxAge: TimeInterval = 30 * 86400) {
        self.folder = folder
        self.budget = budget
        self.maxAge = maxAge
        try? Paths.makeFolder(folder)
        queue.async { self.prune() }
    }

    /// For artwork `path` ({source}/{kind}/{id}) at a request's w and h (600 and w if
    /// absent, as before 0.17.0): the size rendered, and the file it's kept in.
    static func entry(_ path: String, w: String?, h: String?) -> (name: String, w: Int, h: Int) {
        let asked = Int(w ?? "") ?? 600
        let (w, h) = (snap(asked), snap(Int(h ?? "") ?? asked))
        let safe = path.map { $0.isLetter || $0.isNumber || $0 == "." ? String($0) : $0 == "/" ? "-" : "_" }.joined()
        return ("\(safe)-\(w)x\(h).jpg", w, h)
    }

    static func snap(_ n: Int) -> Int { sizes.first { $0 >= n } ?? sizes[sizes.count - 1] }

    /// The JPEG kept as `name`, marked as used now; not through a link: only what the
    /// bridge wrote there is served.
    func read(_ name: String) -> Data? {
        let file = folder.appendingPathComponent(name)
        guard let data = try? PrivateFile.contents(file) else { return nil }
        _ = utimensat(AT_FDCWD, file.path, nil, AT_SYMLINK_NOFOLLOW)
        return data
    }

    func write(_ data: Data, _ name: String) {
        try? PrivateFile.replaceAtomically(folder.appendingPathComponent(name), with: data)
        queue.async {
            if Date().timeIntervalSince(self.pruned) >= 10 { self.prune() }
        }
    }

    /// Waits for a prune that's queued, then prunes now (for tests).
    func pruneNow() { queue.sync { prune() } }

    /// Removes what's older than `maxAge`, then the least recently used until the rest
    /// fit in `budget`. On `queue`.
    private func prune() {
        pruned = Date()
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: folder.path) else { return }
        let oldest = Date().addingTimeInterval(-maxAge).timeIntervalSince1970
        var files: [(name: String, used: TimeInterval, size: Int)] = []
        for name in names {
            var info = stat()
            let path = folder.appendingPathComponent(name).path
            guard lstat(path, &info) == 0, info.st_mode & S_IFMT == S_IFREG else { continue }
            let used = TimeInterval(info.st_mtimespec.tv_sec)
            if used < oldest {
                unlink(path)
            } else {
                files.append((name, used, Int(info.st_size)))
            }
        }
        var total = files.reduce(0) { $0 + $1.size }
        for file in files.sorted(by: { $0.used < $1.used }) where total > budget {
            unlink(folder.appendingPathComponent(file.name).path)
            total -= file.size
        }
    }
}
