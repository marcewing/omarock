// Apple Music for the panel: rows and views built from the bridge's objects
// (apple-bridge/API.md), and the bridge's status in the shape the player card and
// the bar read from mpd. Pure functions, so node can test them
// (tests/apple.test.js).
//
// Spotify's service (spotify/omarock-spotify.py) speaks the same API, so these
// serve it too: the functions that name the service take its name (service),
// "Apple Music" when left out.

var EXPLICIT = "󰬌"
// A song the bridge found it can't play (no Apple Music copy it may stream);
// its row is dimmed, like a local song that has left the library.
var UNPLAYABLE = "Not available to play"

// The bridge's stream (apple-bridge/API.md): from bridge 0.9.0
// http://HOST:8000/omarock-SECRET.ogg, the secret from the token; before it
// http://HOST:8000/omarock.ogg. Its base, without the secret, finds either in
// mpd's queue, so an entry from before a new token or a bridge update still
// counts as the stream (and is taken out with it). Any other address (a
// streamURL of the user's) is its own base.
function streamBase(url) {
  var u = String(url || "")
  var m = /^(.*\/omarock)(-[0-9a-f]+)?\.ogg$/.exec(u)
  // A host name is the same in any case, and Qt asks in lower case, so the
  // bridge's address for it can differ from apple.json's (My-Mac.local).
  return (m ? m[1] : u).replace(/^[a-z]+:\/\/[^\/]*/i, function(h) { return h.toLowerCase() })
}

// The stream's address as mpd should have it: for a Mac reached by its
// .local name, the address that name was checked to lead to
// (tools/omarock-resolve), not the name, which mpd would look up again itself
// each time it connects, and which any account here can answer for while
// the Mac is away. Any other address is left as it is.
function streamAt(url, localHost, address) {
  var u = String(url || "")
  if (!localHost || !address) return u
  var m = /^(https?:\/\/)([^\/:\[\]]+)(:\d+)?(\/.*)?$/i.exec(u)
  if (!m || m[2].replace(/\.$/, "").toLowerCase() !== String(localHost).replace(/\.$/, "").toLowerCase()) return u
  return m[1] + (address.indexOf(":") >= 0 ? "[" + address + "]" : address) + (m[3] || "") + (m[4] || "")
}

// The secret in the stream's address from bridge 0.9.0, "" in any other.
function streamSecret(url) {
  var m = /\/omarock-([0-9a-f]{32})\.ogg$/.exec(String(url || ""))
  return m ? m[1] : ""
}

// A bridge's stream as the bridge names it: http://HOST:8000/omarock.ogg,
// or /omarock-SECRET.ogg from 0.9.0.
function bridgeStream(url) {
  return /^https?:\/\/[^\/]+:8000\/omarock(-[0-9a-f]{32})?\.ogg$/i.test(String(url || ""))
}

// scheme://host:port in lower case, "" for what isn't an http(s) address:
// two addresses of one server compare equal (tools/omarock-account's
// origin_of). The bridge's token goes only to the origin it was paired with.
function origin(url) {
  var m = /^(https?):\/\/(\[[^\]\/]*\]|[^\/:\[\]]+)(?::(\d+))?\/?$/i.exec(String(url || ""))
  if (!m) return ""
  var scheme = m[1].toLowerCase()
  return scheme + "://" + m[2].toLowerCase() + ":" + (m[3] || (scheme === "https" ? "443" : "80"))
}

// Whether version a ("0.14.0") is older than b. Anything that isn't a
// version counts as older.
function versionBelow(a, b) {
  var x = String(a || "").split("."), y = String(b || "").split(".")
  if (!/^\d+(\.\d+)*$/.test(String(a || ""))) return true
  for (var i = 0; i < Math.max(x.length, y.length); i++) {
    var p = parseInt(x[i] || "0", 10), q = parseInt(y[i] || "0", 10)
    if (p !== q) return p < q
  }
  return false
}

// Whether mpd's file is the bridge's stream at url: the same base (as
// streamBase), the same secret by another address of the Mac (its Tailscale
// address, say, and its .local name), or another bridge's stream while url
// is one too: a Mac set up before this one (Play then swaps it for url's).
function isStream(file, url) {
  var secret = streamSecret(url)
  if (secret !== "" && streamSecret(file) === secret) return true
  var base = streamBase(url)
  if (base !== "" && streamBase(file) === base) return true
  return bridgeStream(url) && bridgeStream(file)
}

// Apple's artwork URLs are templates; px is the size on screen, so ask for
// twice that, for sharp covers on HiDPI screens. Only an http or https
// address: a service's, never a file on this machine.
function artUrl(artwork, px) {
  if (!artwork || !/^https?:\/\//i.test(String(artwork.url || ""))) return ""
  var size = Math.max(16, Math.round(px * 2))
  var maxSize = artwork.width > 0 ? Math.min(size, artwork.width) : size
  return artwork.url.split("{w}").join(maxSize).split("{h}").join(maxSize)
    .split("{c}").join("bb").split("{f}").join("jpg")
}

// What the bridge plays: { kind, id, source }.
function ref(item) {
  return { kind: item.kind, id: item.id, source: item.source }
}

// A song's identity across the catalog and the library, to mark the one
// playing in any list ("file" on rows, like mpd's).
function songKey(song) {
  return song ? "apple:" + (song.catalogId || song.id) : ""
}

function formatTime(seconds) {
  seconds = Math.max(0, Math.floor(seconds || 0))
  var h = Math.floor(seconds / 3600)
  var m = Math.floor(seconds / 60) % 60
  var s = seconds % 60
  return (h > 0 ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (s < 10 ? "0" : "") + s
}

function formatTotal(seconds) {
  var minutes = Math.round((seconds || 0) / 60)
  if (minutes < 60) return minutes + " min"
  return Math.floor(minutes / 60) + " h " + (minutes % 60) + " min"
}

// "1,203 songs", as local music's counts read.
function countText(n, word) {
  return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ",") + " " + word + (n === 1 ? "" : "s")
}

function totalSeconds(songs) {
  var seconds = 0
  songs.forEach(function(song) { seconds += song.duration || 0 })
  return seconds
}

// A name to show: a library can have albums with no title, and playlists
// named " ".
function nameOf(item) {
  var name = String(item.title || item.name || "").trim()
  if (name !== "") return name
  return item.kind === "album" ? "Untitled album" : item.kind === "playlist" ? "Untitled playlist" : "Untitled"
}

function titleOf(item) {
  var title = nameOf(item)
  return item.explicit ? title + " " + EXPLICIT : title
}

function yearOf(item) {
  return item.year ? String(item.year) : ""
}

function join(parts) {
  return parts.filter(function(part) { return part !== "" && part !== undefined && part !== null }).join(" · ")
}

// An album's kind of release, after its year.
function releaseKind(album) {
  if (album.isSingle) return "Single"
  if (album.isCompilation) return "Compilation"
  return ""
}

function songRow(song, section) {
  return { kind: "song", section: section || "", lead: "󰝚", title: titleOf(song), name: nameOf(song),
    subtitle: join([song.artist, song.album]), detail: formatTime(song.duration),
    file: songKey(song), apple: ref(song), artwork: song.artwork, item: song }
}

// How many songs, so a one-song "album" shows before it's opened: the songs
// you have of a library album, the whole album's of a catalog one. songs
// replaces it ("1 of 12 songs").
function albumRow(album, section, showArtist, songs) {
  return { kind: "album", section: section || "", lead: "󰀥", title: titleOf(album), name: nameOf(album),
    subtitle: join([showArtist === false ? "" : album.artist, yearOf(album), releaseKind(album),
      songs !== undefined ? songs : album.trackCount > 0 ? countText(album.trackCount, "song") : ""]),
    apple: ref(album), artwork: album.artwork, item: album }
}

function artistRow(artist, section) {
  return { kind: "artist", section: section || "", lead: "󰠃", title: artist.name, name: artist.name,
    subtitle: (artist.genres || [])[0] || "", apple: ref(artist), artwork: artist.artwork }
}

function playlistRow(playlist, section) {
  var parts = []
  if (playlist.source === "catalog" && playlist.curator) parts.push(playlist.curator)
  if (playlist.trackCount > 0) parts.push(countText(playlist.trackCount, "song"))
  return { kind: "playlist", section: section || "", lead: "󰲸", title: nameOf(playlist), name: nameOf(playlist),
    subtitle: join(parts), apple: ref(playlist), artwork: playlist.artwork, playlistName: playlist.name }
}

// A genre: one of Apple's top genres opens its charts; one of your
// library's (API.md, "Your library's genres") opens to its artists.
function genreRow(genre, section) {
  if (genre.source === "library")
    return { kind: "genre", section: section || "", lead: "󰓹", title: genre.name, name: genre.name,
      subtitle: countText(genre.songs || 0, "song"), apple: ref(genre), noQueue: true }
  return { kind: "genre", section: section || "", lead: "󰓹", title: genre.name, name: genre.name,
    subtitle: "Apple Music charts", apple: { kind: "genre", id: genre.id, source: "catalog" }, noQueue: true }
}

// Genres whose name matches the query, from the bridge's genre list.
function matchGenres(genres, query, fold) {
  var q = fold(query.trim())
  if (q === "") return []
  return (genres || []).filter(function(genre) { return fold(genre.name).indexOf(q) >= 0 })
}

// For matching names across the library and the catalog: case, accents and
// spacing don't count.
function foldKey(text) {
  var s = String(text || "").toLowerCase()
  if (typeof s.normalize === "function") s = s.normalize("NFD").replace(/[\u0300-\u036f]/g, "")
  return s.replace(/\s+/g, " ").trim()
}

function itemKey(item) {
  return foldKey(item.title || item.name) + "\u0000" + foldKey(item.artist)
}

// Search results: your library first (what you picked), then Apple Music.
// An album or song you own is listed once, as yours: by catalog id when the
// bridge has one, else by title and artist. So is an artist, by name: yours
// opens to your albums and the catalog's together.
function searchRows(results, genres, service) {
  service = service || "Apple Music"
  var upper = service.toUpperCase()
  var library = results.library || {}
  var catalog = results.catalog || {}
  // Ids and names are the services' and the library's: maps by them have no
  // prototype, so "constructor" or "__proto__" is just a name.
  var owned = Object.create(null)
  ;["songs", "playlists"].forEach(function(type) {
    (library[type] || []).forEach(function(item) {
      if (item.catalogId) owned[item.catalogId] = true
      if (type !== "playlists") owned[type + "\u0000" + itemKey(item)] = true
    })
  })
  function fresh(items, type) {
    return (items || []).filter(function(item) {
      return !owned[item.id] && !(type && owned[type + "\u0000" + itemKey(item)])
    })
  }
  // An album you have only part of is in both lists.
  var albumCounts = ownedCounts(library.albums || [], itemKey)
  function catalogAlbumRow(album, section) {
    var row = albumRow(album, section)
    var have = songsOwned(albumCounts, album, itemKey)
    if (have >= 0) row.subtitle = join([row.subtitle, "you have " + have])
    return row
  }
  var catalogAlbums = (catalog.albums || []).filter(function(album) {
    var have = songsOwned(albumCounts, album, itemKey)
    return have < 0 || partly(album, have)
  })
  var rows = []
  function add(items, section, make) {
    items.forEach(function(item, i) { rows.push(make(item, i === 0 ? section : "")) })
  }
  add(library.playlists || [], "YOUR PLAYLISTS", function(playlist, section) {
    return service === "Apple Music" && isMusicRecent(playlist) ? recentRow(section) : playlistRow(playlist, section)
  })
  add(library.genres || [], "YOUR GENRES", genreRow)
  add(library.artists || [], "YOUR ARTISTS", artistRow)
  add(library.albums || [], "YOUR ALBUMS", function(a, s) { return albumRow(a, s) })
  add(library.songs || [], "YOUR SONGS", songRow)
  add(genres || [], "GENRES", genreRow)
  var yourArtists = Object.create(null)
  ;(library.artists || []).forEach(function(artist) { yourArtists[foldKey(artist.name)] = true })
  add((catalog.artists || []).filter(function(artist) { return !yourArtists[foldKey(artist.name)] }),
    upper + " · ARTISTS", artistRow)
  add(catalogAlbums, upper + " · ALBUMS", catalogAlbumRow)
  add(fresh(catalog.songs, "songs"), upper + " · SONGS", songRow)
  add(fresh(catalog.playlists), upper + " · PLAYLISTS", playlistRow)
  // Before the bridge can reach the catalog, the library still searches.
  if (results.catalogError)
    rows.push({ kind: "note", section: upper, lead: "󰋼", title: "The " + service + " catalog isn't available",
      subtitle: results.catalogError })
  return rows
}

// The album view: Play the album, then its songs, by disc when it has several.
function albumView(album, tracks, service) {
  var artists = Object.create(null)
  var discs = Object.create(null)
  tracks.forEach(function(song) {
    artists[song.artist || ""] = true
    discs[song.discNumber || 1] = true
  })
  var various = Object.keys(artists).length > 1
  var multiDisc = Object.keys(discs).length > 1
  var rows = []
  if (tracks.length > 0)
    rows.push({ kind: "playalbum", lead: "󰐊", title: "Play the album",
      subtitle: countText(tracks.length, "song") + " · " + formatTotal(totalSeconds(tracks)) })
  var lastDisc = 0
  tracks.forEach(function(song, i) {
    var disc = song.discNumber || 1
    var unplayable = song.playable === false
    rows.push({ kind: "track", section: multiDisc && disc !== lastDisc ? "DISC " + disc : "",
      lead: String(song.trackNumber || i + 1), title: titleOf(song), name: song.title,
      subtitle: unplayable ? UNPLAYABLE : various ? song.artist || "" : "",
      detail: unplayable ? "" : formatTime(song.duration), file: songKey(song), apple: ref(song), position: i,
      playable: !unplayable, missing: unplayable, item: song })
    lastDisc = disc
  })
  return { rows: rows, info: {
    title: nameOf(album), artwork: album.artwork, item: album,
    subtitle: join([album.artist, yearOf(album), (album.genres || [])[0]]),
    detail: album.recordLabel || "",
    notes: album.editorialNotes || "", copyright: album.copyright || "",
    emptyText: (service || "Apple Music") + " lists no songs for this album." } }
}

function byYear(a, b) {
  return (a.year || 0) - (b.year || 0)
}

// A single or an EP: Apple marks singles, and names EPs "… - EP".
function isShort(album) {
  return album.isSingle === true || / - (single|ep)$/i.test(album.title || album.name || "")
}

// Play top songs, then the first five. A Play row's items are the songs it
// lists, for Time Machine, which leaves some out: those play, not the
// artist's whole list.
function topSongRows(top) {
  var rows = []
  if (top.length === 0) return rows
  rows.push({ kind: "playall", lead: "󰐊", title: "Play top songs", subtitle: countText(top.length, "song"),
    items: top.map(ref) })
  top.slice(0, 5).forEach(function(song, i) {
    var row = songRow(song, i === 0 ? "TOP SONGS" : "")
    row.subtitle = song.album || ""
    rows.push(row)
  })
  return rows
}

// An artist's top songs above their albums, or below them (the setting
// topSongs, Marc: "I'm constantly scrolling past those"). Play top songs is
// the page's button, under the heading, either way.
function withTopSongs(top, rows, last) {
  return last ? top.slice(0, 1).concat(rows, top.slice(1)) : top.concat(rows)
}

// The artist view: their top songs, then albums by year (singles and EPs
// after the albums), then the albums they appear on; or the top songs last.
function artistView(artist, data, service, topLast) {
  var top = topSongRows(data.topSongs || [])
  var rows = []
  var albums = (data.albums || []).slice().sort(byYear)
  var full = albums.filter(function(album) { return !isShort(album) })
  var singles = albums.filter(isShort)
  full.forEach(function(album, i) { rows.push(albumRow(album, i === 0 ? "ALBUMS" : "", false)) })
  singles.forEach(function(album, i) { rows.push(albumRow(album, i === 0 ? "SINGLES & EPS" : "", false)) })
  ;(data.appearsOn || []).forEach(function(album, i) { rows.push(albumRow(album, i === 0 ? "APPEARS ON" : "")) })
  return { rows: withTopSongs(top, rows, topLast), info: {
    title: artist.name, artwork: artist.artwork,
    subtitle: join(["Artist", (artist.genres || [])[0]]),
    detail: artist.source === "library" ? "In your library" : "",
    notes: artist.editorialNotes || "",
    emptyText: (service || "Apple Music") + " lists nothing for this artist." } }
}

// The same artist on the other side (side is "library" or "catalog") of a
// search's results: the one whose name matches, case and accents aside.
function findArtist(results, side, name) {
  var key = foldKey(name)
  if (key === "") return null
  var artists = ((results || {})[side] || {}).artists || []
  for (var i = 0; i < artists.length; i++)
    if (foldKey(artists[i].name) === key) return artists[i]
  return null
}

// An album as the library and the catalog both name it: "Lvl IV" is
// "LVL IV", and "Let Me Out - Single" is "Let Me Out".
function albumKey(album) {
  return foldKey(album.title || album.name).replace(/ - (single|ep)$/, "")
}

// The songs you have of each album in your library, under its catalog id
// and key(album): the most of any copy (you may have two).
function ownedCounts(albums, key) {
  var counts = Object.create(null)
  albums.forEach(function(album) {
    var n = album.trackCount || 0
    ;[album.catalogId, key(album)].forEach(function(k) {
      if (k) counts[k] = Math.max(counts[k] || 0, n)
    })
  })
  return counts
}

// How many of a catalog album's songs you have, from ownedCounts: -1 for
// none, and its whole count when a copy has them all (or doesn't say).
function songsOwned(counts, album, key) {
  var n = Math.max(counts[album.id] === undefined ? -1 : counts[album.id],
    counts[key(album)] === undefined ? -1 : counts[key(album)])
  if (n < 0) return -1
  return n > 0 && album.trackCount > n ? n : album.trackCount || n
}

// You have only some of its songs: listed with the catalog's albums too.
function partly(album, have) {
  return have >= 0 && album.trackCount > 0 && have < album.trackCount
}

// One artist from both sides, each { artist, data } as the bridge's artist
// route gives it: the catalog's top songs, your albums, then the catalog's
// albums you don't have, its singles and EPs, and the albums they appear on.
function mergedArtistView(mine, theirs, service, topLast) {
  service = service || "Apple Music"
  var topSongs = theirs.data.topSongs || []
  var top = topSongRows(topSongs.length > 0 ? topSongs : mine.data.topSongs || [])
  var rows = []
  var yours = (mine.data.albums || []).slice().sort(byYear)
  var catalog = theirs.data.albums || []
  // An album you have all of is yours only; one you have part of is in both
  // lists, each saying how much you have.
  var counts = ownedCounts(yours, albumKey)
  var whole = Object.create(null)
  catalog.forEach(function(album) {
    ;[album.id, albumKey(album)].forEach(function(k) { whole[k] = Math.max(whole[k] || 0, album.trackCount || 0) })
  })
  var others = catalog.filter(function(album) {
    var have = songsOwned(counts, album, albumKey)
    return have < 0 || partly(album, have)
  }).sort(byYear)
  var full = others.filter(function(album) { return !isShort(album) })
  var singles = others.filter(isShort)
  function theirRow(album, section) {
    var row = albumRow(album, section, false)
    var have = songsOwned(counts, album, albumKey)
    if (have >= 0) row.subtitle = join([row.subtitle, "you have " + have])
    return row
  }
  yours.forEach(function(album, i) {
    var of = Math.max(whole[album.catalogId] || 0, whole[albumKey(album)] || 0)
    rows.push(albumRow(album, i === 0 ? "YOUR ALBUMS" : "", false,
      album.trackCount > 0 && of > album.trackCount ? album.trackCount + " of " + of + " songs" : undefined))
  })
  full.forEach(function(album, i) { rows.push(theirRow(album, i === 0 ? service.toUpperCase() + " ALBUMS" : "")) })
  singles.forEach(function(album, i) { rows.push(theirRow(album, i === 0 ? "SINGLES & EPS" : "")) })
  ;(theirs.data.appearsOn || []).forEach(function(album, i) { rows.push(albumRow(album, i === 0 ? "APPEARS ON" : "")) })
  var artist = theirs.artist
  return { rows: withTopSongs(top, rows, topLast), info: {
    title: artist.name || mine.artist.name, artwork: artist.artwork || mine.artist.artwork,
    subtitle: join(["Artist", (artist.genres || mine.artist.genres || [])[0]]),
    detail: "In your library",
    notes: artist.editorialNotes || "",
    emptyText: service + " lists nothing for this artist." } }
}

// A playlist's view: Play the playlist, then its songs, each with its cover.
// note: why the songs aren't listed (Spotify lists them only for your own
// playlists); the playlist still plays.
function playlistView(playlist, tracks, note) {
  var rows = []
  if (tracks.length > 0)
    rows.push({ kind: "playplaylist", lead: "󰐊", title: "Play the playlist",
      subtitle: countText(tracks.length, "song") + " · " + formatTotal(totalSeconds(tracks)), items: tracks.map(ref) })
  else if (note) {
    rows.push({ kind: "playplaylist", lead: "󰐊", title: "Play the playlist",
      subtitle: playlist.trackCount > 0 ? countText(playlist.trackCount, "song") : "" })
    rows.push({ kind: "note", lead: "󰋼", title: "Its songs aren't listed", subtitle: note })
  }
  tracks.forEach(function(song, i) {
    var unplayable = song.playable === false
    rows.push({ kind: "track", lead: String(i + 1), title: titleOf(song), name: song.title,
      subtitle: unplayable ? UNPLAYABLE : join([song.artist, song.album]),
      detail: unplayable ? "" : formatTime(song.duration), file: songKey(song), apple: ref(song), position: i,
      artwork: song.artwork, playable: !unplayable, missing: unplayable, item: song })
  })
  // Unlisted songs: the playlist's own count, if it has one.
  var count = tracks.length > 0 || !note ? countText(tracks.length, "song")
    : playlist.trackCount > 0 ? countText(playlist.trackCount, "song") : ""
  return { rows: rows, info: {
    title: nameOf(playlist), artwork: playlist.artwork,
    subtitle: join(["Playlist", count, tracks.length > 0 ? formatTotal(totalSeconds(tracks)) : ""]),
    detail: playlist.source === "catalog" ? playlist.curator || "" : "",
    notes: playlist.description || "",
    emptyText: "This playlist is empty. Find a song, album or artist and press A to add it." } }
}

// Recently Added: your library's albums, the one added to last first, as
// Music on the Mac shows them (GET /library/recent). Apple Music only. It
// stands in for Music's smart playlist of that name, whose songs come in no
// order.
var RECENT = "Recently Added"

function recentRow(section) {
  return { kind: "recentlist", section: section || "", lead: "󰎔", title: RECENT, name: RECENT,
    subtitle: "Your albums, the newest first", apple: { kind: "recent", id: "", source: "library" }, noQueue: true }
}

function isMusicRecent(playlist) {
  return playlist.source === "library" && playlist.canEdit === false && playlist.name === RECENT
}

// Music's Favorite Songs (once Loved Songs).
function isFavorites(playlist) {
  return playlist.source === "library" && playlist.name === "Favorite Songs"
}

function recentView(albums) {
  return { rows: albums.map(function(album) { return albumRow(album, "") }), info: {
    title: RECENT, subtitle: join(["Your library", albums.length > 0 ? countText(albums.length, "album") + ", the newest first" : ""]),
    emptyText: "Nothing has been added to your library yet." } }
}

// Your Apple Music playlists: Save the queue as one, then the playlists by
// name; Apple Music's start with Recently Added and Favorite Songs.
function playlistsView(playlists, queueLength, service) {
  service = service || "Apple Music"
  var apple = service === "Apple Music"
  var rows = [{ kind: "savequeue", lead: "󰆓", title: "Save the queue as a playlist",
    subtitle: queueLength > 0 ? countText(queueLength, "song") + " in the queue" : "The queue is empty" }]
  var shown = apple ? playlists.filter(function(playlist) { return !isMusicRecent(playlist) }) : playlists
  var sorted = shown.slice().sort(function(a, b) {
    if (apple && isFavorites(a) !== isFavorites(b)) return isFavorites(a) ? -1 : 1
    return nameOf(a).toLowerCase() < nameOf(b).toLowerCase() ? -1 : 1
  })
  if (apple) rows.push(recentRow("YOUR PLAYLISTS"))
  sorted.forEach(function(playlist, i) {
    var row = playlistRow(playlist, i === 0 && !apple ? "YOUR PLAYLISTS" : "")
    if (apple && isFavorites(playlist)) row.lead = "󰓎"
    rows.push(row)
  })
  if (playlists.length === 0)
    rows.push({ kind: "note", lead: "󰋼", title: "No " + service + " playlists yet",
      subtitle: "Press A on a song, album or artist to start one" })
  return { rows: rows, info: {
    title: service + " playlists", subtitle: playlists.length === 0 ? "None yet" : countText(playlists.length, "playlist") } }
}

// A genre: Apple Music's charts for it.
function genreView(genre, data) {
  var rows = []
  ;(data.albums || []).forEach(function(album, i) { rows.push(albumRow(album, i === 0 ? "TOP ALBUMS" : "")) })
  ;(data.songs || []).forEach(function(song, i) { rows.push(songRow(song, i === 0 ? "TOP SONGS" : "")) })
  return { rows: rows, info: { title: genre.name, subtitle: "Genre · Apple Music charts",
    emptyText: "Apple Music has no charts for this genre." } }
}

// A library genre's albums as its artists, each { name, id, albums }, in
// the bridge's order (by artist, then year), and its compilations: albums
// marked so, by "Various Artists", or by an artist with no id to open.
function libraryGenreArtists(albums) {
  var artists = []
  var byName = Object.create(null)
  var compilations = []
  albums.forEach(function(album) {
    var name = album.artist || ""
    if (album.isCompilation === true || name === "" || /^(various|various artists|va)$/i.test(name.trim())) {
      compilations.push(album)
      return
    }
    var key = foldKey(name)
    var entry = byName[key]
    if (!entry) {
      entry = byName[key] = { name: name, id: "", albums: [] }
      artists.push(entry)
    }
    if (entry.id === "" && album.artistId) entry.id = album.artistId
    entry.albums.push(album)
  })
  return { artists: artists.filter(function(entry) {
    if (entry.id === "") compilations = compilations.concat(entry.albums)
    return entry.id !== ""
  }), compilations: compilations }
}

// One of your library's genres (GET /genres/library/{id}), as a local
// genre is: Shuffle its songs, its artists (each with the cover of their
// first album), then one row for its compilations. year: Time Machine's,
// whose filter (TimeMachine.filterLibraryGenre) data has been through.
function libraryGenreView(genre, data, year) {
  var albums = data.albums || []
  var songs = data.songs || []
  var split = libraryGenreArtists(albums)
  var rows = []
  if (songs.length > 0)
    rows.push({ kind: "shuffleall", lead: "󰒟", title: "Shuffle all songs",
      subtitle: countText(songs.length, "song") + " · " + formatTotal(totalSeconds(songs)),
      items: songs.map(function(song) { return { kind: "song", id: song.id, source: "library" } }) })
  split.artists.forEach(function(entry, i) {
    rows.push({ kind: "artist", section: i === 0 ? "ARTISTS" : "", lead: "󰠃", title: entry.name, name: entry.name,
      subtitle: countText(entry.albums.length, "album"), apple: { kind: "artist", id: entry.id, source: "library" },
      artwork: entry.albums[0].artwork })
  })
  if (split.compilations.length > 0)
    rows.push({ kind: "compilations", section: split.artists.length === 0 ? "ARTISTS" : "", lead: "󰀥",
      title: "Compilations", name: "Compilations", subtitle: countText(split.compilations.length, "album"),
      apple: { kind: "compilations", id: genre.id, source: "library" }, artwork: split.compilations[0].artwork,
      noQueue: true })
  return { rows: rows, info: { title: genre.name,
    subtitle: join(["Genre · your library", countText(split.artists.length, "artist"), countText(albums.length, "album")]),
    emptyText: year > 0 ? "None of your " + genre.name + " songs are from " + year + " or before (Time Machine)."
      : "No songs in your library have this genre." } }
}

// A library genre's compilations, as album rows.
function libraryCompilationsView(genre, data, year) {
  var albums = libraryGenreArtists(data.albums || []).compilations
  return { rows: albums.map(function(album) { return albumRow(album, "") }), info: { title: "Compilations",
    subtitle: join([genre.name, countText(albums.length, "album")]),
    emptyText: year > 0 ? "None of them are from " + year + " or before (Time Machine)." : "No compilations in this genre." } }
}

// The bridge's queue as queue rows; index is the position in the whole queue.
function queueRows(status) {
  var offset = status.queueOffset || 0
  return (status.queue || []).map(function(song, i) {
    return { kind: "queue", index: offset + i, lead: String(offset + i + 1), title: titleOf(song), name: song.title,
      subtitle: join([song.artist, song.album]), detail: formatTime(song.duration),
      file: songKey(song), apple: ref(song), artwork: song.artwork, item: song,
      playing: status.state !== "stopped" && offset + i === status.queueIndex }
  })
}

// The current song, as mpd's currentsong would have it.
function songAsMpd(song) {
  if (!song) return {}
  return { file: songKey(song), title: song.title || "", artist: song.artist || "", album: song.album || "",
    date: yearOf(song), genre: (song.genres || [])[0] || "" }
}

// The bridge's status, as mpd's status would have it, with the volume given
// (mpd's, or Spotify's own).
// Playing on another machine (status.elsewhere) is paused here.
function statusAsMpd(status, volume) {
  var state = status.state === "playing" && !status.elsewhere ? "play"
    : status.state === "playing" || status.state === "paused" ? "pause" : "stop"
  return { state: state, volume: volume, elapsed: status.position || 0,
    duration: status.song ? status.song.duration || 0 : 0,
    song: status.song ? status.queueIndex : -1, songId: status.song ? songKey(status.song) : "",
    random: status.shuffle === true, repeat: status.repeat === "all" || status.repeat === "one",
    single: false, consume: false, queueLength: status.queueLength || 0, updating: false, error: "" }
}

// Badges for the now playing card: Explicit. No sound format: the bridge's
// MusicKit player streams Apple's 256 kbps AAC whatever the catalog offers
// (its audioTraits), and its status audioVariant stays null.
function badges(song) {
  if (!song) return ""
  return song.explicit ? "Explicit" : ""
}

if (typeof module !== "undefined") {
  module.exports = {
    streamBase: streamBase,
    streamSecret: streamSecret,
    streamAt: streamAt,
    origin: origin,
    versionBelow: versionBelow,
    bridgeStream: bridgeStream,
    isStream: isStream,
    artUrl: artUrl,
    nameOf: nameOf,
    ref: ref,
    songKey: songKey,
    formatTime: formatTime,
    formatTotal: formatTotal,
    songRow: songRow,
    albumRow: albumRow,
    artistRow: artistRow,
    playlistRow: playlistRow,
    genreRow: genreRow,
    matchGenres: matchGenres,
    foldKey: foldKey,
    searchRows: searchRows,
    albumView: albumView,
    artistView: artistView,
    findArtist: findArtist,
    mergedArtistView: mergedArtistView,
    playlistView: playlistView,
    playlistsView: playlistsView,
    recentView: recentView,
    genreView: genreView,
    libraryGenreArtists: libraryGenreArtists,
    libraryGenreView: libraryGenreView,
    libraryCompilationsView: libraryCompilationsView,
    queueRows: queueRows,
    songAsMpd: songAsMpd,
    statusAsMpd: statusAsMpd,
    badges: badges
  }
}
