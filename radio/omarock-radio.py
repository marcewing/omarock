#!/usr/bin/python3 -I
"""omarock-radio: internet radio stations for mpd, through a relay that
connects only to servers on the public internet.

A station's stream address comes from Radio Browser, which anyone can edit
(and from whichever of its servers answered), so it can name any server: a
router's page, a NAS, a cloud's metadata service, something on this machine.
mpd would connect wherever it says, follow any redirect, and play the entries
of a playlist from wherever they point. So mpd plays omarock's stations from
here instead:

    http://127.0.0.1:8740/s/<the station's address, base64url>

and this connects to the station itself, with omarock-art's checks:
- http or https, with no login in the address;
- every address the station's name gives on the public internet (not a
  private, shared, link-local, loopback, multicast or reserved one, nor one
  of those inside an IPv6 address), and nothing on this machine; the name is
  looked up once, and the connection made to the address checked;
- at most 5 redirects, each checked again;
- no playlist (M3U, HLS, PLS, XSPF, ASX), by its type or by its first bytes.

The stream's own type and ICY headers (its titles) pass through, and its
bytes as they come. Of mpd's request only its User-Agent and Icy-MetaData go
on: nothing else, so no login (mpd sends ~/.netrc's default one to any
server).

Only the account running it can use it: the kernel's socket table says who
owns the far end of each connection. And no web page: a request must be for
127.0.0.1 or localhost, with no Origin or Sec-Fetch- header.

    GET /health   {"ok": true, "version": ...}
    GET /s/B64    the station's stream
"""
import base64
import binascii
import importlib.machinery
import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import socket
import ssl
import sys
import threading
import time
import urllib.parse

VERSION = "0.1.1"
HOST = "127.0.0.1"
PORT = int(os.environ.get("OMAROCK_RADIO_PORT") or 8740)
ME = os.getuid()
MAX_REDIRECTS = 5
# The station must answer within this, redirects included; a stream that
# then sends nothing for READ_IDLE is over (mpd gives up after about 10 s).
CONNECT_WITHIN = 15.0
READ_IDLE = 30.0
MAX_HEAD = 64 * 1024
MAX_URL = 4096
MAX_STREAMS = 8
# Connections at once, streams and the rest: all this account's (another's
# is closed as it's accepted, Server.verify_request). Each has HEAD_WITHIN to
# send its request, line and headers; its stream then waits for mpd as long as
# READ_IDLE, so mpd paused on it for longer ends it (and mpd connects again).
MAX_CONNECTIONS = 32
HEAD_WITHIN = 10.0
CHUNK = 16384
# How much of the stream is looked at for a playlist, at most, and for how long.
SNIFF = 64
SNIFF_WITHIN = 5.0

log = logging.getLogger("omarock-radio")


def load_art():
    """omarock-art's checks (its address parsing, the public-only connection):
    installed beside this, or in the clone's tools/."""
    here = Path(__file__).resolve().parent
    for path in (here / "omarock-art", here.parent / "tools" / "omarock-art"):
        if path.is_file():
            loader = importlib.machinery.SourceFileLoader("omarock_art", str(path))
            spec = importlib.util.spec_from_loader("omarock_art", loader)
            module = importlib.util.module_from_spec(spec)
            loader.exec_module(module)
            return module
    sys.exit("omarock-radio: omarock-art isn't beside it")


art = load_art()
Refused = art.Refused


def station_url(path):
    """The station's address from /s/B64, or Refused."""
    code = path[len("/s/"):]
    if not code or len(code) > MAX_URL * 2 or not all(c.isalnum() or c in "-_" for c in code):
        raise Refused("not a station's address")
    try:
        url = base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeError):
        raise Refused("not a station's address")
    if len(url) > MAX_URL or any(ord(c) < 0x21 or ord(c) == 0x7F for c in url):
        raise Refused("not a station's address")
    return url


def read_head(sock, until):
    """The status and headers of an answer: (status, reason, [(name, value)],
    the bytes read past them). Takes Shoutcast's "ICY 200 OK" too."""
    data = b""
    while True:
        end = data.find(b"\r\n\r\n")
        cut = 4
        if end < 0:
            end, cut = data.find(b"\n\n"), 2
        if end >= 0: break
        if len(data) > MAX_HEAD: raise art.failed("a broken answer")
        sock.settimeout(max(0.05, until - time.monotonic()))
        more = sock.recv(8192)
        if not more: raise art.failed("a broken answer")
        data += more
    head, rest = data[:end], data[end + cut:]
    lines = head.decode("latin-1").replace("\r\n", "\n").split("\n")
    first = lines[0].split(None, 2)
    if len(first) < 2 or not (first[0].startswith("HTTP/") or first[0] == "ICY") or not first[1].isdigit():
        raise art.failed("a broken answer")
    headers = []
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if sep and name.strip(): headers.append((name.strip(), value.strip()))
    return int(first[1]), first[2] if len(first) > 2 else "", headers, rest


def header(headers, name):
    for key, value in headers:
        if key.lower() == name: return value
    return ""


# What mpd would read as a playlist, and play its entries from wherever they
# point (ffmpeg fetches an HLS playlist's segments itself).
PLAYLIST_TYPES = ("mpegurl", "scpls", "pls", "xspf", "asx", "ms-asf", "ms-wax", "smil", "text/", "html", "xml", "json")
PLAYLIST_STARTS = (b"#extm3u", b"#extinf", b"[playlist]", b"<?xml", b"<asx", b"<playlist", b"<smil", b"<!doctype", b"<html",
                   b"http://", b"https://", b"rtsp://", b"mms://")


def playlist(kind, start):
    kind = kind.split(";", 1)[0].strip().lower()
    if any(p in kind for p in PLAYLIST_TYPES): return True
    first = start.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return any(first.startswith(p) for p in PLAYLIST_STARTS)


def open_station(url, agent, icy):
    """A connection to the station, checked, past its redirects: (socket,
    status, reason, headers, the bytes read past them)."""
    until = time.monotonic() + CONNECT_WITHIN
    redirects = 0
    while True:
        scheme, host, port, target = art.parse(url)
        sock = art.connect(host, port, until)
        try:
            if scheme == "https":
                sock.settimeout(max(0.05, until - time.monotonic()))
                sock = art.tls().wrap_socket(sock, server_hostname=host)
            name = "[%s]" % host if ":" in host else host
            if port != (443 if scheme == "https" else 80): name += ":%d" % port
            ask = ["GET %s HTTP/1.0" % target, "Host: " + name, "User-Agent: " + agent, "Accept: */*", "Connection: close"]
            if icy: ask.append("Icy-MetaData: 1")
            sock.settimeout(max(0.05, until - time.monotonic()))
            sock.sendall(("\r\n".join(ask) + "\r\n\r\n").encode("latin-1"))
            status, reason, headers, rest = read_head(sock, until)
        except ssl.SSLCertVerificationError:
            sock.close()
            raise Refused("its server's certificate doesn't check out")
        except (TimeoutError, socket.timeout):
            sock.close()
            raise art.failed("no answer in time")
        except OSError:
            sock.close()
            raise art.failed("can't reach its server")
        except BaseException:
            sock.close()
            raise
        if status in (301, 302, 303, 307, 308):
            sock.close()
            location = header(headers, "location")
            if not location: raise Refused("a redirect to nowhere")
            redirects += 1
            if redirects > MAX_REDIRECTS: raise Refused("too many redirects")
            url = urllib.parse.urljoin(url, location)
            continue
        return sock, status, reason, headers, rest


def clean(text, most=1024):
    return "".join(c for c in text if c >= " " and c != "\x7f")[:most]


class Relay(BaseHTTPRequestHandler):
    server_version = "omarock-radio/" + VERSION
    sys_version = ""
    protocol_version = "HTTP/1.0"
    # The request has this long (the socket's timeout, set as it's handled).
    timeout = HEAD_WITHIN

    def log_message(self, *args): pass

    def refuse(self, code, why):
        body = json.dumps({"error": why}).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def from_here(self):
        """Why the request is refused, or None: for this address, and no web page's (another
        account's never gets here: Server.verify_request)."""
        if self.headers.get("Host", "") not in ("%s:%d" % (HOST, PORT), "localhost:%d" % PORT):
            return "Not this address."
        if self.headers.get("Origin") is not None or any(k.lower().startswith("sec-fetch-") for k in self.headers.keys()):
            return "Not for web pages."
        return None

    def do_GET(self):
        why = self.from_here()
        if why: return self.refuse(403, why)
        path = self.path.split("?", 1)[0]
        if path == "/health":
            body = json.dumps({"ok": True, "version": VERSION}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not path.startswith("/s/"): return self.refuse(404, "No such thing here.")
        if not self.server.streams.acquire(blocking=False): return self.refuse(503, "Too many stations at once.")
        try:
            self.relay(path)
        finally:
            self.server.streams.release()

    def relay(self, path):
        host = "?"
        try:
            url = station_url(path)
            host = urllib.parse.urlsplit(url).hostname or "?"
            agent = clean(self.headers.get("User-Agent") or "omarock-radio", 200)
            icy = (self.headers.get("Icy-MetaData") or "").strip() == "1"
            sock, status, reason, headers, rest = open_station(url, agent, icy)
        except Refused as e:
            log.warning("refused a station at %s: %s", clean(host, 200), e.why)
            # One that may pass later (the network) is a 502, which mpd's
            # reconnecting tries again; the rest a 403, which it doesn't.
            return self.refuse(502 if e.again < art.REFUSED_FOR else 403, e.why)
        try:
            if 200 <= status < 300:
                # Enough of the stream to tell it isn't a playlist.
                until = time.monotonic() + SNIFF_WITHIN
                while len(rest) < SNIFF and time.monotonic() < until:
                    sock.settimeout(max(0.05, until - time.monotonic()))
                    try:
                        more = sock.recv(CHUNK)
                    except (TimeoutError, socket.timeout):
                        break
                    if not more: break
                    rest += more
                if playlist(header(headers, "content-type"), rest):
                    log.warning("refused a station at %s: a playlist", clean(host, 200))
                    return self.refuse(403, "a playlist, not a stream")
            # mpd now reads the stream for as long as it plays.
            self.connection.settimeout(READ_IDLE)
            self.send_response_only(status, clean(reason, 100) or None)
            for name, value in headers:
                low = name.lower()
                if low in ("content-type", "content-length") or low.startswith("icy-"):
                    self.send_header(clean(name, 64), clean(value))
            self.send_header("Connection", "close")
            self.end_headers()
            if not 200 <= status < 300: return
            if rest: self.wfile.write(rest)
            sock.settimeout(READ_IDLE)
            while True:
                data = sock.recv(CHUNK)
                if not data: break
                self.wfile.write(data)
        except (OSError, ValueError):
            pass
        finally:
            sock.close()


def canned(code, why):
    body = json.dumps({"error": why}).encode()
    return (b"HTTP/1.0 %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
            % (code.encode(), len(body)) + body)


REFUSED = canned("403 Forbidden", "Only the account running omarock-radio can use it.")
BUSY = canned("503 Service Unavailable", "Too many connections at once.")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, address):
        super().__init__(address, Relay)
        self.streams = threading.BoundedSemaphore(MAX_STREAMS)
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.refused, self.refused_logged = 0, 0.0

    # Who's connecting is looked at as the connection is accepted, before a
    # thread is started for it or a byte of it is read (socketserver asks this
    # first): another account's is answered 403 and closed at once, so however
    # many it opens, none is kept, and nothing it sends is parsed.
    def verify_request(self, request, client_address):
        try:
            owners = art.owners(client_address[:2], request.getsockname()[:2])
        except (OSError, ValueError):
            owners = []
        if owners and all(uid == ME for uid in owners):
            return True
        self.refused += 1
        if time.monotonic() - self.refused_logged > 60:
            log.warning("refused a connection from %s%s",
                        "another account (uid %s)" % owners[0] if owners else "a socket that closed before its owner could be checked",
                        " (%d in the last minute)" % self.refused if self.refused > 1 else "")
            self.refused, self.refused_logged = 0, time.monotonic()
        answer(request, REFUSED)
        return False

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            answer(request, BUSY)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()


def answer(request, reply):
    """A short reply to a new connection, never waiting on it (its buffer is empty)."""
    try:
        request.send(reply, socket.MSG_DONTWAIT)
    except OSError:
        pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    server = Server((HOST, PORT))
    log.info("omarock-radio %s on %s:%d", VERSION, HOST, PORT)
    server.serve_forever()


if __name__ == "__main__": main()
