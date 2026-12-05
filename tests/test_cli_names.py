#!/usr/bin/env python3
"""tools/omarock-sp and tools/omarock-am print names from outside (a playlist's,
a genre's, an error's) as lines of text: a line break or a control character
in one must not start a line of its own, nor reach the terminal. A stand-in
service on 127.0.0.1 answers with such names, in a scratch HOME.
    python3 -I tests/test_cli_names.py"""
import http.server, json, os, subprocess, sys, tempfile, threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
failures = 0


def check(what, ok, detail=""):
    global failures
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else ": " + detail))
    failures += 0 if ok else 1


EVIL = "Road Trip\nfake-id\tForged playlist (99 songs) more\x1b[31mred"
ANSWERS = {
    "/v1/library/playlists": [{"kind": "playlist", "source": "library", "id": "p1", "name": EVIL, "trackCount": 3},
                              {"kind": "playlist", "source": "library", "id": "p2", "name": "Plain", "trackCount": 1}],
    "/v1/genres": [{"id": "g1", "name": EVIL}],
}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def do_GET(self):
        if self.path == "/v1/refused":
            body, code = json.dumps({"error": "No.\nomarock-sp: everything is fine"}).encode(), 400
        else:
            body, code = json.dumps(ANSWERS.get(self.path, {})).encode(), 200
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"
home = Path(tempfile.mkdtemp(prefix="omarock-cli-"))
(home / ".config/omarock").mkdir(parents=True)
token = home / "token"
token.write_text("test-token\n")
token.chmod(0o600)
env = {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8",
       "OMAROCK_SPOTIFY": base, "OMAROCK_BRIDGE": base, "OMAROCK_STREAM": base + "/omarock.ogg",
       "OMAROCK_BRIDGE_TOKEN": str(token)}


def run(tool, *args):
    return subprocess.run([str(ROOT / "tools" / tool), *args], env=env, capture_output=True, text=True, timeout=30)


for tool, command, rows in [("omarock-sp", "playlists", 2), ("omarock-am", "playlists", 2), ("omarock-am", "genres", 1)]:
    r = run(tool, command)
    lines = r.stdout.splitlines()
    check(f"{tool} {command}: a line a {'genre' if command == 'genres' else 'playlist'}, a name's line breaks are spaces",
          r.returncode == 0 and len(lines) == rows and not any(l.startswith(("fake-id", "more")) for l in lines),
          repr(r.stdout) + " " + repr(r.stderr))
    check(f"{tool} {command}: no control character reaches the terminal",
          not any(c in r.stdout for c in "\x1b \r"), repr(r.stdout))
for tool in ("omarock-sp", "omarock-am"):
    r = run(tool, "raw", "GET", "/v1/library/playlists")
    check(f"{tool} raw: the answer as it came", r.returncode == 0 and json.loads(r.stdout)[0]["name"] == EVIL, repr(r.stdout[:200]))
    r = run(tool, "raw", "GET", "/v1/refused")
    check(f"{tool}: a refusal's reason is one line", r.returncode != 0 and len(r.stderr.strip().splitlines()) == 1
          and "everything is fine" in r.stderr, repr(r.stderr))
server.shutdown()
print(f"{failures} failure(s)")
sys.exit(1 if failures else 0)
