#!/usr/bin/env python3
"""Tests for omarock-soloist-shim.so, what omarock adds to Soloist: its key off
its command line, and its control port for this account alone. Built as
tools/install-spotify builds it, and loaded into a stand-in for Soloist (a
small C program saying what its main() got and what the system shows as its
command line, or taking connections as Soloist's WebSocket does), never into
Soloist itself.

    python3 -I spotify/test_soloist_shim.py

Another account's connection can't be made here (it takes a second account:
the release checks do that in a test VM). What's checked here is the rest of
the rule: this account's connections reach Soloist, one whose far end has
gone doesn't (its owner can't be checked), and other listeners are left alone.
"""
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
failures = []

STANDIN = r"""
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <netinet/in.h>
#include <arpa/inet.h>
int main(int argc, char **argv) {
  if (argc > 3 && !strcmp(argv[1], "--listen")) {
    // Takes a connection each time a line comes in on stdin, as Soloist's
    // WebSocket server would (accept or accept4), and says hello on it.
    int fd;
    if (!strncmp(argv[2], "unix:", 5)) {
      struct sockaddr_un a = {.sun_family = AF_UNIX};
      strncpy(a.sun_path, argv[2] + 5, sizeof a.sun_path - 1);
      fd = socket(AF_UNIX, SOCK_STREAM, 0);
      if (bind(fd, (struct sockaddr *)&a, sizeof a) || listen(fd, 8)) return 2;
      printf("0\n");
    } else {
      struct sockaddr_in a = {.sin_family = AF_INET};
      inet_pton(AF_INET, argv[2], &a.sin_addr);
      fd = socket(AF_INET, SOCK_STREAM, 0);
      socklen_t len = sizeof a;
      if (bind(fd, (struct sockaddr *)&a, sizeof a) || listen(fd, 8) || getsockname(fd, (struct sockaddr *)&a, &len)) return 2;
      printf("%d\n", ntohs(a.sin_port));
    }
    fflush(stdout);
    char line[64];
    while (fgets(line, sizeof line, stdin)) {
      int c = strcmp(argv[3], "accept4") ? accept(fd, NULL, NULL) : accept4(fd, NULL, NULL, 0);
      if (c < 0) { printf("error\n"); fflush(stdout); continue; }
      send(c, "hello\n", 6, MSG_NOSIGNAL);  // a far end that has gone: no SIGPIPE
      close(c);
      printf("accepted\n");
      fflush(stdout);
    }
    return 0;
  }
  printf("{\"argv\": [");
  for (int i = 0; i < argc; i++) printf("%s\"%s\"", i ? ", " : "", argv[i]);
  char cmd[4096]; FILE *f = fopen("/proc/self/cmdline", "r"); size_t n = fread(cmd, 1, sizeof cmd, f); fclose(f);
  printf("], \"cmdline\": [\"");
  for (size_t i = 0; i + 1 < n; i++) printf(cmd[i] ? "%c" : "\", \"", cmd[i]);
  const char *p = getenv("LD_PRELOAD"), *k = getenv("OMAROCK_SOLOIST_KEY");
  char comm[32] = ""; f = fopen("/proc/self/comm", "r"); if (f) { if (fgets(comm, sizeof comm, f)) comm[strcspn(comm, "\n")] = 0; fclose(f); }
  printf("\"], \"preload\": %s, \"keyfile\": %s, \"comm\": \"%s\", \"fd3\": %s, \"fdvar\": %s}\n", p ? "true" : "false",
         k ? "true" : "false", comm, fcntl(3, F_GETFD) >= 0 ? "true" : "false", getenv("OMAROCK_SOLOIST_FD") ? "true" : "false");
  return 0;
}
"""


def unit_start(standin, shim, tmp):
    """omarock-soloist.service's own start, in a scratch home: it runs the
    build soloist.sha256 names, from the descriptor it hashed, and stops with
    79 for any other."""
    unit = (HERE / "omarock-soloist.service").read_text()
    start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    home = tmp / "home"
    lib, share, conf, bin_ = (home / ".local/lib/omarock-soloist", home / ".local/share/omarock/spotify",
                              home / ".config/omarock", home / "bin")
    for d in (lib, share, conf, bin_):
        d.mkdir(parents=True, exist_ok=True)
    (lib / "soloist").write_bytes(standin.read_bytes())
    (lib / "soloist").chmod(0o700)
    (share / "omarock-soloist-shim.so").write_bytes(shim.read_bytes())
    (conf / "soloist-key").write_text("the-test-key\n")
    (bin_ / "getent").write_text("#!/bin/sh\nexit 0\n")
    (bin_ / "getent").chmod(0o755)
    argv = start[len("ExecStart="):].split(" ", 2)
    assert argv[:2] == ["/usr/bin/bash", "-c"], argv[:2]
    script = argv[2][1:-1].replace("%h", str(home)).replace("%H", "testhost").replace("%%", "%").replace("$$", "$")
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}")
    env.pop("LD_PRELOAD", None)

    def start_unit():
        return subprocess.run(["/usr/bin/bash", "-c", script], env=env, capture_output=True, text=True, timeout=20)

    digest = hashlib.sha256((lib / "soloist").read_bytes()).hexdigest()
    (lib / "soloist.sha256").write_text(f"{digest}  soloist\n")
    run = start_unit()
    got = json.loads(run.stdout) if run.returncode == 0 else {}
    check("the unit starts the build its hash names, named soloist, with the key handed over",
          got.get("comm") == "soloist" and got.get("fd3") is False and "the-test-key" in got.get("argv", []), (run.returncode, run.stderr, got))
    (lib / "soloist.sha256").write_text(f"{'0' * 64}  soloist\n")
    run = start_unit()
    check("and any other build stops with 79", run.returncode == 79 and run.stdout == "", (run.returncode, run.stderr))
    (lib / "soloist.sha256").unlink()
    run = start_unit()
    check("as does one with no hash recorded", run.returncode == 79 and run.stdout == "", (run.returncode, run.stderr))


def check(what, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + what + (f": {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(what)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        shim, standin = tmp / "omarock-soloist-shim.so", tmp / "soloist"
        subprocess.run(["cc", "-O2", "-Wall", "-Werror", "-shared", "-fPIC", "-o", str(shim),
                        str(HERE / "omarock-soloist-shim.c"), "-ldl"], check=True)
        (tmp / "standin.c").write_text(STANDIN)
        subprocess.run(["cc", "-O2", "-o", str(standin), str(tmp / "standin.c")], check=True)
        key = tmp / "soloist-key"
        key.write_text("the-test-key\n")
        key.chmod(0o600)
        env = dict(os.environ, LD_PRELOAD=str(shim), OMAROCK_SOLOIST_KEY=str(key))

        def soloist(keyfile, *args):
            return subprocess.run([str(standin), *args], env=dict(env, OMAROCK_SOLOIST_KEY=str(keyfile)),
                                  capture_output=True, text=True, timeout=10)

        run = soloist(key, "--device-name", "test", "--api-key", "@key", "--ws", "127.0.0.1:8731")
        got = json.loads(run.stdout)
        check("Soloist's main() gets the key in place of @key, without its newline",
              got["argv"][1:] == ["--device-name", "test", "--api-key", "the-test-key", "--ws", "127.0.0.1:8731"], got["argv"])
        check("its command line, as the system shows it, has only @key",
              got["cmdline"][1:] == ["--device-name", "test", "--api-key", "@key", "--ws", "127.0.0.1:8731"]
              and "the-test-key" not in run.stdout.split('"cmdline"')[1], got["cmdline"])
        check("and nothing Soloist starts gets the shim or the key file's name",
              got["preload"] is False and got["keyfile"] is False, got)
        check("its log says the key was handed over (never the key)",
              "omarock-soloist: handed Soloist its key" in run.stderr and "the-test-key" not in run.stderr, run.stderr)

        key.write_text("crlf-key\r\n")
        got = json.loads(soloist(key, "--api-key", "@key").stdout)
        check("a key with a CR LF ending", got["argv"][1:] == ["--api-key", "crlf-key"], got["argv"])

        long_key = "k" * 2000
        key.write_text(long_key + "\n")
        got = json.loads(soloist(key, "--api-key", "@key").stdout)
        check("a key of any length", got["argv"][2:] == [long_key], len(got["argv"][-1]))

        run = soloist(tmp / "none", "--api-key", "@key")
        check("no key file: Soloist doesn't start, exit 78 (the unit's 'no key', not restarted)",
              run.returncode == 78 and run.stdout == "" and "can't read the Soloist key" in run.stderr,
              f"{run.returncode} {run.stderr!r}")
        key.write_text("the-test-key\n")

        # Its unit runs the very file it hashed, as /proc/self/fd/3.
        run = subprocess.run(["bash", "-c", 'exec 3<"$0" && exec -a soloist /proc/self/fd/3 --api-key @key', str(standin)],
                             env=dict(env, OMAROCK_SOLOIST_FD="3"), capture_output=True, text=True, timeout=10)
        got = json.loads(run.stdout)
        check("run as /proc/self/fd/3, it's named soloist again, and fd 3 is closed",
              got["comm"] == "soloist" and got["fd3"] is False and got["fdvar"] is False
              and got["argv"] == ["soloist", "--api-key", "the-test-key"], got)
        run = subprocess.run(["bash", "-c", 'exec 3</dev/null && exec -a soloist "$0" --api-key @key', str(standin)],
                             env=dict(env, OMAROCK_SOLOIST_FD="3"), capture_output=True, text=True, timeout=10)
        got = json.loads(run.stdout)
        check("an fd 3 that isn't the program running is left open",
              got["fd3"] is True and got["fdvar"] is False and got["argv"][1:] == ["--api-key", "the-test-key"], got)
        unit_start(standin, shim, tmp)

        for how in ("accept", "accept4"):
            control_port(standin, env, how)
        other_listeners(standin, env, tmp)
        discovery_port(standin, env)

        unit = (HERE / "omarock-soloist.service").read_text()
        start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
        check("the unit gives Soloist @key, and the shim only to Soloist's exec",
              "--api-key @key" in start and '$$(cat' not in start and "omarock-soloist-shim.so" in start
              and 'export LD_PRELOAD="$$shim" OMAROCK_SOLOIST_KEY="$$key" OMAROCK_SOLOIST_FD=3; exec ' in start, start)
        check("and starts only the Soloist build omarock checked, from the descriptor it hashed",
              'exec 3<"$$dir/soloist"' in start and "sha256sum <&3" in start and "exec -a soloist /proc/self/fd/3 " in start
              and "exit 79" in start and "RestartPreventExitStatus=10 78 79" in unit, start)
    print(f"{len(failures)} failure(s)")
    sys.exit(1 if failures else 0)


class Listening:
    """The stand-in taking connections on ADDRESS, one per go()."""
    def __init__(self, standin, env, address, how):
        self.proc = subprocess.Popen([str(standin), "--listen", address, how, "--api-key", "@key"], env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, bufsize=1)
        self.port = int(self.proc.stdout.readline())

    def go(self):
        self.proc.stdin.write("go\n")
        self.proc.stdin.flush()
        return self.proc.stdout.readline().strip()

    def stop(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=5)
        return self.proc.stderr.read()


HANDSHAKE = ("GET / HTTP/1.1\r\nHost: 127.0.0.1:8731\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
             "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n")


def handshake(address, *headers):
    """A connection that sends a WebSocket handshake at once, as clients do."""
    sock = socket.create_connection(address)
    sock.sendall((HANDSHAKE + "".join(h + "\r\n" for h in headers) + "\r\n").encode())
    return sock


def hello(sock):
    sock.settimeout(5)
    try:
        return sock.recv(16)
    except OSError:
        return b""


def control_port(standin, env, how):
    """A loopback listener, as Soloist's --ws 127.0.0.1:8731."""
    soloist = Listening(standin, env, "127.0.0.1", how)
    try:
        mine = socket.create_connection(("127.0.0.1", soloist.port))
        said = soloist.go()
        check(f"{how}: this account's connection reaches Soloist", said == "accepted" and hello(mine) == b"hello\n", said)
        mine.close()
        # One whose far end is gone before Soloist takes it: its owner can't
        # be checked (the socket table lists it as no one's), so it's refused,
        # and Soloist gets the next one.
        gone = socket.create_connection(("127.0.0.1", soloist.port))
        gone.close()
        time.sleep(0.2)
        mine = socket.create_connection(("127.0.0.1", soloist.port))
        said = soloist.go()
        check(f"{how}: a connection whose far end has gone is refused; Soloist gets the next",
              said == "accepted" and hello(mine) == b"hello\n", said)
        mine.close()
        v6 = socket.socket(socket.AF_INET6)
        v6.connect(("::ffff:127.0.0.1", soloist.port))
        said = soloist.go()
        check(f"{how}: an IPv6 socket's connection to 127.0.0.1 is this account's too",
              said == "accepted" and hello(v6) == b"hello\n", said)
        v6.close()
        # A web page's WebSocket: the browser runs as this account, but its
        # request always has an Origin header (or Sec-Fetch- ones), and
        # omarock-spotify's never does.
        address = ("127.0.0.1", soloist.port)
        mine = handshake(address)
        started = time.monotonic()
        said = soloist.go()
        check(f"{how}: a WebSocket handshake without Origin reaches Soloist at once",
              said == "accepted" and hello(mine) == b"hello\n" and time.monotonic() - started < 0.5, said)
        mine.close()
        for header in ("Origin: http://127.0.0.1:9", "Origin: null", "origin: https://example.com",
                       "Sec-Fetch-Mode: websocket"):
            page = handshake(address, header)
            time.sleep(0.1)
            mine = handshake(address)
            said = soloist.go()
            check(f"{how}: one with '{header}' (a web page's) is closed; Soloist gets the next",
                  said == "accepted" and hello(page) == b"" and hello(mine) == b"hello\n", said)
            page.close()
            mine.close()
    finally:
        log = soloist.stop()
    check(f"{how}: its log says once that the port is guarded, and why it refused some (not another account's)",
          log.count(f"omarock-soloist: guards 127.0.0.1:{soloist.port}:") == 1
          and f"refused a connection to port {soloist.port} that closed before its owner could be checked" in log
          and f"refused a connection to port {soloist.port} from a web page" in log
          and "from another account" not in log, log)


def other_listeners(standin, env, tmp):
    """Anything not listening on a loopback address is left alone (Soloist's
    Connect discovery listens on every interface): a unix socket here."""
    path = tmp / "listener"
    soloist = Listening(standin, env, f"unix:{path}", "accept")
    try:
        gone = socket.socket(socket.AF_UNIX)
        gone.connect(str(path))
        gone.close()
        said = soloist.go()
        check("another listener: even a connection that's gone is handed over, untouched", said == "accepted", said)
    finally:
        log = soloist.stop()
    check("and nothing about it in the log", "guards" not in log and "refused" not in log, log)


NETNS = r"""
set -e
ip link set lo up
ip link add d0 type dummy; ip addr add 10.99.0.1/24 dev d0; ip link set d0 up
# Another machine: a second namespace, joined by a veth pair.
unshare -n sleep 30 & other=$!
sleep 0.2
ip link add v0 type veth peer name v1
ip link set v1 netns $other
ip addr add 10.98.0.1/24 dev v0; ip link set v0 up
nsenter -t $other -n sh -c 'ip link set lo up; ip addr add 10.98.0.2/24 dev v1; ip link set v1 up'
exec python3 -I "$TEST" --in-netns $other
"""


def discovery_port(standin, env):
    """A listener on every interface, as Soloist's Spotify Connect discovery:
    a connection from this machine is checked as on the control port, one
    from another machine is handed over as it comes. In a private network
    namespace (unshare -rn), so nothing listens on your network: this
    machine is 10.99.0.1 there, another machine 10.98.0.2."""
    run = subprocess.run(["unshare", "-rn", "sh", "-c", NETNS], capture_output=True, text=True, timeout=60,
                         env=dict(env, LD_PRELOAD="", TEST=__file__, STANDIN=str(standin), SHIM=env["LD_PRELOAD"]))
    try:
        got = json.loads(run.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check("the discovery port, in a private network namespace", False, run.stdout + run.stderr)
        return
    check("discovery port: this machine's connection (this account's) reaches Soloist", got["mine"] == "accepted", got)
    check("discovery port: one from this machine whose far end has gone is refused; Soloist gets the next",
          got["gone"] == "accepted" and "closed before its owner could be checked" in got["log"], got)
    check("discovery port: another machine's is handed over as it comes, even closed (a phone pairing)",
          got["other"] == "accepted", got)
    check("discovery port: a web page's request from this machine is closed; Soloist gets the next",
          got["page"] == "accepted" and got["page_hello"] == "" and "from a web page" in got["log"], got)
    check("and its log says once how the port is guarded",
          got["log"].count(f"guards 0.0.0.0:{got['port']}: of this machine's programs, only this account's") == 1, got["log"])


def in_netns(other_pid):
    """discovery_port's half inside the namespace: prints what happened, as JSON."""
    env = dict(os.environ, LD_PRELOAD=os.environ["SHIM"])
    soloist = Listening(Path(os.environ["STANDIN"]), env, "0.0.0.0", "accept")
    out = {"port": soloist.port}
    try:
        mine = socket.create_connection(("10.99.0.1", soloist.port))
        out["mine"] = soloist.go()
        mine.close()
        gone = socket.create_connection(("10.99.0.1", soloist.port))
        gone.close()
        time.sleep(0.2)
        mine = socket.create_connection(("10.99.0.1", soloist.port))
        out["gone"] = soloist.go()
        mine.close()
        subprocess.run(["nsenter", "-t", str(other_pid), "-n", "python3", "-I", "-c",
                        f"import socket; socket.create_connection(('10.98.0.1', {soloist.port}), timeout=5).close()"],
                       check=True, timeout=10)
        time.sleep(0.2)
        out["other"] = soloist.go()
        page = handshake(("10.99.0.1", soloist.port), "Origin: http://10.99.0.1:9")
        time.sleep(0.1)
        mine = socket.create_connection(("10.99.0.1", soloist.port))
        out["page"] = soloist.go()
        out["page_hello"] = hello(page).decode()
        page.close()
        mine.close()
    finally:
        out["log"] = soloist.stop()
    print(json.dumps(out))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--in-netns"]:
        in_netns(sys.argv[2])
    else:
        main()
