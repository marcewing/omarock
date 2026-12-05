// ListenerCheck.qml's rule, run as the panel runs it (awk over /proc/net/tcp
// and tcp6), on lines as the kernel writes them: every listening socket on
// the port counts, whatever its address. An IPv6 socket on ::ffff:0.0.0.0
// takes connections to 127.0.0.1 and is listed only in tcp6, in IPv6's form,
// so a rule naming addresses (127.0.0.1's, the wildcards') missed it.
const test = require("node:test")
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { execFileSync } = require("node:child_process")

const root = path.join(__dirname, "..")
const qml = fs.readFileSync(path.join(root, "ListenerCheck.qml"), "utf8")
const rule = /readonly property string rule: '([^']*)'/.exec(qml)[1]

const ME = "1000", OTHER = "100000"
const HEAD4 = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode"
const HEAD6 = "  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode"
// One /proc/net line: local and remote "ADDR:PORT", the state ("0A" listening), the uid.
const row = (i, local, remote, st, uid) =>
  `   ${i}: ${local} ${remote} ${st} 00000000:00000000 00:00000000 00000000 ${uid.padStart(5)}        0 ${4242 + i} 1 0000000000000000 100 0 0 10 0`

// The uids the rule lists for the port, from these tcp and tcp6 lines.
function listed(port, tcp, tcp6) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "omarock-listener-"))
  try {
    fs.writeFileSync(path.join(dir, "tcp"), [HEAD4, ...tcp].join("\n") + "\n")
    fs.writeFileSync(path.join(dir, "tcp6"), [HEAD6, ...tcp6].join("\n") + "\n")
    const hex = ("0000" + port.toString(16).toUpperCase()).slice(-4)
    return execFileSync("awk", ["-v", "p=" + hex, rule, path.join(dir, "tcp"), path.join(dir, "tcp6")], { encoding: "utf8" })
      .split("\n").filter(Boolean)
  } finally {
    fs.rmSync(dir, { recursive: true, force: true })
  }
}

const V4_ANY = "00000000:0000", V6_ANY = "00000000000000000000000000000000:0000"

test("the rule is the one the tools use", () => {
  assert.equal(rule, '$4 == "0A" && $2 ~ (":" p "$") {print $8}')
})

test("a squatter on ::ffff:0.0.0.0 is found (it takes 127.0.0.1's connections)", () => {
  assert.deepEqual(listed(8720, [], [row(0, "0000000000000000FFFF000000000000:2210", V6_ANY, "0A", OTHER)]), [OTHER])
})

test("every listening address on the port counts, ours and others'", () => {
  const tcp = [
    row(0, "0100007F:2210", V4_ANY, "0A", ME),           // 127.0.0.1, ours
    row(1, "0200007F:2210", V4_ANY, "0A", OTHER),        // 127.0.0.2
    row(2, "0101A8C0:2210", V4_ANY, "0A", OTHER),        // 192.168.1.1
  ]
  const tcp6 = [
    row(0, "00000000000000000000000001000000:2210", V6_ANY, "0A", OTHER),  // ::1
    row(1, "0000000000000000FFFF00000100007F:2210", V6_ANY, "0A", OTHER),  // ::ffff:127.0.0.1
    row(2, "00000000000000000000000000000000:2210", V6_ANY, "0A", OTHER),  // ::
  ]
  assert.deepEqual(listed(8720, tcp, tcp6), [ME, OTHER, OTHER, OTHER, OTHER, OTHER])
})

test("only listening sockets, and only on that port", () => {
  const tcp = [
    row(0, "0100007F:2210", "0100007F:9C40", "01", OTHER),  // a connection from it, not a listener
    row(1, "0100007F:9C40", "0100007F:2210", "01", OTHER),  // a connection to it
    row(2, "0100007F:22100", V4_ANY, "0A", OTHER),          // a longer port's text
    row(3, "0100007F:A2210", V4_ANY, "0A", OTHER),
    row(4, "0100007F:2211", V4_ANY, "0A", OTHER),           // the next port
    row(5, "0100007F:2210", V4_ANY, "0A", ME),
  ]
  assert.deepEqual(listed(8720, tcp, []), [ME])
  assert.deepEqual(listed(8730, tcp, []), [])
})
