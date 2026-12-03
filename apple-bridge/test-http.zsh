#!/bin/zsh
# The bridge's HTTPServer (app/Sources/HTTPServer.swift) and its HTTPLimits, built on their
# own with swiftc into a small server on a free scratch port (never 8710), loopback only.
# Nothing else of the bridge runs. ::1 stands for another machine than 127.0.0.1.
#
#   apple-bridge/test-http.zsh
setopt nounset pipefail
bridge_dir=${0:A:h}
scratch=$(mktemp -d)
server=""
trap '[[ -n $server ]] && kill $server 2>/dev/null; rm -rf "$scratch"' EXIT

cat >"$scratch/stubs.swift" <<'EOF'
import Foundation
struct BridgeError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}
enum Log {
    static func info(_ message: String) { FileHandle.standardError.write(Data("info \(message)\n".utf8)) }
    static func error(_ message: String) { FileHandle.standardError.write(Data("error \(message)\n".utf8)) }
}
EOF
# /v1/health for anyone; anything else with the token: /v1/status a 1 s long poll, the
# rest the body's size. A 2 s deadline, to test it quickly.
cat >"$scratch/main.swift" <<'EOF'
import Foundation
func authorized(_ headers: [String: String]) -> Bool { headers["authorization"] == "Bearer test-token" }
var limits = HTTPLimits()
limits.deadline = 2
let server = HTTPServer(hosts: ["127.0.0.1", "::1"], port: 0, limits: limits, authorize: authorized) { request, respond in
    if request.path == "/v1/health" { return respond(.json(200, ["ok": true])) }
    guard authorized(request.headers) else { return respond(.error(401, "Missing or wrong bearer token.")) }
    if request.path == "/v1/status" {
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { respond(.json(200, ["state": "playing"])) }
        return
    }
    respond(.json(200, ["body": request.body.count]))
}
server.start()
dispatchMain()
EOF
# A free port, built in (HTTPServer can't take port 0 for two addresses: each would get
# its own), and checked to be the server's before anything is sent.
print "building the server…"
for _ in 1 2 3; do
  port=$(python3 -I -c 'import socket; s=socket.socket(socket.AF_INET6); s.bind(("::1", 0)); print(s.getsockname()[1])')
  sed -i '' "s/port: [0-9]*, limits/port: $port, limits/" "$scratch/main.swift"
  swiftc -O -swift-version 5 -o "$scratch/server" "$scratch/stubs.swift" "$scratch/main.swift" \
    "$bridge_dir/app/Sources/HTTPServer.swift" || exit 1
  "$scratch/server" 2>"$scratch/log" &
  server=$!
  for _ in {1..50}; do grep -q 'API listening' "$scratch/log" && break; sleep 0.1; done
  [[ $(lsof -nP -a -iTCP:$port -sTCP:LISTEN -t 2>/dev/null | sort -u) == $server ]] && break
  kill $server; server=""
done
[[ -n $server ]] || { print "the test server couldn't listen on a free port"; exit 1; }

python3 -I - "$port" "$server" <<'EOF'
import socket, subprocess, sys, threading, time
port, pid = int(sys.argv[1]), int(sys.argv[2])
failed = False

def check(name, ok, detail=""):
    global failed
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")
    failed |= not ok

def connect(host="127.0.0.1"):
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    s.settimeout(5)
    s.connect((host, port))
    return s

def request(raw, host="127.0.0.1"):
    try:
        s = connect(host)
        s.sendall(raw)
        reply = b""
        while chunk := s.recv(65536):
            reply += chunk
        s.close()
    except OSError as e:
        return type(e).__name__, b""
    status = reply.split(b" ", 2)[1].decode() if reply.startswith(b"HTTP/1.1 ") else "closed"
    return status, reply.split(b"\r\n\r\n", 1)[-1]

def rss():
    return int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout) / 1024

token = b"Authorization: Bearer test-token\r\n"
check("health without a token", request(b"GET /v1/health HTTP/1.1\r\n\r\n")[0] == "200")
check("status with the token", request(b"GET /v1/status HTTP/1.1\r\n" + token + b"\r\n")[0] == "200")
big = b"y" * 100_000
status, body = request(b"POST /v1/x HTTP/1.1\r\n" + token + b"Content-Length: %d\r\n\r\n" % len(big) + big)
check("a 100 KB body with the token", status == "200" and body == b'{"body":100000}', f"{status} {body[:80]}")
check("a 4 KB body without one is read (then 401)",
      request(b"POST /v1/x HTTP/1.1\r\nContent-Length: 4096\r\n\r\n" + b"z" * 4096)[0] == "401")

# A 1 MB body without a token: 413 from the headers alone, before any of it is sent.
s = connect()
s.sendall(b"POST /v1/x HTTP/1.1\r\nContent-Length: 1048576\r\n\r\n")
started = time.time()
reply = s.recv(100)
s.close()
check("a 1 MB body without a token: 413 at once, unread", reply.startswith(b"HTTP/1.1 413") and time.time() - started < 1, repr(reply))
# (The rest of them unread, the close may reach the client as a reset before the 413.)
status = request(b"GET /v1/health HTTP/1.1\r\nX-a: " + b"a" * 20000 + b"\r\n\r\n")[0]
check("20 KB of headers: 413, or reset", status in ("413", "ConnectionResetError"), status)

# The deadline: a request still unfinished after 2 s is closed.
s = connect()
s.sendall(b"GET /v1/health HTTP/1.1\r\n")
started = time.time()
try:
    closed = s.recv(100) == b""
except OSError:
    closed = True
check("an unfinished request is closed at the deadline", closed and 1.5 < time.time() - started < 4, f"{time.time() - started:.1f} s")
s.close()

# Many connections from one address (::1) that send nothing: they're held to 8, and the
# other address still gets answers.
held = []
for _ in range(200):
    try:
        held.append(connect("::1"))
    except OSError:
        pass
time.sleep(0.3)
answers = [request(b"GET /v1/health HTTP/1.1\r\n\r\n")[0] for _ in range(10)]
check("200 idle connections from ::1: 127.0.0.1 still answered", answers.count("200") == 10, str(answers))
fds = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "0-99999", "-i"], capture_output=True, text=True).stdout.count("ESTABLISHED")
check("and the server holds at most 8 of them", fds <= 8 + 2, f"{fds} connections")
for s in held:
    s.close()

# Connect, send a 1 MB body without a token, close, from ::1 for 5 s: memory stays bounded.
end = time.time() + 5
payload = b"POST /v1/x HTTP/1.1\r\nContent-Length: 1048576\r\n\r\n" + b"x" * 1048576
def churn():
    while time.time() < end:
        try:
            s = connect("::1")
            s.sendall(payload)
            s.close()
        except OSError:
            pass
threads = [threading.Thread(target=churn) for _ in range(8)]
for t in threads:
    t.start()
peak, ok = 0, 0
while time.time() < end:
    peak = max(peak, rss())
    ok += request(b"GET /v1/health HTTP/1.1\r\n\r\n")[0] == "200"
    time.sleep(0.25)
for t in threads:
    t.join()
check(f"5 s of 1 MB bodies sent and dropped: RSS at most {peak:.0f} MB", peak < 200, f"{peak:.0f} MB")
check("and health answered throughout", ok >= 15, f"{ok} answers")
sys.exit(failed)
EOF
