import QtQuick
import Quickshell.Io

// Whether what listens on 127.0.0.1:PORT is this account's. Any account can
// bind a free loopback port first (while omarock-spotify or omarock-sxm is
// down, say), and would then get omarock's requests and choose its answers.
// Every listening socket on the port counts, from /proc/net/tcp and tcp6,
// whatever its address: a connection to 127.0.0.1 reaches more than
// 127.0.0.1's own and the wildcard's (an IPv6 socket on ::ffff:0.0.0.0 takes
// it too, and is listed only in tcp6, in IPv6's form), so no list of
// addresses is safe to rely on. Ours only if every one is this account's.
// verify(then) checks again, then calls then(): a check asked for while one
// runs waits for the next run, so it never trusts a look taken before it
// was asked, and they're answered in the order asked. One that can't run
// finds nobody's: not ours.
Job {
  id: check

  deadline: 5000
  property int port: 0
  // The port the last look was at: ours and owner are about it. A caller
  // whose port has changed since it asked (another address in the
  // settings) asks again, rather than send to the new one on the old look.
  property int checked: 0
  property bool ours: false
  // The account that holds the port instead, or "" (ours, or nobody's).
  property string owner: ""
  // Waiting on the run going on, and on the one after it.
  property var waiting: []
  property var next: []

  // The rule, the same as the tools' (held_by_other): p is the port in
  // hex, as /proc/net lists it.
  readonly property string rule: '$4 == "0A" && $2 ~ (":" p "$") {print $8}'

  function verify(then) {
    if (check.running) {
      check.next = check.next.concat([then || null])
      return
    }
    check.waiting = check.waiting.concat([then || null])
    check.start()
  }
  function start() {
    check.checked = check.port
    check.running = true
  }

  // A request that found nothing there (the connection refused or cut): the
  // port may change hands next, so nothing goes to it on that look.
  function forget() { check.ours = false }

  onRunningChanged: {
    if (check.running || check.next.length === 0) return
    Qt.callLater(function() {
      if (!check || check.running || check.next.length === 0) return
      check.waiting = check.next
      check.next = []
      check.start()
    })
  }

  command: ["sh", "-c", "id -u; awk -v p=\"$1\" \"$2\" /proc/net/tcp /proc/net/tcp6 | sort -u | head -n 8",
    "sh", ("0000" + check.port.toString(16).toUpperCase()).slice(-4), check.rule]
  stdout: StdioCollector {
    onStreamFinished: {
      var lines = text.split("\n").filter(function(l) { return l !== "" })
      var me = lines.shift() || ""
      var other = lines.filter(function(uid) { return uid !== me })[0] || ""
      check.ours = lines.length > 0 && other === ""
      check.owner = other
      var waiting = check.waiting
      check.waiting = []
      waiting.forEach(function(then) { if (then) then() })
    }
  }
}
