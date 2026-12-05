#!/usr/bin/env python3
"""Test that a sound output's name never reaches the terminal raw: any
program can make a PipeWire output and call it anything, a terminal's escape
sequences included (one that writes the clipboard, say). ./install's sound
step (taken from it, the rest stood in for) and tools/install-audio, each
with a stand-in pactl listing such an output. And the sound step's update
of the bus installed ("same output") is for the output it plays into.
Nothing here reaches PipeWire, systemd or your files.

    python3 -I tests/test_install_sound.py
"""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALL = HERE.parent / "install"
INSTALL_AUDIO = HERE.parent / "tools" / "install-audio"
NAMES = ["printable", "ok", "bad", "note", "matches", "run", "output_name", "step_bus"]
EVIL = "alsa_output.evil\x1b]52;c;dGVzdA==\x07\x1b[2J"
failures = []


def check(what, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {detail}"), flush=True)
    if not ok:
        failures.append(what)


def functions():
    """The functions' definitions, as install has them."""
    lines = INSTALL.read_text().splitlines()
    out, i = [], 0
    while i < len(lines):
        m = re.match(r"^([a-z_]+)\(\) *\{(.*)$", lines[i])
        if m and m.group(1) in NAMES:
            if m.group(2).rstrip().endswith("}"):
                out.append(lines[i])
            else:
                j = i
                while lines[j] != "}":
                    j += 1
                out.extend(lines[i:j + 1])
                i = j
        i += 1
    return "\n".join(out)


def raw(text):
    """The control characters a terminal would act on, if any."""
    return sorted({hex(ord(c)) for c in text if ord(c) < 0x20 and c not in "\n\t" or 0x7f <= ord(c) < 0xa0})


def main():
    defs = functions()
    found = set(re.findall(r"^([a-z_]+)\(\)", defs, re.M))
    check("the functions are all in install", found == set(NAMES), sorted(set(NAMES) - found))
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        (home / "bin").mkdir(parents=True)
        sinks = [{"name": "alsa_output.speakers", "description": "Speakers"},
                 {"name": EVIL, "description": "Speakers"}]
        (home / "sinks.json").write_text(json.dumps(sinks))
        (home / "bin" / "pactl").write_text(
            "#!/bin/bash\n"
            f'sinks={home}/sinks.json\n'
            'case "$*" in\n'
            '  "-f json list sinks") cat "$sinks" ;;\n'
            '  "list sinks short") jq -r \'to_entries[] | "\\(.key)\\t\\(.value.name)\\tPipeWire\\ts16le 2ch 48000Hz\\tSUSPENDED"\' "$sinks" ;;\n'
            '  get-default-sink) jq -r ".[1].name" "$sinks" ;;\n'
            "esac\n")
        (home / "bin" / "pactl").chmod(0o755)
        # What install-audio would be given.
        (home / "repo" / "tools").mkdir(parents=True)
        (home / "repo" / "tools" / "install-audio").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" >{home}/given\n')
        (home / "repo" / "tools" / "install-audio").chmod(0o755)
        (home / "mpd.conf").write_text('audio_output {\n    target "omarock"\n}\n')
        env = dict(os.environ, HOME=str(home), PATH=f"{home / 'bin'}:{os.environ['PATH']}")

        def step_bus(preset, current=True):
            prelude = (
                "set -uo pipefail\n"
                "bold= dim= reset= green= red= yellow=\n"
                f"share={home}/share repo={home}/repo config={home}/config\n"
                "declare -A preset=() done_=()\n"
                f"preset[output]={shlex.quote(preset)}\n"
                "printed() { :; }; step() { :; }; explain() { :; }; gap() { :; }; block() { :; }\n"
                "answered() { printf '  ? %s → %s\\n' \"$1\" \"$3\" >&2; }\n"
                # As gum would show them, then the first one picked.
                "choose() { shift 2; local i; for ((i = 2; i <= $#; i += 2)); do printf '      • %s\\n' \"${!i}\" >&2; done; printf '%s' \"$1\"; }\n"
                "confirm() { printf '  ? %s\\n' \"$1\" >&2; }\n"
                f"mpd_conf() {{ echo {home}/mpd.conf; }}; up_to_date() {{ {'true' if current else 'false'}; }}; "
                "soloist_follow_bus() { :; }\n")
            return subprocess.run(["bash", "-c", prelude + defs + "\nstep_bus\n"], env=env, capture_output=True,
                                  timeout=60)

        for preset, what in ((EVIL, "picked in the setup window"), (EVIL + "2", "picked in the setup window, and gone"),
                             ("", "picked in the installer")):
            r = step_bus(preset)
            shown = r.stdout.decode(errors="replace") + r.stderr.decode(errors="replace")
            given = (home / "given").read_text() if (home / "given").exists() else ""
            check(f"./install sound, with an output named with escape sequences ({what}): nothing raw on the terminal",
                  not raw(shown) and not raw(given) and "alsa_output.speakers" in given, f"{raw(shown)} {raw(given)} {shown!r}")
            (home / "given").unlink(missing_ok=True)

        # An update of the bus installed ("same output") is for the output it
        # plays into, as shown, whatever install-audio's record says.
        (home / "share/audio").mkdir(parents=True)
        (home / "share/audio/omarock-bus.conf").write_text('          target.object = "alsa_output.speakers"\n')
        r = step_bus("", current=False)
        given = (home / "given").read_text().split() if (home / "given").exists() else []
        check("Update (same output) installs the bus for the output it plays into", given == ["--start", "--output", "alsa_output.speakers"],
              f"{given} {r.stderr.decode(errors='replace')[-300:]!r}")
        (home / "share/audio/omarock-bus.conf").unlink()
        (home / "given").unlink(missing_ok=True)

        r = subprocess.run([str(INSTALL_AUDIO)], env=env, capture_output=True, timeout=60)
        said = r.stderr.decode(errors="replace")
        check("install-audio's list of outputs shows no escape sequences", r.returncode == 2 and not raw(said)
              and "alsa_output.speakers" in said, f"{raw(said)} {said!r}")
        r = subprocess.run([str(INSTALL_AUDIO), "--output", EVIL], env=env, capture_output=True, timeout=60)
        said = r.stderr.decode(errors="replace")
        check("install-audio doesn't print back a name it won't take", r.returncode == 2 and not raw(said), f"{raw(said)} {said!r}")
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
