#!/bin/zsh
# Where the bridge lets its Icecast listen (0.15.1, failing closed from 0.15.2):
# IcecastConfig.check, which reads a user's own icecast.xml before Icecast is started with
# it, IcecastConfig.prepare, which never writes over one, and Icecast.exposedPorts and
# Icecast.connect, which check what a running Icecast listens on. Built on their own with swiftc; the support
# folder is a scratch one (OMAROCK_BRIDGE_SUPPORT), so nothing of the live bridge is read.
# Homebrew's icecast runs with throwaway configs on free ports, never 8000.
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
// (with PORT) / nil / wrong".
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
rm "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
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
rm -f "$OMAROCK_BRIDGE_SUPPORT/config.json"
[[ $v == error ]]; check "an unreadable config.json: an error" $? "$v"

# --- What a running Icecast listens on ---
free_port() { python3 -I -c 'import socket; s=socket.socket(socket.AF_INET6); s.bind(("::", 0)); print(s.getsockname()[1])'; }
mkdir -p "$scratch/logs" "$scratch/web"
run() {  # name: starts Icecast with it, waits until it listens, prints its pid
  icecast -c "$scratch/$1.xml" >/dev/null 2>&1 &
  local pid=$! i
  pids+=($pid)
  for i in {1..40}; do lsof -nP -a -p $pid -iTCP -sTCP:LISTEN >/dev/null 2>&1 && break; sleep 0.1; done
  sleep 0.2
  print -r -- $pid
}
stop() {  # and waits until it's gone (it's not this shell's child: run is in a subshell)
  local i
  kill $1 2>/dev/null
  for i in {1..50}; do kill -0 $1 2>/dev/null || break; sleep 0.1; done
}

p=$(free_port)
config run-loopback "<listen-socket><port>$p</port><bind-address>127.0.0.1</bind-address></listen-socket>
    <listen-socket><port>$p</port><bind-address>::1</bind-address><shoutcast-mount>/live</shoutcast-mount></listen-socket>"
[[ $(verdict run-loopback) == ok ]]; check "loopback on $p and ::1 with a shoutcast port: the file passes" $? "$(verdict run-loopback)"
pid=$(run run-loopback)
listening=$(lsof -nP -a -p $pid -iTCP -sTCP:LISTEN 2>/dev/null | awk 'NR>1{print $9}' | sort | tr '\n' ' ')
ports=$("$scratch/check" ports $pid)
[[ -z $ports && $listening == *"127.0.0.1:$p"* && $listening == *"[::1]:$((p + 1))"* ]]
check "and Icecast runs on loopback only: nothing exposed" $? "listening: $listening; exposed: $ports"
code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:$p/nothing.ogg)
[[ $code == 404 ]]; check "it answers on 127.0.0.1:$p" $? "$code"
v=$("$scratch/check" holder ${commands[icecast]:A} $p)
[[ $v == "ours($pid)" ]]; check "Icecast.connect uses it" $? "$v"
stop $pid
v=$("$scratch/check" ports $pid)
[[ $v == nil ]]; check "once it's gone, its listing is nil, not empty" $? "$v"

# Every address, with a shoutcast port (port + 1): on free ports, for a moment.
p=$(free_port)
config run-every "<listen-socket><port>$p</port><shoutcast-mount>/live</shoutcast-mount></listen-socket>"
pid=$(run run-every)
ports=$("$scratch/check" ports $pid)
v=$("$scratch/check" holder ${commands[icecast]:A} $p)
stop $pid
[[ $ports == "$p $((p + 1))" ]]; check "an Icecast on every address: exposedPorts finds $p and $((p + 1))" $? "got '$ports'"
[[ $v == "unconfined($pid, Optional([$p, $((p + 1))]))" ]]; check "and Icecast.connect won't use it" $? "$v"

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
