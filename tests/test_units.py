#!/usr/bin/env python3
"""Test omarock's systemd user units as written (nothing is installed or
started): a service that keeps failing (its port held by another account, a
venv a Python upgrade broke) is restarted less and less often, not every few
seconds for ever, which systemd's own start limit (5 starts in 10 s) never
stops at a fixed 2 or 5 s. The guard, which cuts links into a radio, is
never more than 10 s away.

    python3 -I tests/test_units.py
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNITS = ["spotify/omarock-soloist.service", "spotify/omarock-spotify.service", "sxm/omarock-sxm.service",
         "radio/omarock-radio.service", "audio/omarock-bus.service", "audio/omarock-guard.service"]
failures = []


def check(what, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {detail}"), flush=True)
    if not ok:
        failures.append(what)


def service(path):
    """The [Service] section's settings."""
    out, section = {}, None
    for line in path.read_text().splitlines():
        if line.startswith("["):
            section = line.strip()
        elif section == "[Service]" and "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip()
    return out


def seconds(value):
    m = re.fullmatch(r"(\d+)\s*(s|sec|min|m)?", value or "")
    if not m:
        return None
    return int(m.group(1)) * (60 if m.group(2) in ("min", "m") else 1)


def main():
    for name in UNITS:
        s = service(ROOT / name)
        steps, first, most = s.get("RestartSteps"), seconds(s.get("RestartSec")), seconds(s.get("RestartMaxDelaySec"))
        check(f"{name}: restarts back off (RestartSteps, RestartMaxDelaySec)",
              steps is not None and steps.isdigit() and int(steps) > 0 and first and most and most > first,
              f"RestartSec={s.get('RestartSec')} RestartSteps={steps} RestartMaxDelaySec={s.get('RestartMaxDelaySec')}")
        # Python runs isolated (-I): no PYTHON* variables from the session, no
        # user site-packages, nothing from the folder it runs in.
        command = s.get("ExecStart", "").split()
        if command and re.search(r"/python3?$", command[0]):
            check(f"{name}: Python runs isolated (-I)", len(command) > 1 and command[1] == "-I", s.get("ExecStart"))
        if name.endswith("omarock-guard.service"):
            check(f"{name}: never more than 10 s away", most is not None and most <= 10, s.get("RestartMaxDelaySec"))
    if shutil.which("systemd-analyze"):
        r = subprocess.run(["systemd-analyze", "--user", "verify", "--man=no"] + [str(ROOT / n) for n in UNITS],
                           capture_output=True, text=True, timeout=60)
        bad = [line for line in (r.stdout + r.stderr).splitlines() if "Unknown key" in line or "Failed to parse" in line]
        check("systemd knows every setting in them", not bad, "\n".join(bad))
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
