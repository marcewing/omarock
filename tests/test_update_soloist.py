#!/usr/bin/env python3
"""Test `tools/update-soloist status` reading a download in a scratch home,
with a stand-in tar: nothing here runs Soloist, reaches systemd or touches
your files.

The panel reads a download under a deadline (`timeout -k 2 15`). A read it
cuts short has to stop whole, its tars too (each in a group of its own
outlived the deadline, writing on), and leave at most one folder behind in
~/.cache/omarock, which the next read empties: a folder each, every time
the panel looked, filled the disk with up to 256 MB a read.

    python3 -I tests/test_update_soloist.py
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPDATE_SOLOIST = HERE.parent / "tools" / "update-soloist"
failures = []

# tar as unpack runs it: a listing at once; an extraction that writes part of
# the program, then takes long (the slow archive), unless told to be quick.
TAR = r"""#!/bin/bash
here=$(dirname "$0")
case " $* " in
  *" -tvzf "*) echo "-rwxr-xr-x u/u 1000 2000-01-01 00:00 soloist"; exit 0 ;;
esac
into=""
while (($#)); do [[ $1 == -C ]] && into=$2; shift; done
[[ -n $into ]] && head -c 1000 /dev/zero >"$into/soloist"
[[ -e $here/quick ]] && exit 0
echo $$ >>"$here/tar.pids"
exec sleep 30
"""


def check(what, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {detail}"), flush=True)
    if not ok:
        failures.append(what)


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        (home / "bin").mkdir(parents=True)
        (home / "Downloads").mkdir()
        (home / "bin" / "tar").write_text(TAR)
        (home / "bin" / "tar").chmod(0o755)
        archive = home / "Downloads" / "soloist_release_x86_64.tar.gz"
        archive.write_bytes(b"\x1f\x8b" + b"\0" * 2000)
        archive.chmod(0o644)
        cache = home / ".cache" / "omarock"
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        env.update(HOME=str(home), PATH=f"{home / 'bin'}:{os.environ['PATH']}")
        pids = home / "bin" / "tar.pids"
        try:
            for run in (1, 2):
                subprocess.run(["timeout", "-k", "2", "3", str(UPDATE_SOLOIST), "status"], env=env,
                               capture_output=True, timeout=30)
                end = time.monotonic() + 3
                while time.monotonic() < end and any(alive(int(p)) for p in pids.read_text().split()):
                    time.sleep(0.1)
                left = [p for p in pids.read_text().split() if alive(int(p))] if pids.exists() else []
                folders = sorted(p.name for p in cache.iterdir() if p.is_dir()) if cache.exists() else []
                check(f"a read cut short by its caller's deadline ({run}): no tar goes on, one folder at most",
                      pids.exists() and not left and len(folders) <= 1, f"still running: {left}, folders: {folders}")
            (home / "bin" / "quick").touch()
            r = subprocess.run([str(UPDATE_SOLOIST), "status"], env=env, capture_output=True, text=True, timeout=60)
            folders = sorted(p.name for p in cache.iterdir() if p.is_dir())
            check("a read that finishes leaves no folder, and says why the download can't be used",
                  r.returncode == 0 and not folders and '"ok": false' in r.stdout.replace('"ok":false', '"ok": false'),
                  f"{r.returncode} {folders} {r.stdout[-300:]!r} {r.stderr[-300:]!r}")
        finally:
            for p in (pids.read_text().split() if pids.exists() else []):
                try: os.kill(int(p), 9)
                except ProcessLookupError: pass
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
