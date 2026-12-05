#!/usr/bin/env python3
"""omarock-radio's relay: mpd's stations go only to public servers.

Runs the relay in this process on a scratch port. Addresses on private
networks and this machine are refused by omarock-art's own checks; the
stand-in stations here are on 127.0.0.1, so the test lets the relay reach
those ports alone, and anything they redirect to is checked as usual.

    python3 -I radio/test_relay.py
"""
import http.client
import importlib.machinery
import importlib.util
import json
import pathlib
import socket
import socketserver
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("omarock_radio", str(HERE / "omarock-radio.py"))
spec = importlib.util.spec_from_loader("omarock_radio", loader)
radio = importlib.util.module_from_spec(spec)
loader.exec_module(radio)

failures = 0


def check(what, ok):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures += 1


def refused(url):
    try:
        sock, *_ = radio.open_station(url, "test", False)
        sock.close()
        return False
    except radio.Refused:
        return True


# A stand-in station: each answer is (head, body), by path; it writes down
# the headers it was sent.
class Station(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def station(answers):
    seen = []

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            data = b""
            while b"\r\n\r\n" not in data:
                more = self.request.recv(4096)
                if not more: return
                data += more
            lines = data.split(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")
            path = lines[0].split()[1]
            seen.append({"path": path, "headers": {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}})
            head, body = answers.get(path, ("HTTP/1.0 404 Not Found\r\n\r\n", b""))
            self.request.sendall(head.encode("latin-1") + body)
            time.sleep(0.2)

    srv = Station(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1], seen


def main():
    # Refused before any connection, by the real checks.
    for url in ["http://127.0.0.1:9/x", "http://localhost:9/x", "http://10.0.0.1/x", "http://192.168.1.1/",
                "http://169.254.169.254/latest/meta-data/", "http://100.64.0.10:8000/x", "http://[::1]:9/",
                "http://[::ffff:127.0.0.1]:9/", "http://[fd00::1]/", "http://0.0.0.0:9/", "http://224.0.0.1/",
                "http://user:pass@example.com/", "ftp://example.com/x", "file:///etc/passwd"]:
        check("refused: " + url, refused(url))

    # The station's address in the relay's path.
    url = "https://stream.example/live?x=1&ü=2"
    code = radio.base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    check("a station's address comes back from its path", radio.station_url("/s/" + code) == url)
    for bad in ["/s/", "/s/!!", "/s/" + radio.base64.urlsafe_b64encode(b"http://a b/").decode().rstrip("=")]:
        try:
            radio.station_url(bad)
            check("refused path " + bad, False)
        except radio.Refused:
            check("refused path " + bad, True)

    check("a playlist by its type", radio.playlist("audio/x-mpegurl", b"\xff\xfb") and radio.playlist("application/vnd.apple.mpegurl", b"")
          and radio.playlist("audio/x-scpls", b"") and radio.playlist("text/html; charset=utf-8", b""))
    check("a playlist by its first bytes", radio.playlist("audio/mpeg", b"\xef\xbb\xbf#EXTM3U\n#EXT-X-VERSION:3")
          and radio.playlist("audio/mpeg", b"  [playlist]\nFile1=") and radio.playlist("", b"http://10.0.0.1/x\n"))
    check("a stream is no playlist", not radio.playlist("audio/mpeg", b"ID3\x04") and not radio.playlist("audio/aacp", b"\xff\xf1")
          and not radio.playlist("application/ogg", b"OggS") and not radio.playlist("", b"\xff\xfb"))

    # End to end: the relay, and stand-in stations it may reach.
    other, other_port, other_seen = station({"/secret": ("HTTP/1.0 200 OK\r\nContent-Type: audio/mpeg\r\n\r\n", b"\xff\xfbINSIDE" * 100)})
    stream = b"\xff\xfb" + bytes(range(256)) * 64
    answers = {
        "/icy": ("ICY 200 OK\r\nicy-name: Test FM\r\nicy-metaint: 8192\r\ncontent-type: audio/mpeg\r\nSet-Cookie: x=1\r\n\r\n", stream),
        "/hls": ("HTTP/1.0 200 OK\r\nContent-Type: audio/mpeg\r\n\r\n", b"#EXTM3U\n#EXTINF:10,\nhttp://10.0.0.1/seg.ts\n"),
        "/m3u": ("HTTP/1.0 200 OK\r\nContent-Type: audio/x-mpegurl\r\n\r\n", b"http://10.0.0.1/x\n"),
        "/to-loopback": ("HTTP/1.0 302 Found\r\nLocation: http://127.0.0.1:%d/secret\r\n\r\n" % other_port, b""),
        "/to-private": ("HTTP/1.0 302 Found\r\nLocation: http://10.1.2.3/x\r\n\r\n", b""),
        "/to-icy": ("HTTP/1.0 301 Moved\r\nLocation: /icy\r\n\r\n", b""),
        "/loop": ("HTTP/1.0 302 Found\r\nLocation: /loop\r\n\r\n", b""),
        "/gone": ("HTTP/1.0 404 Not Found\r\n\r\n", b""),
    }
    good, good_port, good_seen = station(answers)

    real_connect = radio.art.connect

    def connect(host, port, until, local=False):
        if host == "127.0.0.1" and port == good_port:
            return socket.create_connection((host, port), timeout=5)
        return real_connect(host, port, until, local)

    radio.art.connect = connect
    relay = radio.Server(("127.0.0.1", 0))
    radio.PORT = relay.server_address[1]
    threading.Thread(target=relay.serve_forever, daemon=True).start()

    def get(path, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", radio.PORT, timeout=10)
        h = {"Icy-MetaData": "1", "User-Agent": "Music Player Daemon 0.24.17", "Authorization": "Basic dTpw"}
        h.update(headers or {})
        c.putrequest("GET", path, skip_host=True)
        c.putheader("Host", host or "127.0.0.1:%d" % radio.PORT)
        for k, v in h.items(): c.putheader(k, v)
        c.endheaders()
        r = c.getresponse()
        body = r.read(len(stream) + 10)
        hs = {k.lower(): v for k, v in r.getheaders()}
        c.close()
        return r.status, hs, body

    def via(path):
        url = "http://127.0.0.1:%d%s" % (good_port, path)
        return "/s/" + radio.base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")

    status, hs, body = get("/health")
    check("health", status == 200 and json.loads(body)["ok"] is True)

    status, hs, body = get(via("/icy"))
    check("an ICY stream plays through, its titles' headers and bytes as they came",
          status == 200 and hs.get("icy-metaint") == "8192" and hs.get("icy-name") == "Test FM"
          and hs.get("content-type") == "audio/mpeg" and body == stream and "set-cookie" not in hs)
    sent = good_seen[-1]["headers"]
    check("the station gets mpd's User-Agent and Icy-MetaData, never its Authorization",
          sent.get("user-agent") == "Music Player Daemon 0.24.17" and sent.get("icy-metadata") == "1" and "authorization" not in sent)

    status, hs, body = get(via("/to-icy"))
    check("a redirect on the same public server is followed", status == 200 and body == stream)

    before = len(other_seen)
    status, hs, body = get(via("/to-loopback"))
    check("a redirect to this machine is refused, and nothing reaches it", status == 403 and len(other_seen) == before)
    status, hs, body = get(via("/to-private"))
    check("a redirect to a private network is refused", status == 403)
    status, hs, body = get(via("/loop"))
    check("a redirect loop ends", status == 403)
    status, hs, body = get(via("/hls"))
    check("an HLS playlist sent as audio/mpeg is refused", status == 403 and b"10.0.0.1" not in body)
    status, hs, body = get(via("/m3u"))
    check("an M3U playlist is refused", status == 403)
    status, hs, body = get(via("/gone"))
    check("the station's own refusal passes on (mpd doesn't retry a 4xx)", status == 404)
    status, hs, body = get("/s/" + radio.base64.urlsafe_b64encode(b"http://127.0.0.1:%d/secret" % other_port).decode().rstrip("="))
    check("a station on this machine is refused", status == 403 and len(other_seen) == before)
    status, hs, body = get("/s/" + radio.base64.urlsafe_b64encode(b"http://192.168.0.1/").decode().rstrip("="))
    check("a station on a private network is refused (403, not retried)", status == 403)

    status, hs, body = get(via("/icy"), host="attacker.example:%d" % radio.PORT)
    check("a request for another name (DNS rebinding) is refused", status == 403)
    status, hs, body = get(via("/icy"), {"Origin": "https://attacker.example"})
    check("a web page's request (Origin) is refused", status == 403)
    status, hs, body = get(via("/icy"), {"Sec-Fetch-Mode": "no-cors"})
    check("a web page's request (Sec-Fetch-) is refused", status == 403)
    status, hs, body = get("/elsewhere")
    check("anything else is a 404", status == 404)

    # Connections that send nothing (radio.Server.verify_request, Relay.timeout,
    # MAX_CONNECTIONS): another account's are answered and closed as they're
    # accepted, with no thread started; this account's are closed past the
    # deadline; and there are only so many at once.
    def idle(count):
        socks = []
        try:
            for _ in range(count): socks.append(socket.create_connection(("127.0.0.1", radio.PORT), timeout=1))
        except OSError:
            pass
        return socks

    def answered(sock):
        try:
            return sock.recv(200)
        except OSError:
            return None

    real_me = radio.ME
    threads = threading.active_count()
    radio.ME = real_me + 4242  # as if every connection were another account's
    socks = []
    try:
        socks = idle(50)
        replies = [answered(s) for s in socks]
        grew = threading.active_count() - threads
    finally:
        radio.ME = real_me
        for s in socks: s.close()
    check("another account's connections that send nothing are answered 403 and closed at once, with no thread (%d more)" % grew,
          len(replies) == 50 and all(r and r.startswith(b"HTTP/1.0 403") for r in replies) and grew <= 0)

    default = radio.Relay.timeout
    radio.Relay.timeout = 0.5
    try:
        s = socket.create_connection(("127.0.0.1", radio.PORT), timeout=3)
        start = time.monotonic()
        closed = answered(s) == b""
        took = time.monotonic() - start
        s.close()
    finally:
        radio.Relay.timeout = getattr(radio, "HEAD_WITHIN", None)
    check("this account's connection that sends nothing is closed past its deadline (%s s by default; %.1f s here)" % (default, took),
          default is not None and default <= 15 and closed and took < 2.5)

    radio.MAX_CONNECTIONS = 3
    small = radio.Server(("127.0.0.1", 0))
    radio.MAX_CONNECTIONS = 32
    threading.Thread(target=small.serve_forever, daemon=True).start()
    socks = [socket.create_connection(("127.0.0.1", small.server_address[1]), timeout=3) for _ in range(4)]
    time.sleep(0.3)
    fourth = answered(socks[3])
    check("past MAX_CONNECTIONS at once, the next is answered 503 and closed", bool(fourth) and fourth.startswith(b"HTTP/1.0 503"))
    for s in socks: s.close()
    small.shutdown()

    relay.shutdown()
    print("%d failure(s)" % failures)
    sys.exit(1 if failures else 0)


main()
