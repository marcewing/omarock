#!/usr/bin/env python3
"""The Apple Music bridge's token goes only to the bridge it was paired with.

Runs tools/omarock-account in a scratch home against two stand-in bridges on
127.0.0.1 (two ports: two origins), each writing down whether a request
carried the token. Any machine on the network can say it's a bridge, so a new
address must be paired with before it's sent the token.

    python3 -I tests/test_bridge_token.py
"""
import http.server, json, os, pathlib, subprocess, sys, tempfile, threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
ACCOUNT = ROOT / "tools" / "omarock-account"
TOKEN = "t0ken-for-the-real-bridge"
NEW_TOKEN = "t0ken-from-pairing-b"
failures = 0


def check(what, ok):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures += 1


class Bridge(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def answer(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def seen(self):
        auth = self.headers.get("Authorization", "")
        self.server.log.append((self.command, self.path.split("?")[0], auth))
        return auth

    def do_GET(self):
        auth = self.seen()
        if self.path.startswith("/v1/health"):
            body = {"version": "0.16.0", "pairing": True, "authorized": True}
            if auth:
                body["stream"] = "http://127.0.0.1:8000/omarock-" + "ab" * 16 + ".ogg"
            return self.answer(200, body)
        if self.path.startswith("/v1/status"):
            return self.answer(200 if auth else 401, {"state": "stopped"})
        self.answer(404, {"error": "no"})

    def do_POST(self):
        self.seen()
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/v1/pair" and body.get("code") == "123456":
            return self.answer(200, {"token": NEW_TOKEN})
        self.answer(403, {"error": "That isn't the code the Mac shows.", "triesLeft": 4})


def serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
    srv.log = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def tokens_sent(srv):
    return [a for (_, _, a) in srv.log if a]


def account(home, *args, stdin=""):
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "XDG_RUNTIME_DIR": str(home / "run")}
    return subprocess.run([str(ACCOUNT), *args], input=stdin, env=env, capture_output=True, text=True, timeout=30)


def read(path):
    try:
        return path.read_text()
    except OSError:
        return ""


def fresh(home, bridge, origin=None, token=TOKEN):
    cfg = home / ".config" / "omarock"
    cfg.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("bridge-token", "bridge-origin", "apple.json"):
        (cfg / name).unlink(missing_ok=True)
    (cfg / "bridge-token").write_text(token)
    (cfg / "apple.json").write_text(json.dumps({"bridge": bridge}))
    if origin is not None:
        (cfg / "bridge-origin").write_text(origin + "\n")
    return cfg


def main():
    a, url_a = serve()
    b, url_b = serve()
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        (home / "run").mkdir()

        # Paired with A: B, checked from the setup window, gets nothing.
        cfg = fresh(home, url_a, origin=url_a + "/")
        r = account(home, "bridge-check", url_b)
        check("bridge-check on another bridge exits 10", r.returncode == 10)
        check("... and sends that bridge no token", tokens_sent(b) == [])
        r = account(home, "bridge-check", url_a)
        check("bridge-check on the bridge it was paired with still works", r.returncode == 0)
        check("... with the token", tokens_sent(a) == ["Bearer " + TOKEN])
        check("bridge-bound names it", account(home, "bridge-bound").stdout.strip() == url_a.lower())

        # Another address saved (Start in the setup window): no token to it,
        # and the token stays A's.
        a.log.clear(); b.log.clear()
        r = account(home, "apple-bridge", stdin=url_b + "\n")
        check("apple-bridge to another address works", r.returncode == 0)
        check("... sends it no token", tokens_sent(b) == [])
        apple = json.loads((cfg / "apple.json").read_text())
        check("... and saves no stream (the bridge gives it only with a token)", "stream" not in apple and apple["bridge"] == url_b)
        check("... and the token stays the first bridge's", read(cfg / "bridge-origin").strip().rstrip("/") == url_a)

        # A token from before bridge-origin: settled as apple.json's bridge
        # before apple.json can name another.
        a.log.clear(); b.log.clear()
        cfg = fresh(home, url_a)
        r = account(home, "apple-bridge", stdin=url_b + "\n")
        check("a token from before is bound to the bridge apple.json named", read(cfg / "bridge-origin").strip() == url_a)
        check("... and the new address gets no token", tokens_sent(b) == [])
        check("bridge-bound reads without writing", account(home, "bridge-bound", url_b).returncode == 10)

        cfg = fresh(home, url_a)
        r = account(home, "bridge-bound", url_a)
        check("bridge-bound with no record compares with apple.json's bridge", r.returncode == 0)
        check("... and writes nothing", not (cfg / "bridge-origin").exists())
        r = account(home, "bridge-bind")
        check("bridge-bind keeps it", r.returncode == 0 and read(cfg / "bridge-origin").strip() == url_a)

        # Pairing with B binds the new token to B.
        a.log.clear(); b.log.clear()
        cfg = fresh(home, url_b, origin=url_a)
        r = account(home, "bridge-pair", url_b, stdin="123 456\n")
        check("pairing with B works", r.returncode == 0)
        check("... the token is B's", read(cfg / "bridge-token") == NEW_TOKEN)
        check("... bound to B", read(cfg / "bridge-origin").strip() == url_b)
        check("... bridge-origin is yours alone", (cfg / "bridge-origin").exists() and (cfg / "bridge-origin").stat().st_mode & 0o077 == 0)
        check("... and B's stream saved with it", "stream" in json.loads((cfg / "apple.json").read_text()))
        check("... A was sent nothing", a.log == [])
        r = account(home, "bridge-check", url_a)
        check("the old bridge gets no token now", r.returncode == 10 and tokens_sent(a) == [])

        # Two addresses of one bridge compare equal: case, a default port.
        cfg = fresh(home, url_a, origin=url_a.replace("http://", "HTTP://"))
        check("an origin compares in any case", account(home, "bridge-bound", url_a + "/").returncode == 0)

        # A bridge-origin that isn't an address matches nothing.
        a.log.clear()
        cfg = fresh(home, url_a, origin="not an address")
        check("a bridge-origin that isn't an address matches no bridge", account(home, "bridge-check", url_a).returncode == 10 and tokens_sent(a) == [])

        # show says which (no secret).
        cfg = fresh(home, url_a, origin=url_a)
        shown = json.loads(account(home, "show").stdout)
        check("show names the bridge the token is for", shown.get("bridgeOrigin") == url_a and TOKEN not in json.dumps(shown))
    a.shutdown(); b.shutdown()
    print("%d failure(s)" % failures)
    sys.exit(1 if failures else 0)


main()
