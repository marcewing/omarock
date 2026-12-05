#!/usr/bin/python3
"""A fake Radio Browser (radio-browser.info's JSON API), for testing the
panel's radio: a few stations, search by name, tag, region, country and
distance (as Radio Browser does, any part of the name, tag or region), lookup by uuid,
the click counter, and logos it draws itself. The "Artcheck" stations' logos
are fake_art's, good and hostile, served here under /art/. No audio (the fake
mpd never fetches the streams). Every request is logged (path) for the tests.

    fake_radio.py <port-file> <request-log>
"""
from http.server import BaseHTTPRequestHandler
import json
import math
from pathlib import Path
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_mpd import png  # noqa: E402
from hostile import Hostile  # noqa: E402
from fake_art import Server as ArtServer, serve as serve_art  # noqa: E402

PORT = 0
STATIONS = [
    # uuid, name, state, tags, codec, bitrate, hls, clicks, color
    ("st-kexp", "KEXP 90.3 FM", "Washington", "indie,alternative", "AAC+", 64, 0, 900, "e0a020"),
    ("st-kuow", "KUOW 94.9", "Washington", "news,public radio", "MP3", 128, 0, 400, "3060c0"),
    ("st-wxpn", "WXPN 88.5", "Pennsylvania", "aaa,rock", "MP3", 128, 0, 700, "c03030"),
    ("st-wjrr", "101.1 WJRR Orlando's Rock Station", "Florida", "rock", "AAC", 0, 0, 300, "202020"),
    ("st-hls", "HLS Only FM", "Washington", "pop", "AAC", 0, 1, 100, "808080"),
] + [
    # Enough local stations for the list to scroll, each listened to less.
    (f"st-w{n}", f"KW{n:02d} 8{n % 10}.{n % 7} FM", "Washington", "community", "MP3", 128, 0, 90 - n, "4a6a4a")
    for n in range(1, 21)
] + [
    # For "Your area": Portland, Oregon (by coordinates, by its region field,
    # by name), the other Portland, and Vancouver across the border.
    ("st-kopb", "KOPB 91.5 Portland", "Oregon", "area-test", "MP3", 128, 0, 500, "2a6a9a"),
    ("st-kboo", "KBOO 90.7 Portland, OR", "Oregon", "area-test", "MP3", 128, 0, 350, "9a2a6a"),
    ("st-pdxjazz", "Portland Jazz", "Portland, OR", "area-test", "MP3", 128, 0, 200, "6a9a2a"),
    ("st-wmpg", "WMPG Portland", "Portland, ME", "area-test", "MP3", 128, 0, 250, "aa6a2a"),
    ("st-cbc", "CBC Radio One Vancouver", "British Columbia", "area-test", "AAC", 96, 0, 600, "c02020"),
]
# For the covers (tools/omarock-art): a station for each of fake_art's logos,
# found by searching "artcheck", in this order; and one whose logo is a file
# on this machine (OUTSIDE), which no Image may be given.
ART = ["good.jpg", "good.png", "ztxt.png", "favicon.ico", "logo.gif", "endless.png", "big.png", "big-chunked.png",
       "logo.svg", "not-an-image.png", "huge.png", "pdf.png", "loop", "to-file", "trickle.png", "thin.png", "outside.png"]
OUTSIDE = None
# A uuid is whatever Radio Browser's answer says: one that's a name every JS
# object has (outside-names), found by searching "prototype".
STATIONS += [("__proto__", "Prototype Test FM", "Nowhere", "prototype", "MP3", 128, 0, 1, "5a5a5a")]
STATIONS += [(f"st-art-{n}", f"Artcheck {n}", "Nowhere", "test", "MP3", 128, 0, 50 - i, "808080")
             for i, n in enumerate(ART)]
# Where some are, beyond the US and its region field.
EXTRA = {
    "st-kopb": {"geo_lat": 45.52, "geo_long": -122.68},
    "st-cbc": {"geo_lat": 49.28, "geo_long": -123.12, "countrycode": "CA", "country": "Canada", "iso_3166_2": "CA-BC"},
}


def km(a, b, c, d):
    p = math.pi / 180
    h = math.sin((c - a) * p / 2) ** 2 + math.cos(a * p) * math.cos(c * p) * math.sin((d - b) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1, h)))


def station(row):
    uuid, name, state, tags, codec, bitrate, hls, clicks, color = row
    favicon = f"http://127.0.0.1:{PORT}/" + (f"art/{uuid[7:]}" if uuid.startswith("st-art-") else f"logo/{color}.png")
    if uuid == "st-art-outside.png": favicon = "file://" + str(OUTSIDE)
    return dict({"stationuuid": uuid, "name": name, "url": f"http://radio.example/{uuid}",
                 "url_resolved": f"http://radio.example/{uuid}" + ("/hls.m3u8" if hls else ""),
                 "homepage": "", "favicon": favicon, "tags": tags,
                 "country": "The United States Of America", "countrycode": "US", "state": state, "codec": codec,
                 "bitrate": bitrate, "hls": hls, "lastcheckok": 1, "clickcount": clicks, "votes": clicks // 10,
                 "geo_lat": None, "geo_long": None, "iso_3166_2": None}, **EXTRA.get(uuid, {}))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def reply(self, code, data, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        with open(self.server.log_path, "a") as log:
            log.write(json.dumps({"path": url.path, "query": query}) + "\n")
        parts = [p for p in url.path.split("/") if p]
        # Answers a hostile server could give (hostile.py).
        if url.path == "/fake/hostile":
            return self.reply(200, self.server.hostile.set(query))
        if self.server.hostile.applies(url.path):
            return self.server.hostile.answer(self)
        if parts[:1] == ["art"] and len(parts) == 2 and serve_art(self, parts[1]): return
        if parts[:1] == ["logo"]:
            color = parts[1].split(".")[0]
            top = tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))
            with tempfile.NamedTemporaryFile(suffix=".png") as f:
                png(Path(f.name), top, tuple(c // 3 for c in top), 128)
                return self.reply(200, Path(f.name).read_bytes(), "image/png")
        all_stations = [station(r) for r in STATIONS]
        if url.path == "/json/stations/search":
            found = all_stations
            if query.get("name"): found = [s for s in found if query["name"].lower() in s["name"].lower()]
            if query.get("tag"): found = [s for s in found if query["tag"].lower() in s["tags"].lower().split(",")]
            if query.get("state"):
                if query.get("stateExact") == "true": found = [s for s in found if s["state"] == query["state"]]
                else: found = [s for s in found if query["state"].lower() in s["state"].lower()]
            if query.get("countrycode"): found = [s for s in found if s["countrycode"] == query["countrycode"].upper()]
            if query.get("geo_lat"):
                lat, lon, meters = float(query["geo_lat"]), float(query["geo_long"]), float(query.get("geo_distance", 0))
                found = [s for s in found if s["geo_lat"] is not None
                         and km(lat, lon, s["geo_lat"], s["geo_long"]) * 1000 <= meters]
            found.sort(key=lambda s: -s["clickcount"])
            return self.reply(200, found[:int(query.get("limit", 100))])
        if url.path == "/json/stations/byuuid":
            wanted = query.get("uuids", "").split(",")
            return self.reply(200, [s for s in all_stations if s["stationuuid"] in wanted])
        if parts[:2] == ["json", "url"]:
            return self.reply(200, {"ok": True, "message": "retrieved station url"})
        return self.reply(404, {"error": "No such route"})


def main():
    global PORT, OUTSIDE
    port_file, log = Path(sys.argv[1]), Path(sys.argv[2])
    OUTSIDE = port_file.parent / "outside.png"
    png(OUTSIDE, (40, 200, 40), (10, 60, 10), 64)
    server = ArtServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    PORT = server.server_address[1]
    server.log_path = log
    server.hostile = Hostile()
    port_file.write_text(str(PORT))
    print("fake radio ready", flush=True)
    server.serve_forever()


if __name__ == "__main__": main()
