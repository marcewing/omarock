import AppKit
import ProcessTap

/// The sound path: tap → PCMWriter → pipe → `OmarockBridge --encode` (libFLAC, Ogg FLAC;
/// see FlacEncoder), which is Icecast's source for the stream's mount (Secrets.streamMount).
///
/// The pipe outlives the encoder: we keep its read end open too, so when the encoder exits
/// the writer just blocks (the tap side drops audio) instead of failing with EPIPE, and the
/// restarted encoder reads from the same pipe. (Not Foundation's Pipe: Process closes the
/// parent's copy of a Pipe it hands to a child.) Icecast is started as our child, and
/// nothing is sent to anything else on 127.0.0.1:8000 (Icecast).
final class StreamService {
    private let config: Config
    private let sampleRate: Double
    private let pipeRead: Int32
    private let pipeWrite: Int32
    private let writer: PCMWriter
    private let supervisor: TapSupervisor
    /// `OmarockBridge --encode`.
    private var encoder: Process?
    private var icecast: Process?
    private var stopping = false
    private let mount: String

    init(config: Config) throws {
        self.config = config
        mount = try Secrets.streamMount()
        sampleRate = try CoreAudio.nominalSampleRate(CoreAudio.defaultOutputDevice())
        var fds: [Int32] = [0, 0]
        guard Darwin.pipe(&fds) == 0 else { throw BridgeError("pipe() failed: \(String(cString: strerror(errno)))") }
        pipeRead = fds[0]
        pipeWrite = fds[1]
        // Only children we hand a dup of the read end to should inherit the pipe.
        _ = fcntl(pipeRead, F_SETFD, FD_CLOEXEC)
        _ = fcntl(pipeWrite, F_SETFD, FD_CLOEXEC)
        writer = PCMWriter(fd: pipeWrite, sampleRate: sampleRate)

        let target: TapTarget
        if let pid = config.tapPid {
            target = .pid(pid)
        } else if let bundle = config.tapBundle {
            target = .bundleID(bundle)
        } else {
            // The bridge's own playback. MusicKit renders it in MediaPlayer's
            // RemotePlayerService, an XPC service responsible to the bridge, so tap the
            // bridge and everything it is responsible for, and nothing else.
            target = .responsibleTo(getpid())
        }
        supervisor = TapSupervisor(target: target, writer: writer)
    }

    var capturing: Bool { supervisor.state.capturing }

    /// Waits until a helper of the bridge (the process that actually renders MusicKit's
    /// audio) is tapped, and so muted on the Mac. Call before starting playback.
    @MainActor
    func waitUntilPlaybackIsTapped(timeout: TimeInterval = 3) async -> Bool {
        if config.tapPid != nil || config.tapBundle != nil { return supervisor.state.capturing }
        let me = getpid()
        let deadline = Date().addingTimeInterval(timeout)
        supervisor.refreshNow()
        while Date() < deadline {
            let state = supervisor.state
            if state.capturing, state.pids.contains(where: { $0 != me }) { return true }
            try? await Task.sleep(nanoseconds: 20_000_000)
        }
        return false
    }
    var encoderRunning: Bool { encoder?.isRunning ?? false }

    /// Seconds from a status's position to that audio reaching Icecast. The encoder holds it
    /// about half a FLAC frame plus 12 ms (the tap's and the PCMWriter's buffers, the write);
    /// but MusicKit's position is what the output device is playing, which the tap gets that
    /// device's output latency early. On built-in speakers that's the encoder's ~0.022 s less
    /// their 0.028 s, and the stream measured 0.006 s ahead of the position (0.8.1).
    var delay: Double {
        let latency = (try? CoreAudio.outputLatency(CoreAudio.defaultPlaybackDevice())) ?? 0
        return Double(FlacEncoder.blockSize) / 2 / sampleRate + 0.012 - latency
    }

    func start() {
        Log.info("stream: s16le \(Int(sampleRate)) Hz stereo, tapping \(supervisor.target)")
        writer.onOverflow = { frames in Log.error("stream: encoder fell behind, dropped \(frames) frames") }
        writer.onClosed = { err in Log.error("stream: pipe write failed: \(String(cString: strerror(err)))") }
        supervisor.onEvent = { event in
            switch event {
            case .status(let message):
                Log.info("tap: \(message)")
            case .targetExited:
                Log.info("tap: target exited; streaming silence")
            case .rateMismatch(let rate):
                // The output device changed rate under us. Restarting is the simple way
                // to rebuild the writer and encoder at the new rate.
                DispatchQueue.main.async {
                    (NSApp.delegate as? AppDelegate)?.restart(because: "the output rate is now \(Int(rate)) Hz")
                }
            }
        }
        ensureIcecast { [self] in streamOn() }
    }

    private var tapping = false

    /// The encoder, then the tap, once Icecast is the bridge's. Again after a retry.
    private func streamOn() {
        startEncoder()
        guard !tapping else { return }
        tapping = true
        writer.start()
        supervisor.start()
    }

    /// POST /v1/stream/retry (0.17.0): Icecast and the encoder start counting failures
    /// again, and either that gave up (`failed`) is tried again now.
    func retry() {
        guard !stopping else { return }
        icecastBackoff.reset()
        encoderBackoff.reset()
        icecastPause = .now()
        guard icecastState == "failed" || encoderState == "failed" else { return }
        Log.info("stream: trying again (retry)")
        if icecastState == "failed" { icecastState = "starting" }
        if encoderState == "failed" { encoderState = "waiting" }
        ensureIcecast { [self] in streamOn() }
    }

    func stop() {
        stopping = true
        supervisor.stop()
        encoder?.terminate()
        icecast?.terminate()
    }

    // MARK: Icecast

    /// For /v1/health: `running` (the Icecast the bridge started took the last connection),
    /// `starting`, `taken` (something else answers on 127.0.0.1:8000 and gets nothing; from
    /// 0.16.0 that includes an Icecast of this account the bridge didn't start; see
    /// Icecast), `exposed` (icecast.xml, the user's own, listens beyond loopback, so Icecast
    /// isn't run; from 0.15.1), `unchecked` (the bridge couldn't tell where Icecast would
    /// listen: icecast.xml can't be read or checked, or a running Icecast's sockets couldn't
    /// be listed; so it isn't run either; from 0.15.2), `restarting` (it exited, or couldn't
    /// be started, and is tried again after a pause; 0.17.0) or `failed` (from 0.17.0, it
    /// failed `Backoff.limit` times in a row, and the bridge stopped trying until a retry;
    /// before, it couldn't be started). Only a check that completed and found loopback
    /// alone lets Icecast run, or be used.
    private(set) var icecastState = "starting"
    private var icecastBackoff = Backoff("icecast")
    /// Not started again before this, after a failure.
    private var icecastPause = DispatchTime.now()
    /// Why Icecast isn't run, as last logged.
    private var exposure: String?
    private var held: Bool { icecastState == "exposed" || icecastState == "unchecked" }
    /// icecast.xml's date when an Icecast run with it listened beyond loopback: it isn't
    /// started again until the file changes.
    private var exposedConfig: Date?

    /// Makes sure the bridge's own Icecast is the one on 127.0.0.1:8000, then `next`: starts
    /// one if the port is free, and while anything else answers, waits (checking every 5 s)
    /// rather than start a second one beside it. From 0.16.0 it doesn't adopt an Icecast it
    /// didn't start, nor stop one: an earlier bridge's (Icecast.launched) is restarted, so
    /// it runs with icecast.xml as it is now, checked; anyone else's is left running.
    private func ensureIcecast(then next: @escaping () -> Void) {
        let executable = config.icecast
        let child = icecast?.isRunning == true ? icecast?.processIdentifier : nil
        offMain({ () -> (Icecast.Holder, [UInt16]??) in
            // The one on the port is checked by Icecast.connect (unconfined); our own child,
            // wherever it listens, here. Each must be shown to listen on loopback alone.
            (Icecast.holder(executable: executable, caller: "ensureIcecast"),
             child.map { Icecast.exposedPorts(pid: $0, caller: "ensureIcecast, our child") })
        }) { [self] holder, childPorts in
            guard !stopping else { return }
            if let child, let ports = childPorts, ports != [], icecast?.processIdentifier == child, icecast?.isRunning == true {
                icecastIsUnconfined(pid: child, ports: ports)
                DispatchQueue.main.asyncAfter(deadline: .now() + 5) { self.ensureIcecast(then: next) }
                return
            }
            switch holder {
            case .unconfined(let pid, let ports):
                icecastIsUnconfined(pid: pid, ports: ports)
                DispatchQueue.main.asyncAfter(deadline: .now() + 5) { self.ensureIcecast(then: next) }
            case .ours(let pid) where pid != icecast?.processIdentifier:
                // One that outlived its bridge (a crash, say).
                Log.info("icecast: pid \(pid), started by an earlier bridge, is still running; restarting it")
                stopIcecast(pid) { [self] in
                    launchIcecast()
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.ensureIcecast(then: next) }
                }
            case .ours(let pid) where isStale(pid):
                Log.info("icecast: pid \(pid) started before icecast.xml last changed; restarting it")
                stopIcecast(pid) { [self] in
                    launchIcecast()
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.ensureIcecast(then: next) }
                }
            case .ours:
                icecastIsOurs()
                next()
            case .free:
                launchIcecast()
                // Given up on: nothing more until a retry.
                if icecastState == "failed" {
                    if encoderState == "restarting" { encoderState = "waiting" }
                    return
                }
                // Give a fresh Icecast a moment to bind, then check it's the one answering;
                // after a failure, once the pause is over.
                let wait: TimeInterval = held ? 5 : max(1, secondsUntil(icecastPause))
                DispatchQueue.main.asyncAfter(deadline: .now() + wait) { self.ensureIcecast(then: next) }
            case .taken:
                icecastIsTaken()
                DispatchQueue.main.asyncAfter(deadline: .now() + 5) { self.ensureIcecast(then: next) }
            }
        }
    }

    private func icecastIsOurs() {
        if icecastState == "taken" { Log.info("icecast: 127.0.0.1:8000 is the bridge's Icecast again") }
        if held { Log.info("icecast: the bridge's Icecast listens on loopback only; using it") }
        icecastState = "running"
    }

    private func icecastIsTaken() {
        if icecastState != "taken" {
            Log.error("icecast: \(Icecast.NotOurs()); checking again every 5 s. If it's an Icecast of yours (brew services, say), stop it: the bridge runs its own")
        }
        icecastState = "taken"
    }

    /// Stops Icecast `pid` (the bridge's: connect and our child's listing check no other),
    /// which listens on `ports` beyond loopback, and keeps it stopped until icecast.xml
    /// changes; or, `ports` nil, whose sockets couldn't be listed, and tries again in 5 s.
    private func icecastIsUnconfined(pid: pid_t, ports: [UInt16]?) {
        let message: String
        if let ports {
            exposedConfig = configDate() ?? .distantPast
            icecastState = "exposed"
            message = "icecast: pid \(pid) listens on port \(ports.map(String.init).joined(separator: ", ")) beyond the Mac itself, as its config says; stopped it. Give each listen-socket <bind-address>127.0.0.1</bind-address> (the network gets the stream through the bridge), or delete icecast.xml and the bridge writes its own"
        } else {
            icecastState = "unchecked"
            message = "icecast: couldn't list what pid \(pid) listens on, so it isn't used; stopped it, trying again in 5 s"
        }
        if exposure != message { Log.error(message) }
        exposure = message
        stopIcecast(pid) {}
    }

    /// Stops `pid` if it's the Icecast the bridge started (Icecast.stop: this bridge's
    /// child, or the one an earlier bridge recorded), then `next` once it's gone. The child
    /// is let go first, so its termination handler doesn't start another.
    private func stopIcecast(_ pid: pid_t, then next: @escaping () -> Void) {
        if let child = icecast, child.processIdentifier == pid {
            icecast = nil
            if child.isRunning { child.terminate() }
        } else if !Icecast.stop(pid, executable: config.icecast) {
            return next()
        }
        waitForExit(pid, then: next)
    }

    /// The bytes Icecast may run with: those of icecast.xml that IcecastConfig.check found
    /// listening on loopback only, unless an Icecast run with this version of it was found
    /// listening beyond. A deleted icecast.xml is written again first.
    private func configAllowsIcecast() -> Data? {
        if let exposed = exposedConfig, exposed == configDate() ?? .distantPast { return nil }
        exposedConfig = nil
        let verdict: IcecastConfig.Verdict
        do {
            verdict = try IcecastConfig.prepare(listenHost: config.listenHost, icecast: config.icecast)
        } catch {
            verdict = .unchecked("icecast.xml can't be written: \(error)")
        }
        switch verdict {
        case .loopbackOnly(let bytes):
            if held {
                Log.info("icecast: icecast.xml listens on loopback only now; starting Icecast")
                icecastState = "starting"
            }
            exposure = nil
            return bytes
        case .exposed(let problem), .unchecked(let problem):
            icecastState = verdict == .exposed(problem) ? "exposed" : "unchecked"
            if exposure != problem { Log.error("icecast: not started: \(problem)") }
            exposure = problem
            return nil
        }
    }

    private func configDate() -> Date? {
        (try? FileManager.default.attributesOfItem(atPath: Paths.icecastConfig.path))?[.modificationDate] as? Date
    }

    /// Starts Icecast, unless it runs, was given up on, or is in a pause after a failure.
    private func launchIcecast() {
        guard !stopping, icecast?.isRunning != true, icecastState != "failed", DispatchTime.now() >= icecastPause,
              let checked = configAllowsIcecast() else { return }
        do {
            let process = try Icecast.launch(executable: config.icecast, config: checked, output: logFile("icecast.stdout")) { [weak self] p in
                DispatchQueue.main.async {
                    // Only the child the bridge still runs: not one it stopped itself.
                    guard let self, p === self.icecast, !self.stopping, !self.held else { return }
                    self.icecast = nil
                    if self.icecastFailed("exited with status \(p.terminationStatus) (see icecast.stdout and error.log)") {
                        DispatchQueue.main.asyncAfter(deadline: self.icecastPause) { self.launchIcecast() }
                    }
                }
            }
            icecast = process
            icecastBackoff.started()
            Log.info("icecast: started, pid \(process.processIdentifier)")
        } catch {
            // ensureIcecast tries again after the pause.
            icecastFailed("cannot start \(config.icecast): \(error)")
        }
    }

    /// Counts a failure of Icecast's: a pause before it's started again (true), or, after
    /// too many in a row, `failed` (false).
    @discardableResult
    private func icecastFailed(_ why: String) -> Bool {
        guard let delay = icecastBackoff.failed(why) else {
            icecastState = "failed"
            return false
        }
        icecastState = "restarting"
        icecastPause = .now() + delay
        return true
    }

    private func secondsUntil(_ time: DispatchTime) -> TimeInterval {
        let now = DispatchTime.now()
        return time > now ? Double(time.uptimeNanoseconds - now.uptimeNanoseconds) / 1e9 : 0
    }

    /// Whether Icecast `pid` started before icecast.xml's last change, and so runs on an older one.
    /// Either date unknown: stale, so it's restarted rather than trusted (0.15.2).
    private func isStale(_ pid: pid_t) -> Bool {
        guard let written = configDate() else { return true }
        var info = proc_bsdinfo()
        let size = Int32(MemoryLayout<proc_bsdinfo>.size)
        guard proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size else { return true }
        let started = Date(timeIntervalSince1970: TimeInterval(info.pbi_start_tvsec) + TimeInterval(info.pbi_start_tvusec) / 1e6)
        return started < written
    }

    private func waitForExit(_ pid: pid_t, tries: Int = 50, then next: @escaping () -> Void) {
        guard kill(pid, 0) == 0, tries > 0 else { return next() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { self.waitForExit(pid, tries: tries - 1, then: next) }
    }

    /// An admin page from our Icecast (Icecast.admin), or nil: not 200, or not our Icecast.
    func icecastAdmin(_ path: String, caller: String) async -> String? {
        let executable = config.icecast
        return await withCheckedContinuation { continuation in
            offMain({ Result { try Icecast.admin(path, executable: executable, caller: caller) } }) { [self] result in
                switch result {
                case .success(let (status, body)):
                    icecastIsOurs()
                    continuation.resume(returning: status == 200 ? body : nil)
                case .failure(let error):
                    if error is Icecast.NotOurs { icecastIsTaken() }
                    continuation.resume(returning: nil)
                }
            }
        }
    }

    /// Listeners on the stream's mount, or nil if unknown (our Icecast isn't running, or
    /// didn't answer). The mount is hidden (and Icecast serves no status pages); /admin/stats
    /// (admin password) still reports them. For ListenerWatch and /v1/health.
    func listeners() async -> Int? {
        guard icecastState == "running", let xml = await icecastAdmin("/admin/stats", caller: "listener count") else { return nil }
        // <source mount="/omarock-SECRET.ogg">…<listeners>N</listeners>…</source>
        guard let source = xml.range(of: "<source mount=\"\(mount)\">") else { return 0 }  // no source: nobody hears it
        let rest = xml[source.upperBound...]
        let end = rest.range(of: "</source>")?.lowerBound ?? rest.endIndex
        let body = rest[..<end]
        guard let open = body.range(of: "<listeners>"), let close = body.range(of: "</listeners>", range: open.upperBound..<body.endIndex)
        else { return nil }
        return Int(body[open.upperBound..<close.lowerBound])
    }

    /// Runs `work` off the main thread (it blocks on sockets), then `done` with its result on it.
    private func offMain<T>(_ work: @escaping () -> T, then done: @escaping (T) -> Void) {
        DispatchQueue.global(qos: .utility).async {
            let result = work()
            DispatchQueue.main.async { done(result) }
        }
    }

    // MARK: Encoder

    /// For /v1/health (0.17.0): `waiting` (for the bridge's Icecast), `running`,
    /// `restarting` (it exited, or couldn't be started, and is tried again after a pause) or
    /// `failed` (`Backoff.limit` failures in a row: the bridge stopped trying until a retry).
    private(set) var encoderState = "waiting"
    private var encoderBackoff = Backoff("encoder")

    private func startEncoder() {
        guard !stopping, encoder?.isRunning != true, encoderState != "failed" else { return }
        let process = Process()
        process.executableURL = Bundle.main.executableURL
        // No mount argument: the encoder works out the stream's mount itself, so its
        // secret isn't on a command line that `ps` shows.
        process.arguments = ["--encode", String(Int(sampleRate))]
        // Each encoder gets its own copy of the read end; Process may close it after launch.
        process.standardInput = FileHandle(fileDescriptor: dup(pipeRead), closeOnDealloc: true)
        process.standardOutput = logFile("encoder.log")
        process.standardError = logFile("encoder.log")
        process.terminationHandler = { [weak self] p in
            DispatchQueue.main.async {
                guard let self, !self.stopping else { return }
                // A new connection needs the stream's headers again, so a new encoder.
                let why: String
                if p.terminationReason == .exit, p.terminationStatus == Icecast.notOursStatus {
                    self.icecastIsTaken()
                    why = "127.0.0.1:8000 isn't the bridge's Icecast"
                } else if p.terminationReason == .exit, p.terminationStatus == Icecast.unconfinedStatus {
                    // ensureIcecast finds it too, and says why.
                    why = "the bridge's Icecast isn't shown to listen on loopback only"
                } else {
                    why = "exited (\(p.terminationReason == .exit ? "status" : "signal") \(p.terminationStatus), see encoder.log)"
                }
                self.encoderFailed(why)
            }
        }
        do {
            try process.run()
            encoder = process
            encoderBackoff.started()
            encoderState = "running"
            Log.info("encoder: pid \(process.processIdentifier), \(FlacEncoder.blockSize)-sample frames")
        } catch {
            encoderFailed("cannot start: \(error)")
        }
    }

    /// Counts a failure of the encoder's, and starts it again after a pause, unless that
    /// was too many in a row (`failed`). If Icecast is what went away (say, one started by
    /// hand before the bridge), the bridge's runs before the encoder reconnects; if
    /// something else took the port, it waits.
    private func encoderFailed(_ why: String) {
        guard let delay = encoderBackoff.failed(why) else {
            encoderState = "failed"
            return
        }
        encoderState = "restarting"
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { self.ensureIcecast { self.startEncoder() } }
    }

    /// Past Log.limit, it starts again (0.17.0): at each start, so a restart loop can't fill the disk.
    private func logFile(_ name: String) -> FileHandle {
        (try? PrivateFile.appending(Paths.logs.appendingPathComponent(name))) ?? .nullDevice
    }
}
