// Panel.qml's settings writer (settingsWrite), run as the panel runs it, in a
// scratch folder: the changes it's given put into settings.json as the file
// is then, holding omarock's folder's lock, and only if the file still holds
// what was read.
const test = require("node:test")
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { spawn, spawnSync } = require("node:child_process")

const root = path.join(__dirname, "..")
const qml = fs.readFileSync(path.join(root, "Panel.qml"), "utf8")
const texts = { settingsUnreadableText: "unreadable", settingsInvalidText: "invalid" }
const script = Function("root", "return " + /readonly property string settingsWrite: (\[[\s\S]*?\])\.join\("\\n"\)/.exec(qml)[1])(texts).join("\n")

function scratch(content) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "omarock-settings-"))
  if (content !== undefined) fs.writeFileSync(path.join(dir, "settings.json"), content)
  return dir
}
function save(dir, changes, env) {
  return spawnSync("sh", ["-c", script, "sh", dir], { input: JSON.stringify(changes) + "\n", encoding: "utf8", env: env || process.env })
}
function read(dir) { return JSON.parse(fs.readFileSync(path.join(dir, "settings.json"), "utf8")) }

test("only the changes go into the file; what else is in it stays, in its order", () => {
  const dir = scratch(JSON.stringify({ theirs: 1, closeOnLeave: true, maxLabelWidth: 300 }) + "\n")
  const r = save(dir, { closeOnLeave: false, timeMachineYear: 0 })
  assert.equal(r.status, 0, r.stderr)
  assert.deepEqual(read(dir), { theirs: 1, closeOnLeave: false, maxLabelWidth: 300, timeMachineYear: 0 })
  assert.deepEqual(Object.keys(read(dir)), ["theirs", "closeOnLeave", "maxLabelWidth", "timeMachineYear"])
  assert.deepEqual(fs.readdirSync(dir), ["settings.json"])
})

test("no file yet, or an empty one: the changes alone; a new file yours alone, an old one keeping its mode", () => {
  for (const content of [undefined, "", "  \n"]) {
    const dir = scratch(content)
    if (content !== undefined) fs.chmodSync(path.join(dir, "settings.json"), 0o640)
    assert.equal(save(dir, { radio: false }).status, 0)
    assert.deepEqual(read(dir), { radio: false })
    assert.equal(fs.statSync(path.join(dir, "settings.json")).mode & 0o777, content === undefined ? 0o600 : 0o640)
  }
})

test("a file that isn't settings isn't written over, and says why", () => {
  for (const content of ['{"closeOnLeave": true,\n', "[1, 2]\n", '{"a": 1} {"b": 2}\n']) {
    const dir = scratch(content)
    const r = save(dir, { radio: false })
    assert.equal(r.status, 3)
    assert.equal(r.stderr.trim(), "invalid")
    assert.equal(fs.readFileSync(path.join(dir, "settings.json"), "utf8"), content)
    assert.deepEqual(fs.readdirSync(dir), ["settings.json"])
  }
})

test("changed by something else between the read and the move: read again, both changes kept", () => {
  const dir = scratch(JSON.stringify({ closeOnLeave: true }) + "\n")
  // A jq that, the first time, has the file changed meanwhile (as ./install
  // or an editor might), then does its work.
  const bin = fs.mkdtempSync(path.join(os.tmpdir(), "omarock-bin-"))
  const flag = path.join(bin, "once")
  fs.writeFileSync(path.join(bin, "jq"), `#!/bin/sh
if [ ! -e "${flag}" ]; then : >"${flag}"; printf '{"closeOnLeave": true, "installer": 2}\\n' >"${dir}/settings.json"; fi
exec /usr/bin/jq "$@"
`, { mode: 0o755 })
  const r = save(dir, { closeOnLeave: false }, Object.assign({}, process.env, { PATH: bin + ":" + process.env.PATH }))
  assert.equal(r.status, 0, r.stderr)
  assert.deepEqual(read(dir), { closeOnLeave: false, installer: 2 })
})

test("one writer at a time: it waits for omarock's folder's lock", async () => {
  const dir = scratch(JSON.stringify({ closeOnLeave: true }) + "\n")
  const holder = spawn("flock", [dir, "sleep", "1"])
  while (spawnSync("flock", ["-n", dir, "true"]).status === 0) await new Promise(r => setTimeout(r, 20))
  const started = Date.now()
  assert.equal(save(dir, { closeOnLeave: false }).status, 0)
  assert.ok(Date.now() - started > 700, "waited " + (Date.now() - started) + " ms")
  assert.deepEqual(read(dir), { closeOnLeave: false })
  await new Promise(r => holder.on("exit", r))
})

test("./install's settings writes wait for the same lock", async () => {
  const install = fs.readFileSync(path.join(root, "install"), "utf8")
  const lock = /^with_settings_lock\(\) \{.*\}$/m.exec(install)[0]
  const dir = scratch()
  const holder = spawn("flock", [dir, "sleep", "1"])
  while (spawnSync("flock", ["-n", dir, "true"]).status === 0) await new Promise(r => setTimeout(r, 20))
  const started = Date.now()
  const r = spawnSync("bash", ["-c", `config=$1\n${lock}\nwith_settings_lock touch "$1/written"`, "bash", dir], { encoding: "utf8" })
  assert.equal(r.status, 0, r.stderr)
  assert.ok(Date.now() - started > 700, "waited " + (Date.now() - started) + " ms")
  assert.ok(fs.existsSync(path.join(dir, "written")))
  await new Promise(r => holder.on("exit", r))
})

test("a link is written through, its file keeping its mode; one into a folder that isn't there is left alone", () => {
  const dir = scratch()
  const dots = fs.mkdtempSync(path.join(os.tmpdir(), "omarock-dots-"))
  fs.writeFileSync(path.join(dots, "settings.json"), JSON.stringify({ theirs: 1 }) + "\n", { mode: 0o644 })
  fs.chmodSync(path.join(dots, "settings.json"), 0o644)
  fs.symlinkSync(path.join(dots, "settings.json"), path.join(dir, "settings.json"))
  assert.equal(save(dir, { radio: false }).status, 0)
  assert.ok(fs.lstatSync(path.join(dir, "settings.json")).isSymbolicLink())
  assert.deepEqual(read(dots), { theirs: 1, radio: false })
  assert.equal(fs.statSync(path.join(dots, "settings.json")).mode & 0o777, 0o644)
  assert.deepEqual(fs.readdirSync(dots), ["settings.json"])
  fs.unlinkSync(path.join(dir, "settings.json"))
  fs.symlinkSync(path.join(dots, "gone/settings.json"), path.join(dir, "settings.json"))
  const r = save(dir, { radio: false })
  assert.equal(r.status, 3)
  assert.match(r.stderr, /in a folder that isn't there/)
})

test("its ACL and group kept; never its folder's default ACL instead", () => {
  const dir = scratch(JSON.stringify({ theirs: 1 }) + "\n")
  const file = path.join(dir, "settings.json")
  if (spawnSync("setfacl", ["-m", "u:nobody:r,g::-,m::r", "--", file]).status !== 0) return
  const acl = () => spawnSync("getfacl", ["-cnp", "--", file], { encoding: "utf8" }).stdout
  const before = acl()
  assert.equal(save(dir, { radio: false }).status, 0)
  assert.equal(acl(), before)
  assert.equal(fs.statSync(file).gid, process.getgid())
  spawnSync("setfacl", ["-b", "--", file])
  fs.chmodSync(file, 0o640)
  spawnSync("setfacl", ["-d", "-m", "u:nobody:r", "--", dir])
  assert.equal(save(dir, { radio: true }).status, 0)
  assert.doesNotMatch(acl(), /user:\d+:/)
  assert.equal(fs.statSync(file).mode & 0o777, 0o640)
})
