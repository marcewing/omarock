#!/usr/bin/env python3
"""Test omarock's audio bus on a throwaway PipeWire, never the real one.

    audio/test-bus.py

It starts its own pipewire and wireplumber: their own runtime, config and
state directories, a private D-Bus session, and WirePlumber's device monitors
off, so no sound card is opened. Its outputs are silent null sinks, the
speakers and headphones; silent players stand in for mpd and Soloist. With
the bus run as omarock-bus.service runs it (its own pipewire process with
omarock-bus.conf) and omarock-players.conf (PipeWire client config) from
this folder, it checks that:
- the players play into the bus, at full volume, and can't be moved off it;
  the bus's volume can be set (omarock's one volume);
- the bus's output is an ordinary stream, as a routing panel reads it (no
  node.dont-move, no target.object): it plays into the default output and
  follows it, can be moved to another, and WirePlumber keeps it there when
  the bus starts again; with its output gone, it falls back to the default;
- the bus isn't the desktop's default output, and never plays into itself;
- with the bus stopped, the players wait silently, and go back to it when it
  starts again; with no bus at all, they wait silently, never falling back;
- tools/install-audio installs the bus from a commit, refuses --output, and
  takes out an earlier version's pin and omarock-guard (only omarock's own).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEAKERS = "alsa_output.test-speakers"
HEADPHONES = "alsa_output.test-headphones"
PLAYERS = {"spotify": '{ node.name = "spotify" }', "mpd.omarock": '{ node.name = "mpd.omarock" }'}

if os.environ.get("OMAROCK_BUS_TEST") != "private":
    # Again, inside a private D-Bus session.
    os.execvp("dbus-run-session", ["dbus-run-session", "--", "env", "OMAROCK_BUS_TEST=private",
                                   sys.executable, "-I", __file__] + sys.argv[1:])

failures = []


def check(ok, message):
    print(("ok   " if ok else "FAIL ") + message, flush=True)
    if not ok: failures.append(message)


class Graph:
    """A private pipewire and wireplumber, with or without the bus."""

    def __init__(self, with_bus):
        self.work = Path(tempfile.mkdtemp(prefix="omarock-pw-"))
        run = self.work / "run"
        run.mkdir(mode=0o700)
        # A home of its own too: PipeWire also reads ~/.config/pipewire, and
        # other programs' drop-ins there (a silent output of their own, say)
        # mustn't change what this tests.
        (self.work / "home").mkdir()
        self.env = dict(os.environ, HOME=str(self.work / "home"), XDG_RUNTIME_DIR=str(run), XDG_CONFIG_HOME=str(self.work / "config"),
                        XDG_STATE_HOME=str(self.work / "state"), XDG_DATA_HOME=str(self.work / "data"),
                        GIO_USE_VFS="local", GVFS_DISABLE_FUSE="1")
        for key in ("PIPEWIRE_REMOTE", "PIPEWIRE_RUNTIME_DIR", "PULSE_SERVER", "PIPEWIRE_CONFIG_DIR"):
            self.env.pop(key, None)
        conf = self.work / "config"
        for d in ("pipewire/client.conf.d", "wireplumber/wireplumber.conf.d"):
            (conf / d).mkdir(parents=True)
        shutil.copy(HERE / "omarock-players.conf", conf / "pipewire/client.conf.d/50-omarock-players.conf")
        (conf / "wireplumber/wireplumber.conf.d/10-no-devices.conf").write_text(
            "wireplumber.profiles = { main = { monitor.alsa = disabled, monitor.alsa-midi = disabled,"
            " monitor.bluez = disabled, monitor.bluez-midi = disabled, monitor.v4l2 = disabled,"
            " monitor.libcamera = disabled } }\n")
        self.silence = self.work / "silence.wav"
        with wave.open(str(self.silence), "wb") as w:
            w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
            w.writeframes(b"\0" * 4 * 44100 * 300)
        logs = Path(os.environ.get("OMAROCK_BUS_LOGS", self.work))
        tag = "bus" if with_bus else "nobus"
        self.procs = [subprocess.Popen(["pipewire"], env=self.env, stdout=subprocess.DEVNULL,
                                       stderr=(logs / f"pipewire-{tag}.log").open("w"))]
        for _ in range(50):
            if (run / "pipewire-0").exists(): break
            time.sleep(0.1)
        self.procs.append(subprocess.Popen(["wireplumber"], env=self.env, stdout=subprocess.DEVNULL,
                                           stderr=(logs / f"wireplumber-{tag}.log").open("w")))
        time.sleep(2)
        self.bus = None
        if with_bus: self.start_bus()

    def start_bus(self):
        """The bus, as omarock-bus.service runs it: its own pipewire process."""
        self.bus = subprocess.Popen(["pipewire", "-c", str(HERE / "omarock-bus.conf")], env=self.env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(self.bus)
        time.sleep(1.5)

    def stop_bus(self):
        self.bus.terminate()
        self.bus.wait(timeout=5)

    def pw(self, *args):
        return subprocess.run(list(args), env=self.env, capture_output=True, text=True, timeout=20)

    def dump(self):
        objs = json.loads(self.pw("pw-dump").stdout or "[]")
        nodes = {o["id"]: (o.get("info") or {}).get("props") or {} for o in objs if o.get("type") == "PipeWire:Interface:Node"}
        links = {(nodes.get(o["info"]["output-node-id"], {}).get("node.name"), nodes.get(o["info"]["input-node-id"], {}).get("node.name"))
                 for o in objs if o.get("type") == "PipeWire:Interface:Link"}
        return nodes, links

    def names(self):
        return {p.get("node.name") for p in self.dump()[0].values()}

    def node_id(self, name):
        return next((i for i, p in self.dump()[0].items() if p.get("node.name") == name), None)

    def linked_from(self, name):
        return sorted(b for a, b in self.dump()[1] if a == name)

    def default_sink(self):
        for line in self.pw("pw-metadata", "-n", "default", "0", "default.audio.sink").stdout.splitlines():
            if "value:" in line:
                try: return json.loads(line.split("value:'", 1)[1].split("'", 1)[0]).get("name")
                except (IndexError, ValueError): pass
        return None

    def set_default(self, name):
        self.pw("wpctl", "set-default", str(self.node_id(name)))

    def props(self, name):
        return next((p for p in self.dump()[0].values() if p.get("node.name") == name), {})

    def make_sink(self, name, priority, description):
        rank = "" if priority is None else f"priority.session = {priority} "
        self.pw("pw-cli", "create-node", "adapter",
                f'{{ factory.name = support.null-audio-sink node.name = "{name}" node.description = "{description}" '
                f'media.class = Audio/Sink audio.position = [ FL FR ] object.linger = true {rank}}}')

    def remove(self, name):
        i = self.node_id(name)
        if i is not None: self.pw("pw-cli", "destroy", str(i))

    def play(self, props):
        self.procs.append(subprocess.Popen(["pw-play", "--target", "omarock", "-P", props, str(self.silence)],
                                           env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    def close(self):
        for p in reversed(self.procs):
            p.terminate()
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired: p.kill()
        shutil.rmtree(self.work, ignore_errors=True)


def settle(seconds=2):
    time.sleep(seconds)


def scratch_repo(work):
    """A git repo with this folder, tools/install-audio and the
    tools/omarock-files it writes through committed, as install-audio
    installs from a commit."""
    repo = work / "repo"
    (repo / "tools").mkdir(parents=True)
    shutil.copytree(HERE, repo / "audio", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(HERE.parent / "tools" / "install-audio", repo / "tools" / "install-audio")
    shutil.copy(HERE.parent / "tools" / "omarock-files", repo / "tools" / "omarock-files")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-q", "-m", "test"]):
        subprocess.run(["git", "-C", str(repo)] + args, env=env, check=True, capture_output=True, timeout=30)
    return repo


def flags(props):
    return {k: props.get(k) for k in ("node.dont-move", "target.object", "node.dont-fallback", "node.linger") if k in props}


g = Graph(with_bus=True)
try:
    nodes, _ = g.dump()
    check(not any(str(p.get("factory.name", "")).startswith("api.alsa") or "alsa.card" in p for p in nodes.values()),
          "the private PipeWire opened no sound card")
    g.make_sink(SPEAKERS, 1000, "FAKE speakers")
    g.make_sink(HEADPHONES, 900, "FAKE headphones")
    settle()
    for props in PLAYERS.values(): g.play(props)
    settle()
    check({"omarock", "omarock.output", SPEAKERS, HEADPHONES} <= g.names(), "the bus and the fake outputs are up")
    check(g.default_sink() == SPEAKERS, f"the desktop's default output is the speakers, not the bus: {g.default_sink()}")
    check(g.linked_from("omarock.output") == [SPEAKERS], f"the bus plays into the default output: {g.linked_from('omarock.output')}")
    out = g.props("omarock.output")
    check(flags(out) == {} and out.get("node.link-group") and out.get("node.link-group") == g.props("omarock").get("node.link-group"),
          f"the bus's output is an ordinary stream, joined to the bus by its link group: {flags(out)} {out.get('node.link-group')}")
    for name in PLAYERS:
        check(g.linked_from(name) == ["omarock"], f"{name} plays into the bus: {g.linked_from(name)}")
        props = g.props(name)
        check(str(props.get("node.dont-move")).lower() == "true" and str(props.get("node.dont-fallback")).lower() == "true",
              f"{name} is held to the bus: {flags(props)}")

    # A player started again isn't given an old volume or target back.
    g.pw("wpctl", "set-volume", str(g.node_id("mpd.omarock")), "0.5")
    settle(1)
    old = [p for p in g.procs if p.args[:1] == ["pw-play"] and "mpd.omarock" in " ".join(p.args)][0]
    old.terminate(); old.wait(timeout=5)
    settle(1)
    g.play(PLAYERS["mpd.omarock"])
    settle()
    vol = g.pw("wpctl", "get-volume", str(g.node_id("mpd.omarock"))).stdout.strip()
    check(vol.startswith("Volume: 1.00") and g.linked_from("mpd.omarock") == ["omarock"],
          f"a player started again plays at full volume, into the bus: {vol}, {g.linked_from('mpd.omarock')}")

    g.pw("wpctl", "set-volume", str(g.node_id("omarock")), "0.37")
    vol = g.pw("wpctl", "get-volume", str(g.node_id("omarock"))).stdout.strip()
    check(vol.startswith("Volume: 0.37"), f"the bus's volume can be set: {vol}")

    for name in PLAYERS:
        g.pw("pw-metadata", str(g.node_id(name)), "target.object", HEADPHONES)
    settle()
    check(all(g.linked_from(n) == ["omarock"] for n in PLAYERS),
          "the players can't be moved off the bus: " + ", ".join(f"{n} {g.linked_from(n)}" for n in PLAYERS))

    # The default output changed: the bus follows it.
    g.set_default(HEADPHONES)
    settle()
    check(g.default_sink() == HEADPHONES and g.linked_from("omarock.output") == [HEADPHONES],
          f"the default output changed, the bus follows it: {g.default_sink()} {g.linked_from('omarock.output')}")

    # Moved by hand, as a mixer moves an app: target.object set to the
    # output's serial (pipewire-pulse does; WirePlumber remembers a target
    # set so, not one set by name).
    g.pw("pw-metadata", str(g.node_id("omarock.output")), "target.object", str(g.props(SPEAKERS).get("object.serial")), "Spa:Id")
    settle()
    check(g.linked_from("omarock.output") == [SPEAKERS] and g.default_sink() == HEADPHONES,
          f"the bus can be moved to another output: {g.linked_from('omarock.output')}, default {g.default_sink()}")
    check(all(g.linked_from(n) == ["omarock"] for n in PLAYERS), "and the players stay on the bus")

    # The bus's service stopped, then started again.
    g.stop_bus()
    settle()
    check("omarock" not in g.names() and all(g.linked_from(n) == [] for n in PLAYERS),
          "with the bus stopped, the players wait silently: " + ", ".join(f"{n} {g.linked_from(n)}" for n in PLAYERS))
    g.start_bus()
    settle()
    check(all(g.linked_from(n) == ["omarock"] for n in PLAYERS), "the bus started again: the players play into it")
    check(g.linked_from("omarock.output") == [SPEAKERS],
          f"and WirePlumber puts it back where it was moved to: {g.linked_from('omarock.output')}")

    # Its output gone: it falls back to the default, as any app does.
    g.remove(SPEAKERS)
    settle()
    check(g.linked_from("omarock.output") == [HEADPHONES],
          f"with its output gone, the bus falls back to the default: {g.linked_from('omarock.output')}")
    check(all(g.linked_from(n) == ["omarock"] for n in PLAYERS), "and the players stay on the bus")

    # The bus picked as the default output (by hand): it doesn't play into itself.
    g.set_default("omarock")
    settle()
    check("omarock" not in g.linked_from("omarock.output"),
          f"with the bus picked as the default, it doesn't play into itself: {g.linked_from('omarock.output')}")
    g.set_default(HEADPHONES)
    settle()

    # tools/install-audio, from a commit of this folder, with a stand-in
    # systemctl: no output to pick, and an earlier version's pin and guard
    # taken out.
    home = Path(g.env["HOME"])
    repo = scratch_repo(g.work)
    fakebin = g.work / "fakebin"
    fakebin.mkdir()
    # systemctl --user show UNIT -p KEY --value: as systemd answers for a
    # unit it loaded from ~/.config/systemd/user, with no drop-ins.
    (fakebin / "systemctl").write_text('#!/bin/bash\nhere=$(dirname "$0")\necho "$*" >>"$here/systemctl.log"\n'
                                       'if [[ $2 == show ]]; then case $5 in LoadState) echo loaded ;;\n'
                                       '  FragmentPath) echo "$HOME/.config/systemd/user/$3" ;; NeedDaemonReload) echo no ;; *) echo ;; esac; fi\n'
                                       'if [[ $* == *" status "* ]]; then echo "● omarock-bus.service"; echo "     Active: active (running)"; fi\n')
    (fakebin / "systemctl").chmod(0o755)

    def install_audio(*args):
        return subprocess.run([str(repo / "tools/install-audio"), *args], env=dict(g.env, PATH=f"{fakebin}:{g.env['PATH']}"),
                              capture_output=True, text=True, timeout=120)

    share = home / ".local/share/omarock/audio"
    units = home / ".config/systemd/user"
    config = home / ".config/omarock"
    r = install_audio("--output", SPEAKERS)
    check(r.returncode == 2 and "no longer picks an output" in r.stderr and not share.exists(),
          f"install-audio refuses --output, and installs nothing: {r.returncode} {r.stderr[-300:]!r}")
    # What an earlier version left: its guard's unit and script, the records.
    units.mkdir(parents=True)
    share.mkdir(parents=True, mode=0o700)
    config.mkdir(parents=True, mode=0o700)
    (units / "omarock-guard.service").write_text("# omarock-guard (audio/omarock-guard.py): an earlier version's\n[Service]\nExecStart=/bin/true\n")
    (share / "omarock-guard.py").write_text("# the guard\n")
    (config / "audio-output").write_text(SPEAKERS + "\n")
    (config / "audio-output-device.json").write_text('{"name": "%s"}\n' % SPEAKERS)
    r = install_audio()
    log = (fakebin / "systemctl.log").read_text() if (fakebin / "systemctl.log").exists() else ""
    check(r.returncode == 0 and (share / "omarock-bus.conf").read_text() == (HERE / "omarock-bus.conf").read_text()
          and (units / "omarock-bus.service").exists() and (home / ".config/pipewire/client.conf.d/50-omarock-players.conf").exists(),
          f"install-audio installs the bus as it is in the commit: {r.returncode} {r.stderr[-400:]!r}")
    gone = [p for p in (units / "omarock-guard.service", share / "omarock-guard.py", config / "audio-output",
                        config / "audio-output-device.json") if p.exists()]
    check(not gone and "--user disable --now omarock-guard" in log,
          f"and takes out an earlier version's pin and omarock-guard: left {gone}, systemctl {log.splitlines()}")
    # A unit of yours named omarock-guard stays.
    (units / "omarock-guard.service").write_text("[Service]\nExecStart=/bin/true\n")
    (fakebin / "systemctl.log").unlink(missing_ok=True)
    r = install_audio()
    log = (fakebin / "systemctl.log").read_text() if (fakebin / "systemctl.log").exists() else ""
    check(r.returncode == 0 and (units / "omarock-guard.service").exists() and "disable --now omarock-guard" not in log
          and "left as it is" in r.stderr,
          f"a unit of yours named omarock-guard stays, running: {r.returncode} {log.splitlines()} {r.stderr[-300:]!r}")
    r = install_audio("--start")
    log = (fakebin / "systemctl.log").read_text()
    check(r.returncode == 0 and "--user restart omarock-bus" in log,
          f"--start (re)starts the bus: {r.returncode} {log.splitlines()[-3:]} {r.stderr[-300:]!r}")
finally:
    g.close()

g = Graph(with_bus=False)
try:
    g.make_sink(SPEAKERS, 1000, "FAKE speakers")
    settle()
    for props in PLAYERS.values(): g.play(props)
    settle()
    check("omarock" not in g.names(), "no bus in the second graph")
    check(all(g.linked_from(n) == [] for n in PLAYERS) and all(n in g.names() for n in PLAYERS),
          "with no bus, the players wait silently, not on the default output: "
          + ", ".join(f"{n} {g.linked_from(n)}" for n in PLAYERS))
finally:
    g.close()

print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
