#!/bin/zsh
# What the bridge keeps on disk, and how often it restarts what fails (0.17.0): the
# artwork cache (ArtworkCache: a few sizes per artwork URL, within a byte budget, least
# recently used first, nothing unused past its age), the restart pauses (Backoff), and
# the logs, which start again past 10 MB (Log, PrivateFile.appending). Built on their own
# with swiftc; the support folder is a scratch one (OMAROCK_BRIDGE_SUPPORT).
#
#   apple-bridge/test-limits.zsh
setopt nounset pipefail
bridge_dir=${0:A:h}
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
export OMAROCK_BRIDGE_SUPPORT=$scratch/support
cache=$OMAROCK_BRIDGE_SUPPORT/artwork-cache
logs=$OMAROCK_BRIDGE_SUPPORT/log
failed=0

check() {  # name, ok (0/1), detail
  if (( $2 == 0 )); then print -r -- "ok   $1"; else print -r -- "FAIL $1: $3"; failed=1; fi
}

cat >"$scratch/main.swift" <<'EOF'
import Foundation
// sizes square|any: 100 requests for one artwork URL, at 100 sizes (w = h, or each its
// own), each rendered (1 KB) unless it's kept; the files kept after, as "N WxH…".
// prune BUDGET: an ArtworkCache of BUDGET bytes, pruned. read NAME: "ok" if it's kept.
// backoff: the pauses Backoff gives for 13 failures in a row, then after a stable run.
// log TEXT: to bridge.log. append NAME: a line to log/NAME, as StreamService's logs.
let args = CommandLine.arguments
try! Paths.makeSupportPrivate()
let folder = Paths.support.appendingPathComponent("artwork-cache")
switch args[1] {
case "sizes":
    let cache = ArtworkCache(folder: folder)
    var seed: UInt64 = 42
    func random(_ n: Int) -> Int {
        seed = seed &* 6364136223846793005 &+ 1442695040888963407
        return Int(seed >> 33) % n
    }
    for i in 0..<100 {
        let w = args[2] == "square" ? 1 + i * 30 : 1 + random(3000)
        let h = args[2] == "square" ? w : 1 + random(3000)
        let entry = ArtworkCache.entry("library/song/i.AbC", w: String(w), h: String(h))
        if cache.read(entry.name) == nil { cache.write(Data(count: 1024), entry.name) }
    }
    let names = (try! FileManager.default.contentsOfDirectory(atPath: folder.path)).sorted()
    print(names.count, names.map { $0.replacingOccurrences(of: "library-song-i.AbC-", with: "") }.joined(separator: " "))
case "prune":
    ArtworkCache(folder: folder, budget: Int(args[2])!).pruneNow()
case "read":
    print(ArtworkCache(folder: folder).read(args[2]) == nil ? "missing" : "ok")
case "backoff":
    var backoff = Backoff("test")
    let start = Date()
    var pauses: [String] = []
    for i in 0..<13 {
        backoff.started(at: start.addingTimeInterval(Double(i)))
        pauses.append(backoff.failed("it failed", at: start.addingTimeInterval(Double(i) + 0.5)).map { String(Int($0)) } ?? "stop")
    }
    backoff.reset()
    _ = backoff.failed("it failed", at: start)
    backoff.started(at: start)
    pauses.append(backoff.failed("it failed", at: start.addingTimeInterval(Backoff.stable)).map { String(Int($0)) } ?? "stop")
    print(pauses.joined(separator: " "))
    Log.flush()
case "log":
    Log.info(args[2])
    Log.flush()
case "append":
    let handle = try! PrivateFile.appending(Paths.logs.appendingPathComponent(args[2]))
    handle.write(Data("a line\n".utf8))
default:
    exit(2)
}
EOF
print "building…"
src=$bridge_dir/app/Sources
swiftc -O -swift-version 5 -o "$scratch/check" "$scratch/main.swift" \
  "$src/ArtworkCache.swift" "$src/Support.swift" || exit 1

# The artwork cache: one URL's key, 100 sizes.
got=$("$scratch/check" sizes square)
[[ $got == "5 1024x1024.jpg 128x128.jpg 256x256.jpg 512x512.jpg 64x64.jpg" ]]
check "100 square sizes of one artwork: the 5 snapped sizes, no more" $? "$got"
rm -rf "${cache:?}"
got=$("$scratch/check" sizes any)
snapped() {
  local n=${got%% *} name
  [[ $n == <-> ]] && (( n <= 25 )) || return 1
  for name in ${=got#* }; do [[ $name == (64|128|256|512|1024)x(64|128|256|512|1024).jpg ]] || return 1; done
}
snapped
check "100 sizes of one artwork, w and h each their own: 25 at most, all snapped" $? "$got"
rm -rf "${cache:?}"

# The budget: 30 files of 100 KB, a day apart, the newest now; a budget of 1 MB keeps
# 10: the one read just now, however old it was, and the newest 9.
mkdir -p "$cache"
for i in {1..30}; do
  head -c 102400 /dev/zero >"$cache/f$i.jpg"
  touch -t $(date -v-$(( 30 - i ))d +%Y%m%d%H%M) "$cache/f$i.jpg"
done
got=$("$scratch/check" read f1.jpg)
[[ $got == ok ]]; check "a kept file is read" $? "$got"
"$scratch/check" prune 1048576
kept=(${(f)"$(ls "$cache")"})
total=$(( $(cat "$cache"/*(N) | wc -c) ))
(( total <= 1048576 )); check "pruned to the budget (1 MB)" $? "$total bytes, ${#kept} files"
[[ ${#kept} == 10 && -e $cache/f30.jpg && -e $cache/f22.jpg && ! -e $cache/f21.jpg && ! -e $cache/f2.jpg ]]
check "least recently used first: the newest stay" $? "${kept[*]}"
[[ -e $cache/f1.jpg ]]; check "one read just now stays, though it was the oldest" $? "${kept[*]}"
rm -rf "${cache:?}"

# The age: a small file unused for 31 days goes, though it's within the budget.
mkdir -p "$cache"
print old >"$cache/old.jpg"
print new >"$cache/new.jpg"
touch -t $(date -v-31d +%Y%m%d%H%M) "$cache/old.jpg"
"$scratch/check" prune 1048576
[[ ! -e $cache/old.jpg && -e $cache/new.jpg ]]; check "unused for 31 days: removed" $? "$(ls "$cache")"
# Not a link: a link in the cache isn't served, and pruning leaves what it points to.
print "the user's" >"$scratch/elsewhere"
ln -s "$scratch/elsewhere" "$cache/link.jpg"
got=$("$scratch/check" read link.jpg)
[[ $got == missing ]]; check "a link in the cache isn't read" $? "$got"
"$scratch/check" prune 0
[[ $(<"$scratch/elsewhere") == "the user's" ]]; check "pruning leaves what a link points to" $? ""
rm -rf "${cache:?}"

# Restart pauses: 1 s doubling to 5 min, given up on at the 12th failure in a row; a run
# of a minute starts the count again.
got=$("$scratch/check" backoff 2>/dev/null)
[[ $got == "1 2 4 8 16 32 64 128 256 300 300 stop stop 1" ]]
check "restart pauses: 1 s doubling, 5 min at most, stopped after 12, reset by a stable run" $? "$got"
grep -c "test: it failed; trying again" "$logs/bridge.log" | read n
# Once for the 12 in a row, and once after each reset.
(( n == 3 )); check "a failure like the one before isn't logged again" $? "$n lines"
grep -q "test: it failed; that's 12 failures in a row, so the bridge stopped trying" "$logs/bridge.log"
check "giving up is logged, with the count" $? "$(tail -3 "$logs/bridge.log")"

# The logs: past 10 MB, a log starts again and the one before is kept as .old.
rm -f "${logs:?}"/*(N)
head -c $(( 10 * 1024 * 1024 + 1 )) /dev/zero >"$logs/bridge.log"
"$scratch/check" log "after" 2>/dev/null
[[ $(stat -f %z "$logs/bridge.log.old") == $(( 10 * 1024 * 1024 + 1 )) && $(<"$logs/bridge.log") == *" info after" ]]
check "bridge.log past 10 MB: kept as bridge.log.old, and a new one started" $? "$(ls -l "$logs")"
head -c $(( 10 * 1024 * 1024 + 1 )) /dev/zero >"$logs/encoder.log"
print old >"$logs/encoder.log.old"
"$scratch/check" append encoder.log
[[ $(stat -f %z "$logs/encoder.log.old") == $(( 10 * 1024 * 1024 + 1 )) && $(<"$logs/encoder.log") == "a line" ]]
check "encoder.log past 10 MB: replaces the .old, and starts again" $? "$(ls -l "$logs")"
"$scratch/check" append encoder.log
[[ $(wc -l <"$logs/encoder.log") -eq 2 ]]; check "under 10 MB: appended to" $? "$(wc -l <"$logs/encoder.log")"
[[ $(stat -f %Lp "$logs/encoder.log") == 600 ]]; check "a new log is 600" $? "$(stat -f %Lp "$logs/encoder.log")"

exit $failed
