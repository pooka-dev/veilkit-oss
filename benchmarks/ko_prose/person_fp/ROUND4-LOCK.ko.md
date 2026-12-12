# 024 4차 후보 실행 LOCK

> 0.4부터 이 기록이 실행한 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match` 등)을 쓴다. 기록 당시의 커밋·wheel로 재현할 때는 절의 안내와 기록에 적힌 고정 커밋·tar 절차를 먼저 따르고, 그런 안내나 절차가 없으면 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

### v3 실행 선택

독립 리뷰와 관제 승인 후 **`RC2-OFF` → `B-public-r3-off` → `B-public-r3-weighted` → `B-public-r3-full` → `r4-public-body`**를 v3 한 회차에서 비교한다. 앞의 네 경로는 [기존 LOCK](LOCK.ko.md#3차-후보)의 wheel·tar를 사용한다. 관제와 독립 채점자가 v3 자료·규약·채점기·실행 상한을 공식 LOCK에 연결한다.

### 후보 목록과 실행 경로

[공통 정책](LOCK.ko.md#1차-참고-후보와-공통-정책), [NER 번들 및 설치 트리 해시](LOCK.ko.md#ner-번들과-런타임), [격리 실행](LOCK.ko.md#격리-실행과-시간-상한)을 승계한다.

| 후보 ID | 소스 전체 SHA | 실행 바이트 | 정책과 011에 제공할 후보 | 모델 | 실행 상한 |
| --- | --- | --- | --- | --- | --- |
| `r4-public-body` | `6453a8b68cb9b5047d17188bd431332322fbf4ae` | 024 4차 재동결 소스 tar | `Round4Candidate(bundle)`에 공통 정책 적용. 3차 전체 후보를 공개 행정기관 본체 중심으로 거르고, `review_plan`에서 공통 정책의 내장 후보를 포함한다. | 고정 CPU NER | 공통 + NER |

공식 채점기에서 후보 ID가 `r4-public-body`이면 생성 분기를 아래처럼 추가하고 011 실행 경로를 사용한다. 후보 객체의 반환값은 011에 넘길 제안이다. 공통 정책의 내장 후보는 011 계획에 포함된다.

```python
from benchmarks.ko_prose.generalization.round4_policy import Round4Candidate
from benchmarks.ko_prose.person_fp.review import review_plan

candidate = Round4Candidate(bundle)
plan = review_plan(candidate, text, policy_version=revision, token_mode=token_mode)
```

`revision`에 공식 LOCK 정책 버전과 후보 ID를 담는다. 좌표는 `plan.candidates`의 Python 원문 반개구간이다. 초기화 30초·문서당 분석 5초, 좌표·토큰 오류 허용 0건을 적용한다. NER 검증 기준은 한국어 10,000자 warm P95 ≤3초, 피크 RSS ≤1.5 GiB다.

### 설치 파일과 아카이브 고정

> 0.4에서 작업 트리 `benchmarks/ko_prose/person_fp/round4_smoke.py`의 `DetectionPolicy`→`Policy` 이름을 바꿨다. 이 절의 `round4_smoke.py` 행 고정 값은 고정 커밋 `6453a8b`의 파일(기록 절차가 tar에 넣는 파일) 값이며 `dc0ee24`의 같은 경로 파일과도 일치한다. 이 절의 다른 고정 값은 바뀌지 않았다. 재현은 기록의 고정 커밋과 tar 절차를 따른다.

| 실행 바이트 | SHA-256 | 생성·출처 |
| --- | --- | --- |
| 024 4차 재동결 소스 tar `candidate-r4.tar` | `6e019a901b21b649a4d0c951fef4bc6f6387617baf22222621164ef98b978dd3` | Git 2.50.0에서 재동결 커밋과 아래 경로 순서로 생성. |
| 공개 계획 스모크 실행자 `round4_smoke.py` | `cb6222a75d37beccb847d340f51e743895ccc09812f9da816f99d388138d849b` | 타르에 포함한다. |

```sh
source_sha=6453a8b68cb9b5047d17188bd431332322fbf4ae
p=benchmarks/ko_prose
git archive --format=tar "$source_sha" \
  packages/veilkit/src "$p/generalization/candidates.py" \
  "$p/generalization/improved_rules.py" "$p/generalization/fp_reduction.py" \
  "$p/generalization/ranked_prose.py" "$p/generalization/round3_policy.py" \
  "$p/generalization/round4_policy.py" "$p/person_fp/review.py" \
  "$p/address_start/verify_runtime.py" "$p/person_fp/round4_smoke.py" > candidate-r4.tar
shasum -a 256 candidate-r4.tar
```

`PYTHONPATH` 순서는 푼 tar의 `packages/veilkit/src`, tar 루트, 고정 NER 런타임의 `site-packages`다. 공개 스모크를 먼저 검증한 뒤 기존 LOCK의 `run_locked r4-public-body "$LOCK_R4_PYTHONPATH" v3`에 이 검색 경로를 바인딩한다.

### 공개 스모크와 재점검 다이제스트

아래에서 `LOCK_R4_SOURCE`는 해시를 대조한 tar의 루트다. 잠긴 `LOCK_NER_SITE`, `LOCK_BUNDLE`, `LOCK_PYTHON`으로 소스와 런타임 import 원점을 확인한다. 스모크는 공개 3문서의 `key`와 `length` 계획 좌표 및 기존 토큰 침범 여부를 검증한다.

```sh
LOCK_R4_PYTHONPATH="$LOCK_R4_SOURCE/packages/veilkit/src:$LOCK_R4_SOURCE:$LOCK_NER_SITE"
run_r4_archive() (
  set -eu
  run_dir=$(mktemp -d)
  trap 'rm -r -- "$run_dir"' EXIT
  mkdir "$run_dir/home" "$run_dir/tmp"
  cd "$run_dir"
  /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 \
    HOME="$run_dir/home" TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 \
    PYTHONPATH="$LOCK_R4_PYTHONPATH" /usr/bin/sandbox-exec \
    -p '(version 1) (allow default) (deny network*)' "$LOCK_PYTHON" -B -S "$@"
)
run_r4_archive -m benchmarks.ko_prose.address_start.verify_runtime \
  --site-packages "$LOCK_NER_SITE" --veilkit-source "$LOCK_R4_SOURCE/packages/veilkit/src"
run_r4_archive -m benchmarks.ko_prose.person_fp.round4_smoke \
  --bundle "$LOCK_BUNDLE" --veilkit-root "$LOCK_R4_SOURCE/packages/veilkit/src"
```

| 공개 스모크 바이트 | SHA-256 |
| --- | --- |
| 입력 | `33c4130d3ba2111e874e1158065cb99a76c32a6464a0166d4dbffbbe94b7e127` |
| `r4-public-body` 011 계획 | `4ae3a42d21287acd6cd3c629e9d32679fcd35edd3ab3e2f1cfcea55d20ed7566` |

공개 보정 점검 82문서를 코퍼스 순으로 처리해 `[doc_id, [[start, end, kind, sources], ...]]`를 UTF-8 JSONL로 직렬화한 011 계획 SHA-256이다. 기존 계획 회귀는 [집계](round4-results.json)의 세트별 `plan_sha256`에 있다. tar를 분리한 환경에서 후보·VeilKit import 원점과 고정 설치 트리를 검증하고 82문서의 4차 계획 해시를 재현했다.

| 후보 | 공개 보정 점검 011 계획 SHA-256 |
| --- | --- |
| `B-public-r3-off` | `d89d93cea760b9bb5c58b5d328fe0a37c8952c6e3c88702849ecdcb679a8285b` |
| `B-public-r3-full` | `7798bceaf34712ce3097bafd6d9fb2541ed7aca2a20c6ac633e41889270c8be3` |
| `r4-public-body` | `91c86942a1ee6c6c449a58a0a6beb6c674f96f932743452b9f3294147f632e90` |

### 제외 후보와 근거

| 후보 | 제외 근거 |
| --- | --- |
| 기존 1~3차 제외 경로 | [기존 LOCK의 제외 기준](LOCK.ko.md#제외-후보와-근거)을 적용한다. |
| `b027d6c`의 4차 초기 바이트 | 독립 리뷰에서 인명·민간 조직명 제거가 재현돼 `6453a8b`의 재동결 바이트로 교체했다. 초기 자료는 `12d6cc8`에 남아 있다. |

### 사전 등록

1. **PERSON 재현율.** `r4-public-body`의 정확 인명 재현율은 `B-public-r3-off`와 유사할 것으로 예상한다. 독립 공개 점검을 안전 수정 후 다시 실행했을 때도 정확 PERSON 정탐 집합이 같았다(204/225, paired 95% CI [0, 0]%p). 공식 v3에서는 절대 재현율 ≥80%와 문서당 전체 exact FP 중앙값 ≤2·P90 ≤5를 확인한다.
2. **PB.** 공개 행정기관 문형의 추가 적용으로 `B-public-r3-full`보다 PB 적중이 감소할 것으로 예상한다. 관측 폭은 v3의 기관 문형에 의존한다. 공개 점검에서는 기준 80/103, 3차 전체 72/103, 재동결 4차 42/103이다. 기관과 형태가 유사한 민간 조직 및 기관 바로 앞의 인명에서 정확 정탐 손실을 함께 비교한다.
3. **공개 근거의 범위.** 독립 보정 자료의 점검은 7군집이고 작성자 한 명, 짧은 문서가 중심이다. 튜닝의 드문 성 비중은 68%, 점검은 24%다. 기존 공개·개발 세트 9개의 계획은 3차 전체와 일치했다. 별도로 추가한 리뷰·스모크 문서 3개에서 PB 적중 3건 중 2건을 제거했다.
4. **성능.** 10,000자 실제 추론 warm P95 993.53 ms, 프로세스 피크 RSS 217.55 MiB로 019 NER 상한을 충족했다. 1 MiB에서 양쪽에 같은 NER 출력과 복원 후보를 재생했을 때 3차 전체 대비 warm P95 증분은 +9.93%였다. 독립 리뷰의 019 판정에 따라 1 MiB +20%는 규칙 경로에 적용한다. [4차 점검 및 성능 근거](ROUND4.ko.md)
