#!/usr/bin/env python3
"""Test what `tools/omarock-doctor` says of Soloist's guard, in a scratch
home with stand-ins for systemctl, journalctl, ss and ip: nothing here
reaches your systemd, journal, Soloist or mpd.

The shim says once per Soloist start that it guards each port. On a machine
that stays up, those lines age out of the journal while Soloist runs on, and
the doctor then said neither port was guarded. A log that doesn't reach back
to Soloist's start is no answer either way: what tells is whether the shim is
in the Soloist running. One that does, and has no such line, is a no.

    python3 -I tests/test_doctor.py
"""
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCTOR = HERE.parent / "tools" / "omarock-doctor"
failures = []

KEY = "omarock-soloist: handed Soloist its key, off its command line\n"
CONTROL = "omarock-soloist: guards 127.0.0.1:8731: only this account's connections reach Soloist\n"
LATER = "soloist: playing\nomarock-soloist: refused a connection to port 8731 from a web page\n"

# A Soloist, as far as the doctor looks: "@key" among its arguments, and the
# file it's given mapped, as the loader maps the shim.
SOLOIST = """
import mmap, sys, time
with open(sys.argv[2], "rb") as f:
    held = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ)
print("up", flush=True)
time.sleep(60)
"""

SYSTEMCTL = """#!/bin/bash
case " $* " in
  *" is-active "*" omarock-soloist "*) exit 0 ;;
  *" MainPID "*" omarock-soloist "*) cat "$FAKE/pid" ;;
  *" InvocationID "*) echo 0123456789abcdef0123456789abcdef ;;
  *) exit 1 ;;
esac
"""
JOURNALCTL = """#!/bin/bash
[[ " $* " == *" _SYSTEMD_INVOCATION_ID=0123456789abcdef0123456789abcdef "* ]] && cat "$FAKE/log"
exit 0
"""
SS = """#!/bin/bash
echo "LISTEN 0 128 127.0.0.1:8731 0.0.0.0:* users:((\\"soloist\\",pid=$(<"$FAKE/pid"),fd=9))"
echo "LISTEN 0 128 0.0.0.0:$(<"$FAKE/port") 0.0.0.0:* users:((\\"soloist\\",pid=$(<"$FAKE/pid"),fd=10))"
"""
IP = """#!/bin/bash
echo "2: lan0    inet 127.0.0.1/24 scope global lan0"
"""


def check(what, ok, more=""):
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok else f"  {more}"))
    if not ok:
        failures.append(what)


def main():
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as discovery:
        tmp = Path(tmp)
        home, fake, run = tmp / "home", tmp / "fake", tmp / "run"
        for d in (home / ".config/omarock", fake, run):
            d.mkdir(parents=True)
        for name, text in (("systemctl", SYSTEMCTL), ("journalctl", JOURNALCTL), ("ss", SS), ("ip", IP)):
            (fake / name).write_text(text)
            (fake / name).chmod(0o755)
        # Port 1: where nothing answers.
        (home / ".config/omarock/settings.json").write_text(
            '{"spotify": true, "radio": false, "appleMusic": false, "siriusXM": false, "spotifyService": "http://127.0.0.1:1"}')
        discovery.bind(("127.0.0.1", 0))
        discovery.listen()
        port = discovery.getsockname()[1]
        (fake / "port").write_text(str(port))
        found = (f"omarock-soloist: guards 0.0.0.0:{port}: of this machine's programs, only this account's reach "
                 "Soloist (other machines', a phone pairing say, as before)\n")
        shim, other = tmp / "omarock-soloist-shim.so", tmp / "libother.so"
        shim.write_bytes(b"x" * 4096)
        other.write_bytes(b"x" * 4096)
        env = {"HOME": str(home), "XDG_RUNTIME_DIR": str(run), "FAKE": str(fake), "LANG": "C.UTF-8",
               "PATH": f"{fake}:/usr/local/bin:/usr/bin:/bin"}

        def says(mapped, log, replaced=False):
            """What the doctor says of the control port and of discovery: True, False, or None (nothing)."""
            soloist = subprocess.Popen([sys.executable, "-I", "-c", SOLOIST, "@key", str(mapped)],
                                       stdout=subprocess.PIPE, text=True)
            try:
                assert soloist.stdout.readline() == "up\n"
                if replaced:  # a newer one swapped in on disk
                    mapped.unlink()
                    mapped.write_bytes(b"y" * 4096)
                (fake / "pid").write_text(str(soloist.pid))
                (fake / "log").write_text(log)
                out = subprocess.run([str(DOCTOR)], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                     text=True, timeout=60).stdout
            finally:
                soloist.kill()
                soloist.wait()
                soloist.stdout.close()
            answer = []
            for yes, no in (("only your account reaches Soloist's control port", "Soloist's control port isn't guarded"),
                            ("only yours reach Soloist's Spotify Connect discovery", "Connect discovery isn't guarded")):
                answer.append(True if yes in out and no not in out else False if no in out and yes not in out else None)
            return tuple(answer)

        for what, args, want in (
            ("the log has both lines: both guarded", (shim, KEY + CONTROL + found + LATER), (True, True)),
            ("the log goes back to the start, with neither: neither guarded", (shim, KEY + LATER), (False, False)),
            ("the log goes back to the start, with the control port's alone", (shim, KEY + CONTROL), (True, False)),
            ("the lines aged out, the shim in the running Soloist: both guarded", (shim, LATER), (True, True)),
            ("the start aged out, the control port's line left: both guarded", (shim, CONTROL + LATER), (True, True)),
            ("nothing left in the log, the shim in it: both guarded", (shim, ""), (True, True)),
            ("the shim replaced on disk since: both guarded", (shim, LATER, True), (True, True)),
            ("the lines aged out, no shim in it: neither guarded", (other, LATER), (False, False)),
        ):
            got = says(*args)
            check(what, got == want, f"(control, discovery) = {got}, not {want}")
    print(f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
