#!/usr/bin/env python3
"""Test tools/install-sxm in a scratch home, with a stand-in venv (its python
writes down how it was run) and a stand-in systemctl: nothing is installed
from PyPI, and nothing here reaches systemd or your files.

- pip is run on the pinned packages as wheels only, without your pip
  settings (pip.conf, PIP_*) or Python's (PYTHON*): a no-binary there would
  have it build them, fetching build tools no hash checks.
- Making the venv and the service's folder yours alone leaves alone a file
  there that is a hard link to one somewhere else.

    python3 -I tests/test_install_sxm.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALL_SXM = HERE.parent / "tools" / "install-sxm"
failures = []


def check(what, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {detail}"), flush=True)
    if not ok:
        failures.append(what)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        venv = home / ".local/share/omarock/sxm-venv"
        dest = home / ".local/share/omarock/sxm"
        (venv / "bin").mkdir(parents=True)
        dest.mkdir(parents=True)
        (home / "bin").mkdir()
        # How pip was run: by the venv's python, or its pip script.
        logger = ("#!/bin/bash\n"
                  f"python3 -I -c 'import json, os, sys; print(json.dumps({{\"argv\": sys.argv[1:], "
                  f"\"env\": {{k: v for k, v in os.environ.items() if k.startswith((\"PIP_\", \"PYTHON\"))}}}}))' "
                  f'"$(basename "$0")" "$@" >>{home}/pip.log\n')
        for name in ("python", "pip"):
            (venv / "bin" / name).write_text(logger)
            (venv / "bin" / name).chmod(0o755)
        (home / "bin" / "systemctl").write_text("#!/bin/bash\nexit 0\n")
        (home / "bin" / "systemctl").chmod(0o755)
        outside = home / "outside"
        outside.mkdir()
        victim = outside / "shared.txt"
        victim.write_text("yours\n")
        victim.chmod(0o644)
        os.link(victim, dest / "linked.txt")
        own = dest / "own.txt"
        own.write_text("omarock's\n")
        own.chmod(0o644)
        (home / ".config/pip").mkdir(parents=True)
        (home / ".config/pip/pip.conf").write_text("[global]\nno-binary = :all:\nextra-index-url = http://127.0.0.1:9/simple\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PIP_", "XDG_"))}
        env.update(HOME=str(home), PATH=f"{home / 'bin'}:{os.environ['PATH']}", PIP_NO_BINARY=":all:")
        r = subprocess.run([str(INSTALL_SXM)], env=env, capture_output=True, text=True, timeout=120)
        check("install-sxm runs in the scratch home", r.returncode == 0, r.stderr[-500:])
        runs = [json.loads(line) for line in (home / "pip.log").read_text().splitlines()] if (home / "pip.log").exists() else []
        pip = [run for run in runs if "install" in run["argv"]]
        args = pip[0]["argv"] if pip else []
        check("pip runs as the venv's python -I -m pip, isolated, on wheels only, every one hash-checked",
              len(pip) == 1 and args[:5] == ["python", "-I", "-m", "pip", "--isolated"]
              and "--only-binary" in args and args[args.index("--only-binary") + 1] == ":all:" and "--require-hashes" in args,
              str(runs))
        check("with no pip config file read", bool(pip) and pip[0]["env"].get("PIP_CONFIG_FILE") == "/dev/null", str(runs))
        check("a file there that is a hard link to one elsewhere keeps its mode",
              victim.stat().st_mode & 0o777 == 0o644, oct(victim.stat().st_mode & 0o777))
        check("and omarock's own files are made yours alone",
              own.stat().st_mode & 0o777 == 0o600 and dest.stat().st_mode & 0o777 == 0o700,
              f"{oct(own.stat().st_mode & 0o777)} {oct(dest.stat().st_mode & 0o777)}")
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
