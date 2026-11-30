#!/bin/sh
# Run at the repository root with the frozen source commit. Write tar to stdout.
set -eu
p=benchmarks/ko_prose
exec git archive --format=tar "${1:?expected frozen source SHA}" \
  packages/veilkit/src "$p/generalization/candidates.py" \
  "$p/generalization/improved_rules.py" "$p/generalization/fp_reduction.py" \
  "$p/generalization/ranked_prose.py" "$p/generalization/round3_policy.py" \
  "$p/generalization/round4_policy.py" "$p/generalization/round5_policy.py" \
  "$p/generalization/round6_policy.py" "$p/person_fp/review.py" \
  "$p/address_start/verify_runtime.py" "$p/person_fp/round6_smoke.py"
