#!/usr/bin/env python3
"""Test how ./install changes your files, with install's own functions, in a
scratch home, with stand-ins for systemctl, mpd, mpc and the rest first on the
PATH. Nothing here touches your own files, mpd or services.

- A file you keep as a symlink (a dotfiles manager's) stays one: the file it
  leads to is what's replaced, with its mode, group and ACL, and only if it
  still holds what was read; a save in between is never lost.
- Keys, tokens and logins never go through a link, and nothing is written
  empty.
- A settings file that doesn't parse isn't written over.
- A drop-in of yours with omarock's name stays; omarock's goes beside it, and
  one of yours put there meanwhile stays.
- Taking omarock's key out leaves any lines of yours between its markers.
- mpd's database, state and sticker files are made private alone, not the
  folders they're in, a symlinked folder isn't followed, and a file with
  another link keeps its mode.
- No mpd.conf.new: nothing of yours by that name is lost, and no copy of
  mpd.conf is left for others to read.
- The steps: mpd's music folder said changed only when it is; mpd's proxy,
  crash and mpd-mpris drop-ins; Spotify and SiriusXM left on at each login;
  Soloist installed only as it was shown; the pairing's firewall sweep.

    python3 -I tests/test_install_files.py
"""
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
INSTALL = ROOT / "install"
failures = []

NAMES = ["ok", "bad", "note", "matches", "replace_file", "write_private", "edit_settings",
         "settings_unreadable", "dropin_at", "put_dropin", "folder_state", "conf_value", "set_conf_value", "key_out",
         "mpd_dirs", "open_to_others", "own_private", "mpd_tcp", "mpd_socket_undo", "mpd_conf_undo",
         "older_dropin", "mpris_yours", "mpris_unsocketed", "mpris_socket", "turned_on",
         "sweep_pairing_rules", "cleanup_firewall", "soloist_offer", "step_soloist"]
ACL = "system.posix_acl_access"

STUBS = {
    # systemctl: logs what it's asked, and answers from $HOME/.sys: UNIT.active,
    # UNIT.enabled, and UNIT.PROPERTY for show.
    "systemctl": r'''#!/bin/bash
printf '%s\n' "$*" >>"$HOME/systemctl.log"
user=false
[[ ${1:-} == --user ]] && { user=true; shift; }
cmd=${1:-}; shift
units=() now=false prop=""
while (($#)); do
  case $1 in
    -p) prop=$2; shift ;;
    --now) now=true ;;
    -*) ;;
    *) units+=("$1") ;;
  esac
  shift
done
$user || exit 3
case $cmd in
  is-active) for u in "${units[@]}"; do [[ -e $HOME/.sys/$u.active ]] || exit 3; done ;;
  is-enabled) for u in "${units[@]}"; do [[ -e $HOME/.sys/$u.enabled ]] || exit 1; done ;;
  show) [[ -f $HOME/.sys/${units[0]}.$prop ]] && cat "$HOME/.sys/${units[0]}.$prop" ;;
  show-environment) cat "$HOME/.sys/environment" 2>/dev/null ;;
  enable) for u in "${units[@]}"; do touch "$HOME/.sys/$u.enabled"; $now && touch "$HOME/.sys/$u.active"; done ;;
  disable) for u in "${units[@]}"; do rm -f "$HOME/.sys/$u.enabled"; $now && rm -f "$HOME/.sys/$u.active"; done ;;
  start | restart) for u in "${units[@]}"; do touch "$HOME/.sys/$u.active"; done ;;
esac
exit 0
''',
    "mpc": r'''#!/bin/bash
printf '%s %s\n' "${MPD_HOST:-}" "$*" >>"$HOME/mpc.log"
case "$*" in *stats*) echo "Songs: ${FAKE_SONGS:-5}" ;; esac
exit 0
''',
    "mpd": '#!/bin/sh\necho "Music Player Daemon 0.24.16"\n',
    "pacman": "#!/bin/sh\nexit 0\n",
    "xdg-user-dir": '#!/bin/sh\necho "$HOME/Music"\n',
    "ss": "#!/bin/sh\nexit 0\n",
    "hyprctl": "#!/bin/sh\nexit 1\n",
    "journalctl": "#!/bin/sh\nexit 0\n",
    "omarchy": "#!/bin/sh\nexit 0\n",
    "gum": "#!/bin/sh\nexit 1\n",
    "getent": "#!/bin/sh\nexit 2\n",
    "sudo": '#!/bin/sh\necho "sudo $*" >>"$HOME/sudo.log"\nexit 1\n',
    "curl": '#!/bin/sh\necho "curl $*" >>"$HOME/curl.log"\ncat "$HOME/.curl-reply" 2>/dev/null\n',
}

# A stand-in for renameat2, loaded first: before the first exchange
# (RENAME_EXCHANGE) it writes OMAROCK_TEST_WRITE over the file being replaced,
# as an editor's save landing at that moment would; with
# OMAROCK_TEST_EXCHANGE=stuck the second exchange (the one putting it back)
# fails.
SHIM = r'''
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
static int calls;
int renameat2(int od, const char *op, int nd, const char *np, unsigned int flags) {
    static int (*real)(int, const char *, int, const char *, unsigned int);
    if (!real) real = dlsym(RTLD_NEXT, "renameat2");
    const char *mode = getenv("OMAROCK_TEST_EXCHANGE");
    if (mode && (flags & 2)) {
        calls++;
        if (calls == 1) {
            const char *text = getenv("OMAROCK_TEST_WRITE");
            int fd = openat(nd, np, O_WRONLY | O_TRUNC);
            if (fd >= 0) { if (write(fd, text, strlen(text)) < 0) {} close(fd); }
        } else if (calls == 2 && strcmp(mode, "stuck") == 0) {
            errno = EPERM;
            return -1;
        }
    }
    return real(od, op, nd, np, flags);
}
'''


def flat(text):
    """explain's paragraphs, unfolded (fold breaks a long path anywhere)."""
    return re.sub(r"\n  ", "", text)


def check(what, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {detail}"), flush=True)
    if not ok:
        failures.append(what)


def acl(path):
    try:
        return os.getxattr(path, ACL)
    except OSError:
        return None


def getfacl(path):
    return subprocess.run(["getfacl", "-c", "-p", "-n", str(path)], capture_output=True, text=True).stdout


class Home:
    """A scratch home, its stand-ins, and install's functions, sourced."""

    def __init__(self, root, name):
        self.home = Path(root) / name
        self.home.mkdir()
        self.home.chmod(0o700)
        self.bin = self.home / "stub-bin"
        self.bin.mkdir()
        for name, script in STUBS.items():
            (self.bin / name).write_text(script)
            (self.bin / name).chmod(0o755)
        (self.home / ".sys").mkdir()
        self.run_dir = self.home / "run"
        self.run_dir.mkdir(mode=0o700)
        self.answers = self.home / "answers"
        self.answers.write_text("")
        self.tmp = self.home / "tmp"
        self.tmp.mkdir()

    def sys(self, name, value=""):
        (self.home / ".sys" / name).write_text(value)

    def sh(self, script, stdin="", answers="", env=None):
        self.answers.write_text(answers)
        e = dict(os.environ, HOME=str(self.home), PATH=f"{self.bin}:{os.environ['PATH']}",
                 XDG_RUNTIME_DIR=str(self.run_dir), OMAROCK_INSTALL_ANSWERS=str(self.answers),
                 TMPDIR=str(self.tmp), LANG="C.UTF-8")
        for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "MPD_HOST", "LD_PRELOAD"):
            e.pop(k, None)
        e.update(env or {})
        prelude = (f'source <(sed \'$d\' "{INSTALL}")\nrepo="{ROOT}"\n'
                   f"key_begin='-- omarock: begin' key_end='-- omarock: end' bindings={self.home}/bindings.lua\n")
        return subprocess.run(["bash", "-c", prelude + script], input=stdin, env=e, cwd=ROOT,
                              capture_output=True, text=True, timeout=120)

    def log(self, name):
        p = self.home / name
        return p.read_text() if p.exists() else ""


def compile_shim(tmp):
    so = Path(tmp) / "exchange-shim.so"
    src = Path(tmp) / "exchange-shim.c"
    src.write_text(SHIM)
    r = subprocess.run(["cc", "-shared", "-fPIC", "-o", str(so), str(src), "-ldl"], capture_output=True, text=True)
    return so if r.returncode == 0 else None


def files(tmp):
    """Unit helpers: links, keys, settings, drop-ins, the key, mpd's files."""
    h = Home(tmp, "files")
    home = h.home
    dots = home / "dotfiles"
    dots.mkdir()

    # mpd.conf as a dotfiles link: replaced through it.
    conf_real = dots / "mpd.conf"
    conf_real.write_text('music_directory "~/Music"\nbind_to_address "/run/x/mpd/socket"\nbind_to_address "localhost"\n')
    conf_real.chmod(0o640)
    conf = home / "mpd.conf"
    conf.symlink_to(conf_real)
    r = h.sh(f'mpd_tcp "{conf}" edit | replace_file "{conf}"')
    check("replace_file: a symlinked mpd.conf stays a link, the file it leads to replaced, its mode kept",
          r.returncode == 0 and conf.is_symlink() and '# omarock (socket only): bind_to_address "localhost"' in conf_real.read_text()
          and conf_real.stat().st_mode & 0o777 == 0o640, r.stdout + r.stderr)
    plain = home / "plain.conf"
    plain.write_text("old\n")
    plain.chmod(0o600)
    r = h.sh(f'printf "old\\n\\0new\\n" | replace_file "{plain}"')
    check("replace_file: a plain file is replaced, its mode kept",
          plain.read_text() == "new\n" and plain.stat().st_mode & 0o777 == 0o600, r.stderr)
    r = h.sh(f'printf "older\\n\\0new\\n" | replace_file "{plain}"; echo "rc=$?"')
    check("replace_file: a file that no longer holds what was read is left as it is, and said",
          plain.read_text() == "new\n" and "rc=3" in r.stdout and "changed meanwhile" in r.stdout, r.stdout + r.stderr)

    # Keys: never through a link, never empty.
    cfg = home / ".config/omarock"
    cfg.mkdir(parents=True)
    cfg.chmod(0o700)
    target = dots / "token-elsewhere"
    target.write_text("theirs\n")
    (cfg / "bridge-token").symlink_to(target)
    r = h.sh(f'printf secret | write_private "{cfg}/bridge-token"')
    check("write_private: a key isn't written through a symlink",
          r.returncode != 0 and target.read_text() == "theirs\n" and "symlink" in r.stdout, r.stdout + r.stderr)
    (cfg / "bridge-token").unlink()
    r = h.sh(f'printf secret | write_private "{cfg}/bridge-token"')
    check("write_private: a key is written 600",
          r.returncode == 0 and (cfg / "bridge-token").read_text() == "secret"
          and (cfg / "bridge-token").stat().st_mode & 0o777 == 0o600, r.stderr)
    r = h.sh(f'printf "" | write_private "{cfg}/bridge-token"')
    check("write_private: nothing on stdin leaves the key as it was",
          r.returncode != 0 and (cfg / "bridge-token").read_text() == "secret", r.stderr)
    check("and leaves no temporary file behind", sorted(p.name for p in cfg.iterdir()) == ["bridge-token"],
          sorted(p.name for p in cfg.iterdir()))

    # settings.json: through a link; not over one that doesn't parse.
    settings_real = dots / "settings.json"
    settings_real.write_text('{"radio": true}\n')
    settings = cfg / "settings.json"
    settings.symlink_to(settings_real)
    r = h.sh(f'edit_settings "{settings}" \'.[$k] = $v\' radio <<<false')
    check("edit_settings: a symlinked settings.json stays a link, the file it leads to written",
          r.returncode == 0 and settings.is_symlink() and json.loads(settings_real.read_text()) == {"radio": False},
          r.stdout + r.stderr)
    settings.unlink()
    settings.symlink_to(home / "gone/settings.json")
    r = h.sh(f'edit_settings "{settings}" \'.[$k] = $v\' radio <<<false')
    check("edit_settings: a link into a folder that isn't there is left alone",
          r.returncode != 0 and not (home / "gone").exists(), r.stdout + r.stderr)
    settings.unlink()
    r = h.sh(f'edit_settings "{settings}" \'.[$k] = $v\' radio <<<true')
    check("edit_settings: a new settings.json is yours alone",
          r.returncode == 0 and json.loads(settings.read_text()) == {"radio": True}
          and settings.stat().st_mode & 0o777 == 0o600, r.stdout + r.stderr)
    settings.write_text('{"radio": true,}\n')
    r = h.sh(f'settings_unreadable "{settings}"')
    check("settings_unreadable: a hand edit that doesn't parse is caught, and said",
          r.returncode == 0 and "isn't valid JSON" in r.stdout, r.stdout)
    r = h.sh(f'edit_settings "{settings}" \'.[$k] = $v\' radio <<<false')
    check("edit_settings: nor written over", r.returncode != 0 and settings.read_text() == '{"radio": true,}\n',
          r.stdout)
    settings.write_text('{"radio": true}\n')
    check("and a good one isn't", h.sh(f'settings_unreadable "{settings}"').returncode != 0)
    settings.write_text("")
    check("nor an empty one", h.sh(f'settings_unreadable "{settings}"').returncode != 0)

    # Drop-ins: yours stays, omarock's goes beside it.
    d = home / ".config/systemd/user/mpd.service.d"
    d.mkdir(parents=True)
    r = h.sh(f'dropin_at "{d}" private.conf')
    check("dropin_at: no file there: omarock's own name", r.stdout.strip() == f"{d}/private.conf", r.stdout)
    (d / "private.conf").write_text("[Service]\nPrivateTmp=yes\n")
    r = h.sh(f'dropin_at "{d}" private.conf')
    check("dropin_at: a drop-in of yours with that name: omarock's goes beside it",
          r.stdout.strip() == f"{d}/omarock-private.conf", r.stdout)
    r = h.sh(f'printf "# omarock: x\\n" | put_dropin "{d}/private.conf"')
    check("put_dropin: never writes over yours",
          r.returncode != 0 and (d / "private.conf").read_text() == "[Service]\nPrivateTmp=yes\n", r.stdout)
    r = h.sh(f'printf "# omarock: one\\n" | put_dropin "{d}/omarock-private.conf" && '
             f'printf "# omarock: two\\n" | put_dropin "{d}/omarock-private.conf"')
    check("put_dropin: writes and replaces omarock's own, 644",
          r.returncode == 0 and (d / "omarock-private.conf").read_text() == "# omarock: two\n"
          and (d / "omarock-private.conf").stat().st_mode & 0o777 == 0o644, r.stderr)
    (d / "restart.conf").symlink_to(dots / "restart.conf")
    r = h.sh(f'printf "# omarock: x\\n" | put_dropin "{d}/restart.conf"')
    check("put_dropin: nor through a link", r.returncode != 0 and not (dots / "restart.conf").exists(), r.stdout)

    # A drop-in of yours put where omarock's is, while put_dropin waits for what
    # it writes: it stays.
    ours = d / "omarock-race.conf"
    ours.write_text("# omarock: before\n")
    fifo = home / "held"
    os.mkfifo(fifo)
    e = dict(os.environ, HOME=str(home), PATH=f"{h.bin}:{os.environ['PATH']}", OMAROCK_INSTALL_ANSWERS=str(h.answers))
    p = subprocess.Popen(["bash", "-c", f'source <(sed \'$d\' "{INSTALL}")\nrepo="{ROOT}"\nput_dropin "{ours}" <"{fifo}"'],
                         env=e, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    with open(fifo, "w") as w:
        w.write("# omarock: after\n")
        w.flush()
        time.sleep(1.5)
        ours.write_text("[Service]\nMine=yes\n")
    out = p.communicate(timeout=30)[0]
    check("put_dropin: a drop-in of yours that lands there meanwhile is never written over",
          p.returncode != 0 and ours.read_text() == "[Service]\nMine=yes\n" and "isn't omarock's" in out
          and sorted(x.name for x in d.iterdir() if x.name.startswith("omarock-race")) == ["omarock-race.conf"],
          out + repr(ours.read_text()))

    # mpd.conf's music folder through a link.
    conf_real.write_text('music_directory "~/Music"\n')
    r = h.sh(f'set_conf_value "{conf}" music_directory "/music"')
    check("set_conf_value: through the link, which stays, its mode kept",
          r.returncode == 0 and conf.is_symlink() and '"/music"' in conf_real.read_text()
          and conf_real.stat().st_mode & 0o777 == 0o640, r.stderr)

    # The key: omarock's lines out, yours between them kept.
    bind_real = dots / "bindings.lua"
    bind_real.write_text('o.bind("SUPER + A", "a", "a")\n\n-- omarock: begin\n'
                         'o.bind("SUPER + CTRL + M", "omarock", "omarchy-shell shell toggle marcewing.omarock")\n'
                         'o.bind("SUPER + B", "mine", "mine")\n-- omarock: end\n')
    (home / "bindings.lua").symlink_to(bind_real)
    r = h.sh("key_out")
    check("key_out: omarock's lines go, a line of yours between its markers stays, through the link",
          r.returncode == 0 and (home / "bindings.lua").is_symlink()
          and bind_real.read_text() == 'o.bind("SUPER + A", "a", "a")\n\no.bind("SUPER + B", "mine", "mine")\n',
          repr(bind_real.read_text()) + r.stderr)
    bind_real.write_text('o.bind("SUPER + A", "a", "a")\n\n-- omarock: begin\n'
                         'o.bind("SUPER + CTRL + M", "omarock", "omarchy-shell shell toggle marcewing.omarock")\n'
                         '-- omarock: end\n')
    r = h.sh("key_out")
    check("key_out: with only omarock's lines, they go with the blank line above them",
          bind_real.read_text() == 'o.bind("SUPER + A", "a", "a")\n', repr(bind_real.read_text()))
    r = h.sh("key_out")
    check("key_out: with none, nothing changes", r.returncode == 0 and bind_real.read_text() == 'o.bind("SUPER + A", "a", "a")\n',
          r.stdout + r.stderr)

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
    r = h.sh(f'mpd_dirs "{mconf}"')
    got = r.stdout.split()
    check("mpd_dirs: the database file alone, not the folder other programs share",
          f"{share}/mpd.db" in got and str(share) not in got and f"{home}/.config/mpd" in got, got)
    linked = home / "linked"
    linked.symlink_to(share / "other-app")
    (share / "other-app/data").chmod(0o644)
    (share / "mpd.db").chmod(0o644)
    r = h.sh(f'open_to_others "{linked}" "{share}/mpd.db"')
    check("open_to_others: a symlinked folder isn't followed; a file is looked at itself",
          r.stdout.split() == [f"{share}/mpd.db"], r.stdout)


def access(tmp):
    """M9: a replaced file keeps its group and ACL, and gets none it didn't have."""
    h = Home(tmp, "access")
    home = h.home
    dots = home / "dots"
    dots.mkdir()
    nobody = 65534
    conf_real = dots / "mpd.conf"
    conf_real.write_text('music_directory "~/Music"\npassword "pw@read"\n')
    conf_real.chmod(0o640)
    subprocess.run(["setfacl", "-m", f"u:{nobody}:r,g::-,m::r", str(conf_real)], check=True)
    before = getfacl(conf_real)
    conf = home / "mpd.conf"
    conf.symlink_to(conf_real)
    r = h.sh(f'set_conf_value "{conf}" music_directory "/music"')
    check("set_conf_value: the file's ACL comes with it (a named reader kept, the group still kept out)",
          r.returncode == 0 and '"/music"' in conf_real.read_text() and getfacl(conf_real) == before,
          r.stdout + r.stderr + getfacl(conf_real))

    # A folder whose default ACL names another reader, and a file with no ACL.
    shared = home / "shared"
    shared.mkdir()
    subprocess.run(["setfacl", "-d", "-m", f"u:{nobody}:r", str(shared)], check=True)
    plain = shared / "mpd.conf"
    plain.write_text('music_directory "~/Music"\n')
    os.removexattr(plain, ACL) if acl(plain) else None
    plain.chmod(0o640)
    r = h.sh(f'set_conf_value "{plain}" music_directory "/music"')
    check("set_conf_value: a file with no ACL gets none from its folder's default ACL, its mode kept",
          r.returncode == 0 and '"/music"' in plain.read_text() and acl(plain) is None
          and plain.stat().st_mode & 0o777 == 0o640, r.stdout + r.stderr + getfacl(plain))

    groups = [g for g in os.getgroups() if g != os.getgid()]
    if groups:
        g = groups[0]
        grouped = home / "grouped.conf"
        grouped.write_text("a\n")
        os.chown(grouped, -1, g)
        grouped.chmod(0o640)
        r = h.sh(f'printf "a\\n\\0b\\n" | replace_file "{grouped}"')
        check("replace_file: the file's group comes with it",
              r.returncode == 0 and grouped.read_text() == "b\n" and grouped.stat().st_gid == g, r.stdout + r.stderr)
    else:
        print("skip the group check: this account has no other group")

    # The key's file, and omarock-account's music folder, the same way.
    bind_real = dots / "bindings.lua"
    bind_real.write_text('x\n\n-- omarock: begin\no.bind("SUPER + CTRL + M", "omarock", "t")\n-- omarock: end\n')
    bind_real.chmod(0o644)
    subprocess.run(["setfacl", "-m", f"u:{nobody}:-", str(bind_real)], check=True)
    before = getfacl(bind_real)
    (home / "bindings.lua").symlink_to(bind_real)
    r = h.sh("key_out")
    check("key_out: the bindings' ACL comes with them", bind_real.read_text() == "x\n" and getfacl(bind_real) == before,
          r.stdout + r.stderr + getfacl(bind_real))

    mconf_dir = home / ".config/mpd"
    mconf_dir.mkdir(parents=True)
    mconf = mconf_dir / "mpd.conf"
    mconf.write_text('music_directory "~/Music"\npassword "pw@read"\n')
    mconf.chmod(0o640)
    subprocess.run(["setfacl", "-m", f"u:{nobody}:r,g::-,m::r", str(mconf)], check=True)
    before = getfacl(mconf)
    (home / "Tunes").mkdir()
    cfg = home / ".config/omarock"
    cfg.mkdir(parents=True)
    (cfg / "settings.json").write_text(json.dumps({"socket": "~/.mpd/socket"}))
    e = dict(os.environ, HOME=str(home), PATH=f"{h.bin}:{os.environ['PATH']}", XDG_RUNTIME_DIR=str(h.run_dir))
    e.pop("XDG_CONFIG_HOME", None)
    r = subprocess.run([str(ROOT / "tools/omarock-account"), "music-folder"], input=f"{home}/Tunes\n", env=e,
                       capture_output=True, text=True, timeout=60)
    check("omarock-account music-folder: an empty folder isn't taken (mpd would forget every song)",
          r.returncode == 1 and "is empty" in r.stderr and '"~/Music"' in mconf.read_text() and "update" not in h.log("mpc.log"),
          r.stdout + r.stderr)
    (home / "Tunes/song.flac").touch()
    r = subprocess.run([str(ROOT / "tools/omarock-account"), "music-folder"], input=f"{home}/Tunes\n", env=e,
                       capture_output=True, text=True, timeout=60)
    check("omarock-account music-folder: mpd.conf's ACL comes with it",
          r.returncode == 0 and f'"{home}/Tunes"' in mconf.read_text() and getfacl(mconf) == before,
          r.stdout + r.stderr + getfacl(mconf))
    check("omarock-account music-folder: mpd is asked to read it where omarock reaches mpd (its socket setting)",
          f"{home}/.mpd/socket -q update" in h.log("mpc.log"), h.log("mpc.log"))


def exchanged(tmp, shim):
    """M10: what's replaced is swapped in, and a save that landed in between is kept."""
    if not shim:
        print("skip the exchange checks: no C compiler")
        return
    h = Home(tmp, "exchange")
    home = h.home
    conf = home / "mpd.conf"
    conf.write_text('music_directory "~/Music"\n')
    hook = {"LD_PRELOAD": str(shim), "OMAROCK_TEST_EXCHANGE": "change", "OMAROCK_TEST_WRITE": 'music_directory "~/Mine"\n'}
    r = h.sh(f'set_conf_value "{conf}" music_directory "/music"; echo "rc=$?"', env=hook)
    check("set_conf_value: a save landing as it's replaced stays, and it says so",
          conf.read_text() == 'music_directory "~/Mine"\n' and "changed meanwhile" in r.stdout and "rc=0" not in r.stdout
          and sorted(p.name for p in home.iterdir() if p.name.startswith("mpd.conf")) == ["mpd.conf"],
          r.stdout + r.stderr + repr(conf.read_text()))
    conf.write_text('music_directory "~/Music"\n')
    r = h.sh(f'set_conf_value "{conf}" music_directory "/music"; echo "rc=$?"', env=dict(hook, OMAROCK_TEST_EXCHANGE="stuck"))
    kept = [p for p in home.iterdir() if p.name.startswith("mpd.conf.")]
    check("set_conf_value: one that can't be put back is kept, and where is said",
          "rc=4" in r.stdout and len(kept) == 1 and kept[0].read_text() == 'music_directory "~/Mine"\n'
          and str(kept[0]) in r.stdout, r.stdout + r.stderr)

    cfg = home / ".config/omarock"
    cfg.mkdir(parents=True)
    settings = cfg / "settings.json"
    settings.write_text('{"radio": true}\n')
    r = h.sh(f'edit_settings "{settings}" \'.[$k] = $v\' spotify <<<true',
             env=dict(hook, OMAROCK_TEST_WRITE='{"radio": true, "lookup": "spotify"}\n'))
    check("edit_settings: a save landing as it writes is kept, and the setting made on it",
          r.returncode == 0 and json.loads(settings.read_text()) == {"radio": True, "lookup": "spotify", "spotify": True},
          r.stdout + r.stderr + settings.read_text())

    d = home / ".config/systemd/user/mpd.service.d"
    d.mkdir(parents=True)
    (d / "restart.conf").write_text("# omarock: one\n")
    r = h.sh(f'printf "# omarock: two\\n" | put_dropin "{d}/restart.conf"',
             env=dict(hook, OMAROCK_TEST_WRITE="[Service]\nRestart=always\n"))
    check("put_dropin: a drop-in of yours landing as it's replaced stays",
          r.returncode != 0 and (d / "restart.conf").read_text() == "[Service]\nRestart=always\n", r.stdout + r.stderr)


def no_new(tmp):
    """M11, M12: no mpd.conf.new, so none of yours lost and no copy left open."""
    h = Home(tmp, "nonew")
    home = h.home
    conf = home / "mpd.conf"
    conf.write_text('music_directory "~/Music"\n# omarock: a unix socket (Omarchy\'s bar can\'t use TCP)\n'
                    'bind_to_address "/run/u/mpd/socket"\nbind_to_address "0.0.0.0"\n')
    conf.chmod(0o600)
    mine = home / "mpd.conf.new"
    mine.write_text("mine\n")
    r = h.sh(f'umask 022; mpd_tcp "{conf}" edit >/dev/null; mpd_socket_undo "{conf}" after >/dev/null; '
             f'mpd_conf_undo "{conf}" edit >/dev/null')
    check("mpd.conf's edits write nothing beside it: a mpd.conf.new of yours stays, and no copy is left for others",
          mine.read_text() == "mine\n" and sorted(p.name for p in home.iterdir() if p.name.startswith("mpd.conf"))
          == ["mpd.conf", "mpd.conf.new"], r.stdout + r.stderr + str(sorted(p.name for p in home.iterdir())))
    r = h.sh(f'umask 022; mpd_tcp "{conf}" edit | replace_file "{conf}"')
    check("and the edit replaces mpd.conf, kept 600, yours left as it was",
          r.returncode == 0 and "0.0.0.0" in conf.read_text() and conf.read_text().count("# omarock (socket only)") == 1
          and conf.stat().st_mode & 0o777 == 0o600 and mine.read_text() == "mine\n", r.stdout + r.stderr)


def private_walk(tmp):
    """M14: making omarock's files yours alone leaves a file with another link."""
    h = Home(tmp, "walk")
    home = h.home
    outside = home / "Shared/song.txt"
    outside.parent.mkdir()
    outside.write_text("x")
    outside.chmod(0o644)
    cache = home / ".cache/omarock"
    cache.mkdir(parents=True)
    os.link(outside, cache / "linked")
    (cache / "mine").write_text("y")
    (cache / "mine").chmod(0o644)
    (cache / "sub").mkdir(mode=0o755)
    (cache / "sub").chmod(0o755)
    (cache / "to-outside").symlink_to(outside)
    r = h.sh("own_private")
    check("own_private: a file with another link keeps its mode (and its other name with it)",
          outside.stat().st_mode & 0o777 == 0o644, r.stdout + r.stderr)
    check("own_private: omarock's own files and folders become yours alone",
          (cache / "mine").stat().st_mode & 0o777 == 0o600 and (cache / "sub").stat().st_mode & 0o777 == 0o700
          and "yours alone now" in r.stdout, r.stdout + r.stderr)
    r = h.sh("own_private")
    check("own_private: run again, nothing to do (no command)", r.stdout.strip() == "" and r.stderr.strip() == "",
          r.stdout + r.stderr)


def dropins_removed(tmp):
    """M10: --uninstall's drop-ins are deleted only if they're still omarock's
    when they go: one of yours put in a listed one's place stays."""
    import subprocess
    folder = Path(tmp) / "dropins"
    folder.mkdir()
    ours, mine, link = folder / "restart.conf", folder / "private.conf", folder / "no-proxy.conf"
    ours.write_text("# omarock: test\n[Service]\n")
    mine.write_text("[Service]\nUMask=0022\n")
    link.symlink_to(ours)
    tool = Path(__file__).resolve().parent.parent / "tools/omarock-files"
    r = subprocess.run([str(tool), "remove", str(ours), str(mine), str(link), str(folder / "gone.conf")],
                       capture_output=True, text=True, timeout=30)
    check("omarock-files remove: omarock's drop-in goes; a file of yours, or a link, stays as it was",
          not ours.exists() and mine.read_text() == "[Service]\nUMask=0022\n" and link.is_symlink()
          and sorted(p.name for p in folder.iterdir()) == ["no-proxy.conf", "private.conf"], r.stderr)


def commands(h):
    """What systemctl was asked to do, beyond being asked what's there."""
    return [l for l in h.log("systemctl.log").splitlines() if not re.match(r"(--user )?(show|is-active|is-enabled)", l)]


def mpd_home(h, conf_text=None):
    """A home where mpd is set up as ./install leaves it."""
    home = h.home
    sock = h.run_dir / "mpd/socket"
    sock.parent.mkdir()
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(sock))
    s.close()
    conf_dir = home / ".config/mpd"
    conf_dir.mkdir(parents=True, mode=0o700)
    conf = conf_dir / "mpd.conf"
    conf.write_text(conf_text or (
        'music_directory     "~/Music"\nplaylist_directory  "~/.local/share/mpd/playlists"\n'
        'db_file             "~/.local/share/mpd/database"\nstate_file          "~/.local/state/mpd/state"\n'
        'sticker_file        "~/.local/share/mpd/sticker.sql"\nrestore_paused      "yes"\n\n'
        f'# omarock: a unix socket (Omarchy\'s bar can\'t use TCP)\nbind_to_address     "{sock}"\n'))
    conf.chmod(0o600)
    for d in (".local/share/mpd/playlists", ".local/state/mpd"):
        (home / d).mkdir(parents=True, mode=0o700)
    (home / ".local/share/mpd").chmod(0o700)
    (home / ".local/share").chmod(0o700)
    units = home / ".config/systemd/user"
    (units / "mpd.service.d").mkdir(parents=True)
    (units / "mpd.service.d/runtime-dir.conf").write_text("# omarock: x\n[Service]\nRuntimeDirectory=mpd\n")
    mpris = units / "mpd-mpris.service.d"
    mpris.mkdir()
    (mpris / "follow-mpd.conf").write_text("# omarock: follow mpd\n[Service]\nRestart=always\nRestartSec=3\n"
                                           "RestartSteps=5\nRestartMaxDelaySec=5min\n")
    (mpris / "mpd-socket.conf").write_text(
        f'# omarock: mpd-mpris finds mpd on its socket\n[Service]\nExecStart=\n'
        f'ExecStart=mpd-mpris -no-instance -network unix -host "{sock}"\n')
    envd = home / ".config/environment.d"
    envd.mkdir()
    (envd / "omarock-mpd.conf").write_text(f"# omarock: x\nMPD_HOST={sock}\n")
    for u in ("mpd", "mpd-mpris"):
        h.sys(u + ".active")
        h.sys(u + ".enabled")
    h.sys("mpd.UMask", "0077")
    h.sys("mpd.Restart", "on-failure")
    h.sys("mpd.UnsetEnvironment", "http_proxy HTTP_PROXY https_proxy HTTPS_PROXY all_proxy ALL_PROXY")
    h.sys("mpd.MainPID", "0")
    h.sys("mpd-mpris.FragmentPath", "/usr/lib/systemd/user/mpd-mpris.service")
    h.sys("mpd-mpris.DropInPaths", f"{mpris}/follow-mpd.conf {mpris}/mpd-socket.conf")
    h.sys("mpd-mpris.ExecStart", f"{{ path=/usr/bin/mpd-mpris ; argv[]=mpd-mpris -no-instance -network unix "
                                 f"-host {sock} ; ignore_errors=no ; start_time=[n/a] }}")
    return conf, units, sock


def mpd_done(tmp):
    """step_mpd, run again on a machine it set up: it asks nothing, and runs nothing."""
    h = Home(tmp, "mpd-done")
    conf, units, sock = mpd_home(h)
    r = h.sh("step_mpd", answers="Keep that as your music folder?=y\n")
    ran = commands(h)
    check("step_mpd: set up already, nothing changes and no command runs",
          r.returncode == 0 and ran == [] and "$" not in r.stderr, r.stdout + r.stderr + str(ran))


def mpd_folder(tmp):
    """A music folder mpd.conf couldn't take isn't said to have changed."""
    h = Home(tmp, "mpd-folder")
    conf, units, sock = mpd_home(h)
    conf.parent.chmod(0o500)
    try:
        r = h.sh("step_mpd", answers="Keep that as your music folder?=n\nWhere's your music?=/elsewhere\n"
                                     "Restart mpd=y\n")
    finally:
        conf.parent.chmod(0o700)
    check("step_mpd: a music folder mpd.conf couldn't take isn't said to be mpd's, and mpd isn't rescanned",
          "music folder is now" not in r.stdout and "wasn't changed: mpd still reads" in r.stdout
          and "update" not in h.log("mpc.log") and '"~/Music"' in conf.read_text(), r.stdout + r.stderr)


def mpd_empty(tmp):
    """mpd with no songs: the installer has mpd read the music folder only if
    it has something in it. Read while empty (a drive's mount point, the drive
    not mounted), mpd forgets every song it had and empties the queue."""
    h = Home(tmp, "mpd-empty")
    conf, units, sock = mpd_home(h)
    music = h.home / "Music"
    keep = "Keep that as your music folder?=y\nHave mpd read your music folder now=y\n"
    r = h.sh("step_mpd", answers=keep, env={"FAKE_SONGS": "0"})
    check("step_mpd: no songs and no music folder: mpd isn't asked to read it, and the note says why",
          "update" not in h.log("mpc.log") and f"your music folder ({music}) isn't there" in r.stdout, r.stdout + r.stderr)
    music.mkdir()
    r = h.sh("step_mpd", answers=keep, env={"FAKE_SONGS": "0"})
    check("step_mpd: an empty music folder isn't read either",
          "update" not in h.log("mpc.log") and f"your music folder ({music}) is empty" in r.stdout, r.stdout + r.stderr)
    drive = h.home / "drive"
    drive.mkdir()
    (drive / "song.flac").touch()
    music.rmdir()
    music.symlink_to(drive)
    r = h.sh("step_mpd", answers=keep, env={"FAKE_SONGS": "0"})
    check("step_mpd: a music folder with music in it (through a link) is read, after asking",
          "--quiet update" in h.log("mpc.log"), r.stdout + r.stderr + h.log("mpc.log"))


def mpd_proxy(tmp):
    """Proxies out of mpd's environment: the Mac's stream's address has a secret."""
    h = Home(tmp, "mpd-proxy")
    conf, units, sock = mpd_home(h)
    h.sys("mpd.UnsetEnvironment", "")
    r = h.sh("step_mpd", answers="Keep that as your music folder?=y\nKeep mpd's streams off proxies?=y\n"
                                 "Restart mpd to use its new config?=y\n")
    drop = units / "mpd.service.d/no-proxy.conf"
    text = drop.read_text() if drop.exists() else ""
    check("step_mpd: a drop-in takes every proxy variable curl follows out of mpd's environment, then mpd restarts",
          r.returncode == 0 and text.startswith("# omarock:")
          and set(re.search(r"^UnsetEnvironment=(.*)$", text, re.M).group(1).split()) ==
          {"http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"}
          and "--user restart mpd" in h.log("systemctl.log"), r.stdout + r.stderr + text)
    h.sys("mpd.UnsetEnvironment", "http_proxy HTTP_PROXY https_proxy HTTPS_PROXY all_proxy ALL_PROXY")
    (h.home / "systemctl.log").unlink()
    r = h.sh("step_mpd", answers="Keep that as your music folder?=y\n")
    ran = commands(h)
    check("step_mpd: and once it's there, isn't asked again", r.returncode == 0 and ran == [],
          f"rc={r.returncode} {ran} " + r.stdout + r.stderr)
    r = h.sh("un_mpd", answers="Take these out too=n\n")
    check("--uninstall lists it among omarock's changes to mpd", str(drop) in r.stdout.replace("~", str(h.home)),
          r.stdout + r.stderr)
    # An mpd still running with a proxy from before the drop-in: a restart.
    mpd = subprocess.Popen(["sleep", "60"], env=dict(os.environ, all_proxy="http://proxy.invalid:3128"),
                           preexec_fn=lambda: os.umask(0o077))
    try:
        h.sys("mpd.MainPID", str(mpd.pid))
        (h.home / "systemctl.log").unlink()
        r = h.sh("step_mpd", answers="Keep that as your music folder?=y\nRestart mpd to use its new config?=y\n")
        check("step_mpd: an mpd still running with a proxy in its environment is restarted (the proxy never shown)",
              "still has a proxy" in r.stdout and "--user restart mpd" in h.log("systemctl.log")
              and "proxy.invalid" not in r.stdout + r.stderr, r.stdout + r.stderr)
    finally:
        mpd.kill()
        mpd.wait()


def mpd_backoff(tmp):
    """omarock's crash drop-ins back off, and ones from before are updated."""
    h = Home(tmp, "mpd-backoff")
    conf, units, sock = mpd_home(h)
    h.sys("mpd.Restart", "no")
    follow = units / "mpd-mpris.service.d/follow-mpd.conf"
    follow.write_text("# omarock: follow mpd, and come back after it restarts\n[Unit]\nPartOf=mpd.service\n\n"
                      "[Service]\nRestart=always\nRestartSec=3\n")
    r = h.sh("step_mpd", answers="Keep that as your music folder?=y\nBring mpd back after a crash?=y\n"
                                 "Update mpd-mpris's drop-in?=y\n")
    restart = units / "mpd.service.d/restart.conf"
    ok_backoff = lambda t: "RestartSteps=5" in t and "RestartMaxDelaySec=5min" in t
    check("step_mpd: mpd's crash drop-in waits longer each time mpd keeps crashing",
          restart.exists() and ok_backoff(restart.read_text()) and "Restart=on-failure" in restart.read_text(),
          r.stdout + r.stderr)
    check("step_mpd: mpd-mpris's drop-in from before is updated to wait longer too",
          ok_backoff(follow.read_text()) and "PartOf=mpd.service" in follow.read_text(), r.stdout + r.stderr)
    h.sys("mpd.Restart", "on-failure")
    (h.home / "systemctl.log").unlink()
    r = h.sh("step_mpd", answers="Keep that as your music folder?=y\n")
    ran = commands(h)
    check("step_mpd: then nothing is asked or run again", r.returncode == 0 and ran == [],
          f"rc={r.returncode} {ran} " + r.stdout + r.stderr)


def mpris_command_line(tmp):
    """mpd-mpris's command line of yours: named, never silently replaced, and one
    that wins over omarock's is said."""
    h = Home(tmp, "mpris-later")
    conf, units, sock = mpd_home(h)
    mpris = units / "mpd-mpris.service.d"
    (mpris / "mpd-socket.conf").unlink()
    (mpris / "override.conf").write_text("[Service]\nExecStart=\nExecStart=mpd-mpris -instance-name mine\n")
    h.sys("mpd-mpris.DropInPaths", f"{mpris}/follow-mpd.conf {mpris}/override.conf")
    h.sys("mpd-mpris.ExecStart", "{ path=/usr/bin/mpd-mpris ; argv[]=mpd-mpris -instance-name mine ; ignore_errors=no }")
    r = h.sh("step_mpd", answers="Keep that as your music folder?=y\nGive mpd-mpris the socket?=y\n")
    check("step_mpd: a command line of yours that systemd reads after omarock's drop-in: said, and nothing written",
          not (mpris / "mpd-socket.conf").exists() and "override.conf" in r.stdout and "-network unix" in r.stdout
          and "Give mpd-mpris the socket?" not in r.stderr, r.stdout + r.stderr)

    # One read before it: named, and replaced only on a yes.
    h = Home(tmp, "mpris-earlier")
    conf, units, sock = mpd_home(h)
    mpris = units / "mpd-mpris.service.d"
    (mpris / "mpd-socket.conf").unlink()
    (mpris / "local.conf").write_text("[Service]\nExecStart=\nExecStart=mpd-mpris -instance-name mine\n")
    h.sys("mpd-mpris.DropInPaths", f"{mpris}/follow-mpd.conf {mpris}/local.conf")
    h.sys("mpd-mpris.ExecStart", "{ path=/usr/bin/mpd-mpris ; argv[]=mpd-mpris -instance-name mine ; ignore_errors=no }")
    r = h.sh("step_mpd", answers="Keep that as your music folder?=y\nGive mpd-mpris the socket?=n\n")
    check("step_mpd: a command line of yours that omarock's drop-in would take the place of is named before it asks",
          "local.conf (yours)" in flat(r.stdout) and "Give mpd-mpris the socket?" in r.stderr
          and not (mpris / "mpd-socket.conf").exists(), r.stdout + r.stderr)

    # And one that wins anyway (systemd still runs it after the reload): said, not "wrote".
    h = Home(tmp, "mpris-wins")
    conf, units, sock = mpd_home(h)
    mpris = units / "mpd-mpris.service.d"
    (mpris / "mpd-socket.conf").unlink()
    h.sys("mpd-mpris.ExecStart", "{ path=/usr/bin/mpd-mpris ; argv[]=mpd-mpris -instance-name mine ; ignore_errors=no }")
    r = h.sh("mpd_socket=" + str(sock) + "; mpris_socket; echo rc=$?")
    check("mpris_socket: when mpd-mpris still runs without the socket after the reload, it says so",
          "rc=1" in r.stdout and "still doesn't run with the socket" in r.stdout, r.stdout + r.stderr)
    h.sys("mpd-mpris.DropInPaths", f"{mpris}/follow-mpd.conf {mpris}/override.conf")
    (mpris / "override.conf").write_text("[Service]\nExecStart=\nExecStart=mpd-mpris -instance-name mine\n")
    r = h.sh("mpd_socket=" + str(sock) + "; mpris_patched_conf; echo rc=$?")
    check("mpris_patched_conf: not written when a drop-in of yours read after it would win",
          "rc=1" in r.stdout and not (mpris / "omarock-mpris.conf").exists() and "override.conf" in r.stdout,
          r.stdout + r.stderr)


def switched_on(tmp):
    """L19: a source switched off, set up again: its services start at each login."""
    h = Home(tmp, "spotify")
    home = h.home
    cfg = home / ".config/omarock"
    cfg.mkdir(parents=True, mode=0o700)
    (cfg / "spotify.json").write_text('{"clientId": "0123456789abcdef0123456789abcdef"}')
    (cfg / "soloist-key").write_text("not-a-key\n")
    (cfg / "soloist-key").chmod(0o600)
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    for piece in ("spotify", "sxm"):
        (home / ".local/share/omarock" / piece).mkdir(parents=True)
        (home / ".local/share/omarock" / piece / "INSTALLED").write_text(head)
    units = home / ".config/systemd/user"
    units.mkdir(parents=True, exist_ok=True)
    for u in ("omarock-spotify", "omarock-soloist", "omarock-sxm"):
        h.sys(u + ".active")
        # omarock's units, as systemd has them loaded (omarock-files loaded).
        (units / (u + ".service")).write_text("# %s: omarock's, for the test\n[Service]\n" % u)
        h.sys(u + ".service.LoadState", "loaded")
        h.sys(u + ".service.FragmentPath", str(units / (u + ".service")))
        h.sys(u + ".service.NeedDaemonReload", "no")
    (home / ".config/omarock/siriusxm.json").write_text('{"username": "u@example.org", "password": "x"}')
    (home / ".curl-reply").write_text('{"account": true, "loggedIn": true, "soloist": {"loggedIn": true}, '
                                      '"web": {"signedIn": true}}')
    overrides = "step_soloist() { return 0; }; close_pairing_rules() { :; }; up_to_date() { return 0; }\n"
    r = h.sh(overrides + "step_spotify && step_sxm; echo rc=$?")
    log = h.log("systemctl.log")
    check("step_spotify and step_sxm: services that were switched off are on again from each login",
          "rc=0" in r.stdout and "--user enable --now omarock-spotify" in log and "--user enable --now omarock-soloist" in log
          and "--user enable --now omarock-sxm" in log, r.stdout + r.stderr + log)
    (home / "systemctl.log").unlink()
    r = h.sh(overrides + "step_spotify && step_sxm; echo rc=$?")
    ran = commands(h)
    check("and run again, nothing", "rc=0" in r.stdout and ran == [], r.stdout + r.stderr + str(ran))


def owned(tmp):
    """HANCORE 12-06: the tools replace only omarock's own files, never through
    a link, and start a unit only once systemd has that very file loaded
    (omarock-files unit, own, loaded)."""
    tool = Path(__file__).resolve().parent.parent / "tools/omarock-files"

    def run(*args, stdin=b"", home=None):
        env = dict(os.environ, HOME=str(home)) if home else None
        if home:
            env["PATH"] = str(home / "stub-bin") + ":" + env["PATH"]
        return subprocess.run([str(tool), *args], input=stdin, capture_output=True, timeout=30, env=env)
    units = Path(tmp) / "owned-units"
    units.mkdir()
    new = b"# omarock-radio: the test's\n[Service]\n"
    r = run("unit", str(units / "a.service"), stdin=new)
    made = units / "a.service"
    check("unit: a new one is made, yours alone", r.returncode == 0 and made.read_bytes() == new
          and stat.S_IMODE(made.stat().st_mode) == 0o600, r.stderr)
    r = run("unit", str(made), stdin=new + b"# again\n")
    check("unit: an earlier one of omarock's is replaced", r.returncode == 0 and made.read_bytes().endswith(b"# again\n"), r.stderr)
    yours = units / "b.service"
    yours.write_text("[Unit]\nDescription=mine\n")
    r = run("unit", str(yours), stdin=new)
    check("unit: one of yours with its name stays, and it says so",
          r.returncode == 1 and yours.read_text() == "[Unit]\nDescription=mine\n" and b"isn't omarock's" in r.stderr, r.stderr)
    target = Path(tmp) / "owned-target"
    target.write_text("# omarock: looks like omarock's\n")
    link = units / "c.service"
    link.symlink_to(target)
    r = run("unit", str(link), stdin=new)
    check("unit: never through a link", r.returncode == 1 and link.is_symlink()
          and target.read_text() == "# omarock: looks like omarock's\n", r.stderr)
    twice = units / "d.service"
    twice.write_text("# omarock-x: two names\n")
    os.link(twice, Path(tmp) / "owned-other-name")
    r = run("unit", str(twice), stdin=new)
    check("unit: not a file with another name elsewhere", r.returncode == 1 and twice.read_text() == "# omarock-x: two names\n", r.stderr)

    own = Path(tmp) / "owned-folder"
    own.mkdir(mode=0o700)
    r = run("own", str(own / "INSTALLED"), stdin=b"abc\n")
    r2 = run("own", str(own / "INSTALLED"), stdin=b"def\n")
    check("own: made, then replaced, in a folder of omarock's alone", r.returncode == 0 and r2.returncode == 0
          and (own / "INSTALLED").read_bytes() == b"def\n", (r.stderr, r2.stderr))
    r = run("own", str(own / "tool"), "700", stdin=b"#!/bin/sh\n")
    check("own: with the mode asked for", r.returncode == 0 and stat.S_IMODE((own / "tool").stat().st_mode) == 0o700, r.stderr)
    (own / "record").symlink_to(target)
    r = run("own", str(own / "record"), stdin=b"x\n")
    check("own: the record is never written through a link", r.returncode == 1 and (own / "record").is_symlink()
          and target.read_text() == "# omarock: looks like omarock's\n", r.stderr)
    own.chmod(0o755)
    r = run("own", str(own / "INSTALLED"), stdin=b"ghi\n")
    check("own: not in a folder others can open", r.returncode == 1 and (own / "INSTALLED").read_bytes() == b"def\n", r.stderr)
    own.chmod(0o700)

    # loaded: as systemd answers (the stand-in systemctl's $HOME/.sys).
    h = Home(tmp, "owned")
    unitfile = h.home / ".config/systemd/user/omarock-radio.service"
    unitfile.parent.mkdir(parents=True, exist_ok=True)
    unitfile.write_bytes(new)
    for prop, value in (("LoadState", "loaded"), ("FragmentPath", str(unitfile)), ("NeedDaemonReload", "no")):
        h.sys("omarock-radio.service." + prop, value)
    r = run("loaded", str(unitfile), home=h.home)
    check("loaded: systemd has omarock's unit loaded, as installed", r.returncode == 0, r.stderr)
    elsewhere = h.home / "elsewhere.service"
    elsewhere.write_bytes(new)
    h.sys("omarock-radio.service.FragmentPath", str(elsewhere))
    r = run("loaded", str(unitfile), home=h.home)
    check("loaded: a unit of the same name read first is refused", r.returncode == 1 and b"not the unit omarock installed" in r.stderr, r.stderr)
    h.sys("omarock-radio.service.FragmentPath", str(unitfile))
    h.sys("omarock-radio.service.DropInPaths", str(h.home / ".config/systemd/user/omarock-radio.service.d/x.conf"))
    r = run("loaded", str(unitfile), home=h.home)
    check("loaded: so is one a drop-in changes", r.returncode == 1 and b"drop-ins change it" in r.stderr, r.stderr)
    r = run("ours", str(unitfile), home=h.home)
    check("ours: but it's still omarock's to stop or delete (a drop-in of yours doesn't make it yours)", r.returncode == 0, r.stderr)
    (h.home / ".sys/omarock-radio.service.DropInPaths").unlink()
    h.sys("omarock-radio.service.NeedDaemonReload", "yes")
    r = run("loaded", str(unitfile), home=h.home)
    check("loaded: and one with a reload due", r.returncode == 1 and b"reload is due" in r.stderr, r.stderr)


def removed_owned(tmp):
    """release-review, 12-06, removal's side of HANCORE's finding: --remove and
    --uninstall stop, disable and delete only omarock's own units, and the
    token file a setting named stays."""
    h = Home(tmp, "removal")
    units = h.home / ".config/systemd/user"
    units.mkdir(parents=True)
    share = h.home / ".local/share/omarock/radio"
    share.mkdir(parents=True)
    (share / "omarock-radio.py").write_text("# omarock's relay\n")
    unit = units / "omarock-radio.service"

    def loaded_as(path):
        for prop, value in (("LoadState", "loaded"), ("FragmentPath", str(path)), ("NeedDaemonReload", "no")):
            h.sys("omarock-radio.service." + prop, value)
    # One of yours with omarock-radio's name: it stays, stopped by nothing.
    unit.write_text("[Unit]\nDescription=mine\n")
    loaded_as(unit)
    h.sys("omarock-radio.service.active")
    r = h.sh("un_radio --remove; echo rc=$?", answers="Remove omarock-radio?=y\n")
    log = h.log("systemctl.log")
    check("a unit of yours with omarock-radio's name: left as it is, not stopped or disabled; omarock's folder goes",
          unit.exists() and unit.read_text() == "[Unit]\nDescription=mine\n" and "disable" not in log and not share.exists()
          and "left as it is" in r.stdout + r.stderr, r.stdout + r.stderr + log)
    # omarock's own, as systemd has it loaded: stopped, disabled and deleted.
    share.mkdir(parents=True, exist_ok=True)
    unit.write_text("# omarock-radio: omarock's, for the test\n[Service]\n")
    (h.home / "systemctl.log").unlink()
    r = h.sh("un_radio --remove; echo rc=$?", answers="Remove omarock-radio?=y\n")
    log = h.log("systemctl.log")
    check("omarock's own unit: stopped, disabled and deleted",
          not unit.exists() and "--user disable --now omarock-radio.service" in log, r.stdout + r.stderr + log)
    # omarock's file, but systemd loads another of that name first: left, running.
    unit.write_text("# omarock-radio: omarock's, for the test\n[Service]\n")
    other = h.home / "first.service"
    other.write_text("[Unit]\n")
    loaded_as(other)
    (h.home / "systemctl.log").unlink()
    r = h.sh("un_radio --remove; echo rc=$?", answers="Remove omarock-radio?=y\n")
    log = h.log("systemctl.log")
    check("omarock's unit file, but another loaded under its name: nothing stopped, the file stays",
          unit.exists() and "disable" not in log, r.stdout + r.stderr + log)
    # omarock's own, with a drop-in of yours on it: stopped and deleted; the
    # drop-in's folder, yours, stays.
    loaded_as(unit)
    dropins = units / "omarock-radio.service.d"
    dropins.mkdir()
    (dropins / "mine.conf").write_text("[Service]\nEnvironment=MINE=1\n")
    h.sys("omarock-radio.service.DropInPaths", str(dropins / "mine.conf"))
    share.mkdir(parents=True, exist_ok=True)
    (h.home / "systemctl.log").unlink()
    r = h.sh("un_radio --remove; echo rc=$?", answers="Remove omarock-radio?=y\n")
    log = h.log("systemctl.log")
    check("omarock's unit with a drop-in of yours on it: stopped and deleted, with its folder; your drop-in stays",
          not unit.exists() and "--user disable --now omarock-radio.service" in log and not share.exists()
          and (dropins / "mine.conf").exists(), r.stdout + r.stderr + log)
    (h.home / ".sys/omarock-radio.service.DropInPaths").unlink()

    # The settings' Off switch (omarock-sources stop): one of yours with
    # omarock-sxm's name is left running and enabled, and said.
    sxm = units / "omarock-sxm.service"
    sxm.write_text("[Unit]\nDescription=mine\n")
    for prop, value in (("LoadState", "loaded"), ("FragmentPath", str(sxm)), ("NeedDaemonReload", "no")):
        h.sys("omarock-sxm.service." + prop, value)
    (h.home / "systemctl.log").unlink(missing_ok=True)
    r = subprocess.run([str(ROOT / "tools/omarock-sources"), "stop", "siriusxm"], capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, HOME=str(h.home), PATH=f"{h.bin}:{os.environ['PATH']}"))
    log = h.log("systemctl.log")
    check("the settings' Off switch leaves a unit of yours with omarock-sxm's name running and enabled, and says so",
          r.returncode == 1 and "disable" not in log and "isn't omarock's" in r.stderr, (r.returncode, r.stderr, log))
    sxm.write_text("# omarock-sxm: omarock's, for the test\n[Service]\n")
    r = subprocess.run([str(ROOT / "tools/omarock-sources"), "stop", "siriusxm"], capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, HOME=str(h.home), PATH=f"{h.bin}:{os.environ['PATH']}"))
    log = h.log("systemctl.log")
    check("and omarock's own, it stops", r.returncode == 0 and "--user disable --now omarock-sxm" in log, (r.returncode, r.stderr, log))

    # The token file appleTokenFile names is yours: it stays.
    cfg = h.home / ".config/omarock"
    cfg.mkdir(parents=True, exist_ok=True)
    mine = h.home / "my-token"
    mine.write_text("theirs\n")
    (cfg / "settings.json").write_text(json.dumps({"appleTokenFile": str(mine)}))
    (cfg / "apple.json").write_text('{"bridge": "http://100.64.0.10:8710"}')
    (cfg / "bridge-token").write_text("t\n")
    r = h.sh("un_streams() { :; }; un_apple; echo rc=$?", answers="Remove Apple Music from this machine?=y\n")
    check("--remove apple-music: omarock's token goes, the file appleTokenFile names stays, and it says so",
          mine.exists() and mine.read_text() == "theirs\n" and not (cfg / "bridge-token").exists() and not (cfg / "apple.json").exists()
          and "is yours: it stays" in r.stdout, r.stdout + r.stderr)


def soloist_shown(tmp):
    """L3: the Soloist installed is the one ./install showed, unchanged."""
    h = Home(tmp, "soloist")
    home = h.home
    dl = home / "Downloads"
    dl.mkdir(mode=0o700)
    dl.chmod(0o700)
    archive = dl / "soloist_release_x86_64.tar.gz"
    archive.write_bytes(b"shown")
    archive.chmod(0o600)
    st = {"installed": None, "download": {"ok": True, "newer": True, "path": str(archive), "size": 5,
                                          "saved": int(archive.stat().st_mtime), "origin": None}}
    swap = (f'confirm() {{ rm -f "{archive}"; printf other >"{archive}"; chmod 600 "{archive}"; '
            f'touch -d @{int(archive.stat().st_mtime)} "{archive}"; return 0; }}\n'
            f"soloist_status() {{ printf '%s\\n' '{json.dumps(st)}'; }}\n")
    r = h.sh(swap + "step_soloist; echo rc=$?")
    check("step_soloist: a download replaced while the question waited isn't installed",
          "rc=1" in r.stdout and "changed after you were shown it" in r.stdout + r.stderr
          and not (home / ".local/lib/omarock-soloist/soloist").exists(), r.stdout + r.stderr)
    r = h.sh(f"soloist_status() {{ printf '%s\\n' '{json.dumps(dict(st, download=dict(st['download'], origin='https://soloist-builds.spotifycdn.com/x')))}'; }}\n"
             "step_soloist; echo rc=$?", answers="Install this Soloist?=n\n")
    check("step_soloist: what the browser recorded is said as that, and the answer starts at No",
          "Your browser recorded that it came from" in flat(r.stdout) and "Yes [No]" in r.stderr, r.stdout + r.stderr)


def pairing(tmp):
    """L9: the sweep's lock is root's alone, and the timer stays until the rules are out."""
    h = Home(tmp, "pairing")
    r = h.sh('added_rules=("from 192.0.2.0/24 to any port 5999 proto tcp"); cleanup_firewall; echo "left=${#added_rules[@]}"')
    sudo = h.log("sudo.log")
    check("cleanup_firewall: a sweep that fails leaves the timer armed, and says the rules may be open",
          "systemctl stop" not in sudo and "may still be open" in r.stdout and "sudo bash -c" in sudo,
          r.stdout + r.stderr + sudo)
    if not shutil.which("unshare"):
        print("skip the sweep's lock check: no unshare")
        return
    ufw = h.bin / "ufw"
    ufw.write_text("#!/bin/sh\nexit 0\n")
    ufw.chmod(0o755)
    e = dict(os.environ, HOME=str(h.home), PATH=f"{h.bin}:{os.environ['PATH']}", OMAROCK_INSTALL_ANSWERS=str(h.answers),
             TMPDIR=str(h.tmp))
    script = (f'mount -t tmpfs tmpfs /run/lock || exit 9\nsource <(sed \'$d\' "{INSTALL}")\n'
              'sweep_pairing_rules || exit 8\n'
              'lock=$(readlink /proc/$$/fd/9); echo "lock=$lock"; stat -c "%a" "$(dirname "$lock")" "$lock"')
    r = subprocess.run(["unshare", "-rm", "bash", "-c", script], env=e, cwd=ROOT, capture_output=True, text=True,
                       timeout=60)
    if r.returncode == 9:
        print("skip the sweep's lock check: no mount namespace here")
        return
    modes = r.stdout.split("\n")[1:3]
    check("sweep_pairing_rules: the lock is in a folder only root can open",
          r.returncode == 0 and modes[:1] == ["700"], r.stdout + r.stderr)


def main():
    text = INSTALL.read_text()
    found = set(re.findall(r"^([a-z_]+)\(\)", text, re.M))
    check("the helpers are all in install", set(NAMES) <= found, sorted(set(NAMES) - found))
    with tempfile.TemporaryDirectory() as tmp:
        shim = compile_shim(tmp)
        files(tmp)
        access(tmp)
        exchanged(tmp, shim)
        no_new(tmp)
        private_walk(tmp)
        dropins_removed(tmp)
        mpd_done(tmp)
        mpd_folder(tmp)
        mpd_empty(tmp)
        mpd_proxy(tmp)
        mpd_backoff(tmp)
        mpris_command_line(tmp)
        switched_on(tmp)
        owned(tmp)
        removed_owned(tmp)
        soloist_shown(tmp)
        pairing(tmp)
    print(f"{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
