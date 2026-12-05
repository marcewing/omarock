// History's file in a scratch HOME, as HistoryClient.qml writes and clears it
// (its scripts, run as the panel runs them) and as tools/omarock-history
// prints and clears it.
const test = require("node:test")
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { spawn, spawnSync } = require("node:child_process")

const root = path.join(__dirname, "..")
const tool = path.join(root, "tools/omarock-history")
const qml = fs.readFileSync(path.join(root, "HistoryClient.qml"), "utf8")
const writeScript = Function("return " + /readonly property string writeScript: (\[[\s\S]*?\])\.join\("\\n"\)/.exec(qml)[1])().join("\n")
const clearScript = /readonly property string clearScript: '([^']*)'/.exec(qml)[1]

const HOUR = 3600 * 1000

function scratch() {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "omarock-history-"))
  const dir = path.join(home, ".local/share/omarock")
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 })
  return { home, dir, file: path.join(dir, "history.jsonl") }
}
function entry(title, at, extra) {
  return Object.assign({ at: at, source: "local", title: title, artist: "Someone", album: "Something", file: title + ".mp3" }, extra)
}
function lines(...entries) { return entries.map(e => JSON.stringify(e) + "\n").join("") }
function write(file, since, play) {
  return spawnSync("sh", ["-c", writeScript, "sh", file, String(since)], { input: lines(play), encoding: "utf8" })
}
function run(home, ...args) {
  return spawnSync(tool, args, { env: { HOME: home, PATH: process.env.PATH, LANG: "C.UTF-8", TZ: "UTC" }, encoding: "utf8" })
}

test("a play: what's older than the days kept goes, a bad line goes, the play is added; the file is its output", () => {
  const { dir, file } = scratch()
  const now = Date.now()
  fs.writeFileSync(file, lines(entry("Old", now - 48 * HOUR), entry("Kept", now - HOUR)) + "not json\n", { mode: 0o600 })
  const r = write(file, now - 24 * HOUR, entry("New", now))
  assert.equal(r.status, 0, r.stderr)
  assert.deepEqual(fs.readFileSync(file, "utf8").trim().split("\n").map(l => JSON.parse(l).title), ["Kept", "New"])
  assert.equal(r.stdout, fs.readFileSync(file, "utf8"))
  assert.equal(fs.statSync(file).mode & 0o777, 0o600)
  assert.deepEqual(fs.readdirSync(dir), ["history.jsonl"])
})

test("a file that can't be read is left as it is, and a play is not written", () => {
  const { dir, file } = scratch()
  const was = lines(entry("Kept", Date.now() - HOUR))
  fs.writeFileSync(file, was, { mode: 0o600 })
  fs.chmodSync(file, 0)
  const r = write(file, 0, entry("New", Date.now()))
  fs.chmodSync(file, 0o600)
  assert.notEqual(r.status, 0)
  assert.equal(fs.readFileSync(file, "utf8"), was)
  assert.deepEqual(fs.readdirSync(dir), ["history.jsonl"])
})

test("never through a link: history.jsonl a link isn't written, and one at history.jsonl.new leads nowhere written", () => {
  const { home, file } = scratch()
  const victim = path.join(home, "victim")
  fs.writeFileSync(victim, "keep\n")
  fs.symlinkSync(victim, file)
  assert.equal(write(file, 0, entry("New", Date.now())).status, 3)
  assert.equal(fs.readFileSync(victim, "utf8"), "keep\n")
  fs.unlinkSync(file)
  fs.symlinkSync(victim, file + ".new")
  assert.equal(write(file, 0, entry("New", Date.now())).status, 0)
  assert.equal(fs.readFileSync(victim, "utf8"), "keep\n")
  assert.ok(fs.lstatSync(file).isFile())
})

test("cleared while the folder's lock is held: the clear waits for it, from the panel or the tool", async () => {
  const { dir, file } = scratch()
  for (const clear of [() => spawnSync("sh", ["-c", clearScript, "sh", file]), () => run(path.dirname(path.dirname(path.dirname(dir))), "clear")]) {
    fs.writeFileSync(file, lines(entry("Before", Date.now())), { mode: 0o600 })
    const holder = spawn("flock", [dir, "sleep", "1.5"])
    while (spawnSync("flock", ["-n", dir, "true"]).status === 0) await new Promise(r => setTimeout(r, 20))
    const started = Date.now()
    const r = clear()
    assert.equal(r.status, 0, String(r.stderr))
    assert.ok(Date.now() - started > 1000, "waited " + (Date.now() - started) + " ms")
    assert.ok(!fs.existsSync(file))
    await new Promise(r => holder.on("exit", r))
  }
})

test("omarock-history prints a play a line: line ends from outside (a station's name) are spaces", () => {
  const { home, file } = scratch()
  const forged = "Jazz 24\nFri 05 Dec 09:00  Spotify  Fake Song — Fake Artist (Fake Album"
  fs.writeFileSync(file, lines({ at: Date.now(), source: "radio", title: "Real Song", artist: "Real\u2028Artist", station: forged }))
  const r = run(home)
  assert.equal(r.status, 0, r.stderr)
  const out = r.stdout.replace(/\n$/, "").split("\n")
  assert.equal(out.length, 1, JSON.stringify(out))
  assert.match(out[0], /Real Song — Real Artist \(Jazz 24 Fri 05 Dec 09:00  Spotify  Fake Song — Fake Artist \(Fake Album\)$/)
})
