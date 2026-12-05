#!/bin/zsh
# Where the bridge lets its Icecast listen (0.15.1, failing closed from 0.15.2), and which
# Icecast and files it acts on (0.16.0): IcecastConfig.check, which reads a user's own
# icecast.xml before Icecast is started with it, IcecastConfig.prepare, which never writes
# over one (nor through a link, nor into a file swapped in after its check), Icecast.launch,
# which runs Icecast with the bytes that were checked, Icecast.stop, which stops only the
# Icecast the bridge started, and Icecast.exposedPorts and Icecast.connect, which check
# what a running Icecast listens on and whose it is. Also the secrets, bridge.log and the
# support folder, which are never written through a link. Built on their own with swiftc;
# the support folder is a scratch one (OMAROCK_BRIDGE_SUPPORT), so nothing of the live
# bridge is read. Homebrew's icecast runs with throwaway configs on free ports, never 8000.
#
#   apple-bridge/test-icecast.zsh
setopt nounset pipefail
bridge_dir=${0:A:h}
(( $+commands[icecast] )) || { print "no icecast here (brew install icecast)"; exit 1; }
scratch=$(mktemp -d)
pids=()
trap 'kill $pids 2>/dev/null; rm -rf "$scratch"' EXIT
export OMAROCK_BRIDGE_SUPPORT=$scratch/support
failed=0

check() {  # name, ok (0/1), detail
  if (( $2 == 0 )); then print -r -- "ok   $1"; else print -r -- "FAIL $1: $3"; failed=1; fi
}

cat >"$scratch/main.swift" <<'EOF'
import Foundation
// check FILE: "ok", "exposed: why" or "unchecked: why". check: the support folder's.
// prepare EXE: writes the support folder's icecast.xml as the bridge does, then checks it.
// ports PID: the ports it listens on beyond loopback, or "nil". holder EXE PORT: who
// takes a connection to 127.0.0.1:PORT. listings PID N PORT: N listings, as "complete
// (with PORT) / nil / wrong". race EXE swap|link N: prepare N times while another thread
// swaps icecast.xml with a user's file, or with a link to one; "intact" if the user's
// bytes are still there. launch EXE FILE: Icecast.launch with FILE's bytes; its pid.
// checked-launch EXE FILE: checks icecast.xml, puts FILE in its place, then launches with
// the bytes checked; its pid. stop EXE PID: whether Icecast.stop signalled it. launched
// EXE: Icecast.launched. token, support: "ok" or "error: why". log TEXT: to bridge.log.
final class Flag: @unchecked Sendable { var stop = false }
func say(_ verdict: IcecastConfig.Verdict) -> String {
    switch verdict {
    case .loopbackOnly: return "ok"
    case .exposed(let why): return "exposed: \(why)"
    case .unchecked(let why): return "unchecked: \(why)"
    }
}
let args = CommandLine.arguments
switch args[1] {
case "check" where args.count > 2:
    print(say(IcecastConfig.check(try! Data(contentsOf: URL(fileURLWithPath: args[2])))))
case "check":
    print(say(IcecastConfig.check()))
case "prepare":
    try! Paths.makeSupportPrivate()
    try! IcecastConfig.prepare(listenHost: nil, icecast: args[2])
    print(say(IcecastConfig.check()))
case "ports":
    print(Icecast.exposedPorts(pid: pid_t(args[2])!, caller: "test").map { $0.sorted().map(String.init).joined(separator: " ") } ?? "nil")
case "config":
    do { print("ok \(try Config.load().icecast)") } catch { print("error") }
case "holder":
    print(Icecast.holder(executable: args[2], port: UInt16(args[3])!, caller: "test"))
case "listings":
    let pid = pid_t(args[2])!, port = UInt16(args[4])!
    var (complete, unknown, wrong) = (0, 0, 0)
    for _ in 0..<Int(args[3])! {
        switch Icecast.exposedPorts(pid: pid, caller: "test") {
        case nil: unknown += 1
        case let ports? where ports.contains(port): complete += 1
        default: wrong += 1
        }
    }
    print("\(complete) \(unknown) \(wrong)")
case "race":
    try! Paths.makeSupportPrivate()
    let path = Paths.icecastConfig.path
    let other = Paths.support.appendingPathComponent("other.xml").path
    let target = Paths.support.appendingPathComponent("user.xml").path
    let user = Data("<icecast><!-- the user's own: no marker --></icecast>\n".utf8)
    _ = try? IcecastConfig.prepare(listenHost: "a", icecast: args[2])
    if args[3] == "link" {
        FileManager.default.createFile(atPath: target, contents: user)
        symlink(target, other)
    } else {
        FileManager.default.createFile(atPath: other, contents: user)
    }
    let flag = Flag()
    let swapper = Thread { while !flag.stop { _ = renamex_np(path, other, UInt32(RENAME_SWAP)) } }
    swapper.start()
    for i in 0..<Int(args[4])! { _ = try? IcecastConfig.prepare(listenHost: i % 2 == 0 ? "a" : "b", icecast: args[2]) }
    flag.stop = true
    Thread.sleep(forTimeInterval: 0.2)
    let files = args[3] == "link" ? [target] : [path, other]
    print(files.contains { (try? Data(contentsOf: URL(fileURLWithPath: $0))) == user } ? "intact" : "overwritten")
case "launch":
    try! Paths.makeSupportPrivate()
    let bytes = try! Data(contentsOf: URL(fileURLWithPath: args[3]))
    print(try! Icecast.launch(executable: args[2], config: bytes, output: .nullDevice) { _ in }.processIdentifier)
case "checked-launch":
    guard case .loopbackOnly(let bytes) = IcecastConfig.check() else { print("refused"); exit(1) }
    try! FileManager.default.removeItem(at: Paths.icecastConfig)
    try! FileManager.default.copyItem(at: URL(fileURLWithPath: args[3]), to: Paths.icecastConfig)
    print(try! Icecast.launch(executable: args[2], config: bytes, output: .nullDevice) { _ in }.processIdentifier)
case "stop":
    print(Icecast.stop(pid_t(args[3])!, executable: args[2]))
case "launched":
    print(Icecast.launched(executable: args[2]).map { String($0) } ?? "nil")
case "token":
    do { _ = try Secrets.token(); print("ok") } catch { print("error: \(error)") }
case "support":
    do { try Paths.makeSupportPrivate(); print("ok") } catch { print("error: \(error)") }
case "log":
    Log.info(args[2])
    Log.flush()
default:
    exit(2)
}
EOF
print "building…"
src=$bridge_dir/app/Sources
swiftc -O -swift-version 5 -o "$scratch/check" "$scratch/main.swift" \
  "$src/IcecastConfig.swift" "$src/Icecast.swift" "$src/Support.swift" || exit 1

# A config with BODY where the listeners go.
config() {
  local name=$1 body=$2
  print -r -- "<icecast>
    <limits><clients>8</clients><sources>1</sources></limits>
    <authentication><source-password>test-source</source-password><admin-password>test-admin</admin-password></authentication>
$body
    <paths><basedir>$scratch</basedir><logdir>$scratch/logs</logdir><webroot>$scratch/web</webroot></paths>
    <logging><errorlog>-</errorlog><loglevel>1</loglevel></logging>
</icecast>" >"$scratch/$name.xml"
}
verdict() { "$scratch/check" check "$scratch/$1.xml"; }

# --- The file, before Icecast runs ---
refused() {  # name, body, what the message must say
  config $1 $2
  local v=$(verdict $1)
  [[ $v == "exposed: "*"$3"*"<bind-address>127.0.0.1</bind-address>"*"or delete icecast.xml and the bridge writes its own" ]]
  check "refused: $1" $? "$v"
}
passes() {
  config $1 $2
  local v=$(verdict $1)
  [[ $v == ok ]]
  check "runs: $1" $? "$v"
}
refused no-bind-address '<listen-socket><port>8000</port></listen-socket>' \
  "listen-socket on port 8000 listens on every address"
refused network-address '<listen-socket><port>8000</port><bind-address>100.64.0.10</bind-address></listen-socket>' \
  "listen-socket on port 8000 listens on 100.64.0.10"
refused hostname '<listen-socket><port>8000</port><bind-address>localhost</bind-address></listen-socket>' \
  "listens on localhost"
refused mapped '<listen-socket><port>8000</port><bind-address>::ffff:127.0.0.1</bind-address></listen-socket>' \
  "listens on ::ffff:127.0.0.1"
refused padded '<listen-socket><port>8000</port><bind-address> 127.0.0.1</bind-address></listen-socket>' \
  "listens on  127.0.0.1"
refused second-socket '<listen-socket><port>8000</port><bind-address>127.0.0.1</bind-address></listen-socket>
    <listen-socket><port>8001</port></listen-socket>' "listen-socket on port 8001 listens on every address"
refused shoutcast '<listen-socket><port>8000</port><shoutcast-mount>/live</shoutcast-mount></listen-socket>' \
  "listen-socket on port 8000 listens on every address"
refused two-addresses '<listen-socket><port>8000</port><bind-address>127.0.0.1</bind-address><bind-address>100.64.0.10</bind-address></listen-socket>' \
  "listens on 100.64.0.10"
refused root-level '<port>8000</port>' "root-level listener on port 8000 listens on every address"
refused root-level-address '<port>8000</port><bind-address>100.64.0.10</bind-address>' \
  "root-level listener on port 8000 listens on 100.64.0.10"
refused nested-only '<paths><listen-socket><port>8000</port><bind-address>127.0.0.1</bind-address></listen-socket></paths>' \
  "root-level listener on port 8000 listens on every address"
refused comment-inside '<listen-socket><port>8000</port><bind-address>1<!-- -->00.64.0.10</bind-address></listen-socket>' \
  "listens on an address the bridge can't read"
refused element-inside '<listen-socket><port>8000</port><bind-address><a>127.0.0.1</a></bind-address></listen-socket>' \
  "listens on an address the bridge can't read"
refused prefixed '<x:listen-socket xmlns:x="urn:x"><x:port>8000</x:port></x:listen-socket>' \
  "listen-socket on port 8000 listens on every address"
passes loopback '<listen-socket><port>8000</port><bind-address>127.0.0.1</bind-address></listen-socket>'
passes loopback-v6 '<listen-socket><port>8000</port><bind-address>::1</bind-address></listen-socket>'
passes loopback-both '<listen-socket><port>8000</port><bind-address>127.0.0.1</bind-address></listen-socket>
    <listen-socket><port>8000</port><bind-address>::1</bind-address><shoutcast-mount>/live</shoutcast-mount></listen-socket>'
passes root-level-loopback '<port>8000</port><bind-address>127.0.0.2</bind-address>'
passes cdata '<listen-socket><port>8000</port><bind-address><![CDATA[127.0.0.1]]></bind-address></listen-socket>'

print -r -- '<?xml version="1.0"?>
<!DOCTYPE icecast [ <!ENTITY a "127.0.0.1"> ]>
<icecast><listen-socket><port>8000</port><bind-address>&a;</bind-address></listen-socket></icecast>' >"$scratch/doctype.xml"
v=$(verdict doctype); [[ $v == "unchecked: "*"has a DOCTYPE"* ]]; check "unchecked: doctype" $? "$v"
print -r -- '<icecast><listen-socket>' >"$scratch/broken.xml"
v=$(verdict broken); [[ $v == "unchecked: "*"isn't an Icecast config the bridge can read"* ]]; check "unchecked: broken" $? "$v"
print -r -- '<shoutcast/>' >"$scratch/other-root.xml"
v=$(verdict other-root); [[ $v == "unchecked: "*"isn't an Icecast config"* ]]; check "unchecked: another root" $? "$v"

# Only UTF-8 is checked: anything else is refused, even when it would listen on loopback.
not_utf8="unchecked: icecast.xml isn't UTF-8, so the bridge can't check where Icecast listens: save it as UTF-8, or delete icecast.xml and the bridge writes its own"
config loopback-source '<listen-socket><port>8000</port><bind-address>127.0.0.1</bind-address></listen-socket>'
{ printf '\xff\xfe'; iconv -f UTF-8 -t UTF-16LE "$scratch/loopback-source.xml" } >"$scratch/utf16.xml"
v=$(verdict utf16); [[ $v == $not_utf8 ]]; check "unchecked: utf-16 with a BOM" $? "$v"
iconv -f UTF-8 -t UTF-16BE "$scratch/loopback-source.xml" >"$scratch/utf16-bare.xml"
v=$(verdict utf16-bare); [[ $v == $not_utf8 ]]; check "unchecked: utf-16 without one" $? "$v"
{ print -r -- '<?xml version="1.0" encoding="ISO-8859-1"?>'; printf '<!-- caf\xe9 -->\n'; cat "$scratch/loopback-source.xml" } >"$scratch/latin1.xml"
v=$(verdict latin1); [[ $v == $not_utf8 ]]; check "unchecked: latin-1" $? "$v"
{ print -r -- '<?xml version="1.0" encoding="ISO-8859-1"?>'; cat "$scratch/loopback-source.xml" } >"$scratch/latin1-ascii.xml"
v=$(verdict latin1-ascii); [[ $v == $not_utf8 ]]; check "unchecked: ascii declared latin-1" $? "$v"
{ print -r -- "<?xml version='1.0' encoding='UTF-8'?>"; cat "$scratch/loopback-source.xml" } >"$scratch/declared.xml"
v=$(verdict declared); [[ $v == ok ]]; check "runs: declared utf-8" $? "$v"
{ printf '\xef\xbb\xbf'; cat "$scratch/loopback-source.xml" } >"$scratch/bom.xml"
v=$(verdict bom); [[ $v == ok ]]; check "runs: utf-8 with a BOM" $? "$v"

# The bridge's own config passes; a user's own (no marker) is left as it is, byte for byte,
# whatever it's in, and so is one that can't be read.
v=$("$scratch/check" prepare ${commands[icecast]:A} 2>/dev/null)
[[ $v == ok ]]; check "the bridge's own icecast.xml runs" $? "$v"
grep -q -F 'Written by the omarock bridge at each launch' "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
check "it has the marker" $? "no marker"
cp "$scratch/no-bind-address.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
v=$("$scratch/check" prepare ${commands[icecast]:A} 2>/dev/null)
cmp -s "$scratch/no-bind-address.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
check "a user's own icecast.xml isn't rewritten" $? "it changed"
[[ $v == "exposed: "*"listens on every address"* ]]; check "and it's refused" $? "$v"
for kind in utf16 utf16-bare latin1; do
  cp "$scratch/$kind.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
  v=$("$scratch/check" prepare ${commands[icecast]:A} 2>/dev/null)
  cmp -s "$scratch/$kind.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
  check "$kind, the user's own: left byte for byte" $? "it changed"
  [[ $v == $not_utf8 ]]; check "and unchecked" $? "$v"
done
# One with the marker in UTF-16 is still not the bridge's: the marker is UTF-8 bytes.
{ print -r -- "<icecast>"; print -r -- "<!-- Written by the omarock bridge at each launch. Delete this line to keep your own edits. -->"; print -r -- "</icecast>" } |
  iconv -f UTF-8 -t UTF-16LE >"$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
cp "$OMAROCK_BRIDGE_SUPPORT/icecast.xml" "$scratch/marked-utf16.xml"
"$scratch/check" prepare ${commands[icecast]:A} >/dev/null 2>&1
cmp -s "$scratch/marked-utf16.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
check "a UTF-16 file with the marker: left as it is" $? "it changed"
cp "$scratch/network-address.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
chmod 000 "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
v=$("$scratch/check" prepare ${commands[icecast]:A} 2>/dev/null)
chmod 600 "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
cmp -s "$scratch/network-address.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
check "an unreadable one (chmod 000): left as it is" $? "it changed"
[[ $v == "unchecked: icecast.xml can't be read (Permission denied)"* ]]; check "and unchecked" $? "$v"
rm -f "${OMAROCK_BRIDGE_SUPPORT:?}/icecast.xml"
v=$("$scratch/check" check)
[[ $v == "unchecked: icecast.xml can't be read (No such file or directory)"* ]]; check "no icecast.xml: unchecked" $? "$v"
v=$("$scratch/check" prepare ${commands[icecast]:A} 2>/dev/null)
[[ $v == ok ]] && grep -q -F 'Written by the omarock bridge' "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
check "then prepare writes the bridge's own" $? "$v"

# config.json: none is the defaults; one that can't be read is an error, not the defaults
# (which would listen on every address, whatever its listenHost says).
v=$("$scratch/check" config 2>/dev/null)
[[ $v == "ok "* ]]; check "no config.json: the defaults" $? "$v"
print -r -- '{ "listenHost": "127.0.0.1" }' >"$OMAROCK_BRIDGE_SUPPORT/config.json"
chmod 000 "$OMAROCK_BRIDGE_SUPPORT/config.json"
v=$("$scratch/check" config 2>/dev/null)
rm -f "${OMAROCK_BRIDGE_SUPPORT:?}/config.json"
[[ $v == error ]]; check "an unreadable config.json: an error" $? "$v"

# --- Swapped in after the check: prepare writes only into the file it checked ---
# Another thread keeps swapping icecast.xml with a user's file (no marker), or with a link
# to one, while prepare runs: the user's bytes must survive. (At ea4a37f, which checked by
# path and then opened by path to write, both are overwritten.)
for kind in swap link; do
  v=$("$scratch/check" race ${commands[icecast]:A} $kind 2000 2>/dev/null)
  [[ $v == intact ]]; check "a user's file $([[ $kind == swap ]] && print "swapped in" || print "behind a link swapped in") while prepare runs 2000 times: left alone" $? "$v"
  rm -f "${OMAROCK_BRIDGE_SUPPORT:?}"/{icecast,other,user}.xml
done
v=$("$scratch/check" prepare ${commands[icecast]:A} 2>/dev/null)
[[ $v == ok ]]; check "then prepare writes the bridge's own again" $? "$v"

# --- The bridge's own files: never through a link, never one it can't read ---
mv "$OMAROCK_BRIDGE_SUPPORT/token" "$scratch/token.saved"
print -r -- "the user's" >"$scratch/elsewhere"
ln -s "$scratch/elsewhere" "$OMAROCK_BRIDGE_SUPPORT/token"
v=$("$scratch/check" token 2>/dev/null)
[[ $v == "error: "*"it's a link"* && $(<"$scratch/elsewhere") == "the user's" ]]
check "a link where the token goes: not followed, an error" $? "$v"
rm -f "${OMAROCK_BRIDGE_SUPPORT:?}/token"
: >"$OMAROCK_BRIDGE_SUPPORT/token"
v=$("$scratch/check" token 2>/dev/null)
[[ $v == ok && $(wc -c <"$OMAROCK_BRIDGE_SUPPORT/token") -eq 65 ]]; check "an empty token: a new one, in that file" $? "$v"
chmod 000 "$OMAROCK_BRIDGE_SUPPORT/token"
v=$("$scratch/check" token 2>/dev/null)
chmod 600 "$OMAROCK_BRIDGE_SUPPORT/token"
[[ $v == "error: "*"Permission denied"* && $(wc -c <"$OMAROCK_BRIDGE_SUPPORT/token") -eq 65 ]]
check "an unreadable token: an error, not replaced" $? "$v"
mv -f "$scratch/token.saved" "$OMAROCK_BRIDGE_SUPPORT/token"
mkdir -p "$OMAROCK_BRIDGE_SUPPORT/log"
rm -f "${OMAROCK_BRIDGE_SUPPORT:?}/log/bridge.log"
ln -s "$scratch/elsewhere" "$OMAROCK_BRIDGE_SUPPORT/log/bridge.log"
"$scratch/check" log "a line" 2>/dev/null
[[ $(<"$scratch/elsewhere") == "the user's" ]]; check "a link where bridge.log goes: not written through" $? "$(<"$scratch/elsewhere")"
rm -f "${OMAROCK_BRIDGE_SUPPORT:?}/log/bridge.log"
mkdir "$scratch/other-support"
ln -s "$scratch/other-support" "$scratch/linked-support"
v=$(OMAROCK_BRIDGE_SUPPORT=$scratch/linked-support "$scratch/check" support 2>/dev/null)
[[ $v == "error: "*"isn't a folder of this account's"* ]]; check "a support folder that's a link: an error, left as it is" $? "$v"

# --- What a running Icecast listens on, and whose it is ---
free_port() { python3 -I -c 'import socket; s=socket.socket(socket.AF_INET6); s.bind(("::", 0)); print(s.getsockname()[1])'; }
mkdir -p "$scratch/logs" "$scratch/web"
listens() {  # pid: waits until it listens
  local i
  for i in {1..40}; do lsof -nP -a -p $1 -iTCP -sTCP:LISTEN >/dev/null 2>&1 && break; sleep 0.1; done
  sleep 0.2
}
run() {  # name: starts Icecast with it as anyone could, waits until it listens, prints its pid
  icecast -c "$scratch/$1.xml" >/dev/null 2>&1 &
  local pid=$!
  pids+=($pid)
  listens $pid
  print -r -- $pid
}
launch() {  # name: starts it as the bridge does (Icecast.launch), likewise
  local pid=$("$scratch/check" launch ${commands[icecast]:A} "$scratch/$1.xml" 2>/dev/null)
  pids+=($pid)
  listens $pid
  print -r -- $pid
}
stop() {  # and waits until it's gone (it's not this shell's child: run is in a subshell)
  local i
  kill $1 2>/dev/null
  for i in {1..50}; do kill -0 $1 2>/dev/null || break; sleep 0.1; done
}
alive() { kill -0 $1 2>/dev/null; }
gone() {  # pid: waits until it's gone
  local i
  for i in {1..50}; do alive $1 || break; sleep 0.1; done
  ! alive $1
}

p=$(free_port)
config run-loopback "<listen-socket><port>$p</port><bind-address>127.0.0.1</bind-address></listen-socket>
    <listen-socket><port>$p</port><bind-address>::1</bind-address><shoutcast-mount>/live</shoutcast-mount></listen-socket>"
[[ $(verdict run-loopback) == ok ]]; check "loopback on $p and ::1 with a shoutcast port: the file passes" $? "$(verdict run-loopback)"

# One the bridge didn't start (brew services, say): used for nothing, stopped by nothing.
pid=$(run run-loopback)
v=$("$scratch/check" holder ${commands[icecast]:A} $p)
[[ $v == taken ]]; check "an Icecast the bridge didn't start: Icecast.connect sends it nothing (taken)" $? "$v"
v=$("$scratch/check" stop ${commands[icecast]:A} $pid)
[[ $v == false ]] && alive $pid; check "and Icecast.stop leaves it running" $? "$v"
print -r -- "$pid 0 0" >"$OMAROCK_BRIDGE_SUPPORT/icecast.launch"
v=$("$scratch/check" holder ${commands[icecast]:A} $p)/$("$scratch/check" stop ${commands[icecast]:A} $pid)
[[ $v == taken/false ]] && alive $pid; check "a launch record with its pid but another start time: still not the bridge's" $? "$v"
stop $pid

# The one the bridge started.
pid=$(launch run-loopback)
listening=$(lsof -nP -a -p $pid -iTCP -sTCP:LISTEN 2>/dev/null | awk 'NR>1{print $9}' | sort | tr '\n' ' ')
ports=$("$scratch/check" ports $pid)
[[ -z $ports && $listening == *"127.0.0.1:$p"* && $listening == *"[::1]:$((p + 1))"* ]]
check "the bridge's Icecast runs on loopback only: nothing exposed" $? "listening: $listening; exposed: $ports"
[[ $(ps -o args= -p $pid) == *" -c /dev/stdin" ]]; check "from the bytes on its stdin, not a file" $? "$(ps -o args= -p $pid)"
code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:$p/nothing.ogg)
[[ $code == 404 ]]; check "it answers on 127.0.0.1:$p" $? "$code"
v=$("$scratch/check" holder ${commands[icecast]:A} $p)
[[ $v == "ours($pid)" ]]; check "Icecast.connect uses it" $? "$v"
v=$("$scratch/check" stop ${commands[icecast]:A} $pid)
[[ $v == true ]] && gone $pid; check "and Icecast.stop stops it" $? "$v"
v=$("$scratch/check" ports $pid)
[[ $v == nil ]]; check "once it's gone, its listing is nil, not empty" $? "$v"
v=$("$scratch/check" launched ${commands[icecast]:A})
[[ $v == nil ]]; check "and it's no longer the bridge's launch" $? "$v"

# Icecast runs with the bytes that were checked: icecast.xml replaced after the check, by
# one on every address, isn't what it runs with, nor what a reload (SIGHUP) reads.
p=$(free_port)
config checked "<listen-socket><port>$p</port><bind-address>127.0.0.1</bind-address></listen-socket>"
config swapped "<listen-socket><port>$p</port></listen-socket>"
cp "$scratch/checked.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
pid=$("$scratch/check" checked-launch ${commands[icecast]:A} "$scratch/swapped.xml" 2>/dev/null)
pids+=($pid)
listens $pid
ports=$("$scratch/check" ports $pid)
cmp -s "$scratch/swapped.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml" && [[ -z $ports ]]
check "icecast.xml swapped for one on every address after the check: Icecast runs with the checked bytes" $? "exposed: '$ports'"
kill -HUP $pid; sleep 2.5
ports=$("$scratch/check" ports $pid)
alive $pid && [[ -z $ports ]]; check "and after a reload (SIGHUP), still: loopback only" $? "exposed: '$ports'"
"$scratch/check" stop ${commands[icecast]:A} $pid >/dev/null
gone $pid
# For comparison, ea4a37f's launch: the path, read when Icecast opens it.
cp "$scratch/checked.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
v=$("$scratch/check" check)
cp "$scratch/swapped.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
icecast -c "$OMAROCK_BRIDGE_SUPPORT/icecast.xml" >/dev/null 2>&1 &
pid=$!
pids+=($pid)
listens $pid
ports=$("$scratch/check" ports $pid)
stop $pid
[[ $v == ok && -n $ports && $ports != nil ]]; check "(by path, as at ea4a37f, the same swap runs on every address: $ports)" $? "$v, '$ports'"
rm -f "${OMAROCK_BRIDGE_SUPPORT:?}/icecast.xml"

# Every address, with a shoutcast port (port + 1): on free ports, for a moment.
p=$(free_port)
config run-every "<listen-socket><port>$p</port><shoutcast-mount>/live</shoutcast-mount></listen-socket>"
pid=$(launch run-every)
ports=$("$scratch/check" ports $pid)
v=$("$scratch/check" holder ${commands[icecast]:A} $p)
"$scratch/check" stop ${commands[icecast]:A} $pid >/dev/null
gone $pid
[[ $ports == "$p $((p + 1))" ]]; check "the bridge's Icecast on every address: exposedPorts finds $p and $((p + 1))" $? "got '$ports'"
[[ $v == "unconfined($pid, Optional([$p, $((p + 1))]))" ]]; check "and Icecast.connect won't use it" $? "$v"
pid=$(run run-every)
v=$("$scratch/check" holder ${commands[icecast]:A} $p)/$("$scratch/check" stop ${commands[icecast]:A} $pid)
[[ $v == taken/false ]] && alive $pid; check "one on every address the bridge didn't start: sent nothing, left running" $? "$v"
stop $pid

# A process with thousands of descriptors, opening and closing more all the time, and a
# listener on every address past them all: each listing finds it, or is nil; none is
# complete without it.
p=$(free_port)
python3 -I - $p >"$scratch/churn.out" 2>&1 <<'PY' &
import os, resource, socket, sys, threading, time
resource.setrlimit(resource.RLIMIT_NOFILE, (8192, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
held = [os.open("/dev/null", os.O_RDONLY) for _ in range(3000)]
s = socket.socket(socket.AF_INET6); s.bind(("::", int(sys.argv[1]))); s.listen(1)
print(s.fileno(), flush=True)
def churn():
    while True:
        batch = [socket.socket() for _ in range(300)]
        for b in batch: b.close()
for _ in range(2): threading.Thread(target=churn, daemon=True).start()
time.sleep(30)
PY
churn=$!
pids+=($churn)
for i in {1..50}; do [[ -s $scratch/churn.out ]] && break; sleep 0.1; done
v=$("$scratch/check" listings $churn 300 $p)
kill $churn 2>/dev/null
read complete unknown wrong <<<"$v"
(( wrong == 0 && complete > 0 )); check "a listener at fd $(head -1 "$scratch/churn.out") among 3000 descriptors and churn: $complete complete, $unknown nil, $wrong wrong" $? "$v"

exit $failed
