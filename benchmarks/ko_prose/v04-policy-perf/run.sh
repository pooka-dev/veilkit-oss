set -eu
: "${V030:?}" "${OUT:?}"
test -f "$V030/packages/veilkit/src/veilkit/__init__.py"
mkdir -p "$OUT/excluded"
IDX="$OUT/tree.index"
rm -f "$IDX"
GIT_INDEX_FILE="$IDX" git read-tree HEAD
GIT_INDEX_FILE="$IDX" git add -A
TREE=$(GIT_INDEX_FILE="$IDX" git write-tree)
rm -f "$IDX"
{
  echo "HEAD $(git rev-parse HEAD)"
  echo "working-tree $TREE (uncommitted; commit not authorized)"
  for f in _detection.py _fields.py _regions.py _packs.py _policy.py _internet.py _phone.py; do
    echo "blob $(git rev-parse "$TREE:packages/veilkit/src/veilkit/$f") $f"
  done
  echo "tree $(git rev-parse "$TREE:packages/veilkit/src/veilkit/_lexicons" 2>/dev/null || echo none) _lexicons"
  echo "dirty-files $(git status --porcelain | wc -l)"
} > "$OUT/tree.txt"
quiet() {
  uptime | sed -E 's/.*load averages?: *([0-9.]+).*/\1/' | awk -v max="${1:-2.0}" '{ exit !($1 <= max) }'
}
for round in 1 2 3 4; do
  for profile in default kr us multi; do
    if [ $((round % 2)) -eq 1 ]; then order="v030 v04"; else order="v04 v030"; fi
    attempt=1
    while :; do
      ok=1
      for ver in $order; do
        until quiet; do sleep 5; done
        name="$ver-$profile-$round-a$attempt"
        src="packages/veilkit/src"
        if [ "$ver" = "v030" ]; then src="$V030/packages/veilkit/src"; fi
        echo "$name start $(date -u +%Y-%m-%dT%H:%M:%SZ) $(uptime)" >> "$OUT/load.txt"
        PYTHONPATH="$src" .venv/bin/python benchmarks/ko_prose/benchmark.py --profile "$profile" > "$OUT/$name.json"
        echo "$name end $(date -u +%Y-%m-%dT%H:%M:%SZ) $(uptime)" >> "$OUT/load.txt"
        quiet 2.5 || ok=0
      done
      if [ "$ok" -eq 1 ]; then
        for ver in $order; do mv "$OUT/$ver-$profile-$round-a$attempt.json" "$OUT/$ver-$profile-$round.json"; done
        break
      fi
      for ver in $order; do mv "$OUT/$ver-$profile-$round-a$attempt.json" "$OUT/excluded/"; done
      attempt=$((attempt + 1))
    done
  done
done
for f in "$OUT"/v030-*.json; do grep -q '"policy_api": "DetectionPolicy"' "$f" || { echo "not 0.3.0: $f"; exit 1; }; done
for f in "$OUT"/v04-*.json; do grep -q '"policy_api": "Policy"' "$f" || { echo "not 0.4: $f"; exit 1; }; done
echo done
