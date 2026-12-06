#!/usr/bin/env python3
"""Test omarock's audio bus on a throwaway PipeWire, never the real one.

    audio/test-bus.py

It starts its own pipewire and wireplumber: their own runtime, config and
state directories, a private D-Bus session, and WirePlumber's device monitors
off, so no sound card is opened. Its outputs are silent null sinks: the
speakers the bus is pinned to, a radio's audio interface (ranked last), an
unranked tunnel to another radio, and a laptop's own output. Silent players
stand in for mpd and Soloist. With the bus run as omarock-bus.service runs
it (its own pipewire process with omarock-bus.conf, pinned to the speakers)
and omarock-players.conf (PipeWire client config) from this folder, it
checks that:
- the bus plays into the card, and the players into the bus;
- the bus's volume can be set (omarock's one volume);
- the bus and the players can't be moved, to a radio or elsewhere;
- with the card gone the bus falls silent, never onto another output, and
  it plays into the card again when the card comes back;
- the bus is the default output only when nothing but a radio is left;
- with the bus stopped, the players wait silently, and go back to it when it
  starts again; with no bus at all, they wait silently, never falling back;
- omarock-guard cuts links made by hand into a radio, from the bus, its
  monitor or a player, and lets a recorder listen; a link it couldn't check
  or cut at first is cut when tried again, and said to be only then; it
  doesn't wait on a notification, nor take a node's name for an option;
- the bus is pinned to a device, as tools/install-audio installs it: two
  stand-in cards of one model with no serial number (test-device.c), where
  the radio's, given the speakers' output's name, gets nothing; and a run of
  install-audio that fails, or that would move a running bus, changes no
  record;
- the guard reads a long update of pw-dump's in one pass, and starts again on
  one too big (a stand-in pw-dump, no PipeWire).
"""
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
CARD = "alsa_output.test-speakers"
RADIO = "alsa_output.test-radio-tx"
LAPTOP = "alsa_output.test-laptop"
# A tunnel to a radio that nobody ranked: with no priority.session, it counts
# as 0 and outranks the bus.
TUNNEL = "test-tunnel-tx"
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

    def start_bus(self, conf=None):
        """The bus, as omarock-bus.service runs it: its own pipewire process."""
        # As tools/install-audio installs it: pinned to the (fake) card.
        if conf is None:
            conf = self.work / "omarock-bus.conf"
            conf.write_text((HERE / "omarock-bus.conf").read_text().replace("@OUTPUT@", CARD))
        self.bus = subprocess.Popen(["pipewire", "-c", str(conf)], env=self.env,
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


# Loads the guard and asks still() about a link there now: its own serial, and
# another.
STILL = r"""
import importlib.util, json, subprocess, sys
spec = importlib.util.spec_from_file_location("guard", sys.argv[1])
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
objs = json.loads(subprocess.run(["pw-dump", "--no-colors"], capture_output=True, text=True).stdout)
link = next(o for o in objs if o.get("type") == "PipeWire:Interface:Link" and o.get("info"))
serial = link["info"]["props"]["object.serial"]
print(guard.still(link["id"], serial), guard.still(link["id"], int(serial) + 100000))
"""


def settle(seconds=2):
    time.sleep(seconds)


def stubs(folder):
    """What the guard runs, in folder (first on its PATH): PipeWire's own
    pw-dump and pw-cli, unless a file beside them says to fail once (a check
    that gets no answer in time; a cut refused), and a notify-send that only
    writes down what it was given, and waits while notify-waits is there (as
    notify-send does for an --action)."""
    folder.mkdir()
    real = {name: shutil.which(name) for name in ("pw-dump", "pw-cli")}
    (folder / "pw-dump").write_text(
        '#!/bin/bash\nhere=$(dirname "$0")\n'
        'if [[ $* != *--monitor* && -e $here/dump-hangs ]]; then rm -f "$here/dump-hangs"; exec sleep 8; fi\n'
        f'exec {real["pw-dump"]} "$@"\n')
    (folder / "pw-cli").write_text(
        '#!/bin/bash\nhere=$(dirname "$0")\n'
        'if [[ $1 == destroy && -e $here/destroy-fails ]]; then rm -f "$here/destroy-fails"; echo refused >&2; exit 1; fi\n'
        f'exec {real["pw-cli"]} "$@"\n')
    (folder / "notify-send").write_text(
        '#!/bin/bash\nhere=$(dirname "$0")\n'
        'python3 -I -c \'import json, sys; print(json.dumps(sys.argv[1:]))\' "$@" >>"$here/notifications"\n'
        'while [[ -e $here/notify-waits ]]; do sleep 0.2; done\n')
    for f in folder.iterdir():
        f.chmod(0o755)
    return folder


def notifications(folder):
    try: return [json.loads(line) for line in (folder / "notifications").read_text().splitlines()]
    except FileNotFoundError: return []


def guard_log(graph, since=0):
    return (graph.work / "guard.log").read_text()[since:]


def test_device(work):
    """test-device.c built, or None (no compiler, or no PipeWire headers)."""
    out = work / "test-device"
    try:
        flags = subprocess.run(["pkg-config", "--cflags", "--libs", "libpipewire-0.3"], capture_output=True,
                               text=True, timeout=20, check=True).stdout.split()
        subprocess.run(["cc", "-O1", "-o", str(out), str(HERE / "test-device.c")] + flags, capture_output=True,
                       timeout=120, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return out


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


g = Graph(with_bus=True)
try:
    nodes, _ = g.dump()
    check(not any(str(p.get("factory.name", "")).startswith("api.alsa") or "alsa.card" in p for p in nodes.values()),
          "the private PipeWire opened no sound card")
    g.make_sink(CARD, 1000, "FAKE speakers")
    g.make_sink(LAPTOP, 900, "FAKE laptop output")
    g.make_sink(RADIO, -1000, "FAKE radio interface (a radio)")
    g.make_sink(TUNNEL, None, "FAKE tunnel to a radio (unranked)")
    settle()
    check({"omarock", "omarock.output", CARD, RADIO, LAPTOP, TUNNEL} <= g.names(), "the bus and the fake outputs are up")
    check(g.linked_from("omarock.output") == [CARD], f"the bus plays into the card: {g.linked_from('omarock.output')}")
    check(g.default_sink() == CARD, f"the desktop's default output is the card, not the bus: {g.default_sink()}")
    for props in PLAYERS.values(): g.play(props)
    settle()
    for name in PLAYERS:
        check(g.linked_from(name) == ["omarock"], f"{name} plays into the bus: {g.linked_from(name)}")
    props = g.dump()[0][g.node_id("spotify")]
    check(str(props.get("node.dont-move")).lower() == "true" and str(props.get("node.dont-fallback")).lower() == "true",
          f"the players carry the lock: dont-move {props.get('node.dont-move')}, dont-fallback {props.get('node.dont-fallback')}")

    # A player's own volume isn't restored: it comes back at full.
    g.pw("wpctl", "set-volume", str(g.node_id("mpd.omarock")), "0.2")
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

    for name in ["omarock.output"] + list(PLAYERS):
        g.pw("pw-metadata", str(g.node_id(name)), "target.object", RADIO)
    settle()
    check(g.linked_from("omarock.output") == [CARD], f"the bus can't be moved to the radio: {g.linked_from('omarock.output')}")
    check(all(g.linked_from(n) == ["omarock"] for n in PLAYERS),
          "the players can't be moved off the bus: " + ", ".join(f"{n} {g.linked_from(n)}" for n in PLAYERS))

    # The guard: links made by hand into the radio are cut; a recorder may listen.
    stub = stubs(g.work / "stubs")
    g.procs.append(subprocess.Popen([sys.executable, "-I", str(HERE / "omarock-guard.py")],
                                    env=dict(g.env, OMAROCK_GUARD_DEBUG=os.environ.get("OMAROCK_BUS_DEBUG", ""),
                                             PATH=f"{stub}:{g.env['PATH']}"),
                                    stdout=subprocess.DEVNULL, stderr=(g.work / "guard.log").open("w")))
    settle()
    g.procs.append(subprocess.Popen(["pw-record", "--target", "omarock", "-P", '{ stream.capture.sink = true node.name = "visualizer" }',
                                     str(g.work / "rec.wav")], env=g.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    for out_port in ("omarock.output:output_FL", "omarock:monitor_FL", "spotify:output_FL"):
        g.pw("pw-link", out_port, RADIO + ":playback_FL")
    g.pw("pw-link", "mpd.omarock:output_FR", TUNNEL + ":playback_FR")
    settle()
    cuts = (g.work / "guard.log").read_text()
    check(not {RADIO, TUNNEL} & {b for _, b in g.dump()[1]}, "the guard cut every link made by hand into a radio: "
          + ", ".join(l.split(": ", 1)[1] for l in cuts.splitlines() if "cut link" in l))
    check(g.linked_from("omarock.output") == [CARD] and all(g.linked_from(n) == ["omarock"] for n in PLAYERS),
          "and left the bus's and players' own links alone")
    check("visualizer" in {b for a, b in g.dump()[1] if a == "omarock"}, "a recorder may still listen to the bus")
    # The Spotify desktop app (a "spotify" stream not aimed at the bus) isn't omarock's.
    desktop = subprocess.Popen(["pw-play", "--target", CARD, "-P", '{ node.name = "spotify" }', str(g.silence)],
                               env=g.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    g.procs.append(desktop)
    settle()
    objs = json.loads(g.pw("pw-dump").stdout)
    desktop_ids = [o["id"] for o in objs if o.get("type") == "PipeWire:Interface:Node"
                   and ((o.get("info") or {}).get("props") or {}).get("node.name") == "spotify"
                   and ((o.get("info") or {}).get("props") or {}).get("target.object") == CARD]
    desktop_links = [o for o in objs if o.get("type") == "PipeWire:Interface:Link" and o["info"]["output-node-id"] in desktop_ids]
    check(len(desktop_links) >= 1 and "spotify → " + CARD not in (g.work / "guard.log").read_text(),
          f"the guard leaves the Spotify desktop app's link to the card alone ({len(desktop_links)} links)")
    desktop.terminate(); desktop.wait(timeout=5)
    # Soloist (by its program, "soloist") is guarded wherever it's aimed: a
    # stand-in under that name, aimed at the radio by mistake.
    fake = g.work / "soloist"
    shutil.copy(shutil.which("pw-cat"), fake)  # PipeWire names the program from the executable
    log_before = len((g.work / "guard.log").read_text())
    stray = subprocess.Popen([str(fake), "--playback", "--target", RADIO, "-P", '{ node.name = "spotify" }', str(g.silence)],
                             env=g.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    g.procs.append(stray)
    settle(3)
    objs = json.loads(g.pw("pw-dump").stdout)
    nodes = {o["id"]: ((o.get("info") or {}).get("props") or {}) for o in objs if o.get("type") == "PipeWire:Interface:Node"}
    stray_into = [nodes.get(o["info"]["input-node-id"], {}).get("node.name") for o in objs
                  if o.get("type") == "PipeWire:Interface:Link" and nodes.get(o["info"]["output-node-id"], {}).get("target.object") == RADIO]
    binaries = {((o.get("info") or {}).get("props") or {}).get("application.process.binary") for o in objs
                if o.get("type") == "PipeWire:Interface:Client"}
    cut_lines = [l for l in (g.work / "guard.log").read_text()[log_before:].splitlines()
                 if l.startswith("omarock-guard: cut link") and "spotify →" in l and RADIO in l]
    check("soloist" in binaries and RADIO not in stray_into and len(cut_lines) >= 1,
          f"a Soloist aimed at the radio by mistake is cut off it: links {stray_into}, "
          f"programs seen {sorted(b for b in binaries if b)}, cuts {len(cut_lines)}")
    if os.environ.get("OMAROCK_BUS_DEBUG") or not cut_lines:
        print("\n".join(l for l in (g.work / "guard.log").read_text()[log_before:].splitlines() if f"omarock.output [pipewire] → {CARD}" not in l and "→ omarock: True" not in l))
        print([((o.get("info") or {}).get("props") or {}) for o in objs if o.get("type") == "PipeWire:Interface:Node"
               and ((o.get("info") or {}).get("props") or {}).get("target.object") == RADIO])
    stray.terminate(); stray.wait(timeout=5)

    # A cut that can't be made at once is tried again until it's made, and
    # said to be made only then: the check before the cut gets no answer once
    # (pw-dump past the guard's 5 s), then pw-cli refuses it once.
    (stub / "dump-hangs").touch()
    (stub / "destroy-fails").touch()
    log_before, said_before = len(guard_log(g)), len(notifications(stub))
    g.pw("pw-link", "omarock.output:output_FL", TUNNEL + ":playback_FL")
    settle(12)
    said = [a[a.index("--") + 1] if "--" in a else a[-2] for a in notifications(stub)[said_before:]]
    lines = [l for l in guard_log(g, log_before).splitlines() if "cut link" in l and TUNNEL in l]
    check(TUNNEL not in g.linked_from("omarock.output") and not (stub / "dump-hangs").exists()
          and not (stub / "destroy-fails").exists() and len(lines) >= 2
          and lines[0].startswith("omarock-guard: couldn't cut link") and lines[-1].startswith("omarock-guard: cut link")
          and said == ["omarock couldn't cut an audio link", "omarock cut an audio link"],
          f"a link it couldn't check, then couldn't cut, is cut when tried again, and said so only then: "
          f"{g.linked_from('omarock.output')}, {lines}, {said}")

    # A name that looks like an option goes to notify-send as text, after
    # "--": as an --action, notify-send would wait until the notification
    # closed. Nor does the guard wait for notify-send: a link made meanwhile is
    # cut too.
    (stub / "notify-waits").touch()
    said_before = len(notifications(stub))
    dashed = subprocess.Popen([str(fake), "--playback", "--target", RADIO, "-P", '{ node.name = "--action=a" }', str(g.silence)],
                              env=g.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    g.procs.append(dashed)
    settle(3)
    g.pw("pw-link", "mpd.omarock:output_FL", RADIO + ":playback_FL")
    settle(3)
    said = notifications(stub)[said_before:]
    (stub / "notify-waits").unlink()
    check(any(a[:6] == ["-u", "critical", "-a", "omarock", "--", "omarock cut an audio link"]
              and a[6].startswith("--action=a → ") for a in said) and RADIO not in g.linked_from("mpd.omarock"),
          f"a node named like an option is notify-send's text, and the guard goes on meanwhile: {said}, "
          f"mpd.omarock {g.linked_from('mpd.omarock')}")
    dashed.terminate(); dashed.wait(timeout=5)

    g.remove(CARD)
    settle()
    check(g.linked_from("omarock.output") == [], f"with the card gone, the bus plays into nothing: {g.linked_from('omarock.output')}")
    check(all(g.linked_from(n) == ["omarock"] for n in PLAYERS), "and the players stay on the bus")
    check(g.default_sink() == LAPTOP, f"the desktop's default goes to the laptop output, not the radio: {g.default_sink()}")
    g.remove(LAPTOP)
    settle()
    check(g.linked_from("omarock.output") == [] and all(g.linked_from(n) == ["omarock"] for n in PLAYERS),
          f"with only radios left, the bus still plays into nothing: {g.linked_from('omarock.output')}")
    # The desktop's default is then the unranked radio tunnel (the business of
    # whatever set it up), or the silent bus if every radio is ranked.
    print(f"     (the desktop's default with only radios left: {g.default_sink()})", flush=True)
    g.remove(TUNNEL)
    settle(3)
    check(g.default_sink() == "omarock", f"with only ranked radios left, the desktop's default is the silent bus: {g.default_sink()}")
    g.make_sink(CARD, 1000, "FAKE speakers")
    settle(3)
    check(g.linked_from("omarock.output") == [CARD], f"the card back, the bus plays into it again: {g.linked_from('omarock.output')}")

    # The guard holds the bus to the output install-audio pinned (its record),
    # whatever the bus's own settings say by then.
    pin = Path(g.env["HOME"]) / ".config/omarock/audio-output"
    pin.parent.mkdir(parents=True, exist_ok=True)
    pin.write_text(CARD + "\n")
    g.make_sink("alsa_output.spare", 0, "FAKE spare output")  # something for the guard to look again at
    settle()
    check(g.linked_from("omarock.output") == [CARD], f"with the record naming the card, the bus's link is left alone: {g.linked_from('omarock.output')}")
    log_before = len((g.work / "guard.log").read_text())
    pin.write_text("alsa_output.elsewhere\n")
    g.remove("alsa_output.spare")
    settle()
    said = (g.work / "guard.log").read_text()[log_before:]
    check(CARD not in g.linked_from("omarock.output") and "not alsa_output.elsewhere, the output it was pinned to" in said,
          f"with the bus's settings naming another output than the record, its link is cut: {g.linked_from('omarock.output')}")
    pin.write_text(CARD + "\n")

    # A link is cut by its number only while that's still the link judged:
    # PipeWire gives a removed link's number to the next.
    probe = subprocess.run([sys.executable, "-I", "-c", STILL, str(HERE / "omarock-guard.py")], env=g.env,
                           capture_output=True, text=True, timeout=60)
    check(probe.stdout.split() == ["True", "False"], f"a link is the one judged only while its serial is: {probe.stdout!r} {probe.stderr[-300:]!r}")

    # The bus's service stopped, then started again.
    g.stop_bus()
    settle()
    check("omarock" not in g.names() and all(g.linked_from(n) == [] for n in PLAYERS),
          "with the bus stopped, the players wait silently: " + ", ".join(f"{n} {g.linked_from(n)}" for n in PLAYERS))
    g.start_bus()
    settle()
    check(g.linked_from("omarock.output") == [CARD] and all(g.linked_from(n) == ["omarock"] for n in PLAYERS),
          "the bus started again: the players play into it, and it into the card")

    # The bus pinned to a device, not only a name, as tools/install-audio
    # installs it (from a commit of this folder): two cards of one model with
    # no serial number, the speakers' and a radio's, which WirePlumber names
    # in the order they come ("….2" for the second). Unplugged, and the
    # radio's back first, the radio's gets the speakers' name.
    tool = test_device(g.work)
    if tool is None:
        print("     (the device pin skipped: test-device.c needs cc and PipeWire's headers)", flush=True)
    else:
        home = Path(g.env["HOME"])
        record, device = home / ".config/omarock/audio-output", home / ".config/omarock/audio-output-device.json"
        SPEAKERS = "alsa_output.usb-Generic_USB_Audio-00.analog-stereo"
        SECOND = "alsa_output.usb-Generic_USB_Audio-00.2.analog-stereo"
        cards = {}

        def plug(port, name, description):
            """A card of that model in USB port PORT, its output called name."""
            dev = (f'{{ device.bus-path = "pci-0000:00:14.0-usb-0:{port}:1.0" device.bus-id = "usb-Generic_USB_Audio-00" '
                   'device.serial = "Generic_USB_Audio" device.vendor.id = "0x0d8c" device.product.id = "0x0014" '
                   'device.bus = "usb" media.class = "Audio/Device" }')
            node = f'{{ node.name = "{name}" node.description = "{description}" media.class = "Audio/Sink" audio.position = [ FL FR ] }}'
            p = subprocess.Popen([str(tool), dev, node], env=g.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            g.procs.append(p)
            cards[port] = p
            if select.select([p.stdout], [], [], 10)[0]:
                p.stdout.readline()  # its id: it's there
            settle(1)

        def unplug(port):
            p = cards.pop(port)
            p.terminate()
            p.wait(timeout=5)
            settle(1)

        repo = scratch_repo(g.work)
        fakebin = g.work / "fakebin"
        fakebin.mkdir()
        (fakebin / "systemctl").write_text('#!/bin/bash\nhere=$(dirname "$0")\necho "$*" >>"$here/systemctl.log"\n'
                                           '[[ $* != *is-active* ]] || [[ -e $here/bus-active ]]\n')
        (fakebin / "systemctl").chmod(0o755)

        def install_audio(*args):
            return subprocess.run([str(repo / "tools/install-audio"), *args], env=dict(g.env, PATH=f"{fakebin}:{g.env['PATH']}"),
                                  capture_output=True, text=True, timeout=120)

        def records():
            return tuple(f.read_bytes() if f.exists() else None for f in (record, device))

        plug("1", SPEAKERS, "FAKE speakers' card")
        plug("2", SECOND, "FAKE radio interface (same model)")
        r = install_audio("--output", SPEAKERS)
        pinned = json.loads(device.read_text()) if device.exists() else None
        check(r.returncode == 0 and record.read_text() == SPEAKERS + "\n" and pinned == {"name": SPEAKERS, "device": {
            "device.bus-path": "pci-0000:00:14.0-usb-0:1:1.0", "device.serial": "Generic_USB_Audio",
            "device.vendor.id": "0x0d8c", "device.product.id": "0x0014"}},
              f"install-audio records the output's device, its port: {r.returncode} {pinned} {r.stderr[-400:]!r}")
        check("FAKE radio interface (same model) is the same model as FAKE speakers' card" in r.stderr
              and "usb-0:1:1.0" in r.stderr, f"and says another output here is the same model: {r.stderr[-400:]!r}")
        g.stop_bus()
        g.start_bus(home / ".local/share/omarock/audio/omarock-bus.conf")
        settle(3)
        check(g.linked_from("omarock.output") == [SPEAKERS], f"the bus plays into the speakers' card: {g.linked_from('omarock.output')}")
        unplug("1")
        unplug("2")
        log_before = len(guard_log(g))
        plug("2", SPEAKERS, "FAKE radio interface (same model)")
        settle(3)
        said = guard_log(g, log_before)
        settle(3)
        cuts = (said.count("omarock-guard: cut link"), guard_log(g, log_before).count("omarock-guard: cut link"))
        check(g.linked_from("omarock.output") == [] and "not the device it was pinned to (plugged into pci-0000:00:14.0-usb-0:1:1.0)" in said
              and cuts[0] >= 1 and cuts[0] == cuts[1],
              f"the radio's card, given the speakers' output's name, gets nothing (cut once a channel, no more): "
              f"{g.linked_from('omarock.output')} {cuts} {said[-300:]!r}")
        unplug("2")
        plug("1", SPEAKERS, "FAKE speakers' card")
        settle(3)
        check(g.linked_from("omarock.output") == [SPEAKERS], f"the speakers' card back, the bus plays into it again: {g.linked_from('omarock.output')}")

        # With the output away, an install keeps the device it was; one it
        # never saw isn't installed.
        unplug("1")
        before = records()
        r = install_audio()
        check(r.returncode == 0 and "isn't connected now; the bus will wait for it" in r.stderr and records() == before,
              f"with the output away, an install keeps its device: {r.returncode} {r.stderr[-300:]!r}")
        r = install_audio("--output", "alsa_output.nowhere")
        check(r.returncode == 1 and "can't tell which device it is" in r.stderr and records() == before,
              f"an output it can't see isn't installed: {r.returncode} {r.stderr[-300:]!r}")
        # A run that fails leaves the records, which the guard holds the bus
        # to, as they were; so does one changing the output of a running bus
        # without restarting it.
        r = install_audio("--output", "alsa_output.elsewhere", "nosuchcommit")
        check(r.returncode != 0 and records() == before, f"an install that fails changes no record: {r.returncode} {r.stderr[-300:]!r}")
        (fakebin / "bus-active").touch()
        r = install_audio("--output", CARD)
        check(r.returncode == 2 and "--start" in r.stderr and records() == before,
              f"a running bus's output changes only with --start: {r.returncode} {r.stderr[-300:]!r}")
        (fakebin / "bus-active").unlink()

        # A bus installed before the device was recorded goes by the name
        # alone, as it did, until it's installed again.
        device.unlink()
        log_before = len(guard_log(g))
        plug("2", SPEAKERS, "FAKE radio interface (same model)")
        settle(3)
        check(g.linked_from("omarock.output") == [SPEAKERS] and "cut link" not in guard_log(g, log_before),
              f"without a device recorded, the name alone goes, as before: {g.linked_from('omarock.output')}")
        unplug("2")
finally:
    g.close()

g = Graph(with_bus=False)
try:
    g.make_sink(CARD, 1000, "FAKE speakers")
    g.make_sink(RADIO, -1000, "FAKE radio interface (a radio)")
    settle()
    for props in PLAYERS.values(): g.play(props)
    settle()
    check("omarock" not in g.names(), "no bus in the second graph")
    check(all(g.linked_from(n) == [] for n in PLAYERS) and all(n in g.names() for n in PLAYERS),
          "with no bus, the players wait silently, not on the default output: "
          + ", ".join(f"{n} {g.linked_from(n)}" for n in PLAYERS))
finally:
    g.close()

# The guard reads each of pw-dump's updates in one pass, however long (a
# desktop's whole graph comes at once as it starts), and starts again on one
# too big to be a graph's. A stand-in pw-dump, no PipeWire: 20 MB in one
# update, or 80 MB of one that never ends.
FAKE_DUMP = r"""
import json, os, sys, time
if "--monitor" not in sys.argv:
    sys.exit(1)
if os.environ["FAKE_DUMP"] == "long":
    items = [{"id": 2, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "mpd.omarock"}}},
             {"id": 3, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "omarock"}}},
             {"id": 4, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 2, "input-node-id": 3, "props": {}}}]
    items += [{"id": i, "type": "PipeWire:Interface:Module", "info": {"props": {"module.name": "x" * 300}}} for i in range(10, 60000)]
    sys.stdout.write(json.dumps(items, indent=2) + "\n")
else:
    sys.stdout.write("[\n")
    line = '  {"id": 1, "type": "PipeWire:Interface:Module", "info": {"props": {"pad": "' + "x" * 900 + '"}}},\n'
    for _ in range(80 * 1024):
        sys.stdout.write(line)
sys.stdout.flush()
time.sleep(600)
"""
work = Path(tempfile.mkdtemp(prefix="omarock-guard-"))
try:
    (work / "bin").mkdir()
    (work / "bin" / "pw-dump").write_text(f"#!{sys.executable} -I\n{FAKE_DUMP}")
    (work / "bin" / "pw-dump").chmod(0o755)
    for kind, seconds in (("long", 30), ("endless", 30)):
        err = (work / f"{kind}.log").open("w+")
        guard = subprocess.Popen([sys.executable, "-I", str(HERE / "omarock-guard.py")], stdout=subprocess.DEVNULL, stderr=err,
                                 start_new_session=True,
                                 env=dict(os.environ, HOME=str(work), PATH=f"{work / 'bin'}:{os.environ['PATH']}",
                                          FAKE_DUMP=kind, OMAROCK_GUARD_DEBUG="1"))
        start, done = time.monotonic(), False
        while time.monotonic() - start < seconds and not done:
            time.sleep(0.5)
            said = (work / f"{kind}.log").read_text()
            done = "link 4: mpd.omarock" in said if kind == "long" else (guard.poll() is not None and "starting again" in said)
        took = time.monotonic() - start
        try: os.killpg(guard.pid, 15)
        except ProcessLookupError: pass
        guard.wait(timeout=10)
        check(done, f"the guard reads a 20 MB update in one pass ({took:.1f} s)" if kind == "long" else
              f"and starts again on an update of over 64 MB ({took:.1f} s)")
finally:
    shutil.rmtree(work, ignore_errors=True)

print(f"\n{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
