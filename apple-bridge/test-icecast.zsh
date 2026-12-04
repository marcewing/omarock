#!/bin/zsh
# Where the bridge lets its Icecast listen (0.15.1): IcecastConfig.exposure, which reads a
# user's own icecast.xml before Icecast is started with it, and Icecast.exposedPorts, which
# checks what a running Icecast listens on. Built on their own with swiftc; the support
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
// check FILE: exposure, or "ok". ports PID: the ports it listens on beyond loopback.
// prepare: writes the support folder's icecast.xml as the bridge does.
let args = CommandLine.arguments
switch args[1] {
case "check":
    print(IcecastConfig.exposure(try! Data(contentsOf: URL(fileURLWithPath: args[2]))) ?? "ok")
case "ports":
    print(Icecast.exposedPorts(pid: pid_t(args[2])!).sorted().map(String.init).joined(separator: " "))
case "prepare":
    try! Paths.makeSupportPrivate()
    try! IcecastConfig.prepare(listenHost: nil, icecast: args[2])
    print(IcecastConfig.exposure() ?? "ok")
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
  [[ $v == *"$3"*"<bind-address>127.0.0.1</bind-address>"*"or delete icecast.xml and the bridge writes its own" ]]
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
v=$(verdict doctype); [[ $v == *"has a DOCTYPE"* ]]; check "refused: doctype" $? "$v"
print -r -- '<icecast><listen-socket>' >"$scratch/broken.xml"
v=$(verdict broken); [[ $v == *"isn't an Icecast config the bridge can read"* ]]; check "refused: broken" $? "$v"
print -r -- '<shoutcast/>' >"$scratch/other-root.xml"
v=$(verdict other-root); [[ $v == *"isn't an Icecast config"* ]]; check "refused: another root" $? "$v"
# UTF-16, which libxml2 reads: still checked.
config utf16-source '<listen-socket><port>8000</port></listen-socket>'
{ printf '\xff\xfe'; iconv -f UTF-8 -t UTF-16LE "$scratch/utf16-source.xml" } >"$scratch/utf16.xml"
v=$(verdict utf16); [[ $v == *"listens on every address"* ]]; check "refused: utf-16" $? "$v"

# The bridge's own config passes; a user's own (no marker) is left as it is.
v=$("$scratch/check" prepare ${commands[icecast]:A} 2>/dev/null)
[[ $v == ok ]]; check "the bridge's own icecast.xml runs" $? "$v"
grep -q -F 'Written by the omarock bridge at each launch' "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
check "it has the marker" $? "no marker"
cp "$scratch/no-bind-address.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
v=$("$scratch/check" prepare ${commands[icecast]:A} 2>/dev/null)
cmp -s "$scratch/no-bind-address.xml" "$OMAROCK_BRIDGE_SUPPORT/icecast.xml"
check "a user's own icecast.xml isn't rewritten" $? "it changed"
[[ $v == *"listens on every address"* ]]; check "and it's refused" $? "$v"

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
stop() { kill $1 2>/dev/null; wait $1 2>/dev/null; }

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
stop $pid

# Every address, with a shoutcast port (port + 1): on free ports, for a moment.
p=$(free_port)
config run-every "<listen-socket><port>$p</port><shoutcast-mount>/live</shoutcast-mount></listen-socket>"
pid=$(run run-every)
ports=$("$scratch/check" ports $pid)
stop $pid
[[ $ports == "$p $((p + 1))" ]]; check "an Icecast on every address: exposedPorts finds $p and $((p + 1))" $? "got '$ports'"

exit $failed
