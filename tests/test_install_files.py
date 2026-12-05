#!/usr/bin/env python3
"""Test how ./install changes your files: its helpers, taken from it, in a
scratch home. Nothing here touches your own files, mpd or services.

- A file you keep as a symlink (a dotfiles manager's) stays one: the file it
  leads to is what's replaced, all at once, with its mode.
- Keys, tokens and logins never go through a link, and nothing is written
  empty.
- A settings file that doesn't parse isn't written over.
- A drop-in of yours with omarock's name stays; omarock's goes beside it.
- Taking omarock's key out leaves any lines of yours between its markers.
- mpd's database, state and sticker files are made private alone, not the
  folders they're in, and a symlinked folder isn't followed.

    python3 -I tests/test_install_files.py
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALL = HERE.parent / "install"
failures = []

NAMES = ["ok", "bad", "note", "matches", "swap_in", "write_private", "write_settings",
         "settings_unreadable", "dropin_at", "put_dropin", "conf_value", "set_conf_value", "key_out",
         "mpd_dirs", "open_to_others"]


def functions():
    """The helpers' definitions, as install has them."""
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


def check(what, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {detail}"), flush=True)
    if not ok:
        failures.append(what)


def main():
    defs = functions()
    found = set(re.findall(r"^([a-z_]+)\(\)", defs, re.M))
    check("the helpers are all in install", found == set(NAMES), sorted(set(NAMES) - found))
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        dots = home / "dotfiles"
        dots.mkdir()
        env = dict(os.environ, HOME=str(home))

        def sh(script, stdin=""):
            prelude = ("set -uo pipefail\nprinted() { :; }\ngreen= red= yellow= reset=\n"
                       f"key_begin='-- omarock: begin' key_end='-- omarock: end' bindings={home}/bindings.lua\n")
            return subprocess.run(["bash", "-c", prelude + defs + "\n" + script], input=stdin, env=env,
                                  capture_output=True, text=True, timeout=30)

        # mpd.conf as a dotfiles link: replaced through it.
        conf_real = dots / "mpd.conf"
        conf_real.write_text('music_directory "~/Music"\nbind_to_address "localhost"\n')
        conf_real.chmod(0o640)
        conf = home / "mpd.conf"
        conf.symlink_to(conf_real)
        Path(str(conf) + ".new").write_text('music_directory "~/Music"\n')
        r = sh(f'swap_in "{conf}"')
        check("swap_in: a symlinked mpd.conf stays a link, the file it leads to replaced, its mode kept",
              r.returncode == 0 and conf.is_symlink() and conf_real.read_text() == 'music_directory "~/Music"\n'
              and conf_real.stat().st_mode & 0o777 == 0o640 and not Path(str(conf) + ".new").exists(), r.stderr)
        plain = home / "plain.conf"
        plain.write_text("old\n")
        plain.chmod(0o600)
        Path(str(plain) + ".new").write_text("new\n")
        r = sh(f'swap_in "{plain}"')
        check("swap_in: a plain file is replaced, its mode kept",
              plain.read_text() == "new\n" and plain.stat().st_mode & 0o777 == 0o600, r.stderr)

        # Keys: never through a link, never empty.
        cfg = home / ".config/omarock"
        cfg.mkdir(parents=True)
        cfg.chmod(0o700)
        target = dots / "token-elsewhere"
        target.write_text("theirs\n")
        (cfg / "bridge-token").symlink_to(target)
        r = sh(f'printf secret | write_private "{cfg}/bridge-token"')
        check("write_private: a key isn't written through a symlink",
              r.returncode != 0 and target.read_text() == "theirs\n" and "symlink" in r.stdout, r.stdout + r.stderr)
        (cfg / "bridge-token").unlink()
        r = sh(f'printf secret | write_private "{cfg}/bridge-token"')
        check("write_private: a key is written 600",
              r.returncode == 0 and (cfg / "bridge-token").read_text() == "secret"
              and (cfg / "bridge-token").stat().st_mode & 0o777 == 0o600, r.stderr)
        r = sh(f'printf "" | write_private "{cfg}/bridge-token"')
        check("write_private: nothing on stdin leaves the key as it was",
              r.returncode != 0 and (cfg / "bridge-token").read_text() == "secret", r.stderr)
        check("and leaves no temporary file behind", sorted(p.name for p in cfg.iterdir()) == ["bridge-token"],
              sorted(p.name for p in cfg.iterdir()))

        # settings.json: through a link; not over one that doesn't parse.
        settings_real = dots / "settings.json"
        settings_real.write_text('{"radio": true}\n')
        settings = cfg / "settings.json"
        settings.symlink_to(settings_real)
        r = sh(f'printf "%s\\n" \'{{"radio": false}}\' | write_settings "{settings}"')
        check("write_settings: a symlinked settings.json stays a link, the file it leads to written",
              r.returncode == 0 and settings.is_symlink() and settings_real.read_text() == '{"radio": false}\n', r.stderr)
        settings.unlink()
        settings.symlink_to(home / "gone/settings.json")
        r = sh(f'printf "{{}}\\n" | write_settings "{settings}"')
        check("write_settings: a link into a folder that isn't there is left alone",
              r.returncode != 0 and not (home / "gone").exists(), r.stdout + r.stderr)
        settings.unlink()
        settings.write_text('{"radio": true,}\n')
        r = sh(f'settings_unreadable "{settings}"')
        check("settings_unreadable: a hand edit that doesn't parse is caught, and said",
              r.returncode == 0 and "isn't valid JSON" in r.stdout, r.stdout)
        settings.write_text('{"radio": true}\n')
        check("and a good one isn't", sh(f'settings_unreadable "{settings}"').returncode != 0)
        settings.write_text("")
        check("nor an empty one", sh(f'settings_unreadable "{settings}"').returncode != 0)

        # Drop-ins: yours stays, omarock's goes beside it.
        d = home / ".config/systemd/user/mpd.service.d"
        d.mkdir(parents=True)
        r = sh(f'dropin_at "{d}" private.conf')
        check("dropin_at: no file there: omarock's own name", r.stdout.strip() == f"{d}/private.conf", r.stdout)
        (d / "private.conf").write_text("[Service]\nPrivateTmp=yes\n")
        r = sh(f'dropin_at "{d}" private.conf')
        check("dropin_at: a drop-in of yours with that name: omarock's goes beside it",
              r.stdout.strip() == f"{d}/omarock-private.conf", r.stdout)
        r = sh(f'printf "# omarock: x\\n" | put_dropin "{d}/private.conf"')
        check("put_dropin: never writes over yours",
              r.returncode != 0 and (d / "private.conf").read_text() == "[Service]\nPrivateTmp=yes\n", r.stdout)
        r = sh(f'printf "# omarock: one\\n" | put_dropin "{d}/omarock-private.conf" && '
               f'printf "# omarock: two\\n" | put_dropin "{d}/omarock-private.conf"')
        check("put_dropin: writes and replaces omarock's own",
              r.returncode == 0 and (d / "omarock-private.conf").read_text() == "# omarock: two\n", r.stderr)
        (d / "restart.conf").symlink_to(dots / "restart.conf")
        r = sh(f'printf "# omarock: x\\n" | put_dropin "{d}/restart.conf"')
        check("put_dropin: nor through a link", r.returncode != 0 and not (dots / "restart.conf").exists(), r.stdout)

        # mpd.conf's music folder through a link.
        r = sh(f'set_conf_value "{conf}" music_directory "/music"')
        check("set_conf_value: through the link, which stays, its mode kept",
              r.returncode == 0 and conf.is_symlink() and '"/music"' in conf_real.read_text()
              and conf_real.stat().st_mode & 0o777 == 0o640, r.stderr)

        # The key: omarock's lines out, yours between them kept.
        bind_real = dots / "bindings.lua"
        bind_real.write_text('o.bind("SUPER + A", "a", "a")\n\n-- omarock: begin\n'
                             'o.bind("SUPER + CTRL + M", "omarock", "omarchy-shell shell toggle marcewing.omarock")\n'
                             'o.bind("SUPER + B", "mine", "mine")\n-- omarock: end\n')
        (home / "bindings.lua").symlink_to(bind_real)
        r = sh("key_out")
        check("key_out: omarock's lines go, a line of yours between its markers stays, through the link",
              r.returncode == 0 and (home / "bindings.lua").is_symlink()
              and bind_real.read_text() == 'o.bind("SUPER + A", "a", "a")\n\no.bind("SUPER + B", "mine", "mine")\n',
              repr(bind_real.read_text()) + r.stderr)
        bind_real.write_text('o.bind("SUPER + A", "a", "a")\n\n-- omarock: begin\n'
                             'o.bind("SUPER + CTRL + M", "omarock", "omarchy-shell shell toggle marcewing.omarock")\n'
                             '-- omarock: end\n')
        r = sh("key_out")
        check("key_out: with only omarock's lines, they go with the blank line above them",
              bind_real.read_text() == 'o.bind("SUPER + A", "a", "a")\n', repr(bind_real.read_text()))

        # mpd's files: those alone, not the folder they share.
        share = home / ".local/share"
        (share / "other-app").mkdir(parents=True)
        (share / "other-app/data").write_text("x")
        (share / "mpd.db").write_text("db")
        playlists = home / ".config/mpd/playlists"
        playlists.mkdir(parents=True)
        mconf = home / ".config/mpd/mpd.conf"
        mconf.write_text(f'music_directory "~/Music"\nplaylist_directory "~/.config/mpd/playlists"\n'
                         f'db_file "~/.local/share/mpd.db"\nstate_file "~/.local/state/mpd/state"\n')
        r = sh(f'mpd_dirs "{mconf}"')
        got = r.stdout.split()
        check("mpd_dirs: the database file alone, not the folder other programs share",
              f"{share}/mpd.db" in got and str(share) not in got and f"{home}/.config/mpd" in got, got)
        linked = home / "linked"
        linked.symlink_to(share / "other-app")
        (share / "other-app/data").chmod(0o644)
        r = sh(f'open_to_others "{linked}" "{share}/mpd.db"')
        check("open_to_others: a symlinked folder isn't followed; a file is looked at itself",
              r.stdout.split() == [f"{share}/mpd.db"], r.stdout)
    print(f"{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
