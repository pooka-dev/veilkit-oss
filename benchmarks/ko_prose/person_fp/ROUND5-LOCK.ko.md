# 024 5차 후보 실행 LOCK

> 0.4부터 이 기록이 실행한 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match` 등)을 쓴다. 기록 당시의 커밋·wheel로 재현할 때는 절의 안내와 기록에 적힌 고정 커밋·tar 절차를 먼저 따르고, 그런 안내나 절차가 없으면 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

### v4 실행 선택

독립 리뷰와 관제 승인 후 `r5-public-context`를 v4 후보로 연결한다. `r4-public-body`는 직전 전체 후보, `B-public-r3-off`는 기준 대조로 사용한다. 두 대조 경로와 다른 기존 후보의 소스·wheel·tar는 [3차 LOCK](LOCK.ko.md#3차-후보)과 [4차 LOCK](ROUND4-LOCK.ko.md)을 따른다. 관제와 독립 채점자가 v4 자료·규약·실행 상한을 공식 LOCK에 연결한다.

### 후보 목록과 실행 경로

[공통 정책](LOCK.ko.md#1차-참고-후보와-공통-정책), [NER 번들 및 설치 트리 해시](LOCK.ko.md#ner-번들과-런타임), [격리 실행](LOCK.ko.md#격리-실행과-시간-상한)을 승계한다.

| 후보 ID | 소스 전체 SHA | 실행 바이트 | 정책과 011에 제공할 후보 | 모델 | 실행 상한 |
| --- | --- | --- | --- | --- | --- |
| `r5-public-context` | `f9a980d8111d9463dccfafe6dbc496efc8563979` | 024 5차 소스 tar | `Round5Candidate(bundle)`의 장소·문맥·코드 제안을 공통 정책의 내장 후보와 함께 `review_plan`으로 실행한다. | 고정 CPU NER | 공통 + NER |

공식 채점기의 `r5-public-context` 분기에 다음 호출을 연결한다.

```python
from benchmarks.ko_prose.generalization.round5_policy import Round5Candidate
from benchmarks.ko_prose.person_fp.review import review_plan

candidate = Round5Candidate(bundle)
plan = review_plan(candidate, text, policy_version=revision, token_mode=token_mode)
```

`revision`에 공식 LOCK 정책 버전과 후보 ID를 포함한다. `plan.candidates` 좌표는 Python 원문 반개구간이다. 공통 초기화 30초·문서당 분석 5초, 좌표·기존 토큰 오류 0건이다. 019 NER 요건은 10,000자 warm P95 ≤3초와 피크 RSS ≤1.5 GiB다.

### 설치 파일과 아카이브 고정

> 0.4에서 작업 트리 `benchmarks/ko_prose/person_fp/round5_smoke.py`의 `DetectionPolicy`→`Policy` 이름을 바꿨다. 이 절의 `round5_smoke.py` 행 고정 값은 고정 커밋 `f9a980d`의 파일(기록 절차가 tar에 넣는 파일) 값이며 `dc0ee24`의 같은 경로 파일과도 일치한다. 이 절의 다른 고정 값은 바뀌지 않았다. 재현은 기록의 고정 커밋과 tar 절차를 따른다.

| 실행 바이트 | SHA-256 | 생성·출처 |
| --- | --- | --- |
| 024 5차 소스 tar `candidate-r5.tar` | `df8b27cf1fd2aefbdd7d6731ed84c5fb86a5060bf2bf0dacc97bbee46a57945c` | Git 2.50.0에서 아래 경로 순서로 생성했다. |
| 공개 계획 스모크 실행자 `round5_smoke.py` | `b84e7b4123cbe614b04c7d5a52ab7cec147f7953ef0c5e69e28bf36f08467344` | 타르에 포함한다. |

```sh
source_sha=f9a980d8111d9463dccfafe6dbc496efc8563979
p=benchmarks/ko_prose
git archive --format=tar "$source_sha" \
  packages/veilkit/src "$p/generalization/candidates.py" \
  "$p/generalization/improved_rules.py" "$p/generalization/fp_reduction.py" \
  "$p/generalization/ranked_prose.py" "$p/generalization/round3_policy.py" \
  "$p/generalization/round4_policy.py" "$p/generalization/round5_policy.py" \
  "$p/person_fp/review.py" "$p/address_start/verify_runtime.py" \
  "$p/person_fp/round5_smoke.py" > candidate-r5.tar
shasum -a 256 candidate-r5.tar
```

해시를 확인한 tar의 루트를 `LOCK_R5_SOURCE`로 설정한다. 기존 LOCK에 고정된 `LOCK_NER_SITE`, `LOCK_PYTHON`, `LOCK_BUNDLE`을 사용한다.

```sh
LOCK_R5_PYTHONPATH="$LOCK_R5_SOURCE/packages/veilkit/src:$LOCK_R5_SOURCE:$LOCK_NER_SITE"
run_r5_archive() (
  set -eu
  run_dir=$(mktemp -d)
  trap 'rm -r -- "$run_dir"' EXIT
  mkdir "$run_dir/home" "$run_dir/tmp"
  cd "$run_dir"
  /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 \
    HOME="$run_dir/home" TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 \
    PYTHONPATH="$LOCK_R5_PYTHONPATH" /usr/bin/sandbox-exec \
    -p '(version 1) (allow default) (deny network*)' "$LOCK_PYTHON" -B -S "$@"
)
run_r5_archive -m benchmarks.ko_prose.address_start.verify_runtime \
  --site-packages "$LOCK_NER_SITE" --veilkit-source "$LOCK_R5_SOURCE/packages/veilkit/src"
run_r5_archive -m benchmarks.ko_prose.person_fp.round5_smoke \
  --bundle "$LOCK_BUNDLE" --veilkit-root "$LOCK_R5_SOURCE/packages/veilkit/src"
```

공개 스모크와 해시를 대조한 뒤 공식 채점기에서 기존 LOCK의 `run_locked r5-public-context "$LOCK_R5_PYTHONPATH" v4` 형태로 호출한다.

### 공개 스모크와 계획 다이제스트

스모크는 `key`와 `length`를 각각 확인한다. 점검 계획은 코퍼스 순으로 문서 ID와 `(start, end, kind, sources)`를 연결한 UTF-8 JSONL의 SHA-256이다. 격리 tar에서 공개 스모크를 두 번 실행했고 112문서 점검 계획을 재현했다.

| 입력과 실행 | SHA-256 |
| --- | --- |
| 공개 스모크 입력 | `1893297574acc6c52ddf60ca81ef2b1b984a6bb3b139ad4b9d67bad468ed61f6` |
| `r5-public-context` 공개 스모크 계획 | `7d230776075fe3253fc95ca8ff06744f1ddf1b8f468a2690bef40e4e1f458106` |
| `B-public-r3-off` 공개 보정 점검 계획 | `4da370adaeeffd2512c74557c1d8a4df9ad16cc81ba3007f40762256bdf557e2` |
| `r4-public-body` 공개 보정 점검 계획 | `e810e3454aba8ae468bb6377f9d279a266d05312ef96f1c4a021acca0703e650` |
| `r5-public-context` 공개 보정 점검 계획 | `f6bf4f0ef5d592a2e3f870bd3940e395693e8c3ee13faf8dd70b2ebc034206e3` |

### 제외 후보와 근거

| 후보 | 제외 근거 |
| --- | --- |
| 일반 학교 접미사·번호까지 제거한 초안 | 공립·민간 학교, 보호 인명, 개인 주소와 생활 방 번호를 구별할 근거가 부족해 튜닝 단계에서 범위를 좁혔다. |
| 기존 실험·진단 경로 | [기존 LOCK](LOCK.ko.md#제외-후보와-근거)의 제외 근거를 적용한다. |

### 사전 등록

1. **PERSON.** v4에서 `B-public-r3-off` 대비 대등한 정확 재현율을 예상한다. 공개 점검에서 두 기준과 후보의 정탐은 모두 398/426이고 기준 대비 paired 95% CI는 [0, 0]%p였다. 공식 기준 R≥80%를 별도로 판정한다.
2. **오탐.** v4에서 4차 대비 공개 장소·문맥어·문서코드와 양성이 없는 문서의 전체 오탐 감소를 예상한다. 공개 점검에서 4차→5차 전체 FP 161→154, PB 55→49/147, 양성이 없는 문서 FP 17→16이다. 문서당 중앙값/P90은 두 경로 모두 1/3이었다. v4의 P90≤5 충족 여부는 공식 결과에서 판정한다.
3. **근거의 범위.** 확장 공개 점검에 PUBLIC_PLACE·CONTEXT·ADDRESS_LIKE_ID 독립 분모가 없고 CODE 적중은 0/29로 동일했다. 문형의 실제 겹침에 따라 개선 폭이 달라진다. 공공 시설과 유사한 민간 조직명 및 장소 옆 주소의 정확 정탐을 함께 확인한다.
4. **비교 단위.** 보고값은 모든 유형 exact FP의 문서당 중앙값·nearest-rank P90, PERSON exact P/R, 보호값 없는 문서 FP 합과 분모를 포함한다. PUBLIC_PLACE·CONTEXT·ADDRESS_LIKE_ID·CODE·PB는 유형별 보존 구간에 대한 적중을 별도로 기록한다. [공개 점검과 검증 원자료](ROUND5.ko.md)
5. **성능.** 10,000자 실제 추론에서 warm P95 563.73 ms, 피크 RSS 192 MiB로 019 NER 상한을 충족했다. 4차 대비 P95 증분은 +3.14%다. [실행별 집계](round5-results.json)
