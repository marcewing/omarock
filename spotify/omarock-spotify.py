#!/usr/bin/env python3
"""omarock-spotify: Spotify for omarock, speaking the Apple Music bridge's API.

Spotify's Soloist (omarock-soloist.service) plays, into omarock's PipeWire bus.
This service drives it over Soloist's local WebSocket API, and uses the Spotify
Web API (your own developer app: spotify_web.py) for what Soloist can't do:
search, browsing, the library, playlists, and starting an album or playlist at
a given song. It answers omarock (and tools/omarock-sp) on 127.0.0.1:8730 with
the JSON of apple-bridge/API.md, so omarock's Apple Music code serves Spotify too.

Also:
- With omarock's sound output (the bus, audio/), Soloist plays into it and
  its own volume stays at 100: the bus's volume is omarock's one volume.
  Without it, Soloist's volume is the volume: in the status ("volume"), set
  with POST /v1/volume.
- One player at a time: mpd starting to play pauses Spotify; Spotify starting
  to play pauses mpd (stops it on a stream, which is live).
- Spotify is omarock's current source ("current" in the status) from when it
  starts playing, or omarock switches to it (POST /v1/activate), until mpd
  plays or omarock switches away (POST /v1/release). So the mode lives here,
  as Apple Music's lives in mpd's queue, and omarock-sp shows it.
- The media keys: Spotify is an MPRIS player too (spotify_mpris.py), so
  `omarchy-shell media` can pause it, skip and so on. From when mpd plays
  until Spotify plays again, it offers nothing, so the keys act on mpd.
- Spotify's sign-in ends after 6 months: GET /v1/login gives the page to open,
  and /callback takes Spotify's answer (this port is the app's redirect URI),
  once, within 10 minutes. POST /v1/logout forgets it, and voids a sign-in
  begun before it (Soloist stays paired).

    omarock-spotify.py [--port 8730]
"""
import html
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import unicodedata
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import soloist_ws  # noqa: E402
import spotify_web  # noqa: E402

VERSION = "0.3.10"
SOLOIST_PORT = 8731
SOLOIST_DATA = Path.home() / ".local/share/omarock-soloist"
# omarock's sound output (audio/, ./install sound): Soloist plays into it
# while it's set up (its unit decides as it starts).
BUS_CONF = Path.home() / ".local/share/omarock/audio/omarock-bus.conf"
SETTINGS = Path.home() / ".config/omarock/settings.json"
SIGN_IN_DAYS = 182
LOGIN_FOR = 600  # seconds a sign-in page begun here may take
# What the panel is given: each name or text at most TEXT_MOST characters
# (Spotify's longest are a few hundred), a list in one at most LIST_MOST
# long, an image's address at most URL_MOST; an album at most ALBUM_TRACKS
# songs, read in at most ALBUM_PAGES pages; and an answer at most
# ANSWER_MAX bytes, which the panel reads whole.
TEXT_MOST = 1000
LIST_MOST = 20
URL_MOST = 2048
ALBUM_TRACKS = 1000
ALBUM_PAGES = 25
ANSWER_MAX = 8 * 1024 * 1024


def log(message):
    print("omarock-spotify: " + message, file=sys.stderr, flush=True)


# ---------- Spotify's objects, as apple-bridge/API.md's ----------

def fold(text):
    s = unicodedata.normalize("NFD", str(text or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in s if not unicodedata.combining(c))).strip()


def artwork(images):
    """The largest image, as the bridge's artwork (a plain URL: no {w} {h}).
    Spotify's are https addresses; anything else (a file here) is left out."""
    images = [i for i in (images or [])[:LIST_MOST] if isinstance(i, dict) and isinstance(i.get("url"), str)
              and len(i["url"]) <= URL_MOST and i["url"].startswith("https://")]
    if not images:
        return None
    best = max(images, key=lambda i: i.get("width") if isinstance(i.get("width"), int) else 0)
    out = {"url": best["url"]}
    if best.get("width"): out["width"] = best["width"]
    if best.get("height"): out["height"] = best["height"]
    return out


def year_and_date(release_date):
    out = {}
    if release_date and release_date[:4].isdigit():
        out["year"] = int(release_date[:4])
        if len(release_date) == 10:
            out["releaseDate"] = release_date
    return out


def names(artists):
    return ", ".join(a["name"] for a in (artists or []) if a and a.get("name"))


def short(value):
    """A name or text at most TEXT_MOST characters, a list at most LIST_MOST
    of them: an album's name goes into each of its songs, so one of
    megabytes would make an answer of gigabytes."""
    if isinstance(value, str):
        return value[:TEXT_MOST]
    if isinstance(value, list):
        return [short(v) for v in value[:LIST_MOST]]
    return value


def clean(obj):
    """Fields Spotify doesn't give are left out, not null (apple-bridge/API.md)."""
    return {k: short(v) for k, v in obj.items() if v is not None and v != "" and v != []}


def song(track, source="catalog", album=None):
    album = album or track.get("album") or {}
    artists = track.get("artists") or []
    out = {"kind": "song", "id": track["id"], "source": source, "catalogId": track["id"],
           "title": track.get("name", ""), "artist": names(artists),
           "artistId": artists[0]["id"] if artists and artists[0].get("id") else None,
           "album": album.get("name"), "albumId": album.get("id"),
           "duration": track["duration_ms"] / 1000 if track.get("duration_ms") else None,
           "trackNumber": track.get("track_number"), "discNumber": track.get("disc_number"),
           "explicit": bool(track.get("explicit")), "isrc": (track.get("external_ids") or {}).get("isrc"),
           "artwork": artwork(album.get("images")), "playable": track.get("is_playable", True) is not False}
    out.update(year_and_date(album.get("release_date")))
    return clean(out)


def album_obj(album, source="catalog"):
    artists = album.get("artists") or []
    copyrights = album.get("copyrights") or []
    out = {"kind": "album", "id": album["id"], "source": source, "catalogId": album["id"],
           "title": album.get("name", ""), "artist": names(artists),
           "artistId": artists[0]["id"] if artists and artists[0].get("id") else None,
           "genres": album.get("genres") or None, "trackCount": album.get("total_tracks"),
           "recordLabel": album.get("label"), "copyright": copyrights[0]["text"] if copyrights else None,
           "isCompilation": album.get("album_type") == "compilation", "isSingle": album.get("album_type") == "single",
           "artwork": artwork(album.get("images"))}
    out.update(year_and_date(album.get("release_date")))
    return clean(out)


def artist_obj(artist, source="catalog"):
    return clean({"kind": "artist", "id": artist["id"], "source": source, "name": artist.get("name", ""),
                  "genres": artist.get("genres") or None, "artwork": artwork(artist.get("images"))})


def playlist_obj(playlist, me=""):
    owner = playlist.get("owner") or {}
    mine = owner.get("id") == me
    items = playlist.get("items") or playlist.get("tracks") or {}
    return clean({"kind": "playlist", "id": playlist["id"], "source": "library" if mine else "catalog",
                  "name": playlist.get("name", ""), "curator": owner.get("display_name"),
                  # Cut first: the pattern's time grows with the square of a run of "<".
                  "description": re.sub(r"<[^>]+>", "", str(playlist.get("description") or "")[:TEXT_MOST]) or None,
                  "trackCount": items.get("total"), "canEdit": mine or bool(playlist.get("collaborative")),
                  "artwork": artwork(playlist.get("images"))})


def uri_id(uri):
    return (uri or "").rsplit(":", 1)[-1]


def song_from_entity(entity):
    """A song from Soloist's entity, before the Web API fills in the rest."""
    d = (entity or {}).get("decorations") or {}
    parent = ((d.get("parent") or {}).get("entity") or {})
    covers = ((d.get("visual_identity") or {}).get("cover")) or []
    sizes = {"small": 64, "default": 300, "large": 640, "xlarge": 1000}
    images = [{"url": c["url"], "width": sizes.get(c.get("size"), 0)} for c in covers if c.get("url")]
    creators = [((c.get("decorations") or {}).get("identity") or {}).get("name") for c in d.get("creators") or []]
    duration = (d.get("playback") or {}).get("duration_ms")
    tid = uri_id(entity.get("uri"))
    return clean({"kind": "song", "id": tid, "source": "catalog", "catalogId": tid,
                  "title": (d.get("identity") or {}).get("name", ""),
                  "artist": ", ".join(c for c in creators if c),
                  "album": ((parent.get("decorations") or {}).get("identity") or {}).get("name"),
                  "albumId": uri_id(parent.get("uri")) if parent.get("uri") else None,
                  "duration": duration / 1000 if duration else None, "artwork": artwork(images), "playable": True})


# ---------- Soloist: its state, and commands to it ----------

class Soloist:
    def __init__(self):
        self.cond = threading.Condition()
        self.send_lock = threading.Lock()
        self.ws = None
        self.seq = 1
        self.connected = False
        self.logged_in = False
        # This Soloist is Spotify's active device, the one heard. Soloist
        # reports the account's playback wherever it plays; the device
        # playing instead, while another one is (its name, from the Web API).
        self.active = False
        self.elsewhere = ""
        self.status = "idle"
        self.item = None
        self.context = None
        self.position = {"position_ms": 0, "timestamp_ms": 0, "speed": 0}
        self.volume = 100
        self.options = {}
        self.previous = []
        self.upcoming = []
        self.tracks = {}          # id -> song, filled in from the Web API
        self.wanted = []          # ids to fill in
        self.full_queue_at = 0.0
        self.on_playing = None    # called when Spotify starts playing
        # Spotify isn't omarock's current source: mpd played since Spotify
        # did, or omarock switched away (POST /v1/release). The media keys
        # are mpd's meanwhile (spotify_mpris.py shows nothing to act on).
        self.yielded = True

    def changed(self):
        with self.cond:
            self.seq += 1
            self.cond.notify_all()

    def command(self, name, **args):
        with self.send_lock:
            if not self.ws:
                raise RuntimeError("Spotify's Soloist isn't running (systemctl --user status omarock-soloist)")
            self.ws.command(name, **args)

    def wait(self, since, test=None, timeout=3.0):
        """Wait for a change after seq since (and test(), if given)."""
        deadline = time.monotonic() + timeout
        with self.cond:
            while time.monotonic() < deadline:
                if self.seq != since and (test is None or test()):
                    return True
                self.cond.wait(deadline - time.monotonic())
        return False

    def run(self):
        while True:
            try:
                ws = soloist_ws.WebSocket(port=SOLOIST_PORT, check=soloist_not_ours)
            except (OSError, soloist_ws.Closed):
                time.sleep(3)
                continue
            with self.send_lock:
                self.ws = ws
            self.connected = True
            log("connected to Soloist")
            try:
                ws.command("get_auth_state")
                ws.command("get_state")
                ws.command("get_queue", limit=0)
                while True:
                    self.handle(ws.recv())
            except (OSError, soloist_ws.Closed, ValueError) as e:
                log(f"lost Soloist ({e}); reconnecting")
            with self.send_lock:
                self.ws = None
            self.connected = False
            self.changed()
            time.sleep(2)

    def want(self, entity):
        tid = uri_id((entity or {}).get("uri"))
        if (entity or {}).get("entity_type") == "track" and tid and tid not in self.tracks and tid not in self.wanted:
            self.wanted.append(tid)

    def heard(self):
        """The playback status here: another device's playing is, here, paused."""
        return "paused" if self.playing_elsewhere() else self.status

    def playing_elsewhere(self):
        return not self.active and self.status in ("playing", "buffering")

    def play_here(self):
        """Play on this device. Soloist's own play resumes on whichever device
        is active, another machine's say, so then move the playback here."""
        if self.active:
            self.command("play")
            return
        dev = device_id()
        if not dev:
            raise RuntimeError("Soloist has no device id yet: is omarock-soloist running?")
        status, data = spotify_web.call("PUT", "/me/player", {"device_ids": [dev], "play": True})
        if status >= 400:
            raise ApiError(status, data)

    def play_here_soon(self):
        """play_here, off the caller's thread (the media keys'), logging what fails."""
        def run():
            try: self.play_here()
            except Exception as e: log(f"couldn't play here: {e}")  # noqa: BLE001
        threading.Thread(target=run, daemon=True).start()

    def refuse_elsewhere(self):
        """Pause, skip and seek act on the device playing: not another machine's."""
        if self.playing_elsewhere():
            raise RuntimeError(f"Spotify is playing on {self.elsewhere or 'another device'}: Play moves it here")

    def find_elsewhere(self):
        """The name of the device playing instead, for "playing on …"."""
        try:
            status, data = spotify_web.call("GET", "/me/player")
        except (spotify_web.NotSignedIn, spotify_web.ApiError, OSError) as e:
            log(f"couldn't tell which device is playing: {e}")
            return
        device = (data or {}).get("device") or {} if status == 200 and isinstance(data, dict) else {}
        if self.playing_elsewhere():
            self.elsewhere = device.get("name") or "another device"
            self.changed()

    def handle(self, m):
        t = m.get("type")
        was_playing = self.heard() == "playing"
        was_elsewhere = self.playing_elsewhere()
        if t == "auth_state":
            self.logged_in, self.active = bool(m.get("logged_in")), bool(m.get("is_active"))
        elif t == "playback_state":
            self.status = m.get("status", self.status)
            self.item, self.context = m.get("item"), m.get("context")
            self.position = m.get("position") or self.position
            self.volume = m.get("volume", self.volume)
            self.active = bool(m.get("is_active", self.active))
            self.options = m.get("options") or self.options
            self.want(self.item)
        elif t == "track_changed":
            self.item = m.get("item")
            self.want(self.item)
            self.full_queue()
        elif t == "playback_changed":
            self.status = m.get("status", self.status)
        elif t == "volume_changed":
            self.volume = m.get("volume", self.volume)
            if not BUS_CONF.exists():
                self.changed()
                return
            if self.volume != 100:
                # The bus's volume is the volume; Soloist's stays at full.
                log(f"Soloist's volume went to {self.volume}; back to 100")
                threading.Thread(target=lambda: self.safe("set_volume", volume=100), daemon=True).start()
            return
        elif t == "device_changed":
            self.active = bool(m.get("is_active", self.active))
        elif t == "context_changed":
            self.context = m.get("context")
        elif t == "options_changed":
            self.options = m.get("options") or self.options
        elif t == "position_sync":
            old = self.position_now()
            self.position = m.get("position") or self.position
            if abs(self.position_now() - old) < 2:
                return  # it only kept time: no change to report
        elif t == "queue_changed":
            self.previous, self.upcoming = m.get("previous") or [], m.get("upcoming") or []
            for e in self.previous + self.upcoming:
                self.want(e.get("item"))
            if len(self.upcoming) >= 10:
                self.full_queue()  # broadcasts carry 10; ask for all
        elif t == "error":
            log("Soloist: " + str(m.get("message")))
            return
        else:
            return
        # Only a start counts: a late report of playing, after a release has
        # paused it, mustn't make Spotify current again. And only a start
        # here: another machine's Spotify playing doesn't stop this one's mpd.
        started = self.heard() == "playing" and not was_playing
        if started:
            self.yielded = False
        if not self.playing_elsewhere():
            self.elsewhere = ""
        elif not was_elsewhere:
            threading.Thread(target=self.find_elsewhere, daemon=True).start()
        self.changed()
        if started and self.on_playing:
            threading.Thread(target=self.on_playing, daemon=True).start()

    def safe(self, name, **args):
        try: self.command(name, **args)
        except RuntimeError as e: log(str(e))

    def full_queue(self):
        if time.monotonic() - self.full_queue_at > 2:
            self.full_queue_at = time.monotonic()
            threading.Thread(target=lambda: self.safe("get_queue", limit=0), daemon=True).start()

    def position_now(self):
        p = self.position
        ms = p.get("position_ms", 0)
        if p.get("speed") and p.get("timestamp_ms"):
            ms += (time.time() * 1000 - p["timestamp_ms"]) * p["speed"]
        return max(0.0, ms / 1000)

    def song_for(self, entity):
        if not entity:
            return None
        tid = uri_id(entity.get("uri"))
        return self.tracks.get(tid) or song_from_entity(entity)

    def queue_list(self):
        """The queue as the status lists it, as (uri, song): the songs before
        the one playing, it, then those to come; and where it is (0 without
        one). A queue jump's index is a place in it."""
        listed, index = [], 0
        for entity in [e.get("item") for e in reversed(self.previous)]:
            song = self.song_for(entity)
            if song: listed.append((entity.get("uri"), song))
        current = self.song_for(self.item)
        if current:
            index = len(listed)
            listed.append((self.item.get("uri"), current))
        for entity in [e.get("item") for e in self.upcoming]:
            song = self.song_for(entity)
            if song: listed.append((entity.get("uri"), song))
        return listed, index

    def context_uri(self):
        """What it plays from ("spotify:album:…"), or ""."""
        c = self.context
        return (c.get("uri") if isinstance(c, dict) else c if isinstance(c, str) else "") or ""

    def status_json(self):
        state = {"playing": "playing", "buffering": "playing", "paused": "paused"}.get(self.heard(), "stopped")
        if not self.item:
            state = "stopped"
        current = self.song_for(self.item)
        listed, index = self.queue_list()
        queue = [song for _, song in listed]
        repeat = (self.options or {}).get("repeat", "off")
        out = {"seq": self.seq, "state": state, "current": not self.yielded, "position": round(self.position_now(), 2), "positionAt": time.time(),
               "queue": queue, "queueIndex": index if current else 0, "queueOffset": 0, "queueLength": len(queue),
               "shuffle": bool((self.options or {}).get("shuffle")),
               "repeat": {"context": "all", "track": "one"}.get(repeat, "off")}
        if current and state != "stopped":
            out["song"] = current
        # Without the bus, Soloist's own volume is the one that counts.
        if not BUS_CONF.exists():
            out["volume"] = self.volume
        if self.playing_elsewhere():
            out["elsewhere"] = self.elsewhere or "another device"
        return out

    def enrich_forever(self):
        """Artist names, album ids, track numbers: Soloist's events leave them out."""
        spotify_web.turns.background = True  # one request a song: it can wait
        while True:
            if not self.wanted:
                time.sleep(0.5)
                continue
            tid = self.wanted.pop(0)
            try:
                status, data = spotify_web.call("GET", f"/tracks/{tid}")
                if status == 200 and isinstance(data, dict):
                    self.tracks[tid] = song(data)
                    self.changed()
            except (spotify_web.NotSignedIn, spotify_web.ApiError, OSError) as e:
                log(f"couldn't fill in track {tid}: {e}")
                time.sleep(5)


# ---------- mpd: one player at a time ----------

def mpd_socket():
    """Where omarock reaches mpd: its socket setting (./install sets it when
    mpd listens elsewhere), else mpd's socket in the runtime folder."""
    try:
        with open(SETTINGS) as f:
            path = json.load(f).get("socket")
        if isinstance(path, str) and path:
            return os.path.expanduser(path)
    except (OSError, ValueError, AttributeError):
        pass
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid(), "mpd/socket")


def mpd_command(lines):
    """Send commands to mpd on a short connection; returns the reply lines."""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5)
        s.connect(mpd_socket())
        f = s.makefile("rwb")
        f.readline()
        out = []
        for line in lines:
            f.write(line.encode() + b"\n")
            f.flush()
            while True:
                reply = f.readline().decode().rstrip("\n")
                if reply == "OK" or reply.startswith("ACK") or not reply:
                    break
                out.append(reply)
        return out


def mpd_state():
    reply = mpd_command(["status", "currentsong"])
    fields = dict(l.split(": ", 1) for l in reply if ": " in l)
    return fields.get("state", ""), fields.get("file", "")


def pause_mpd(quiet=False):
    """Spotify started: mpd stops playing (a stream stops, as it's live)."""
    try:
        state, file = mpd_state()
        if state == "play":
            mpd_command(["stop" if "://" in file else "pause 1"])
            if not quiet:
                log("Spotify started playing: " + ("stopped" if "://" in file else "paused") + " mpd")
    except OSError as e:
        log(f"couldn't reach mpd: {e}")


def mpd_changed(soloist, last, state):
    """mpd's state went from last (None: just connected) to state."""
    if state != "play" or last == "play":
        return
    if not soloist.yielded:
        soloist.yielded = True
        soloist.changed()
    if last is not None and soloist.heard() in ("playing", "buffering"):
        log("mpd started playing: pausing Spotify")
        soloist.safe("pause")


def watch_mpd(soloist):
    """mpd started: Spotify pauses."""
    while True:
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(mpd_socket())
                f = s.makefile("rwb")
                f.readline()
                last = None
                while True:
                    f.write(b"status\n"); f.flush()
                    state = ""
                    while True:
                        line = f.readline().decode().rstrip("\n")
                        if not line or line == "OK" or line.startswith("ACK"):
                            break
                        if line.startswith("state: "):
                            state = line[7:]
                    mpd_changed(soloist, last, state)
                    last = state
                    f.write(b"idle player\n"); f.flush()
                    while True:
                        line = f.readline().decode().rstrip("\n")
                        if not line:
                            raise OSError("mpd closed the connection")
                        if line == "OK":
                            break
        except OSError:
            time.sleep(3)


# ---------- the Web API side ----------

class Web:
    def __init__(self):
        self.lock = threading.Lock()
        self.me = None
        self.library = None
        self.library_at = 0.0
        self.pending_login = None
        self.signing = threading.Lock()  # for pending_login, taken once
        self.artists = {}  # (id, source) -> (when, page)

    def get(self, path):
        status, data = spotify_web.call("GET", path)
        if status == 404:
            raise LookupError(f"Spotify has no {path}")
        if status >= 400:
            raise ApiError(status, data)
        return data

    def pages(self, path, limit=50, most=500):
        """Every item of a paged list, up to most, in as many pages as that
        takes (and one more): a page with nothing on it ends it, whatever
        its "next" says, and one with more than asked for is cut."""
        items = []
        url = path + ("&" if "?" in path else "?") + f"limit={limit}"
        for _ in range(-(-most // limit) + 1):
            if not url or len(items) >= most:
                break
            data = self.get(url)
            page = [i for i in (data.get("items") or []) if i]
            if not page:
                break
            items += page[:most - len(items)]
            url = data.get("next")
        return items

    def me_id(self):
        if self.me is None:
            self.me = self.get("/me")
        return self.me.get("id", "")

    def country(self):
        self.me_id()
        return self.me.get("country", "")

    def library_items(self, refresh=False):
        """Your library: liked songs, saved albums, followed artists, playlists (10 minutes)."""
        with self.lock:
            if self.library is None or refresh or time.monotonic() - self.library_at > 600:
                me = self.me_id()

                def part(name, read):
                    # Spotify is replacing these list endpoints (2026): one
                    # that goes leaves its part empty, not the whole library.
                    try:
                        return read()
                    except (ApiError, LookupError) as e:
                        log(f"your Spotify {name}: {e}")
                        return []
                self.library = {
                    "songs": part("liked songs", lambda: [dict(song(i["track"], "library"), added=i.get("added_at"))
                                                          for i in self.pages("/me/tracks", most=1000) if i.get("track")]),
                    "albums": part("albums", lambda: [dict(album_obj(i["album"], "library"), added=i.get("added_at"))
                                                      for i in self.pages("/me/albums", most=500) if i.get("album")]),
                    "artists": part("artists", lambda: [artist_obj(a, "library") for a in self.followed_artists()]),
                    "playlists": part("playlists", lambda: [playlist_obj(p, me) for p in self.pages("/me/playlists", most=200)]),
                }
                self.library_at = time.monotonic()
            return self.library

    def followed_artists(self, most=500):
        """As pages() does it: ten pages of 50 (and one more), an empty one the end."""
        items, url = [], "/me/following?type=artist&limit=50"
        for _ in range(-(-most // 50) + 1):
            if not url or len(items) >= most:
                break
            data = self.get(url).get("artists") or {}
            page = [a for a in (data.get("items") or []) if a]
            if not page:
                break
            items += page[:most - len(items)]
            url = data.get("next")
        return items

    def search(self, query, scope, limit):
        out = {}
        if scope in ("all", "library"):
            q = fold(query)
            lib = self.library_items()
            def hits(items, *keys):
                found = [i for i in items if any(q in fold(i.get(k)) for k in keys)]
                found.sort(key=lambda i: (not fold(i.get(keys[0])).startswith(q), fold(i.get(keys[0]))))
                return found[:limit]
            out["library"] = {"songs": hits(lib["songs"], "title", "artist", "album"),
                              "albums": hits(lib["albums"], "title", "artist"),
                              "artists": hits(lib["artists"], "name"),
                              "playlists": hits(lib["playlists"], "name")}
        if scope in ("all", "catalog"):
            try:
                n = max(1, min(int(limit), 10))
                data = self.get("/search?" + urllib.parse.urlencode(
                    {"q": query, "type": "track,album,artist,playlist", "limit": n, "market": "from_token"}))
                me = self.me_id()

                def found(kind):
                    return [i for i in ((data.get(kind) or {}).get("items") or [])[:n] if i]
                out["catalog"] = {
                    "songs": [song(t) for t in found("tracks")],
                    "albums": [album_obj(a) for a in found("albums")],
                    "artists": [artist_obj(a) for a in found("artists")],
                    "playlists": [playlist_obj(p, me) for p in found("playlists")]}
            except (ApiError, spotify_web.ApiError, LookupError) as e:
                out["catalog"] = {"songs": [], "albums": [], "artists": [], "playlists": []}
                out["catalogError"] = str(e)
        return out

    def album(self, aid, source="catalog", library=False):
        """An album and its songs: at most ALBUM_TRACKS, in ALBUM_PAGES pages
        (Spotify's are 50 songs), an empty page the end."""
        data = self.get(f"/albums/{aid}?market=from_token")
        page = data.get("tracks") or {}
        tracks = []
        for _ in range(ALBUM_PAGES):
            items = [t for t in (page.get("items") or []) if t]
            tracks += [song(t, source, album=data) for t in items[:ALBUM_TRACKS - len(tracks)]]
            nxt = page.get("next")
            if not items or not nxt or len(tracks) >= ALBUM_TRACKS:
                break
            page = self.get(nxt)
        out = {"album": album_obj(data, source), "tracks": tracks}
        if library:
            # For the album view: the saved album, and the liked songs.
            pairs = [(out["album"], "spotify:album:" + aid)] + [(t, "spotify:track:" + t["id"]) for t in tracks]
            known = self.in_library([uri for _, uri in pairs])
            for obj, uri in pairs:
                if uri in known:
                    obj["inLibrary"] = known[uri]
        return out

    def in_library(self, uris):
        """{uri: in your library} for these URIs, 40 a call; what Spotify
        doesn't answer is left out."""
        out = {}
        for i in range(0, len(uris), 40):
            part = uris[i:i + 40]
            status, data = spotify_web.call("GET", "/me/library/contains?" + urllib.parse.urlencode({"uris": ",".join(part)}))
            if status == 200 and isinstance(data, list) and len(data) == len(part):
                out.update(zip(part, map(bool, data)))
        return out

    def artist(self, aid, source="catalog"):
        # Kept 10 minutes: a page costs Spotify up to 13 requests, and the
        # panel's previews come back to the same artists.
        kept = self.artists.get((aid, source))
        if kept and time.monotonic() - kept[0] < 600:
            return kept[1]
        artist = self.get(f"/artists/{aid}")
        # An artist's albums come 10 at a time now (larger pages answer 400).
        albums = self.pages(f"/artists/{aid}/albums?include_groups=album,single,compilation&market=from_token", limit=10, most=100)
        seen, own = set(), []
        for a in albums:
            key = (fold(a.get("name")), a.get("album_type"))
            if key not in seen:
                seen.add(key)
                own.append(album_obj(a))
        appears = self.pages(f"/artists/{aid}/albums?include_groups=appears_on&market=from_token", limit=10, most=10)
        # Spotify took away artist top tracks (2026): a search by artist stands in.
        found = self.get("/search?" + urllib.parse.urlencode(
            {"q": f'artist:"{artist.get("name", "")}"', "type": "track", "limit": 10, "market": "from_token"}))
        top = [song(t) for t in ((found.get("tracks") or {}).get("items") or [])[:10]
               if t and any(a.get("id") == aid for a in (t.get("artists") or [])[:LIST_MOST])]
        page = {"artist": artist_obj(artist, source), "albums": own,
                "appearsOn": [album_obj(a) for a in appears], "topSongs": top}
        if len(self.artists) >= 100:
            oldest = min(list(self.artists.items()), key=lambda kv: kv[1][0])[0]
            self.artists.pop(oldest, None)
        self.artists[(aid, source)] = (time.monotonic(), page)
        return page

    def playlist(self, pid):
        data = self.get(f"/playlists/{pid}?market=from_token")
        obj = playlist_obj(data, self.me_id())
        if "items" not in data or not isinstance(data.get("items"), dict) or not data["items"].get("href"):
            # Spotify lists the songs of your own (or collaborative) playlists only.
            return {"playlist": obj, "tracks": [], "note": "Spotify lists the songs of your own playlists only. It can still play this one."}
        tracks = []
        for entry in self.pages(f"/playlists/{pid}/items?market=from_token", most=1000):
            t = entry.get("item") or entry.get("track")
            if t and t.get("type") == "track" and t.get("id"):
                tracks.append(song(t))
        return {"playlist": obj, "tracks": tracks}

    def expand(self, items, soloist):
        """Items to track URIs, as the bridge expands them to songs."""
        uris = []
        for item in items:
            kind, iid = item.get("kind"), item.get("id", "")
            if kind == "song":
                uris.append("spotify:track:" + iid)
            elif kind == "album":
                uris += ["spotify:track:" + t["id"] for t in self.album(iid)["tracks"] if t.get("playable", True)]
            elif kind == "playlist":
                uris += ["spotify:track:" + t["id"] for t in self.playlist(iid)["tracks"]]
            elif kind == "artist":
                uris += ["spotify:track:" + t["id"] for t in self.artist(iid)["topSongs"]]
            elif kind == "queue":
                uris += ["spotify:track:" + s["id"] for s in soloist.status_json()["queue"]]
            else:
                raise ValueError(f"can't play a {kind}")
        return uris

    def info(self, source, kind, iid):
        if kind == "song":
            data = self.get(f"/tracks/{iid}?market=from_token")
            item, uri = song(data, source), "spotify:track:" + iid
        elif kind == "album":
            data = self.get(f"/albums/{iid}?market=from_token")
            item, uri = album_obj(data, source), "spotify:album:" + iid
        else:
            raise ValueError("kind is song or album.")
        out = {"item": item, "catalog": clean({"id": iid, "url": (data.get("external_urls") or {}).get("spotify")})}
        status, contains = spotify_web.call("GET", "/me/library/contains?" + urllib.parse.urlencode({"uris": uri}))
        if status == 200 and isinstance(contains, list) and contains:
            out["inLibrary"] = bool(contains[0])
        if out.get("inLibrary"):
            lib = self.library_items()
            mine = next((x for x in lib["songs" if kind == "song" else "albums"] if x["id"] == iid), None)
            out["library"] = clean({"id": iid, "added": (mine or {}).get("added")})
        return out


class ApiError(Exception):
    def __init__(self, status, data):
        message = ((data or {}).get("error") or {}).get("message") if isinstance(data, dict) else None
        super().__init__(f"Spotify said {status}" + (f": {message}" if message else ""))
        self.status = status


def device_id():
    try:
        return (SOLOIST_DATA / ".device_id").read_text().strip()
    except OSError:
        return ""


# ---------- the HTTP API ----------

# Only the account running this service. Every account here can reach
# 127.0.0.1, so a header alone (below) keeps out web pages but not another
# account's programs: the kernel's socket table says who owns the other end.
ME = os.getuid()
_refused_logged = 0.0


def proc_address(ip, port):
    """An address as /proc/net/tcp and tcp6 show it: each 32-bit word of the
    address in hex, in this machine's byte order, then the port."""
    raw = socket.inet_pton(socket.AF_INET6 if ":" in ip else socket.AF_INET, ip)
    return "".join("%08X" % w for w in struct.unpack("=%dI" % (len(raw) // 4), raw)) + ":%04X" % port


def socket_owners(peer, ours, queued=False):
    """The accounts owning the far end of a loopback connection (peer, ours:
    (address, port) as seen here), from /proc/net/tcp and tcp6: [] when it has
    closed (the table lists a closed socket with no inode, and a TIME_WAIT one
    as uid 0: no owner left to check). queued: a connection we made, whose far
    end may still wait in the listener's queue, with no inode yet but the
    listener's account: an established row counts then."""
    pairs = [(peer[0], ours[0])]
    if ":" not in peer[0]:  # an IPv6 socket connected to 127.0.0.1
        pairs.append(("::ffff:" + peer[0], "::ffff:" + ours[0]))
    wanted = {(proc_address(a, peer[1]), proc_address(b, ours[1])) for a, b in pairs}
    owners = []
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) > 9 and (f[1], f[2]) in wanted and (f[9] != "0" or (queued and f[3] == "01")):
                owners.append(int(f[7]))
    return owners


def soloist_not_ours(sock):
    """Why omarock-spotify won't talk to what answered on Soloist's control
    port, or None: another account can bind 127.0.0.1:8731 while Soloist is
    down, and would get its commands and choose its answers. The far end of
    this very connection, before anything is sent."""
    global _soloist_refused_logged
    try:
        owners = socket_owners(sock.getpeername()[:2], sock.getsockname()[:2], queued=True)
    except OSError:
        owners = []
    if owners and all(uid == ME for uid in owners):
        return None
    if time.monotonic() - _soloist_refused_logged > 60:
        _soloist_refused_logged = time.monotonic()
        log("didn't use Soloist's control port: " + (f"another account (uid {owners[0]}) holds it" if owners
                                                    else "its owner couldn't be found"))
    return "Soloist's control port is held by another account"


_soloist_refused_logged = 0.0


def from_another_account(sock):
    """Why a connection is refused, or None: it has to be this account's."""
    global _refused_logged
    try:
        owners = socket_owners(sock.getpeername()[:2], sock.getsockname()[:2])
    except OSError:
        owners = []
    if owners and all(uid == ME for uid in owners):
        return None
    if time.monotonic() - _refused_logged > 60:
        _refused_logged = time.monotonic()
        log("refused a connection " + (f"from another account (uid {owners[0]})" if owners
                                       else "that closed before its owner could be checked"))
    return "Only the account running omarock-spotify can use it."


# Connections at once, all this account's (another's is closed as it's
# accepted: Server.verify_request); each has HEAD_WITHIN to send its request,
# and the socket's timeout bounds each read and write after that.
MAX_CONNECTIONS = 64
HEAD_WITHIN = 10.0


def canned(code, why):
    body = json.dumps({"error": why}).encode()
    return (b"HTTP/1.1 %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
            % (code.encode(), len(body)) + body)


BUSY = canned("503 Service Unavailable", "Too many connections at once.")


def answer(request, reply):
    """A short reply to a new connection, never waiting on it (its buffer is empty)."""
    try:
        request.send(reply, socket.MSG_DONTWAIT)
    except OSError:
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, handler):
        super().__init__(address, handler)
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)

    # Who's connecting is looked at as the connection is accepted, before a
    # thread is started for it or a byte of it is read (socketserver asks this
    # first): another account's is answered 403 and closed at once, so however
    # many it opens, none is kept.
    def verify_request(self, request, client_address):
        why = from_another_account(request)
        if why is None:
            return True
        answer(request, canned("403 Forbidden", why))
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


class Handler(BaseHTTPRequestHandler):
    # The request has this long (the socket's timeout, set as it's handled).
    timeout = HEAD_WITHIN

    def log_message(self, *args): pass

    def reply(self, code, data, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        if len(body) > ANSWER_MAX:
            code, kind = 502, "application/json"
            body = json.dumps({"error": "Spotify's answer was too big to pass on"}).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try: self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError): pass

    def do_GET(self): self.handle_any("GET")
    def do_POST(self): self.handle_any("POST")

    # Only omarock's own clients, never a web page (another account's are
    # refused as they're accepted). A page can't send a
    # header of its own here without asking first (CORS), which this never
    # allows, and a page that points a name of its own at 127.0.0.1 (DNS
    # rebinding) arrives with that name as its Host. The sign-in comes back
    # through the browser, so /callback needs only the right Host.
    def refused(self, path):
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return "Not this address."
        if path != "/callback" and self.headers.get("X-Omarock") != "1":
            return "Only omarock asks here (X-Omarock: 1)."
        kind = self.headers.get("Content-Type", "").split(";")[0].strip()
        if int(self.headers.get("Content-Length") or 0) and kind != "application/json":
            return "The body has to be JSON (Content-Type: application/json)."
        return None

    def handle_any(self, method):
        url = urllib.parse.urlparse(self.path)
        why = self.refused(url.path)
        if why:
            return self.reply(403, {"error": why})
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        # The Top 100's searches can wait for what you're looking at.
        spotify_web.turns.background = query.get("background") == "1"
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            return self.reply(400, {"error": "The body isn't JSON."})
        if url.path == "/callback":
            return self.callback(query)
        parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
        if parts[:1] != ["v1"]:
            return self.reply(404, {"error": "No such endpoint."})
        try:
            return self.reply(200, self.route(method, parts[1:], query, body))
        except spotify_web.NotSignedIn as e:
            return self.reply(409, {"error": f"Spotify sign-in needed ({e}). Sign in again: omarock-sp login"})
        except LookupError as e:
            return self.reply(404, {"error": str(e)})
        except ValueError as e:
            return self.reply(400, {"error": str(e)})
        except RuntimeError as e:
            return self.reply(409, {"error": str(e)})
        except (ApiError, spotify_web.ApiError) as e:
            return self.reply(502, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            log(f"{method} {url.path}: {e!r}")
            return self.reply(500, {"error": f"omarock-spotify failed: {e}"})

    def callback(self, query):
        # The sign-in begun here, used once, within LOGIN_FOR; and one begun
        # before Sign out saves nothing (finish_login).
        with WEB.signing:
            pending = WEB.pending_login
            ok = bool(pending and query.get("state") == pending["state"] and query.get("code"))
            if ok:
                WEB.pending_login = None
        if ok and time.monotonic() - pending.get("at", 0) > LOGIN_FOR:
            ok, query = False, {"error": "that sign-in page is too old: sign in again"}
        if ok:
            try:
                spotify_web.finish_login(query["code"], pending)
                WEB.me = None
                log("signed in to Spotify again")
                page = "<h2>omarock is signed in to Spotify.</h2><p>You can close this tab.</p>"
            except (spotify_web.NotSignedIn, spotify_web.ApiError) as e:
                ok, page = False, f"<h2>Spotify sign-in failed</h2><p>{html.escape(str(e))}</p>"
        else:
            page = f"<h2>Spotify sign-in failed: {html.escape(query.get('error', 'no sign-in was started here'))}</h2>"
        self.reply(200 if ok else 400, page.encode(), "text/html; charset=utf-8")

    def route(self, method, parts, query, body):
        path = "/".join(parts)
        if method == "GET":
            if path == "health":
                return health()
            if path == "status":
                return long_poll(query.get("since"))
            if path == "login":
                url, pending = spotify_web.authorize_url()
                with WEB.signing:
                    WEB.pending_login = pending
                return {"url": url}
            if path == "search":
                return WEB.search(query.get("q", ""), query.get("scope", "all"), int(query.get("limit", 8)))
            if path == "genres":
                return []  # Spotify took away browse categories (2026)
            if parts[:1] == ["genres"]:
                raise LookupError("Spotify has no genre charts for apps any more")
            if len(parts) == 3 and parts[0] == "albums":
                return WEB.album(parts[2], parts[1], library=True)
            if len(parts) == 3 and parts[0] == "artists":
                return WEB.artist(parts[2], parts[1])
            if len(parts) == 3 and parts[0] == "playlists":
                return WEB.playlist(parts[2])
            if path == "library/playlists":
                return sorted(WEB.library_items(refresh=True)["playlists"], key=lambda p: fold(p.get("name")))
            if len(parts) == 4 and parts[0] == "info":
                return WEB.info(parts[1], parts[2], parts[3])
        if method == "POST":
            return post(path, parts, body)
        raise LookupError("No such endpoint.")


def health():
    signed = spotify_web.signed_in_at()
    out = {"ok": True, "version": VERSION, "authorized": SOLOIST.logged_in and signed is not None,
           "current": not SOLOIST.yielded,
           "canPlayCatalog": SOLOIST.logged_in, "stream": "", "storefront": "",
           "soloist": {"connected": SOLOIST.connected, "loggedIn": SOLOIST.logged_in, "active": SOLOIST.active},
           "web": {"signedIn": signed is not None}}
    if signed:
        out["web"]["signInEndsAt"] = signed + SIGN_IN_DAYS * 86400
    try:
        out["storefront"] = WEB.country()
    except Exception:  # noqa: BLE001
        pass
    return out


def long_poll(since):
    if since is not None:
        deadline = time.monotonic() + 25
        with SOLOIST.cond:
            while str(SOLOIST.seq) == str(since) and time.monotonic() < deadline:
                SOLOIST.cond.wait(deadline - time.monotonic())
    return SOLOIST.status_json()


def settled(since, test=None, timeout=3.0):
    """The new status, once Soloist has reported the change (the bridge's
    replies are settled too)."""
    SOLOIST.wait(since, test, timeout)
    return SOLOIST.status_json()


def web_play(body):
    dev = device_id()
    if not dev:
        raise RuntimeError("Soloist has no device id yet: is omarock-soloist running?")
    status, data = spotify_web.call("PUT", "/me/player/play?" + urllib.parse.urlencode({"device_id": dev}), body)
    if status >= 400:
        raise ApiError(status, data)


def post(path, parts, body):
    seq = SOLOIST.seq
    if path == "logout":
        # The Web API's sign-in only: Soloist stays paired to the account. A
        # sign-in begun before this goes too, even one whose page is done and
        # whose tokens are on their way (spotify_web.finish_login).
        with WEB.signing:
            WEB.pending_login = None
        spotify_web.sign_out()
        with WEB.lock:
            WEB.me, WEB.library, WEB.library_at = None, None, 0.0
        return {"ok": True}
    if path == "play":
        items, mode, start = body.get("items") or [], body.get("mode", "play"), int(body.get("start", 0))
        if not items:
            raise ValueError("nothing to play")
        if mode == "play":
            if len(items) == 1 and items[0].get("kind") in ("album", "playlist"):
                kind, iid = items[0]["kind"], items[0]["id"]
                web_play({"context_uri": f"spotify:{kind}:{iid}", "offset": {"position": max(0, start)}})
            elif len(items) == 1 and items[0].get("kind") == "artist":
                web_play({"context_uri": "spotify:artist:" + items[0]["id"]})
            else:
                uris = WEB.expand(items, SOLOIST)[:500]
                if not uris:
                    raise ValueError("nothing playable")
                web_play({"uris": uris, "offset": {"position": min(max(0, start), len(uris) - 1)}})
            return settled(seq, lambda: SOLOIST.heard() == "playing", 6)
        # next and add: Spotify's queue takes songs after what's queued already.
        for uri in WEB.expand(items, SOLOIST)[:100]:
            SOLOIST.command("add_to_queue", uri=uri)
        return settled(seq)
    if path == "activate":
        # omarock switched to Spotify: mpd stops playing, and Spotify carries
        # on with what it had, if anything.
        SOLOIST.yielded = False
        SOLOIST.changed()
        pause_mpd(quiet=True)
        if SOLOIST.item and SOLOIST.heard() not in ("playing", "buffering") and body.get("resume", True):
            SOLOIST.play_here()
            return settled(seq, lambda: SOLOIST.heard() == "playing", 6)
        return SOLOIST.status_json()
    if path == "release":
        # omarock switched away: Spotify pauses and stops being the source
        # (here: another machine's Spotify plays on).
        playing = SOLOIST.heard() in ("playing", "buffering")
        if playing:
            SOLOIST.command("pause")
        SOLOIST.yielded = True
        SOLOIST.changed()
        return settled(SOLOIST.seq, lambda: SOLOIST.heard() not in ("playing", "buffering")) if playing else SOLOIST.status_json()
    if path == "pause":
        SOLOIST.refuse_elsewhere()
        SOLOIST.command("pause")
        return settled(seq, lambda: SOLOIST.heard() != "playing")
    if path == "resume":
        # Here: playing on another machine, it moves to this one.
        if SOLOIST.item:
            SOLOIST.play_here()
            return settled(seq, lambda: SOLOIST.heard() == "playing", 6)
        return SOLOIST.status_json()
    if path == "toggle":
        return post("pause" if SOLOIST.heard() == "playing" else "resume", parts, body)
    if path in ("next", "previous"):
        SOLOIST.refuse_elsewhere()
        SOLOIST.command("skip_next" if path == "next" else "skip_prev")
        return settled(seq)
    if path == "seek":
        SOLOIST.refuse_elsewhere()
        SOLOIST.command("seek", position_ms=int(float(body["position"]) * 1000))
        return settled(seq, timeout=1.5)
    if path == "queue/jump":
        # A song from the queue plays here.
        if SOLOIST.item and not SOLOIST.active:
            SOLOIST.play_here()
            SOLOIST.wait(seq, lambda: SOLOIST.active, 6)
            seq = SOLOIST.seq
        # Straight there with the Web API, not a skip a song: skip_prev
        # restarts a song a few seconds in, so stepping back landed one
        # short (Marc, 10-26), and each step showed on the bar.
        listed, current = SOLOIST.queue_list()
        index = int(body["index"])
        if not 0 <= index < len(listed):
            raise ValueError("no song at that place in the queue")
        uris = [uri for uri, _ in listed]
        if SOLOIST.item and index == current:
            # The song playing: from its start.
            SOLOIST.command("seek", position_ms=0)
            return settled(seq, timeout=1.5)
        context, played = SOLOIST.context_uri(), False
        if context.startswith(("spotify:album:", "spotify:playlist:")):
            try:
                web_play({"context_uri": context, "offset": {"uri": uris[index]}})
                played = True
            except ApiError as e:
                log(f"queue jump: {uris[index]} isn't in {context} ({e}): playing the queue's songs instead")
        if not played:
            # Not from an album or playlist, or queued by hand: the queue as
            # omarock lists it, from there.
            web_play({"uris": uris[:500], "offset": {"position": index}})
        return settled(seq, lambda: (SOLOIST.item or {}).get("uri") == uris[index], 6)
    if path == "queue/remove":
        raise RuntimeError("Spotify can't take songs out of its queue")
    if path == "volume":
        if BUS_CONF.exists():
            raise RuntimeError("omarock's sound output sets the volume, not Spotify")
        SOLOIST.command("set_volume", volume=max(0, min(100, int(round(float(body["volume"]))))))
        return settled(seq, timeout=0.5)
    if path == "shuffle":
        SOLOIST.command("set_shuffle", enabled=bool(body.get("on")))
        return settled(seq)
    if path == "repeat":
        mode = body.get("mode", "off")
        SOLOIST.command("set_repeat_track", enabled=mode == "one")
        SOLOIST.command("set_repeat_context", enabled=mode == "all")
        return settled(seq)
    if path == "library/playlists":
        status, data = spotify_web.call("POST", "/me/playlists", {"name": body["name"], "public": False})
        if status >= 400:
            raise ApiError(status, data)
        uris = WEB.expand(body.get("items") or [], SOLOIST)
        add_to_playlist(data["id"], uris)
        WEB.library_items(refresh=True)
        return playlist_obj(dict(data, items={"total": len(uris)}), WEB.me_id())
    if len(parts) == 4 and parts[:2] == ["library", "playlists"] and parts[3] == "tracks":
        uris = WEB.expand(body.get("items") or [], SOLOIST)
        add_to_playlist(parts[2], uris)
        WEB.library_items(refresh=True)
        return next((p for p in WEB.library["playlists"] if p["id"] == parts[2]), {"kind": "playlist", "id": parts[2]})
    if path in ("library/add", "library/remove"):
        # Spotify's one library endpoint (2026) takes up to 40 URIs at a time.
        uris = library_uris(body.get("items") or [])
        for i in range(0, len(uris), 40):
            status, data = spotify_web.call("PUT" if path == "library/add" else "DELETE",
                                            "/me/library?" + urllib.parse.urlencode({"uris": ",".join(uris[i:i + 40])}))
            if status >= 400:
                raise ApiError(status, data)
        with WEB.lock:
            WEB.library = None  # read again when next asked
        return {"ok": True}
    raise LookupError("No such endpoint.")


def library_uris(items):
    """Songs and albums as the URIs Spotify's library takes."""
    if not items:
        raise ValueError("nothing to add")
    kinds = {"song": "track", "album": "album"}
    if any(item.get("kind") not in kinds for item in items):
        raise ValueError("Spotify's library takes songs and albums.")
    return [f"spotify:{kinds[item['kind']]}:{item['id']}" for item in items]


def add_to_playlist(pid, uris):
    for i in range(0, len(uris), 100):
        status, data = spotify_web.call("POST", f"/playlists/{pid}/items", {"uris": uris[i:i + 100]})
        if status >= 400:
            raise ApiError(status, data)


SOLOIST = Soloist()
WEB = Web()


def main():
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8730
    SOLOIST.on_playing = pause_mpd
    threading.Thread(target=SOLOIST.run, daemon=True).start()
    threading.Thread(target=SOLOIST.enrich_forever, daemon=True).start()
    threading.Thread(target=watch_mpd, args=(SOLOIST,), daemon=True).start()
    try:
        import spotify_mpris
        spotify_mpris.start(SOLOIST, log)
    except Exception as e:  # noqa: BLE001 (the API works without the media keys)
        log(f"no MPRIS, so no media keys: {e}")
    server = Server(("127.0.0.1", port), Handler)
    log(f"listening on 127.0.0.1:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
