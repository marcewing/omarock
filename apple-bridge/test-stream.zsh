#!/bin/zsh
# The stream's relay (app/Sources/StreamRelay.swift, 0.15.0) in front of a scratch Icecast:
# Homebrew's icecast with a throwaway config (127.0.0.1 only, test passwords) on a free
# port, never 8000, started as the bridge starts it (Icecast.launch, which the relay
# checks for from 0.16.0), and the relay, built on its own with swiftc, on ::1 of that
# port. A source made up here stands in for the bridge's encoder. ::1 is the network side.
# The support folder is a scratch one, with test passwords.
#
#   apple-bridge/test-stream.zsh
setopt nounset pipefail
bridge_dir=${0:A:h}
(( $+commands[icecast] )) || { print "no icecast here (brew install icecast)"; exit 1; }
scratch=$(mktemp -d)
pids=()
# The relay started Icecast, so it outlives it: by the launch record.
trap 'kill $pids $(cut -d" " -f1 "$scratch/support/icecast.launch" 2>/dev/null) 2>/dev/null; rm -rf "$scratch"' EXIT
export OMAROCK_BRIDGE_SUPPORT=$scratch/support
mkdir -m 700 "$OMAROCK_BRIDGE_SUPPORT"
print test-admin >"$OMAROCK_BRIDGE_SUPPORT/admin.password"
print test-source >"$OMAROCK_BRIDGE_SUPPORT/source.password"
chmod 600 "$OMAROCK_BRIDGE_SUPPORT"/*.password

# relay PORT ICECAST CONFIG: starts Icecast with CONFIG as the bridge does, then the relay.
cat >"$scratch/main.swift" <<'EOF'
import Foundation
let args = CommandLine.arguments
_ = try! Icecast.launch(executable: args[2], config: try! Data(contentsOf: URL(fileURLWithPath: args[3])), output: .nullDevice) { _ in }
Thread.sleep(forTimeInterval: 1)
let relay = StreamRelay(hosts: ["::1"], port: UInt16(args[1])!, mount: "/test.ogg", icecast: args[2])
relay.start()
dispatchMain()
EOF
print "building the relay…"
src=$bridge_dir/app/Sources
swiftc -O -swift-version 5 -o "$scratch/relay" "$scratch/main.swift" \
  "$src/StreamRelay.swift" "$src/HTTPServer.swift" "$src/Icecast.swift" "$src/Support.swift" || exit 1

port=$(python3 -I -c 'import socket; s=socket.socket(socket.AF_INET6); s.bind(("::1", 0)); print(s.getsockname()[1])')
mkdir -p "$scratch/logs" "$scratch/web"
cat >"$scratch/icecast.xml" <<EOF
<icecast>
    <location>test</location><admin>test</admin><hostname>localhost</hostname>
    <limits><clients>32</clients><sources>2</sources><header-timeout>15</header-timeout><source-timeout>10</source-timeout>
        <burst-on-connect>1</burst-on-connect><burst-size>0</burst-size></limits>
    <authentication><source-password>test-source</source-password><relay-password>test-relay</relay-password>
        <admin-user>admin</admin-user><admin-password>test-admin</admin-password></authentication>
    <listen-socket><port>$port</port><bind-address>127.0.0.1</bind-address></listen-socket>
    <mount type="normal"><mount-name>/test.ogg</mount-name><hidden>1</hidden><public>0</public></mount>
    <fileserve>1</fileserve>
    <paths><basedir>$scratch</basedir><logdir>$scratch/logs</logdir><webroot>$scratch/web</webroot>
        <pidfile>$scratch/icecast.pid</pidfile></paths>
    <logging><accesslog>access.log</accesslog><errorlog>error.log</errorlog><loglevel>2</loglevel></logging>
</icecast>
EOF
"$scratch/relay" $port ${commands[icecast]:A} "$scratch/icecast.xml" 2>"$scratch/relay.log" &
pids+=($!)
sleep 2.5

python3 -I - "$port" <<'EOF'
import socket, sys, threading, time
port = int(sys.argv[1])
failed = False

def check(name, ok, detail=""):
    global failed
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")
    failed |= not ok

# The source: 32 KB/s of bytes as application/octet-stream, which Icecast passes on as is.
source_up = threading.Event()
def source():
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall(b"PUT /test.ogg HTTP/1.1\r\nHost: a\r\nAuthorization: Basic dGVzdHNvdXJjZQ==\r\n\r\n"
              .replace(b"dGVzdHNvdXJjZQ==", __import__("base64").b64encode(b"source:test-source"))
              .replace(b"Host: a\r\n", b"Host: a\r\nContent-Type: application/octet-stream\r\n"))
    source_up.set()
    try:
        while True:
            s.sendall(b"\x55" * 3200)
            time.sleep(0.1)
    except OSError:
        pass
threading.Thread(target=source, daemon=True).start()
source_up.wait()
time.sleep(1)

def listen(host, path=b"/test.ogg", seconds=1.0):
    try:
        s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
        s.settimeout(3)
        s.connect((host, port))
        s.sendall(b"GET " + path + b" HTTP/1.0\r\nHost: a\r\n\r\n")
        data, end = b"", time.time() + seconds
        s.settimeout(0.3)
        while time.time() < end:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            data += chunk
        s.close()
    except OSError as e:
        return type(e).__name__, 0
    head, _, body = data.partition(b"\r\n\r\n")
    return head.split(b"\r\n")[0].decode(errors="replace"), len(body)

line, n = listen("::1")
check("the mount through the relay", line.endswith("200 OK") and n > 10000, f"{line}, {n} bytes")
line, n = listen("::1", b"/omarock-guess.ogg")
check("another path through the relay: 404", " 404 " in line, line)
line, n = listen("::1", b"/admin/stats")
check("Icecast's admin pages through the relay: 404", " 404 " in line, line)
line, n = listen("127.0.0.1")
check("127.0.0.1 is Icecast's own", line.endswith("200 OK") and n > 10000, f"{line}, {n} bytes")

# Connections that never finish a request, from the network side, renewed a second after
# they're closed, never reach Icecast: it still takes a source and serves the mount. (A
# listener from another address gets through too, as test-http.zsh checks of the same
# limits; here every connection is from ::1, which gets 4 places.)
stop = time.time() + 12
def hold():
    while time.time() < stop:
        try:
            s = socket.create_connection(("::1", port), timeout=1)
            s.sendall(b"GET /test.ogg HTTP/1.0\r\n")
            while time.time() < stop:
                try:
                    if s.recv(100) == b"":
                        break
                except socket.timeout:
                    pass
            s.close()
        except OSError:
            pass
        time.sleep(1)
for _ in range(50):
    threading.Thread(target=hold, daemon=True).start()
time.sleep(2)
line, n = listen("127.0.0.1")
check("50 half-open connections through the relay: Icecast still serves the mount", n > 10000, f"{line}, {n} bytes")
s = socket.create_connection(("127.0.0.1", port), timeout=3)
s.sendall(b"PUT /second.ogg HTTP/1.1\r\nHost: a\r\nContent-Type: application/octet-stream\r\nAuthorization: Basic "
          + __import__("base64").b64encode(b"source:test-source") + b"\r\nExpect: 100-continue\r\n\r\n")
reply = s.recv(100)
s.close()
check("and takes a new source", reply.startswith(b"HTTP/1.1 100") or reply.startswith(b"HTTP/1.0 200"), repr(reply[:40]))
sys.exit(failed)
EOF
failed=$?

# An Icecast the bridge didn't start, in its place (brew services, say): the relay sends
# it nothing, not even the request for the mount, and answers 503.
launched=$(cut -d" " -f1 "$scratch/support/icecast.launch")
kill $launched
for i in {1..50}; do kill -0 $launched 2>/dev/null || break; sleep 0.1; done
icecast -c "$scratch/icecast.xml" >/dev/null 2>&1 &
pids+=($!)
sleep 1.5
code=$(curl -s -m 3 -g -o /dev/null -w '%{http_code}' -A relay-check "http://[::1]:$port/test.ogg")
grep -q relay-check "$scratch/logs/access.log" 2>/dev/null
asked=$?
if [[ $code == 503 ]] && (( asked != 0 )); then
  print "ok   an Icecast the bridge didn't start on the port: 503, and it was asked nothing"
else
  print "FAIL an Icecast the bridge didn't start on the port: $code, asked: $(( asked == 0 ))"
  failed=1
fi
exit $failed
