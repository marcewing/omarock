import QtQuick
import Quickshell.Io
import "History.js" as History

// History's file (History.js): ~/.local/share/omarock/history.jsonl, a line
// of JSON a play. Read when the list opens. A play is added by writing the
// file again: what's in it, less what's older than the days kept, then the
// play. Only one panel adds (Keeper.js): framework's two bars would each add
// every play. Reads and writes go in order, one at a time.
Item {
  id: root

  property string path: ""
  property int days: 7
  // The last days' entries, oldest first, as last read or written here.
  property var entries: []

  // The list to show again: read, added to, cleared.
  signal changed()

  // Writing the file, and clearing it, hold a lock on its folder, which
  // tools/omarock-history clear takes too: a play written as History is
  // cleared lands before the clear or after it, never with what the clear
  // took out. A play is written in one go: the file as it is, less what's
  // older than $2, then the play (stdin), into a new file beside it (mktemp),
  // moved into its place. A read that fails writes nothing, and a file that's
  // a link isn't written through. What it wrote is its output.
  readonly property string writeScript: [
    'umask 077',
    'f=$1; d=${f%/*}',
    'mkdir -p -- "$d" && exec 9<"$d" && flock -w 10 9 || exit 1',
    '[ ! -L "$f" ] || exit 3',
    'tmp=$(mktemp -- "$f.XXXXXX") || exit 1',
    'trap \'rm -f -- "$tmp"; exit 1\' HUP INT TERM',
    'if [ ! -e "$f" ] || jq -c -R --argjson since "$2" \'fromjson? | select(type == "object" and (.at | type) == "number" and .at >= $since)\' "$f" >"$tmp"; then',
    '  cat >>"$tmp" && mv -T -- "$tmp" "$f" && exec cat -- "$f"',
    'fi',
    'rm -f -- "$tmp"; exit 1'
  ].join("\n")
  readonly property string clearScript: 'd=${1%/*}; [ -d "$d" ] || exit 0; exec 9<"$d" && flock -w 10 9 && rm -f -- "$1"'

  function read(callback) {
    root.run(["sh", "-c", '[ -e "$1" ] || exit 0; exec cat -- "$1"', "sh", root.path], function(text, code) {
      // A read that failed leaves the list as it was.
      if (code === 0) {
        root.entries = History.prune(History.parse(text), Date.now(), root.days)
        root.changed()
      }
      if (callback) callback(root.entries)
    })
  }

  function add(entry) {
    if (root.path === "") return
    var since = Date.now() - Math.max(1, root.days) * 24 * 3600 * 1000
    root.run(["sh", "-c", root.writeScript, "sh", root.path, String(Math.floor(since))], function(text, code) {
      if (code !== 0) return
      root.entries = History.prune(History.parse(text), Date.now(), root.days)
      root.changed()
    }, History.line(entry) + "\n")
  }

  // callback(whether it's cleared).
  function clear(callback) {
    root.run(["sh", "-c", root.clearScript, "sh", root.path], function(text, code) {
      if (code === 0) {
        root.entries = []
        root.changed()
      }
      if (callback) callback(code === 0)
    })
  }

  // ---------- One command at a time; callback(its output, its exit code) ----------
  // What's written goes on the command's stdin (input), never its command
  // line (StdinProcess).

  property var queue: []
  function run(command, callback, input) {
    root.queue = root.queue.concat([{ command: command, callback: callback || null, input: input || "" }])
    root.next()
  }
  function next() {
    if (process.running || root.queue.length === 0) return
    process.current = root.queue[0]
    root.queue = root.queue.slice(1)
    process.output = ""
    process.feed(process.current.command, process.current.input)
  }
  StdinProcess {
    id: process
    property var current: null
    property string output: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: process.output = text
    }
    stderr: StdioCollector {}
    onExited: function(exitCode) {
      var callback = process.current ? process.current.callback : null
      process.current = null
      // Gone with a plugin reload, mid-command.
      if (!root || typeof root.next !== "function") return
      if (callback) callback(process.output, exitCode)
      Qt.callLater(root.next)
    }
  }
}
