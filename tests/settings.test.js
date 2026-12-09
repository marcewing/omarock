const test = require("node:test")
const assert = require("node:assert/strict")
const Settings = require("../Settings.js")

test("a value comes from settings.json, else the widget's settings, else its default", () => {
  assert.equal(Settings.value({ spotify: true }, { spotify: false }, "spotify"), true)
  assert.equal(Settings.value({}, { spotify: true }, "spotify"), true)
  assert.equal(Settings.value({ spotify: null }, {}, "spotify"), false)
  assert.equal(Settings.value(null, null, "lookup"), "Apple Music")
  assert.equal(Settings.value({}, {}, "socket", "/run/x"), "/run/x")
  assert.equal(Settings.value({ appleIdleStop: 0 }, { appleIdleStop: 60 }, "appleIdleStop"), 0)
})

test("Spotify's sign-in row: Sign in, and once signed in, Sign out", () => {
  const out = row(Settings.shown({ spotify: { setUp: true } }), "spotifyLogin")
  assert.equal(out.button, "Sign in")
  const signed = row(Settings.shown({ spotify: { setUp: true, signedIn: true } }), "spotifyLogin")
  assert.equal(signed.button, "Sign out")
  assert.equal(signed.label, "Signed in to Spotify")
  assert.equal(signed.type, "action")
})

test("the file-only settings aren't on the screen, and still apply from the file", () => {
  const all = { local: { setUp: true }, spotify: { setUp: true }, sxm: { setUp: true }, apple: { setUp: true }, sound: { setUp: true } }
  const fileOnly = ["socket", "spotifyService", "sxmService", "radioBrowser", "appleTokenFile", "appleBridge", "appleStream", "appleRejoin",
    "chartSource", "timeMachineYear", "historyAfter"]
  assert.ok(!keys(Settings.shown(all)).some(k => fileOnly.includes(k)))
  assert.ok(!Settings.groups.some(g => g.title === "ADVANCED"))
  assert.equal(Settings.value({ socket: "/run/mpd/socket" }, {}, "socket", ""), "/run/mpd/socket")
  assert.equal(Settings.value({}, { sxmService: "http://127.0.0.1:9" }, "sxmService", ""), "http://127.0.0.1:9")
})

test("the file parses to settings, or none; withValue changes one and keeps the rest", () => {
  const file = Settings.parse('{"radio": true, "theirs": 1}')
  assert.deepEqual(Settings.withValue(file, "spotify", false), { radio: true, theirs: 1, spotify: false })
  assert.deepEqual(file, { radio: true, theirs: 1 })
  assert.deepEqual(Settings.parse(""), {})
  assert.deepEqual(Settings.parse("not json"), {})
  assert.deepEqual(Settings.parse("[1]"), {})
  assert.deepEqual(Settings.withValue(null, "radio", false), { radio: false })
})

test("a file that isn't settings is unreadable, and isn't written over; an empty one is just none yet", () => {
  for (const text of ["not json", '{"radio": true,}', "[1]", "null", "42", '"radio"', "{} x"])
    assert.equal(Settings.unreadable(text), true, JSON.stringify(text))
  for (const text of ["", " \n", undefined, null, "{}", '{"radio": true}\n'])
    assert.equal(Settings.unreadable(text), false, JSON.stringify(text))
})

test("defaults cover the stored settings only: a source's switch, not the sound output's line", () => {
  assert.ok(!("tuiCommand" in Settings.defaults))
  assert.equal(Settings.defaults.maxLabelWidth, 300)
  assert.equal(Settings.defaults.spotify, false)
  assert.ok(!("sxmPassword" in Settings.defaults) && !("musicFolder" in Settings.defaults) && !("sound" in Settings.defaults))
})

test("Time Machine is off until switched on, in a group of its own; the year is in the file only", () => {
  assert.equal(Settings.defaults.timeMachine, false)
  assert.equal(row(Settings.shown({}), "timeMachine").type, "boolean")
  assert.deepEqual(Settings.groups.find(g => g.title === "TIME MACHINE").keys, ["timeMachine"])
  assert.ok(!("timeMachineYear" in Settings.defaults))
  assert.equal(Settings.value({ timeMachineYear: 1996 }, {}, "timeMachineYear", 0), 1996)
  assert.match(row(Settings.shown({}), "lookup").description, /Top 100/)
})

test("History is on, for 7 days, both settings; and a button clears it", () => {
  assert.equal(Settings.defaults.history, true)
  assert.equal(Settings.defaults.historyDays, 7)
  assert.deepEqual(Settings.groups.find(g => g.title === "HISTORY").keys, ["history", "historyDays", "historyClear"])
  const days = row(Settings.shown({}), "historyDays")
  assert.equal(days.type, "integer")
  assert.ok(days.min === 1 && days.max === 90)
  assert.equal(row(Settings.shown({}), "historyClear").type, "action")
})

const keys = rows => rows.map(r => r.key)
const row = (rows, key) => rows.find(r => r.key === key)

test("a source not set up: its Set up button, and none of its other rows", () => {
  const rows = Settings.shown({ local: { setUp: true } })
  const spotify = row(rows, "spotify")
  assert.equal(spotify.type, "action")
  assert.equal(spotify.button, "Set up…")
  assert.match(spotify.description, /Premium/)
  for (const key of ["spotifyClient", "soloistKey", "spotifyLogin", "spotifyRemove", "spotifyUpdate", "sxmPassword",
    "bridgePair", "appleRemove", "soundRemove"])
    assert.ok(!keys(rows).includes(key), key)
  assert.equal(row(rows, "sound").button, "Set up…")
  assert.ok(keys(rows).includes("musicFolder") && keys(rows).includes("radio"))
})

test("a source set up: its switch, its settings and Remove; the sound output a line", () => {
  const rows = Settings.shown({ spotify: { setUp: true }, sound: { setUp: true } })
  assert.equal(row(rows, "spotify").type, "boolean")
  assert.ok(Settings.stored(row(rows, "spotify")))
  assert.ok(["spotifyClient", "soloistKey", "spotifyLogin", "spotifyRemove"].every(k => keys(rows).includes(k)))
  assert.ok(!keys(rows).includes("spotifyUpdate"))
  assert.equal(row(rows, "sound").type, "info")
  assert.ok(keys(rows).includes("soundRemove"))
  assert.equal(row(rows, "siriusXM").type, "action")
})

test("Fix while something's wrong, else Update while one waits", () => {
  const fix = row(Settings.shown({ sxm: { setUp: true, attention: "Can't reach omarock-sxm", update: true } }), "sxmUpdate")
  assert.equal(fix.button, "Fix…")
  assert.equal(fix.label, "Set SiriusXM up again")
  const update = row(Settings.shown({ spotify: { setUp: true, update: "Soloist stops working in 9 days" } }), "spotifyUpdate")
  assert.equal(update.button, "Update…")
  assert.equal(update.description, "Soloist stops working in 9 days")
  assert.match(row(Settings.shown({ sound: { setUp: true, update: true } }), "soundUpdate").description, /sound output has changes to install/)
  assert.match(row(Settings.shown({ spotify: { setUp: true, update: true } }), "spotifyUpdate").description, /Spotify service/)
  assert.ok(!keys(Settings.shown({ spotify: { setUp: false, update: true } })).includes("spotifyUpdate"))
})

test("local music's Set up shows only while mpd can't be reached; every row is in a group", () => {
  assert.ok(keys(Settings.shown({ local: { setUp: false } })).includes("localSetUp"))
  assert.ok(!keys(Settings.shown({ local: { setUp: true } })).includes("localSetUp"))
  const grouped = Settings.groups.flatMap(g => g.keys)
  assert.deepEqual([...grouped].sort(), Settings.schema.map(f => f.key).sort())
  assert.deepEqual(Object.keys(Settings.pieces).sort(), ["apple", "local", "radio", "sound", "spotify", "sxm"])
})

test("the settings' tabs: omarock's own groups first, then a tab for each piece set up on its own", () => {
  assert.deepEqual(Settings.tabs, ["omarock", "Apple Music", "SiriusXM", "Spotify", "Sound"])
  assert.ok(Settings.groups.every(g => Settings.tabs.includes(g.tab)))
  assert.deepEqual(Settings.groups.filter(g => g.tab === "omarock").map(g => g.title),
    ["YOUR MUSIC AND THE RADIO", "HISTORY", "TIME MACHINE", "THE PANEL AND THE BAR"])
  // A source's own tab names it: its group has no heading.
  for (const [tab, first] of [["Apple Music", "appleMusic"], ["SiriusXM", "siriusXM"], ["Spotify", "spotify"], ["Sound", "sound"]]) {
    const groups = Settings.groups.filter(g => g.tab === tab)
    assert.equal(groups.length, 1)
    assert.equal(groups[0].title, "")
    assert.equal(groups[0].keys[0], first)
  }
})

test("the radio's relay: Fix… when it's missing or stopped, Update… when it's out of date, nothing when it's fine", () => {
  const row = states => Settings.shown(states).find(f => f.key === "radioUpdate")
  assert.equal(row({ radio: { setUp: true } }), undefined)
  assert.equal(row({ radio: { setUp: true, attention: "omarock-radio isn't running" } }).button, "Fix…")
  assert.equal(row({ radio: { setUp: true, update: true } }).button, "Update…")
  assert.equal(row({ radio: { setUp: false, update: true } }), undefined)
})

test("the music folder has Rescan beside it, and its tab's dot while mpd has no songs", () => {
  const folder = row(Settings.shown({ local: { setUp: true, attention: "" } }), "musicFolder")
  assert.equal(folder.button, "Rescan")
  assert.equal(folder.action, "rescanLibrary")
  assert.ok(!folder.flagged)
  const empty = row(Settings.shown({ local: { setUp: true, attention: "mpd has no songs, and your music folder isn't there" } }), "musicFolder")
  assert.equal(empty.flagged, true)
  assert.equal(empty.detail, "Your music folder: mpd has no songs, and your music folder isn't there")
  assert.equal(empty.type, "folder")
})
