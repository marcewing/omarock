import QtQuick
import Quickshell.Io

// A command given its input on stdin, never on its command line, where other
// accounts on this machine can read it (ps). It's how the panel writes its
// files: the settings (which can hold the Apple Music stream's private
// address), History and its caches, and HTTP (Fetch.qml). feed() runs it;
// the input is written as it starts, then stdin closes. A Job: it has a
// deadline, and a start that fails ends as an exit.
Job {
  id: root

  property string input: ""

  function feed(command, text) {
    root.command = command
    root.input = text
    root.stdinEnabled = true
    root.running = true
  }

  // A file of omarock's (name, in the folder dir) replaced by text, yours
  // alone: written into a new file beside it, whose name no one can have
  // put a link at (mktemp), then moved into its place. Whatever stops it
  // leaves nothing behind.
  readonly property string replaceScript: [
    'umask 077',
    'mkdir -p -- "$1" && tmp=$(mktemp -- "$1/$2.XXXXXX") || exit 1',
    'trap \'rm -f -- "$tmp"; exit 1\' HUP INT TERM',
    'cat >"$tmp" && mv -T -- "$tmp" "$1/$2" && exit 0',
    'rm -f -- "$tmp"; exit 1'
  ].join("\n")
  function replaceFile(dir, name, text) {
    root.feed(["sh", "-c", root.replaceScript, "sh", dir, name], text)
  }

  onStarted: {
    write(root.input)
    root.input = ""
    root.stdinEnabled = false
  }
}
