#!/usr/bin/python3
"""A fake omarock bridge (apple-bridge/API.md), for testing the panel's Apple Music
mode away from the Mac.

Serves a small made-up catalog and library over HTTP on 127.0.0.1, with the
bridge's JSON shapes, a long-polled status, a player that keeps time, and
artwork PNGs it draws itself. Every request is logged (method, path, body) so
the tests can check what the panel asked for. Nothing here makes a sound.

    fake_bridge.py <port-file> <token> <request-log> [--spotify <mpd-socket>]

--spotify makes it omarock-spotify (spotify/omarock-spotify.py) instead: no
token, no genres, a queue that songs can't be taken out of, catalog playlists
whose songs aren't listed, and "current" in the status. Like the real service,
it watches the (fake) mpd: Spotify starting to play stops or pauses mpd and
makes Spotify current; mpd starting to play pauses Spotify and makes it not
current; /v1/activate and /v1/release are omarock switching to and from it.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
import os
from pathlib import Path
import random
import socket
import sys
import tempfile
import threading
import time
import unicodedata
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_mpd import png  # noqa: E402
from hostile import Hostile  # noqa: E402

PORT = 0


def art(color):
    return {"url": f"http://127.0.0.1:{PORT}/v1/artwork/{color}/{{w}}x{{h}}bb.png", "width": 1200, "height": 1200,
            "bgColor": color, "textColor": "f2f2f2"}


def fold(text):
    text = unicodedata.normalize("NFD", str(text).lower())
    return "".join(c for c in text if not unicodedata.combining(c))


ARTISTS = [
    {"kind": "artist", "id": "c-ar-1", "source": "catalog", "name": "Hüsker Dü", "genres": ["Punk"],
     "editorialNotes": "Minneapolis trio."},
    {"kind": "artist", "id": "c-ar-2", "source": "catalog", "name": "Bob Mould", "genres": ["Alternative"]},
    # What the fake SiriusXM plays on 80s on 8, to look up.
    {"kind": "artist", "id": "c-ar-3", "source": "catalog", "name": "REO Speedwagon", "genres": ["Rock"]},
]
ALBUMS = {
    # id: (title, artist id, artist, year, color, extra, [(title, seconds, disc)])
    "c-al-1": ("Zen Arcade", "c-ar-1", "Hüsker Dü", 1984, "8a3324", {"recordLabel": "SST Records"},
               [("Something I Learned Today", 124, 1), ("Broken Home, Broken Heart", 121, 1),
                ("Chartered Trips", 213, 2), ("Turn On the News", 263, 2)]),
    "c-al-2": ("New Day Rising", "c-ar-1", "Hüsker Dü", 1985, "c9a227", {"recordLabel": "SST Records"},
               [("New Day Rising", 151, 1), ("Girl Who Lives on Heaven Hill", 188, 1), ("Celebrated Summer", 244, 1)]),
    "c-al-3": ("Workbook", "c-ar-2", "Bob Mould", 1989, "3a6ea5", {"recordLabel": "Virgin"},
               [("Sunspots", 140, 1), ("See a Little Light", 197, 1)]),
    "c-al-4": ("Makes No Sense at All", "c-ar-1", "Hüsker Dü", 1985, "5a8a3c", {"isSingle": True},
               [("Makes No Sense at All", 165, 1)]),
    "c-al-5": ("Hi Infidelity", "c-ar-3", "REO Speedwagon", 1980, "b03030", {"recordLabel": "Epic"},
               [("Keep On Loving You", 200, 1), ("Take It On The Run", 239, 1)]),
}


def make_catalog():
    songs, albums = {}, {}
    n = 0
    for album_id, (title, artist_id, artist, year, color, extra, tracks) in ALBUMS.items():
        album = {"kind": "album", "id": album_id, "source": "catalog", "catalogId": album_id, "title": title,
                 "artist": artist, "artistId": artist_id, "genres": ["Punk"], "year": year,
                 "releaseDate": f"{year}-07-01", "trackCount": len(tracks), "isCompilation": False,
                 "isSingle": False, "explicit": False, "audioTraits": ["lossless"], "artwork": art(color),
                 "editorialNotes": f"{title}, from {year}.", "copyright": f"℗ {year}", "tracks": []}
        album.update(extra)
        number = {}
        for name, seconds, disc in tracks:
            n += 1
            number[disc] = number.get(disc, 0) + 1
            song = {"kind": "song", "id": f"c-so-{n}", "source": "catalog", "catalogId": f"c-so-{n}", "title": name,
                    "artist": artist, "album": title, "albumId": album_id, "artistId": artist_id, "genres": ["Punk"],
                    "year": year, "releaseDate": album["releaseDate"], "duration": float(seconds),
                    "trackNumber": number[disc], "discNumber": disc, "explicit": name == "Turn On the News",
                    "audioTraits": ["lossless"], "artwork": art(color), "playable": True}
            songs[song["id"]] = song
            album["tracks"].append(song["id"])
        albums[album_id] = album
    return songs, albums


def make_library_genres(songs, catalog_albums):
    """The library's genres (API.md, "Your library's genres"): albums, by
    artist then year, each with its genre. Workbook, New Day Rising and Hi
    Infidelity are copies of catalog albums; Copper Blue (1992) and a
    compilation are on this Mac only."""
    only = {}

    def mine(sid, title, artist, album, album_id, artist_id, year, seconds, number):
        only[sid] = {"kind": "song", "id": sid, "source": "library", "title": title, "artist": artist, "album": album,
                     "albumId": album_id, "artistId": artist_id, "genres": [], "year": year, "duration": float(seconds),
                     "trackNumber": number, "discNumber": 1, "artwork": art("4a4a8a"), "playable": True}
        return only[sid]

    def copy(cid, aid, artist_id, genre):
        album = dict(public(catalog_albums[cid]), id=aid, source="library", catalogId=cid, artistId=artist_id)
        tracks = [dict(songs[s], id="l-" + s, source="library", genres=[genre]) for s in catalog_albums[cid]["tracks"]]
        return dict(album, genres=[genre], _genre=genre, _songs=tracks)

    sugar = [mine("l-so-1", "The Act We Act", "Sugar", "Copper Blue", "l-al-6", "l-ar-3", 1992, 230, 1),
             mine("l-so-2", "A Good Idea", "Sugar", "Copper Blue", "l-al-6", "l-ar-3", 1992, 225, 2)]
    dial = [mine("l-so-3", "Kiss Me on the Bus", "The Replacements", "Left of the Dial", "l-al-7", "", 1987, 168, 1),
            mine("l-so-4", "Pretty in Pink", "The Psychedelic Furs", "Left of the Dial", "l-al-7", "", 1987, 239, 2)]
    albums = [
        copy("c-al-3", "l-al-3", "l-ar-2", "Alternative & Punk"),
        copy("c-al-1", "l-al-1", "l-ar-1", "Alternative & Punk"),
        copy("c-al-2", "l-al-2", "l-ar-1", "Punk"),
        {"kind": "album", "id": "l-al-6", "source": "library", "title": "Copper Blue", "artist": "Sugar",
         "artistId": "l-ar-3", "genres": ["Alternative & Punk"], "year": 1992, "trackCount": 2, "isCompilation": False,
         "artwork": art("4a4a8a"), "_genre": "Alternative & Punk", "_songs": sugar},
        copy("c-al-5", "l-al-5", "l-ar-4", "Rock"),
        {"kind": "album", "id": "l-al-7", "source": "library", "title": "Left of the Dial", "artist": "Various Artists",
         "genres": ["Alternative & Punk"], "year": 1987, "trackCount": 2, "isCompilation": True,
         "artwork": art("8a4a4a"), "_genre": "Alternative & Punk", "_songs": dial},
    ]
    artists = {"l-ar-2": "Bob Mould", "l-ar-3": "Sugar", "l-ar-4": "REO Speedwagon"}
    return albums, only, artists


# Built in main, once the port (in the artwork URLs) is known.
SONGS, CATALOG_ALBUMS = {}, {}
GENRE_ALBUMS, LIBRARY_ONLY, GENRE_ARTISTS = [], {}, {}
GENRES = [{"id": "20", "name": "Alternative"}, {"id": "21", "name": "Rock"}, {"id": "14", "name": "Pop"},
          {"id": "1006", "name": "Punk"}]


class NoEndpoint(Exception):
    """A route this bridge doesn't have (an older bridge's 404)."""


class Refused(Exception):
    """Something the service can't do (a 409), like Spotify removing from its queue."""


class Dropped(Exception):
    """Out of reach (POST /v1/fake/offline): the connection closes unanswered."""


class TimedOut(Exception):
    """The bridge's own 20 s limit: it stops, touching nothing, and says so (a 504)."""


def public(album):
    return {k: v for k, v in album.items() if k != "tracks" and not k.startswith("_")}


class Bridge:
    def __init__(self, log, mpd_socket=None):
        self.log = log
        # As omarock-spotify, with the fake mpd's socket.
        self.spotify = mpd_socket is not None
        self.mpd_socket = mpd_socket
        self.current = False
        self.lock = threading.Condition()
        self.seq = 1
        self.queue = [SONGS[i] for i in CATALOG_ALBUMS["c-al-2"]["tracks"]]
        self.index = 0
        self.state = "paused"
        self.base, self.started = 30.0, time.monotonic()
        self.shuffle, self.repeat = False, "off"
        # GET /v1/info, which older bridges lack (POST /v1/fake/info turns it on).
        self.info_route = False
        # The status's songs without albumId, artistId and inLibrary, and an
        # album's songs without inLibrary, as an older bridge sends them
        # (POST /v1/fake/bare).
        self.bare = False
        # The status's song from the library, but only on a playlist added to
        # it, as bridge 0.4.2 tells it: its artist id doesn't open on the
        # library's artist route (MusicKit doesn't list its album; bridges
        # before 0.4.2), and /v1/info says it isn't in the library until its
        # catalog copy is added (POST /v1/fake/orphan).
        self.orphan = False
        # Play answering 3 s late (POST /v1/fake/slow).
        self.slow = False
        # A play (not an add) failing as the real bridge's does when Apple
        # takes longer than its 20 s limit: a 504, the queue untouched
        # (POST /v1/fake/playfails).
        self.playfails = False
        # Albums and artists answering 1 s late, as a Spotify artist page
        # does (up to 13 Web API requests; POST /v1/fake/slowpages).
        self.slowpages = False
        # Searches answering late: POST /v1/fake/slowsearch {on, seconds}
        # (0.5 s if not said).
        self.slowsearch = 0
        # The machine it plays for (X-Omarock-Client), as the bridge 0.5 and
        # omarock-spotify 0.2.3 tell it: to another, while playing, the
        # status says where (and Spotify's says paused), and pause, skip and
        # seek are refused; Play moves it. POST /v1/fake/elsewhere {name}:
        # another machine pressed Play.
        self.owner, self.away = "", False
        self.refused = 0
        # POST /v1/library/add, which older bridges lack (POST /v1/fake/library
        # takes it away); what it added, and what Spotify's remove took out.
        self.library_route = True
        self.saved, self.unsaved = set(), set()
        # The library's genres in search and GET /v1/genres/library/…, which
        # older bridges lack (POST /v1/fake/genres {on} switches them).
        self.genres_route = not self.spotify
        # Bridge 0.7.0's stream, whose silence a stock libFLAC keeps up with:
        # health's minBitrate (POST /v1/fake/minbitrate {on} switches it, for
        # an older bridge).
        self.min_bitrate = True
        # health's streamDelay: how long the Mac holds the sound before
        # Icecast. 0 here, so the panel shows the status as it comes; POST
        # /v1/fake/streamdelay {seconds} sets it, {seconds: null} leaves it
        # out (as bridge 0.7.0 does).
        self.stream_delay = 0.0
        # Bridge 0.9.0's stream: its address has a secret from the token,
        # http://HOST:PORT/omarock-SECRET.ogg (HOST as the request named it),
        # and health gives it only with the token. Off, the stream is
        # /omarock.ogg for anyone, as before 0.9.0 (POST /v1/fake/secretstream
        # {on} switches it).
        self.secret_stream = False
        # health's "icecast" (from bridge 0.12.0): left out unless POST
        # /v1/fake/icecast {state} sets it ("taken", "exposed"; null leaves it out).
        self.icecast = None
        # health's version: the bridge this checkout comes with, as a bridge
        # that's up to date would say (POST /v1/fake/version {version} sets
        # another).
        try:
            shipped = (Path(__file__).resolve().parents[2] / "apple-bridge/app/project.yml").read_text()
            self.version = next(l.split(":", 1)[1].strip().strip('"') for l in shipped.splitlines()
                                if l.strip().startswith("MARKETING_VERSION:"))
        except (OSError, StopIteration):
            self.version = "0.16.0"
        # Bridge 0.10.0's pairing (API.md, "Pairing"): health's "pairing", and
        # a code that POST /v1/pair trades for the token. POST /v1/fake/pair
        # {code, tries, seconds} opens one as the Mac's installer would ({code:
        # null} closes it); POST /v1/fake/pairing {on} switches pairing, off as
        # before 0.10.0. The pairing/open|close routes work too, from anywhere.
        self.pairing = not self.spotify
        self.pair = None
        self.pair_closed = None
        # omarock-spotify 0.3 without omarock's sound output: Soloist's own
        # volume, in the status and set by POST /v1/volume (POST
        # /v1/fake/volume {on} switches it; off, as with the bus). Its
        # {delay} makes each POST /v1/volume answer that many seconds late.
        self.volume = None
        self.volume_delay = 0.0
        # omarock-spotify's Web API sign-in: POST /v1/logout forgets it, POST
        # /v1/fake/signin {on} sets it (no browser here).
        self.signed_in = True
        # Bridge 0.11.0's status audioVariant: what the Mac's player says it's
        # playing, null for plain AAC (POST /v1/fake/variant {value} sets it).
        self.audio_variant = None
        # Out of reach: POST /v1/fake/offline {closed, hang} (seconds). For
        # `closed`, every request (a long poll waiting too) closes unanswered,
        # as a refused or reset connection does; then for `hang`, a request
        # waits until it's over and is answered then, as one sent into a
        # network that drops packets is once the network is back.
        self.closed_until = self.offline_until = 0.0
        # Answers a hostile server could give (hostile.py): POST /v1/fake/hostile.
        self.hostile = Hostile()
        # The library: a copy of Zen Arcade, and two playlists of songs.
        zen = dict(public(CATALOG_ALBUMS["c-al-1"]), id="l-al-1", source="library", catalogId="c-al-1")
        self.library_albums = [zen]
        # Its artist, as the library has it (Apple Music; Spotify's are followed artists).
        self.library_artists = [] if self.spotify else [
            {"kind": "artist", "id": "l-ar-1", "source": "library", "name": "Hüsker Dü"}]
        self.playlists = {
            "p-1": {"kind": "playlist", "id": "p-1", "source": "library", "name": "PunkRock", "curator": "You",
                    "canEdit": True, "lastModified": "2026-10-19T15:00:00Z", "artwork": art("aa2222"),
                    "songs": ["c-so-1", "c-so-5"]},
            "p-2": {"kind": "playlist", "id": "p-2", "source": "library", "name": "Road Songs", "curator": "You",
                    "canEdit": True, "lastModified": "2026-10-18T09:00:00Z", "songs": ["c-so-9"]},
        }
        if not self.spotify:
            # Music's own: Favorite Songs, and the smart playlist Recently
            # Added, which the panel's own Recently Added stands in for.
            self.playlists["p-fav"] = {"kind": "playlist", "id": "p-fav", "source": "library", "name": "Favorite Songs",
                                       "canEdit": False, "songs": ["c-so-5", "c-so-8"]}
            self.playlists["p-new"] = {"kind": "playlist", "id": "p-new", "source": "library", "name": "Recently Added",
                                       "canEdit": False, "songs": ["c-so-8", "c-so-1"]}
        self.catalog_playlists = {
            "c-pl-1": {"kind": "playlist", "id": "c-pl-1", "source": "catalog", "name": "Punk Essentials",
                       "curator": "Apple Music Punk", "description": "The canon.", "artwork": art("222222"),
                       "songs": ["c-so-1", "c-so-5", "c-so-8"]},
        }

    def owns(self, kind, cid):
        """Whether the library has it: Zen Arcade, and whatever was added;
        not the orphan song playing until it's added."""
        if (kind, cid) in self.unsaved: return False
        if (kind, cid) in self.saved: return True
        if self.orphan and kind == "song" and self.queue and cid == self.queue[self.index]["catalogId"]: return False
        zen = CATALOG_ALBUMS["c-al-1"]
        return cid in zen["tracks"] if kind == "song" else cid == "c-al-1"

    # Pairing (API.md): a code open for so many seconds and tries.
    def open_pair(self, code, tries, seconds):
        with self.lock:
            if code is None:
                if self.pair: self.pair, self.pair_closed = None, {"closed": "cancelled"}
                return
            self.pair = {"code": str(code), "tries": int(tries), "until": time.monotonic() + float(seconds)}
            self.pair_closed = None

    def pair_state(self):
        if self.pair and time.monotonic() >= self.pair["until"]:
            self.pair, self.pair_closed = None, {"closed": "expired"}
        if self.pair:
            return {"open": True, "expiresIn": int(self.pair["until"] - time.monotonic()), "triesLeft": self.pair["tries"]}
        return dict({"open": False}, **(self.pair_closed or {}))

    def claim(self, code, client, token):
        if not self.pairing:
            return 404, {"error": "No such endpoint."}
        digits = "".join(c for c in code if c.isdigit()) if isinstance(code, str) else ""
        if len(digits) != 6 or any(not (c.isdigit() or c in " -") for c in code):
            return 400, {"error": "A pairing code is 6 digits."}
        with self.lock:
            if not self.pair_state()["open"]:
                return 409, {"error": "No pairing code is open on the Mac: run ./install pair there."}
            if not hmac.compare_digest(digits, self.pair["code"]):
                self.pair["tries"] -= 1
                left = self.pair["tries"]
                if left <= 0:
                    self.pair, self.pair_closed = None, {"closed": "tries"}
                    return 403, {"error": "That isn't the code the Mac shows, and that was the last try: run ./install pair on the Mac for a new one.",
                                 "triesLeft": 0}
                return 403, {"error": "That isn't the code the Mac shows.", "triesLeft": left}
            self.pair = None
            self.pair_closed = {"closed": "paired", "client": client} if client else {"closed": "paired"}
            return 200, {"token": token or "fake-bridge-token"}

    def changed(self):
        self.seq += 1
        self.lock.notify_all()
        # Spotify started playing: it's the source, and mpd stops.
        if self.spotify and self.state == "playing" and not self.was_playing:
            self.current = True
            threading.Thread(target=self.stop_mpd, daemon=True).start()
        self.was_playing = self.state == "playing"

    was_playing = False

    def mpd(self, command):
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(self.mpd_socket)
            f = s.makefile("rwb")
            f.readline()
            f.write((command + "\n").encode()); f.flush()
            lines = []
            for raw in f:
                line = raw.decode().rstrip("\n")
                if line == "OK" or line.startswith("ACK"): break
                lines.append(line)
            return dict(l.split(": ", 1) for l in lines if ": " in l)

    def stop_mpd(self):
        status = self.mpd("status")
        if status.get("state") == "play":
            file = self.mpd("currentsong").get("file", "")
            self.mpd("stop" if "://" in file else "pause 1")

    def watch_mpd(self):
        """mpd starting to play pauses Spotify, which stops being the source."""
        last = None
        while True:
            try:
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(self.mpd_socket)
                    f = s.makefile("rwb")
                    f.readline()
                    while True:
                        f.write(b"status\n"); f.flush()
                        state = ""
                        for raw in f:
                            line = raw.decode().rstrip("\n")
                            if line == "OK" or line.startswith("ACK"): break
                            if line.startswith("state: "): state = line[7:]
                        if state == "play" and last != "play":
                            with self.lock:
                                self.current = False
                                # Another machine's Spotify plays on.
                                if self.state == "playing" and last is not None and not self.away:
                                    self.base, self.started, self.state = self.position(), time.monotonic(), "paused"
                                self.changed()
                        last = state
                        f.write(b"idle player\n"); f.flush()
                        for raw in f:
                            if raw == b"OK\n": break
            except OSError:
                time.sleep(0.5)

    def position(self):
        return self.base + (time.monotonic() - self.started if self.state == "playing" else 0)

    def elsewhere(self, client):
        return self.owner if self.away and client != self.owner and self.state == "playing" else ""

    def status(self, client=""):
        out = {"seq": self.seq, "state": self.state, "current": self.current, "position": round(self.position(), 2),
               "positionAt": time.time(), "queue": self.queue, "queueIndex": self.index, "queueOffset": 0,
               "queueLength": len(self.queue), "shuffle": self.shuffle, "repeat": self.repeat}
        if self.volume is not None:
            out["volume"] = self.volume
        if not self.spotify:
            out["audioVariant"] = self.audio_variant
        if self.elsewhere(client):
            out["elsewhere"] = self.owner
            if self.spotify: out["state"] = "paused"
        if self.queue and self.state != "stopped":
            song = self.queue[self.index]
            # A song only in the library (Copper Blue's) has no catalog copy to own.
            out["song"] = dict(song, inLibrary=self.owns("song", song["catalogId"])) if "catalogId" in song else song
        if self.bare and "song" in out:
            out["song"] = {k: v for k, v in out["song"].items() if k not in ("albumId", "artistId", "inLibrary")}
        if self.orphan and "song" in out:
            # As the bridge sends a library song: no catalogId, no inLibrary.
            song = {k: v for k, v in out["song"].items() if k not in ("inLibrary", "catalogId")}
            out["song"] = dict(song, id="l-" + out["song"]["catalogId"], source="library", artistId="l-ar-gone")
        return out

    def play_at(self, index, state="playing"):
        self.index, self.base, self.started, self.state = index, 0.0, time.monotonic(), state
        self.changed()

    def playlist(self, source, pid):
        table = self.playlists if source == "library" else self.catalog_playlists
        if pid not in table: raise KeyError(pid)
        p = table[pid]
        return dict({k: v for k, v in p.items() if k != "songs"}, trackCount=len(p["songs"])), [SONGS[s] for s in p["songs"]]

    def playlist_view(self, source, pid):
        playlist, tracks = self.playlist(source, pid)
        if self.spotify and source == "catalog":
            return {"playlist": playlist, "tracks": [],
                    "note": "Spotify lists the songs of your own playlists only. It can still play this one."}
        return {"playlist": playlist, "tracks": tracks}

    def album(self, source, aid):
        if source == "library":
            album = next((a for a in self.library_albums if a["id"] == aid), None)
            if album is None:
                album = next(a for a in GENRE_ALBUMS if a["id"] == aid)
                return public(album), album["_songs"]
            return album, [dict(SONGS[s], id="l-" + s, source="library") for s in CATALOG_ALBUMS[album["catalogId"]]["tracks"]]
        return public(CATALOG_ALBUMS[aid]), [SONGS[s] for s in CATALOG_ALBUMS[aid]["tracks"]]

    def expand(self, items):
        """Items to songs, as the bridge plays them or adds them to playlists."""
        songs = []
        for item in items:
            kind, iid, source = item["kind"], item.get("id", ""), item.get("source", "catalog")
            if kind == "song" and iid in LIBRARY_ONLY: songs.append(LIBRARY_ONLY[iid])
            elif kind == "song": songs.append(SONGS[iid[2:] if iid.startswith("l-") else iid])
            elif kind == "album": songs += self.album(source, iid)[1]
            elif kind == "playlist": songs += self.playlist(source, iid)[1]
            elif kind == "artist": songs += [s for s in SONGS.values() if s["artistId"] == iid][:5]
            elif kind == "queue": songs += self.queue
            else: raise ValueError("can't play a " + kind)
        return songs

    def info(self, source, kind, iid):
        """GET /v1/info (API.md, "Info"): the library holds Zen Arcade."""
        zen = CATALOG_ALBUMS["c-al-1"]
        if kind == "song":
            cid = iid[2:] if iid.startswith("l-") else iid
            item = SONGS[cid] if source == "catalog" else dict(SONGS[cid], id=iid, source="library")
            mine = self.owns("song", cid)
            library = {"id": "l-" + cid, "added": "2019-04-02T17:03:11Z", "playCount": 12, "skipCount": 1,
                       "lastPlayed": "2026-10-18T21:40:02Z", "rating": 80, "fileKind": "Apple Music AAC audio file",
                       "bitrate": 256, "sampleRate": 44100, "fileSize": 4194304, "cloud": True, "drm": True}
        elif kind == "album":
            cid = "c-al-1" if iid == "l-al-1" else iid
            item = self.album(source, iid)[0]
            mine = self.owns("album", cid)
            library = {"id": "l-al-1", "added": "2019-04-02T17:03:11Z", "trackCount": 4, "playCount": 40,
                       "lastPlayed": "2026-10-18T21:40:02Z"}
        else:
            raise ValueError("info is for songs and albums")
        out = {"item": item, "inLibrary": mine,
               "catalog": {"id": cid, "url": f"https://music.apple.com/us/{kind}/{cid}"}}
        if mine or source == "library": out["library"] = library
        return out

    def library_genres(self):
        genres = {}
        for album in GENRE_ALBUMS:
            g = genres.setdefault(album["_genre"], {"kind": "genre", "id": album["_genre"], "source": "library",
                                                    "name": album["_genre"], "songs": 0, "years": {}})
            for song in album["_songs"]:
                g["songs"] += 1
                year = str(song.get("year", 0))
                g["years"][year] = g["years"].get(year, 0) + 1
        return list(genres.values())

    def library_genre(self, name):
        """GET /v1/genres/library/{name}: its albums, and its songs, short."""
        genre = next((g for g in self.library_genres() if g["id"] == name), None)
        if genre is None: raise KeyError(f"No library genre {name}.")
        albums = [a for a in GENRE_ALBUMS if a["_genre"] == name]
        songs = [{k: v for k, v in (("id", s["id"]), ("year", s.get("year")), ("duration", s["duration"])) if v}
                 for a in albums for s in a["_songs"]]
        return {"genre": genre, "albums": [dict(public(a), trackCount=len(a["_songs"])) for a in albums], "songs": songs}

    def search(self, q, scope, limit):
        words = fold(q).split()
        # Every word somewhere in the names, as Apple's search finds "title artist".
        def hit(*names):
            hay = " ".join(fold(n or "") for n in names)
            return all(w in hay for w in words)
        # Library songs match by title only, so the artist searches keep their rows.
        library = {"songs": [dict(SONGS[s], id="l-" + s, source="library") for s in CATALOG_ALBUMS["c-al-1"]["tracks"]
                             if hit(SONGS[s]["title"])][:limit], "albums": [a for a in self.library_albums if hit(a["title"]) or hit(a["artist"])][:limit],
                   "artists": [a for a in self.library_artists if hit(a["name"])][:limit],
                   "playlists": [self.playlist("library", p)[0] for p, v in self.playlists.items() if hit(v["name"])][:limit]}
        catalog = {"songs": [s for s in SONGS.values() if hit(s["title"], s["artist"])][:limit],
                   "albums": [public(a) for a in CATALOG_ALBUMS.values() if hit(a["title"], a["artist"])][:limit],
                   "artists": [a for a in ARTISTS if hit(a["name"])][:limit],
                   "playlists": [self.playlist("catalog", p)[0] for p, v in self.catalog_playlists.items() if hit(v["name"])][:limit]}
        if self.genres_route:
            wanted = fold(q.strip())
            library["genres"] = sorted((g for g in self.library_genres() if wanted and wanted in fold(g["name"])),
                                       key=lambda g: -g["songs"])[:limit]
        out = {}
        if scope in ("all", "library"): out["library"] = library
        if scope in ("all", "catalog"): out["catalog"] = catalog
        return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def reply(self, code, data, content_type="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the panel dropped an image it no longer shows

    def handle_any(self, method):
        bridge = self.server.bridge
        url = urlparse(self.path)
        # As omarock-spotify: only requests that say they're omarock's.
        if bridge.spotify and url.path.startswith("/v1/") and self.headers.get("X-Omarock") != "1":
            return self.reply(403, {"error": "Only omarock asks here (X-Omarock: 1)."})
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        parts = [p for p in url.path.split("/") if p]
        if url.path == "/v1/fake/hostile":
            return self.reply(200, bridge.hostile.set(body))
        if bridge.hostile.applies(url.path):
            return bridge.hostile.answer(self)
        if parts[:2] == ["v1", "artwork"] and len(parts) == 4:
            size = int(parts[3].split("x")[0])
            color = parts[2]
            top = tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))
            with tempfile.NamedTemporaryFile(suffix=".png") as f:
                png(Path(f.name), top, tuple(c // 3 for c in top), min(size, 512))
                return self.reply(200, Path(f.name).read_bytes(), "image/png")
        if parts[1:2] != ["fake"]:
            while time.monotonic() < bridge.offline_until:
                if time.monotonic() < bridge.closed_until:
                    self.close_connection = True
                    return
                time.sleep(0.1)
        with bridge.lock:
            bridge.log.write(json.dumps({"method": method, "path": url.path, "query": query, "body": body,
                                         "auth": bool(self.headers.get("Authorization")),
                                         "host": self.headers.get("Host") or ""}) + "\n")
            bridge.log.flush()
        if url.path == "/v1/health":
            if bridge.spotify:
                web = {"signedIn": True, "signInEndsAt": int(time.time()) + 180 * 86400} if bridge.signed_in else {"signedIn": False}
                return self.reply(200, {"ok": True, "version": "fake", "authorized": bridge.signed_in, "canPlayCatalog": True,
                                        "current": bridge.current, "stream": "", "storefront": "US", "web": web})
            health = {"ok": True, "version": bridge.version, "authorized": True, "canPlayCatalog": True,
                      "stream": f"http://127.0.0.1:{PORT}/omarock.ogg", "storefront": "us"}
            if bridge.secret_stream:
                host = (self.headers.get("Host") or "127.0.0.1").rsplit(":", 1)[0]
                secret = hmac.new(self.server.token.encode(), b"stream", hashlib.sha256).hexdigest()[:32]
                if self.server.token and self.headers.get("Authorization") == "Bearer " + self.server.token:
                    health["stream"] = f"http://{host}:{PORT}/omarock-{secret}.ogg"
                else:
                    del health["stream"]
            if bridge.min_bitrate:
                health["minBitrate"] = True
            if bridge.pairing:
                health["pairing"] = True
            if bridge.stream_delay is not None:
                health["streamDelay"] = bridge.stream_delay
            if bridge.icecast is not None:
                health["icecast"] = bridge.icecast
            return self.reply(200, health)
        if url.path == "/v1/pair" and method == "POST" and not bridge.spotify:
            return self.reply(*bridge.claim(body.get("code"), self.headers.get("X-Omarock-Client", ""), self.server.token))
        if self.server.token and self.headers.get("Authorization") != "Bearer " + self.server.token:
            return self.reply(401, {"error": "Wrong or missing token"})
        if bridge.slowpages and method == "GET" and parts[1:2] in (["albums"], ["artists"]):
            time.sleep(1)
        if bridge.slowsearch and method == "GET" and parts[1:2] == ["search"]:
            time.sleep(bridge.slowsearch)
        if bridge.volume_delay and method == "POST" and parts[1:] == ["volume"]:
            time.sleep(bridge.volume_delay)
        try:
            return self.reply(200, self.route(bridge, method, parts[1:], query, body))
        except NoEndpoint:
            return self.reply(404, {"error": "No such endpoint."})
        except Refused as e:
            return self.reply(409, {"error": str(e)})
        except Dropped:
            self.close_connection = True
        except TimedOut:
            return self.reply(504, {"error": "Apple Music didn't answer."})
        except KeyError as e:
            return self.reply(404, {"error": f"No such item {e}"})
        except (ValueError, IndexError) as e:
            return self.reply(400, {"error": str(e)})

    def route(self, b, method, parts, query, body):
        path = "/".join(parts)
        client = self.headers.get("X-Omarock-Client", "")
        if method == "GET" and path == "pair":
            if not b.pairing: raise NoEndpoint()
            with b.lock:
                return b.pair_state()
        if method == "GET" and path == "status":
            with b.lock:
                since = query.get("since")
                deadline = time.monotonic() + 25
                while since is not None and int(since) == b.seq and time.monotonic() < deadline:
                    b.lock.wait(deadline - time.monotonic())
                    if time.monotonic() < b.closed_until: raise Dropped()
                return b.status(client)
        # A Mac slow to load what it's asked to play, as it is with a hundred
        # songs (POST /v1/fake/slow {on}): the reply waits, the rest doesn't.
        if method == "POST" and path == "play" and b.slow:
            time.sleep(3)
        if method == "POST" and path == "play" and b.playfails and body.get("mode", "play") == "play":
            raise TimedOut()
        with b.lock:
            if method == "POST":
                if path == "fake/pair":
                    b.open_pair(body.get("code"), body.get("tries", 5), body.get("seconds", 600))
                    return {"ok": True}
                if path == "fake/pairing":
                    b.pairing = bool(body["on"])
                    return {"ok": True}
                if path in ("pair/open", "pair/close"):
                    if not b.pairing: raise NoEndpoint()
                    if path == "pair/open":
                        code = "%06d" % random.randrange(1000000)
                        b.open_pair(code, 5, 600)
                        return {"code": code, "expiresIn": 600, "tries": 5}
                    if b.pair_state()["open"]: b.pair, b.pair_closed = None, {"closed": "cancelled"}
                    return b.pair_state()
                if path == "fake/elsewhere":
                    b.owner, b.away = body["name"], True
                    if b.queue and b.state != "playing":
                        b.base, b.started, b.state = b.position(), time.monotonic(), "playing"
                    b.changed()
                    return {"ok": True}
                if b.elsewhere(client):
                    if path in ("pause", "next", "previous", "seek"):
                        b.refused += 1
                        raise Refused(f"{'Spotify' if b.spotify else 'Apple Music'} is playing on {b.owner}: Play moves it here")
                    if path == "toggle": path = "resume"
                if client and (path in ("resume", "queue/jump", "activate") or path == "play" and body.get("mode", "play") == "play"):
                    if b.away or b.owner != client:
                        b.owner, b.away = client, False
                        b.changed()
                if path == "fake/info":
                    b.info_route = bool(body["on"])
                    return {"ok": True}
                if path == "fake/genres":
                    b.genres_route = bool(body["on"])
                    return {"ok": True}
                if path == "fake/variant":
                    b.audio_variant = body.get("value")
                    b.changed()
                    return {"ok": True}
                if path == "fake/minbitrate":
                    b.min_bitrate = bool(body["on"])
                    return {"ok": True}
                if path == "fake/secretstream":
                    b.secret_stream = bool(body["on"])
                    return {"ok": True}
                if path == "fake/icecast":
                    b.icecast = body.get("state")
                    return {"ok": True}
                if path == "fake/version":
                    b.version = str(body.get("version"))
                    return {"ok": True}
                if path == "fake/streamdelay":
                    b.stream_delay = None if body.get("seconds") is None else float(body["seconds"])
                    return {"ok": True}
                if path == "fake/advance":
                    # The song playing ends, and the next one starts by itself.
                    b.play_at(min(len(b.queue) - 1, b.index + 1))
                    return {"ok": True}
                if path == "fake/volume":
                    b.volume = 40 if body["on"] else None
                    b.volume_delay = float(body.get("delay", 0))
                    b.changed()
                    return b.status(client)
                if path == "fake/signin":
                    b.signed_in = body["on"]
                    return {"ok": True}
                if path == "logout" and b.spotify:
                    b.signed_in = False
                    return {"ok": True}
                if path == "volume":
                    if b.volume is None:
                        raise Refused("omarock's sound output sets the volume, not Spotify")
                    b.volume = max(0, min(100, int(round(float(body["volume"])))))
                    b.changed()
                    return b.status(client)
                if path == "fake/library":
                    # And forget what was added or taken out.
                    b.library_route = bool(body["on"])
                    b.saved, b.unsaved = set(), set()
                    b.changed()
                    return {"ok": True}
                if path in ("library/add", "library/remove"):
                    if not b.library_route or (path == "library/remove" and not b.spotify): raise NoEndpoint()
                    kinds = ("song", "album") if b.spotify else ("song", "album", "playlist")
                    added = 0
                    for item in body["items"]:
                        if item["kind"] not in kinds: raise ValueError("can't add a " + item["kind"])
                        # Apple Music's bridge adds catalog items only, and counts them.
                        if not b.spotify and path == "library/add" and item.get("source") == "library": continue
                        key = (item["kind"], item["id"][2:] if item["id"].startswith("l-") else item["id"])
                        (b.saved if path == "library/add" else b.unsaved).add(key)
                        (b.unsaved if path == "library/add" else b.saved).discard(key)
                        added += 1
                    b.changed()
                    return {"ok": True} if b.spotify else {"ok": True, "added": added}
                if path == "fake/offline":
                    now = time.monotonic()
                    b.closed_until = now + float(body.get("closed", 0))
                    b.offline_until = b.closed_until + float(body.get("hang", 0))
                    b.lock.notify_all()
                    return {"ok": True}
                if path == "fake/slowsearch":
                    b.slowsearch = float(body.get("seconds", 0.5)) if body["on"] else 0
                    return {"ok": True}
                if path in ("fake/bare", "fake/orphan", "fake/slow", "fake/slowpages", "fake/playfails"):
                    setattr(b, path[5:], bool(body["on"]))
                    b.changed()
                    return {"ok": True}
                if b.spotify and path == "activate":
                    b.current = True
                    if b.queue and b.state != "playing":
                        b.base, b.started, b.state = b.position(), time.monotonic(), "playing"
                    else:
                        threading.Thread(target=b.stop_mpd, daemon=True).start()
                    b.changed()
                    return b.status(client)
                if b.spotify and path == "release":
                    if b.state == "playing":
                        b.base, b.started, b.state = b.position(), time.monotonic(), "paused"
                    b.current = False
                    b.changed()
                    return b.status(client)
                if b.spotify and path == "queue/remove":
                    raise Refused("Spotify can't take songs out of its queue")
                if path == "play":
                    songs = b.expand(body["items"])
                    mode = body.get("mode", "play")
                    if mode == "play":
                        b.queue = songs
                        b.play_at(min(body.get("start", 0), len(songs) - 1))
                    elif mode == "next":
                        b.queue[b.index + 1:b.index + 1] = songs
                        b.changed()
                    else:
                        b.queue = b.queue + songs
                        b.changed()
                    return b.status(client)
                if path in ("pause", "resume", "toggle"):
                    want = {"pause": "paused", "resume": "playing"}.get(path) or ("paused" if b.state == "playing" else "playing")
                    if b.queue and want != b.state:
                        b.base, b.started, b.state = b.position(), time.monotonic(), want
                        b.changed()
                    return b.status(client)
                if path in ("next", "previous"):
                    b.play_at(max(0, min(len(b.queue) - 1, b.index + (1 if path == "next" else -1))))
                    return b.status(client)
                if path == "seek":
                    b.base, b.started = float(body["position"]), time.monotonic()
                    return b.status(client)
                if path == "queue/jump":
                    b.play_at(int(body["index"]))
                    return b.status(client)
                if path == "queue/remove":
                    i = int(body["index"])
                    del b.queue[i]
                    if i < b.index: b.index -= 1
                    b.changed()
                    return b.status(client)
                if path == "shuffle":
                    b.shuffle = bool(body["on"])
                    b.changed()
                    return b.status(client)
                if path == "repeat":
                    b.repeat = body["mode"]
                    b.changed()
                    return b.status(client)
                if path == "library/playlists":
                    pid = f"p-{len(b.playlists) + 1}"
                    b.playlists[pid] = {"kind": "playlist", "id": pid, "source": "library", "name": body["name"],
                                        "curator": "You", "canEdit": True, "lastModified": "2026-10-19T16:00:00Z",
                                        "songs": [s["id"] for s in b.expand(body.get("items", []))]}
                    return b.playlist("library", pid)[0]
                if len(parts) == 4 and parts[:2] == ["library", "playlists"] and parts[3] == "tracks":
                    p = b.playlists[parts[2]]
                    p["songs"] += [s["id"] for s in b.expand(body["items"])]
                    p["lastModified"] = "2026-10-19T16:30:00Z"
                    return b.playlist("library", parts[2])[0]
            if method == "GET":
                limit = int(query.get("limit", 8))
                if path == "search": return b.search(query["q"], query.get("scope", "all"), limit)
                if parts[0] == "info":
                    if not b.info_route: raise NoEndpoint()
                    return b.info(parts[1], parts[2], parts[3])
                if parts[0] == "albums":
                    album, tracks = b.album(parts[1], parts[2])
                    if parts[1] == "catalog" and not b.bare:
                        # inLibrary, as bridge 0.4.1 and omarock-spotify 0.2.2 give it.
                        # An album added to Apple Music brings its songs; Spotify
                        # saves the album apart from the songs.
                        whole = not b.spotify and b.owns("album", parts[2])
                        tracks = [dict(t, inLibrary=whole or b.owns("song", t["id"])) for t in tracks]
                        if b.spotify: album = dict(album, inLibrary=b.owns("album", parts[2]))
                    return {"album": album, "tracks": tracks}
                if parts[0] == "artists" and parts[1] == "library" and parts[2] in GENRE_ARTISTS:
                    # An artist met in a library genre: their albums there.
                    artist = {"kind": "artist", "id": parts[2], "source": "library", "name": GENRE_ARTISTS[parts[2]]}
                    albums = [public(a) for a in GENRE_ALBUMS if a.get("artistId") == parts[2]]
                    top = [s for a in GENRE_ALBUMS if a.get("artistId") == parts[2] for s in a["_songs"]][:5]
                    return {"artist": artist, "albums": albums, "topSongs": top, "appearsOn": []}
                if parts[0] == "artists" and parts[1] == "library":
                    artist = next((a for a in b.library_artists if a["id"] == parts[2]), None)
                    if artist is None: raise KeyError(f"No library artist with id {parts[2]}.")
                    albums = [a for a in b.library_albums if a["artist"] == artist["name"]]
                    top = [dict(SONGS[s], id="l-" + s, source="library") for s in CATALOG_ALBUMS["c-al-1"]["tracks"]]
                    return {"artist": artist, "albums": albums, "topSongs": top, "appearsOn": []}
                if parts[0] == "artists":
                    artist = next(a for a in ARTISTS if a["id"] == parts[2])
                    albums = [public(a) for a in CATALOG_ALBUMS.values() if a["artistId"] == parts[2]]
                    top = [s for s in SONGS.values() if s["artistId"] == parts[2]][:5]
                    return {"artist": artist, "albums": albums, "topSongs": top, "appearsOn": []}
                if parts[0] == "playlists":
                    return b.playlist_view(parts[1], parts[2])
                if path == "library/playlists":
                    return sorted((b.playlist("library", p)[0] for p in b.playlists), key=lambda p: p["name"].lower())
                if path == "library/recent":
                    # The library's albums, the one added to last first.
                    if b.spotify: raise NoEndpoint()
                    order = ["l-al-6", "l-al-5", "l-al-1", "l-al-3"]
                    return [b.album("library", aid)[0] for aid in order]
                if path == "genres": return [] if b.spotify else GENRES
                if parts[:2] == ["genres", "library"]:
                    if not b.genres_route: raise NoEndpoint()
                    return b.library_genre(unquote(parts[2]))
                if parts[0] == "genres":
                    if b.spotify: raise KeyError("Spotify has no genre charts")
                    genre = next(g for g in GENRES if g["id"] == parts[1])
                    return {"genre": genre, "albums": [public(CATALOG_ALBUMS["c-al-2"]), public(CATALOG_ALBUMS["c-al-3"])],
                            "songs": [SONGS["c-so-5"], SONGS["c-so-8"]]}
        raise KeyError(path)

    def do_GET(self): self.handle_any("GET")
    def do_POST(self): self.handle_any("POST")


def main():
    global PORT, SONGS, CATALOG_ALBUMS, GENRE_ALBUMS, LIBRARY_ONLY, GENRE_ARTISTS
    port_file, token, log = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    mpd_socket = sys.argv[sys.argv.index("--spotify") + 1] if "--spotify" in sys.argv else None
    # FAKE_BRIDGE_PORT: a fixed port (the installer's test expects the real one, 8710).
    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("FAKE_BRIDGE_PORT", "0"))), Handler)
    server.daemon_threads = True
    PORT = server.server_address[1]
    SONGS, CATALOG_ALBUMS = make_catalog()
    GENRE_ALBUMS, LIBRARY_ONLY, GENRE_ARTISTS = make_library_genres(SONGS, CATALOG_ALBUMS)
    server.token = token
    server.bridge = Bridge(log.open("a"), mpd_socket)
    if mpd_socket:
        threading.Thread(target=server.bridge.watch_mpd, daemon=True).start()
    port_file.write_text(str(PORT))
    print("fake spotify ready" if mpd_socket else "fake bridge ready", flush=True)
    server.serve_forever()


if __name__ == "__main__": main()
