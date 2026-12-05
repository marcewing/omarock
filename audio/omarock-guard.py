#!/usr/bin/env python3
"""omarock-guard: omarock's sound goes where its bus says, and nowhere else.

The bus (omarock-bus.conf) and the players' settings (omarock-players.conf)
keep omarock's sound on one path: mpd and Spotify's Soloist into the
"omarock" bus, and the bus into one pinned output, your speakers, never an
output that must not carry music (a radio's). Those settings stop
WirePlumber and mixers from moving it. They can't stop a link made by hand
(pw-link, a patchbay), so this watches PipeWire's links as they're made and
cuts any that carry omarock's sound elsewhere:
- from a player (mpd.*; Spotify's Soloist, by its program, wherever it's
  aimed; or "spotify" aimed at the bus): only into the bus;
- from the bus's output: only into the output its own target.object names,
  and only if that's the output tools/install-audio pinned it to (its record,
  ~/.config/omarock/audio-output), so an edit to the bus's settings alone
  doesn't move omarock's sound; and only into the device that output was
  then (audio-output-device.json: the port it's plugged into, its serial
  number), so another device given the output's name doesn't get it either
  (two of the same model with no serial number can swap names when one is
  plugged in again);
- from the bus's monitor: only into recorders (Stream/Input/Audio, such as a
  visualiser), never into another output.
Recorders may listen anywhere. PipeWire reuses a removed link's number, so a
link is cut only if it's still the one judged. A link it couldn't check or
cut (PipeWire didn't answer, or refused) is tried again each second until
it's gone. Each cut is logged (the journal, as a user service) and shown as
a desktop notification, at most once per ten minutes for the same source and
output; so is a cut that failed.

    omarock-guard.py                   watch until stopped
    omarock-guard.py --identify NAME   the record of output NAME's device, for
                                       tools/install-audio
    OMAROCK_GUARD_DEBUG=1 ...          also log every link it judges
"""
import codecs
import json
import os
import re
import select
import shutil
import subprocess
import sys
import time

BUS = "omarock"
BUS_OUTPUT = "omarock.output"
MPD = re.compile(r"^mpd[.].*$")
NOTIFY_EVERY = 600  # seconds, for the same source and output
PIN = os.path.expanduser("~/.config/omarock/audio-output")
PIN_DEVICE = os.path.expanduser("~/.config/omarock/audio-output-device.json")
# What tells a device from another of the same model, as PipeWire has it from
# udev or BlueZ: the port it's plugged into, its serial number (a cheap USB
# codec has none), its model, a Bluetooth device's address.
IDENTITY = ("device.bus-path", "device.serial", "device.vendor.id", "device.product.id", "api.bluez5.address")
UNKNOWN = object()  # a device that isn't in the graph: matches no record
RETRY = 1.0  # seconds before a link not yet cut is tried again
CONFIRM = 2.0  # seconds a cut sent may take to show in the graph
MOST = 64 * 1024 * 1024  # characters of one pw-dump update: a desktop's whole graph is a few MB


def pinned():
    """The output tools/install-audio pinned the bus to, from its record; None
    for a bus installed before it kept one (then the bus's own word goes). A
    record it can't read matches no output."""
    try:
        with open(PIN) as f:
            return f.read().strip() or None
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return ""


def pinned_device():
    """The device tools/install-audio pinned the bus to ({"name", "device"},
    from its record); None for a bus installed before it kept one (then the
    output's name alone goes). A record it can't read matches no device."""
    try:
        with open(PIN_DEVICE) as f:
            record = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def log(message):
    print("omarock-guard: " + message, file=sys.stderr, flush=True)


def plain(text, most=200):
    """Text from PipeWire's clients, as a log line or a notification shows it:
    no control characters, nothing that reorders text, and not too long."""
    text = re.sub(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]", "", str(text))
    return text if len(text) <= most else text[:most] + "…"


children = []  # notifications sent: (process, when)


def notify(title, message):
    """A desktop notification, not waited for: the guard goes on judging."""
    if shutil.which("notify-send"):
        try:
            children.append((subprocess.Popen(["notify-send", "-u", "critical", "-a", "omarock", "--", title, message],
                                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL), time.monotonic()))
        except OSError:
            pass


def reap():
    """Notifications done are reaped; one still going after 30 s is stopped."""
    for child, at in list(children):
        if child.poll() is None and time.monotonic() - at > 30:
            child.kill()
        if child.poll() is not None:
            children.remove((child, at))


class Graph:
    def __init__(self):
        self.objects = {}

    def update(self, items):
        for item in items:
            if not isinstance(item, dict) or "id" not in item:
                continue
            if item.get("info") is None:
                self.objects.pop(item["id"], None)
            else:
                merged = self.objects.get(item["id"], {})
                merged.update(item)
                self.objects[item["id"]] = merged

    def binary(self, props):
        """The program behind a node: its client's application.process.binary."""
        try: client = self.objects.get(int(props.get("client.id")))
        except (TypeError, ValueError): return ""
        return (((client or {}).get("info") or {}).get("props") or {}).get("application.process.binary", "")

    def node(self, node_id):
        o = self.objects.get(node_id)
        return ((o or {}).get("info") or {}).get("props") or {} if o and o.get("type") == "PipeWire:Interface:Node" else None

    def device(self, props):
        """The device behind a node (node props): its props; None for a node
        with none (a virtual output), UNKNOWN when it isn't in the graph."""
        if props.get("device.id") is None:
            return None
        try: o = self.objects.get(int(props.get("device.id")))
        except (TypeError, ValueError): return UNKNOWN
        if not o or o.get("type") != "PipeWire:Interface:Device":
            return UNKNOWN
        return (o.get("info") or {}).get("props") or {}

    def identity(self, props):
        """What tells the device behind a node from another of its model (the
        IDENTITY properties it has); None for a node with no device, UNKNOWN
        when its device isn't in the graph."""
        device = self.device(props)
        if device is None or device is UNKNOWN:
            return device
        return {key: str(device[key]) for key in IDENTITY if device.get(key) not in (None, "")}

    def links(self):
        return [o for o in self.objects.values() if o.get("type") == "PipeWire:Interface:Link" and o.get("info")]


def allowed(source, sink, program="", pin=None, record=None, device=None):
    """Whether a link from node props source into sink may carry omarock's
    sound; program is the source's process (soloist: Spotify's, for omarock);
    pin, the output install-audio pinned the bus to, if it says; record, the
    device it pinned it to (pinned_device()), if it says, and device, the
    sink's (Graph.identity)."""
    name = source.get("node.name", "")
    into = sink.get("node.name", "")
    if sink.get("media.class") == "Stream/Input/Audio":
        return True  # a recorder or visualiser listening
    if MPD.match(name) or program == "soloist" or (name == "spotify" and source.get("target.object") == BUS):
        return into == BUS
    if name == BUS_OUTPUT:
        return (into != "" and into == source.get("target.object") and (pin is None or into == pin)
                and (record is None or (record.get("name") == into and record.get("device") == device)))
    if name == BUS:
        return False  # the bus's monitor, into anything but a recorder
    return True


notified = {}
cutting = {}  # object.serial -> (when, what, pair): cut, until the graph says it's gone
failing = set()  # object.serials not cut yet, said once


def still(link_id, serial):
    """Whether link_id is still the link with that object.serial: a link is cut
    by its number, and PipeWire gives a removed link's number to a new one.
    None when PipeWire doesn't say: no answer, or not a whole one."""
    if not isinstance(serial, (int, str)):
        return True  # no serial to tell them apart (an older PipeWire)
    try:
        # The link alone, quickly. An id that isn't there prints nothing, and
        # so might a pw-dump that couldn't ask: then the whole graph, which,
        # if it's a whole answer, has the core in it.
        found = dump(str(link_id))
        if not any(o.get("id") == link_id for o in found):
            found = dump()
            if not any(o.get("type") == "PipeWire:Interface:Core" for o in found):
                return None
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    return any(o.get("id") == link_id and o.get("type") == "PipeWire:Interface:Link"
               and str(((o.get("info") or {}).get("props") or {}).get("object.serial")) == str(serial) for o in found)


def dump(*args):
    """pw-dump's objects (all, or the one id given): raises if it fails."""
    found = json.loads(subprocess.run(["pw-dump", "--no-colors", *args], capture_output=True, text=True,
                                      timeout=5, check=True).stdout or "[]")
    if not isinstance(found, list):
        raise ValueError("not a list")
    return [o for o in found if isinstance(o, dict)]


def say(pair, title, what):
    """A desktop notification, at most once per ten minutes for the same pair
    and title."""
    key = (title,) + pair
    if time.monotonic() - notified.get(key, -NOTIFY_EVERY) >= NOTIFY_EVERY:
        notified[key] = time.monotonic()
        notify(title, what)


def was_cut(link_id, what, pair):
    log(f"cut link {link_id}: {what}")
    say(pair, "omarock cut an audio link", what)


def not_cut(serial, link_id, what, pair, why):
    if serial not in failing:
        failing.add(serial)
        log(f"couldn't cut link {link_id}: {what} ({why}); trying again")
        say(pair, "omarock couldn't cut an audio link", what)


def check(graph, cut):
    """cut: the links cut, by object.serial: PipeWire reuses a removed
    object's id, so a new link can carry an id that was cut before. Returns
    whether a link judged unsafe may still be there (one it couldn't check
    or cut, or one whose cut the graph doesn't show yet): then it's judged
    again in RETRY seconds."""
    pin, record = pinned(), pinned_device()
    reap()
    links = graph.links()
    serials = {(link["info"].get("props") or {}).get("object.serial", ("id", link["id"])) for link in links}
    for serial in [s for s in cutting if s not in serials]:
        _, link_id, what, pair = cutting.pop(serial)
        cut.add(serial)
        failing.discard(serial)
        was_cut(link_id, what, pair)
    again = False
    for link in links:
        info = link["info"]
        serial = (info.get("props") or {}).get("object.serial", ("id", link["id"]))
        source, sink = graph.node(info.get("output-node-id")), graph.node(info.get("input-node-id"))
        if source is None or sink is None or serial in cut:
            continue
        device = graph.identity(sink) if source.get("node.name") == BUS_OUTPUT else None
        ok = allowed(source, sink, graph.binary(source), pin, record, device)
        if os.environ.get("OMAROCK_GUARD_DEBUG"):
            log(f"link {link['id']}: {plain(source.get('node.name'))} [{plain(graph.binary(source))}] → "
                f"{plain(sink.get('node.name'))}: {ok}")
        if ok:
            failing.discard(serial)
            continue
        what = f"{plain(source.get('node.name'))} → {plain(sink.get('node.name'))} ({plain(sink.get('node.description', ''))})"
        if source.get("node.name") == BUS_OUTPUT and pin is not None and source.get("target.object") != pin:
            what += f": the bus's settings name {plain(source.get('target.object'))}, not {plain(pin)}, the output it was pinned to"
        elif source.get("node.name") == BUS_OUTPUT and record is not None and record.get("device") != device:
            what += ": not the device it was pinned to" + (
                f" (plugged into {plain(record['device']['device.bus-path'])})"
                if isinstance(record.get("device"), dict) and record["device"].get("device.bus-path") else "")
        pair = (source.get("node.name"), sink.get("node.name"))
        sent = cutting.get(serial)
        if sent and time.monotonic() - sent[0] < CONFIRM:
            again = True
            continue
        there = still(link["id"], serial)
        if there is False:
            # Gone: cut, or its number another link's now.
            cutting.pop(serial, None)
            cut.add(serial)
            failing.discard(serial)
            if sent:
                was_cut(link["id"], what, pair)
            continue
        again = True
        if there is None:
            not_cut(serial, link["id"], what, pair, "PipeWire didn't say whether it's still there")
            continue
        try:
            result = subprocess.run(["pw-cli", "destroy", str(link["id"])], capture_output=True, text=True, timeout=5)
            error = "" if result.returncode == 0 else (result.stderr.strip() or f"pw-cli exited with {result.returncode}")
        except (subprocess.SubprocessError, OSError) as e:
            error = str(e) or type(e).__name__
        if error:
            cutting.pop(serial, None)
            not_cut(serial, link["id"], what, pair, plain(error))
        else:
            cutting[serial] = (time.monotonic(), link["id"], what, pair)
    return again


def identify(name):
    """--identify NAME: output NAME's record ({"name", "device"}) for
    tools/install-audio; exit 3 when no output has that name now. Another
    output here of the same model, which only its port tells apart, is
    pointed out."""
    try:
        found = dump()
    except (subprocess.SubprocessError, OSError, ValueError):
        found = []
    if not any(o.get("type") == "PipeWire:Interface:Core" for o in found):
        print("omarock-guard: PipeWire didn't list its outputs", file=sys.stderr)
        return 1
    graph = Graph()
    graph.update(found)
    sinks = [p for p in (graph.node(i) for i in list(graph.objects)) if p and p.get("media.class") == "Audio/Sink"]
    mine = [p for p in sinks if p.get("node.name") == name]
    if not mine:
        return 3
    if len(mine) > 1:
        print(f"omarock-guard: more than one output is called {plain(name)}", file=sys.stderr)
        return 1
    device = graph.identity(mine[0])
    if device is UNKNOWN:
        print(f"omarock-guard: PipeWire didn't list the device behind {plain(name)}", file=sys.stderr)
        return 1
    if device:
        props = graph.device(mine[0])
        model = [props.get(k) for k in ("device.vendor.id", "device.product.id", "device.serial")]
        for other in sinks:
            them = graph.device(other)
            if other is mine[0] or not isinstance(them, dict) or other.get("device.id") == mine[0].get("device.id"):
                continue
            same = (props.get("device.bus-id") and them.get("device.bus-id") == props.get("device.bus-id")) or (
                all(model) and [them.get(k) for k in ("device.vendor.id", "device.product.id", "device.serial")] == model)
            if same:
                where = device.get("device.bus-path")
                print(f"note: {plain(other.get('node.description') or other.get('node.name'))} is the same model as "
                      f"{plain(mine[0].get('node.description') or name)}, with nothing but the port each is plugged into "
                      "to tell them apart. omarock plays only into the one plugged in "
                      + (f"at {plain(where)}" if where else "now")
                      + ": plugged in elsewhere, it stays silent until you install it again.", file=sys.stderr)
    print(json.dumps({"name": name, "device": device}))
    return 0


def main():
    if sys.argv[1:2] == ["--identify"]:
        if len(sys.argv) != 3:
            sys.exit(__doc__)
        sys.exit(identify(sys.argv[2]))
    graph = Graph()
    cut = set()
    monitor = subprocess.Popen(["pw-dump", "--monitor", "--no-colors"], stdout=subprocess.PIPE)
    fd = monitor.stdout.fileno()
    text = codecs.getincrementaldecoder("utf-8")("replace")
    decoder = json.JSONDecoder()
    # Each update is a JSON array, its "]" alone on a line: what has come is
    # read once one of those has, not again for each line on the way.
    chunks, size, tail, again = [], 0, "", False
    log("watching")
    while True:
        if not select.select([fd], [], [], RETRY if again else None)[0]:
            again = check(graph, cut)
            continue
        data = os.read(fd, 1 << 16)
        if not data:
            break
        piece = text.decode(data)
        chunks.append(piece)
        size += len(piece)
        if size > MOST:
            log(f"pw-dump's update is over {MOST >> 20} MB: starting again")
            monitor.kill()
            sys.exit(1)
        if "\n]" not in tail + piece:
            tail = (tail + piece)[-1:]
            continue
        buffer, seen = "".join(chunks), 0
        while (end := buffer.find("\n]", seen)) >= 0:
            head, at, updates = buffer[:end + 2], 0, []
            try:
                while (at := json.decoder.WHITESPACE.match(head, at).end()) < len(head):
                    items, at = decoder.raw_decode(head, at)
                    updates.append(items)
            except ValueError:
                seen = end + 2  # not an update's end after all
                continue
            buffer, seen = buffer[end + 2:], 0
            for items in updates:
                if isinstance(items, list):
                    graph.update(items)
                    again = check(graph, cut)
        chunks, size, tail = [buffer], len(buffer), buffer[-1:]
    sys.exit(monitor.wait() or 1)


if __name__ == "__main__":
    main()
