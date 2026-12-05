// Internet radio for the panel: stations from Radio Browser
// (radio-browser.info, a free community directory), and the station mpd
// plays, in the shape the player card and the bar read from mpd. Pure
// functions, so node can test them (tests/radio.test.js).
//
// A station queued by omarock is played through omarock-radio, the relay
// on 127.0.0.1 (radio/): its address there, with "#omarock-radio=<uuid>"
// after it. A station's own address comes from Radio Browser, anyone's to
// edit, and mpd would connect wherever it named (a router, a NAS, something
// on this machine); the relay connects only to public servers. The relay
// never sees what follows "#", and mpd keeps it, so the queue and the
// "Radio" playlist (the favorites) say which station it is.

var MARKER = "#omarock-radio="
var FAVORITE = "󰋑"
var RELAY = "http://127.0.0.1:8740"

function streamUrl(station, relay) {
  return relayUrl(station.url_resolved, relay) + MARKER + station.stationuuid
}

// The relay's address for a station's stream: /s/ and the stream's address
// in base64url (UTF-8), so nothing in it reads as a suffix or a query to mpd.
function relayUrl(url, relay) {
  return String(relay || RELAY).replace(/\/+$/, "") + "/s/" + base64url(String(url || ""))
}

// Whether mpd's file is a station played through this relay.
function relayed(file, relay) {
  return String(file || "").indexOf(String(relay || RELAY).replace(/\/+$/, "") + "/s/") === 0 && isRadio(file)
}

function base64url(text) {
  var bytes = []
  for (var i = 0; i < text.length; i++) {
    var c = text.charCodeAt(i)
    if (c >= 0xd800 && c < 0xdc00 && i + 1 < text.length) {
      var d = text.charCodeAt(i + 1)
      if (d >= 0xdc00 && d < 0xe000) { c = 0x10000 + ((c - 0xd800) << 10) + (d - 0xdc00); i++ }
    }
    if (c >= 0xd800 && c < 0xe000) c = 0xfffd
    if (c < 0x80) bytes.push(c)
    else if (c < 0x800) bytes.push(0xc0 | (c >> 6), 0x80 | (c & 63))
    else if (c < 0x10000) bytes.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63))
    else bytes.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63))
  }
  var abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_", out = ""
  for (var j = 0; j < bytes.length; j += 3) {
    var n = (bytes[j] << 16) | ((bytes[j + 1] || 0) << 8) | (bytes[j + 2] || 0)
    out += abc[(n >> 18) & 63] + abc[(n >> 12) & 63]
    if (j + 1 < bytes.length) out += abc[(n >> 6) & 63]
    if (j + 2 < bytes.length) out += abc[n & 63]
  }
  return out
}

function uuidOf(file) {
  var at = (file || "").indexOf(MARKER)
  return at >= 0 ? file.slice(at + MARKER.length) : ""
}

function isRadio(file) {
  return uuidOf(file) !== ""
}

// Only http and https: mpd plays many other kinds of address (sftp://,
// which sends your SSH keys to the server it names; nfs://, alsa://...), and
// a station's comes from whichever Radio Browser server answered.
function streamOk(url) {
  return /^https?:\/\/[^\s#]+$/i.test(String(url || ""))
}

// mpd can't play HLS.
function playable(station) {
  return streamOk(station.url_resolved) && station.hls !== 1
}

// Why a station can't play, or "".
function unplayable(station) {
  return !streamOk(station.url_resolved) ? "isn't an http or https stream" : station.hls === 1 ? "only streams HLS, which mpd can't play" : ""
}

// Radio Browser's own servers, as its list names them (de1.api.radio-browser.info).
function serverOk(name) {
  return /^[a-z0-9-]+\.api\.radio-browser\.info$/i.test(String(name || ""))
}

function nameOf(station) {
  return String(station.name || "").trim() || "Untitled station"
}

// A station's logo: an http or https address, never a file on this machine.
function logoOf(station) {
  var url = String(station && station.favicon || "")
  return /^https?:\/\//i.test(url) ? url : ""
}

function describe(station) {
  var tags = String(station.tags || "").split(",").map(function(t) { return t.trim() }).filter(function(t) { return t })
  var place = station.state || station.country || ""
  var sound = station.codec && station.codec !== "UNKNOWN" ? station.codec + (station.bitrate > 0 ? " " + station.bitrate + "k" : "") : ""
  return [place, tags.slice(0, 2).join(", "), sound].filter(function(p) { return p }).join(" · ")
}

function stationRow(station, section, playingUuid, favoriteUuids) {
  var favorite = favoriteUuids.indexOf(station.stationuuid) >= 0
  var ok = playable(station)
  return { kind: "station", section: section || "", lead: "󰐹", title: nameOf(station), name: nameOf(station),
    subtitle: ok ? describe(station) : station.hls === 1 ? "Can't play: HLS only" : "Can't play: not an http or https stream", detail: favorite ? FAVORITE : "",
    stationUuid: station.stationuuid, favorite: favorite, artwork: logoOf(station) ? { url: logoOf(station) } : undefined,
    noQueue: true, missing: !ok, playing: station.stationuuid === playingUuid }
}

// The list: the station playing when it's neither a favorite nor local
// (one found by search, so A can keep it), the favorites, then the most
// listened stations near you. place: the local section's name ("near
// Portland"), or "" when no area is set.
function listRows(favorites, local, playingUuid, place, playing) {
  var ids = favorites.map(function(s) { return s.stationuuid })
  var rows = []
  var listed = ids.concat(local.map(function(s) { return s.stationuuid }))
  if (playing && listed.indexOf(playing.stationuuid) < 0) rows.push(stationRow(playing, "NOW PLAYING", playingUuid, ids))
  favorites.forEach(function(s, i) { rows.push(stationRow(s, i === 0 ? "FAVORITES" : "", playingUuid, ids)) })
  local.filter(function(s) { return ids.indexOf(s.stationuuid) < 0 }).forEach(function(s, i) {
    rows.push(stationRow(s, i === 0 ? "LOCAL · " + place.toUpperCase() : "", playingUuid, ids))
  })
  // No area set: say how, as the local stations are otherwise just missing.
  if (!place)
    rows.push({ kind: "note", section: "LOCAL", lead: "󰋼", title: "Set your area for its local stations",
      subtitle: "In omarock's settings (,): Your area, a city or region" })
  return rows
}

// ---------- Local stations: those of an area (Places.area) ----------
//
// Radio Browser's stations say where they are in their own words: a
// region field typed by volunteers ("Maine", "Portland, OR", "Bayern"),
// often left out, and coordinates on a fifth of them. So an area's stations
// are searched for several ways (localQueries), and each one found is
// weighed (localTier): near (within the radius by its coordinates, or a
// city near by name) comes before the rest of the area's regions.

var LOCAL_LIMIT = 40

// The local section's name: "near Portland", "Maine", "Germany".
function localPlace(area) {
  if (!area) return ""
  return area.kind === "city" ? "near " + area.name : area.name
}

// The searches (Radio Browser's /json/stations/search) that find an area's
// stations: by coordinates; by each region's names (the region field
// holds any of them, "Lewiston, Maine" too) and the city's; and stations
// named or tagged for its region, or for a city no other shares its name with.
function localQueries(area) {
  if (!area) return []
  var common = "hidebroken=true&order=clickcount&reverse=true"
  var out = []
  function add(field, value, cc, limit) {
    out.push(field + "=" + encodeURIComponent(value) + (cc ? "&countrycode=" + cc : "") + "&" + common + "&limit=" + limit)
  }
  if (area.kind === "country") {
    out.push("countrycode=" + area.cc + "&" + common + "&limit=" + LOCAL_LIMIT)
    return out
  }
  if (area.lat !== null && area.lat !== undefined)
    out.push("geo_lat=" + area.lat + "&geo_long=" + area.lon + "&geo_distance=" + area.radius * 1000 + "&" + common + "&limit=100")
  area.regions.forEach(function(r) { r.names.slice(0, 2).forEach(function(n) { add("state", n, r.cc, 100) }) })
  var home = area.regions[0]
  if (area.kind === "city") add("state", area.name, area.cc, 100)
  if (home) {
    add("name", home.names[0], home.cc, 50)
    add("tag", home.names[0].toLowerCase(), home.cc, 50)
  }
  if (area.kind === "city" && !area.ambiguous) {
    add("name", area.name, area.cc, 50)
    add("tag", area.name.toLowerCase(), area.cc, 50)
  }
  return out
}

// Folded text as words: punctuation is a space ("St.Louis" is "st louis").
function wordsOf(text, Places) {
  return " " + Places.fold(text).replace(/[^a-z0-9]+/g, " ").trim() + " "
}

// Whether words (wordsOf) have a name (folded) among them, whole.
function hasWord(words, name) {
  name = String(name || "").replace(/[^a-z0-9]+/g, " ").trim()
  return name !== "" && words.indexOf(" " + name + " ") >= 0
}

// How local a station is to an area: 1 near, 2 elsewhere in its regions,
// 0 not local. Places: Places.js. crowded: coordinates many stations share
// (one operator's address), which say nothing about where each one plays.
function localTier(area, station, Places, crowded) {
  var cc = String(station.countrycode || "").toUpperCase()
  if (area.kind === "country") return cc === area.cc ? 2 : 0
  var mine = area.regions
  var known = mine.some(function(r) { return r.cc === cc })
  var lat = station.geo_lat, lon = station.geo_long
  var placed = lat !== null && lat !== undefined && lon !== null && lon !== undefined && !crowded[lat + "," + lon]
  var tooFar = false
  if (placed && area.lat !== null && area.lat !== undefined) {
    var d = Places.km(area.lat, area.lon, lat, lon)
    if (d <= area.radius) return 1
    // A little past the radius, its region can still count it; far past, not.
    if (d > area.radius * 1.5) return 0
    tooFar = true
  }
  if (!known) return 0
  function named(r, part) {
    return r.cc === cc && (r.names.some(function(n) { return Places.fold(n) === part }) || (r.short !== "" && Places.fold(r.short) === part))
  }
  var whole = Places.fold(station.state)
  var parts = whole === "" ? [] : [whole].concat(whole.split(/[,\/;]/).map(function(p) { return p.trim() }).filter(function(p) { return p !== "" }))
  var region = false, near = false
  for (var i = 0; i < parts.length; i++) {
    var part = parts[i]
    if (mine.some(function(r) { return named(r, part) })) region = true
    else if (area.near.indexOf(part) >= 0) near = true
    else if (area.others.some(function(r) { return r.cc === cc && (r.names.indexOf(part) >= 0 || (r.short !== "" && r.short === part)) }))
      // Another region's: "Portland, OR" isn't Portland, Maine.
      return 0
    // A city of its regions, but far away: "St. Louis, Missouri".
    else if ((area.far || []).indexOf(part) >= 0) return 0
  }
  // ISO 3166-2 ("US-ME", "CA-ON"), where it's filled in.
  var iso = String(station.iso_3166_2 || "").toUpperCase().split("-")
  if (iso.length === 2 && iso[0] === cc) {
    var sub = iso[1]
    if (mine.some(function(r) { return r.cc === cc && (r.short === sub || r.code === cc + "." + sub) })) region = true
  }
  if (near && !tooFar) return 1
  // Its name and tags, unless they name a big city far off ("Z107.7 St. Louis").
  var words = wordsOf((station.name || "") + " " + (station.tags || ""), Places)
  if (!near && (area.farBig || []).some(function(n) { return hasWord(words, n) })) return 0
  // The city's name; one another city shares, with its region ("Portland, OR").
  var city = Places.fold(area.name)
  var home = mine[0]
  if (area.kind === "city" && cc === area.cc && (!area.ambiguous ? hasWord(words, city)
      : home && home.names.concat(home.short ? [home.short] : []).some(function(n) { return hasWord(words, city + " " + Places.fold(n)) })))
    return tooFar ? 2 : 1
  if (near || region) return 2
  if (home && cc === home.cc && home.names.some(function(n) { return hasWord(words, Places.fold(n)) })) return 2
  return 0
}

// An area's stations, from what its searches found: near ones first, then
// the rest of its regions, each by how much they're listened to.
function localStations(area, found, Places, limit) {
  if (!area) return []
  var seen = Object.create(null)
  var stations = found.filter(function(s) {
    if (!s || seen[s.stationuuid]) return false
    seen[s.stationuuid] = true
    return true
  })
  var at = {}
  stations.forEach(function(s) {
    if (s.geo_lat === null || s.geo_lat === undefined) return
    var key = s.geo_lat + "," + s.geo_long
    at[key] = (at[key] || 0) + 1
  })
  var crowded = {}
  for (var key in at) if (at[key] >= 8) crowded[key] = true
  return stations.map(function(s) { return { station: s, tier: localTier(area, s, Places, crowded) } })
    .filter(function(t) { return t.tier > 0 })
    .sort(function(a, b) { return a.tier - b.tier || (b.station.clickcount || 0) - (a.station.clickcount || 0) })
    .slice(0, limit || LOCAL_LIMIT)
    .map(function(t) { return t.station })
}

function searchRows(stations, playingUuid, favoriteUuids) {
  var seen = Object.create(null)
  return stations.filter(function(s) {
    if (seen[s.stationuuid]) return false
    seen[s.stationuuid] = true
    return true
  }).map(function(s, i) { return stationRow(s, i === 0 ? "STATIONS" : "", playingUuid, favoriteUuids) })
}

// A plain ICY title read both ways: "Artist - Title" (split at the first
// " - ", as a title may have one: "Song - Live") and "Title - Artist" (at
// the last), and a show's name at the front ("The World's Your Oyster:
// Dumb - Nirvana", WRCT), if it has one. null when there's no " - ".
function titleParts(raw) {
  raw = String(raw || "").trim()
  if (/\btext="/.test(raw)) return null
  var first = raw.indexOf(" - "), last = raw.lastIndexOf(" - ")
  if (first <= 0 || last + 3 >= raw.length) return null
  var colon = raw.indexOf(": ")
  var show = colon > 0 && colon + 2 < first ? raw.slice(0, colon).trim() : ""
  return {
    artistFirst: { artist: raw.slice(0, first).trim(), title: raw.slice(first + 3).trim() },
    titleFirst: { artist: raw.slice(last + 3).trim(), title: raw.slice(0, last).trim() },
    show: show,
    cut: show ? colon + 2 : 0
  }
}

// How a station writes its titles, from what has been learned of it
// (RadioClient's votes, below): the title first, a show's name in front.
function titleForm(votes) {
  votes = votes || {}
  return { titleFirst: (votes.title || 0) > (votes.artist || 0), show: (votes.show || 0) > 0 }
}

// What to ask your library about a title, to learn its station's form:
// whether each reading's artist is an artist you have (the artist before
// and after the show's name, and the one at the end), and whether the
// song at the end's artist has the title without the show's name.
function titleQuestions(raw) {
  var parts = titleParts(raw)
  if (!parts) return null
  return {
    artistFirst: parts.artistFirst.artist,
    bareArtist: parts.show ? parts.artistFirst.artist.slice(parts.cut).trim() : "",
    titleFirst: parts.titleFirst.artist,
    bareTitle: parts.show ? parts.titleFirst.title.slice(parts.cut).trim() : "",
    show: parts.show
  }
}

// The votes one title gives, from the library's answers (known: true for
// each question that found songs). An artist you have at the end, and none
// at the front, is a vote for the title first; the other way round, for
// the artist first. The show's name: an artist or a song you have once it
// is gone, or the same name in front of the station's last title.
function titleVotes(questions, known, previousRaw) {
  var votes = { artist: 0, title: 0, show: 0 }
  if (!questions) return votes
  var front = known.artistFirst || known.bareArtist
  if (known.titleFirst && !front) votes.title = 1
  if (front && !known.titleFirst) votes.artist = 1
  if ((known.bareArtist && !known.artistFirst && !known.titleFirst) || known.bareTitle) votes.show = 1
  var previous = titleParts(previousRaw)
  if (questions.show && previous && previous.show === questions.show) votes.show = 1
  return votes
}

// The song from a station's ICY title. iHeart's is Artist - text="Title"
// song_spot="M" … amgArtworkURL="…"; most are "Artist - Title", some
// "Title - Artist", some with a show's name first: form (titleForm) says
// which, for the station playing. show: the show's name, once it's known
// to be one.
function parseTitle(raw, form) {
  raw = String(raw || "").trim()
  form = form || {}
  var song = { artist: "", title: "", art: "", show: "" }
  var text = raw.match(/\btext="([^"]*)"/)
  if (text) {
    song.title = text[1]
    song.artist = raw.slice(0, raw.indexOf(text[0])).replace(/\s*-\s*$/, "").trim()
    var art = raw.match(/\bamgArtworkURL="([^"]*)"/)
    if (art && /^https?:\/\//.test(art[1])) song.art = art[1]
    return song
  }
  var parts = titleParts(raw)
  if (!parts) {
    song.title = raw
    return song
  }
  var reading = form.titleFirst ? parts.titleFirst : parts.artistFirst
  song.artist = reading.artist
  song.title = reading.title
  if (form.show && parts.show) {
    if (form.titleFirst) song.title = song.title.slice(parts.cut).trim()
    else song.artist = song.artist.slice(parts.cut).trim()
    song.show = parts.show
  }
  return song
}

// The station playing, as mpd's currentsong would have it: the song as the
// title and artist (when the station sends them), the station as the album,
// with the show's name after it ("WRCT · The World's Your Oyster"); the
// station's name alone too, for History.
function songAsMpd(mpdSong, station, form) {
  var file = mpdSong ? mpdSong.file || "" : ""
  if (!file) return {}
  var name = station ? nameOf(station) : (mpdSong.name || "Radio")
  var song = parseTitle(mpdSong.title, form)
  // No song: the station is the title, and the album line stays empty.
  return { file: file, title: song.title || name, artist: song.title ? song.artist : "",
    album: song.title ? name + (song.show ? " · " + song.show : "") : "", station: name, show: song.show,
    genre: station ? String(station.tags || "").split(",")[0] : "" }
}

// n and p: the next or previous favorite, wrapping around.
function stepStation(favorites, currentUuid, delta) {
  var ring = favorites.filter(playable)
  if (ring.length === 0) return null
  var at = -1
  ring.forEach(function(s, i) { if (s.stationuuid === currentUuid) at = i })
  if (at < 0) return ring[0]
  return ring[(at + delta + ring.length) % ring.length]
}

if (typeof module !== "undefined") {
  module.exports = {
    MARKER: MARKER,
    RELAY: RELAY,
    streamUrl: streamUrl,
    relayUrl: relayUrl,
    relayed: relayed,
    base64url: base64url,
    uuidOf: uuidOf,
    isRadio: isRadio,
    playable: playable,
    streamOk: streamOk,
    unplayable: unplayable,
    serverOk: serverOk,
    describe: describe,
    listRows: listRows,
    logoOf: logoOf,
    localPlace: localPlace,
    localQueries: localQueries,
    localTier: localTier,
    localStations: localStations,
    searchRows: searchRows,
    titleParts: titleParts,
    titleForm: titleForm,
    titleQuestions: titleQuestions,
    titleVotes: titleVotes,
    parseTitle: parseTitle,
    songAsMpd: songAsMpd,
    stepStation: stepStation
  }
}
