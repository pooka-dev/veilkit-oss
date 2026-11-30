# 024 6차 후보 실행 LOCK

## v4 실행 선택과 중단 조건

독립 리뷰와 관제 승인 후 후보 ID `r6-public-institution`을 공식 011 채점기에 연결한다. 대조군은 `B-public-r3-off`, `r4-public-body`다. 공통 정책·기존 후보 소스와 wheel·CPU NER 번들 5개 파일·설치 트리·실행 상한은 [공통 LOCK](LOCK.ko.md)과 [r4 LOCK](ROUND4-LOCK.ko.md)을 따른다. 기존 후보의 바이트는 각 LOCK의 원래 커밋에서 생성한다.

[후보와 함께 동결한 사전 등록](ROUND6-PREREG.ko.md)을 적용한다. r4 대비 전체 FP의 예상 상대 감소는 0~5%이며 악화 가능성도 있다. r5의 공개 이득은 tune −27%에서 check −4%로 축소됐고 r4 P90은 공개 3, 블라인드 v3에서 7이었다. 공개 이득 0건인 장소 규칙은 제거했다. **ORG exact recall이 r4보다 낮거나 paired 95% CI 하한이 −3%p 미만이거나 r4의 민간 ORG 정확 구간이 하나라도 사라지면 중단한다.** 판정 불가 시 보류한다. [공개 검증 결과](ROUND6.ko.md)

## 실행 경로

| 후보 ID | 소스 전체 SHA | 실행 바이트 | 정책·모델 |
| --- | --- | --- | --- |
| `r6-public-institution` | `15f31f7881c127cb1924b29fd815b7ef6b77a6cc` | `candidate-r6.tar` | `Round6Candidate(bundle)` 및 공통 정책의 내장 후보, 고정 CPU NER |

```python
from benchmarks.ko_prose.generalization.round6_policy import Round6Candidate
from benchmarks.ko_prose.person_fp.review import review_plan

candidate = Round6Candidate(bundle)
plan = review_plan(candidate, text, policy_version=revision, token_mode=token_mode)
```

`revision`에는 공식 정책 버전과 후보 ID를 포함한다. `plan.candidates`의 원문 Python 반개구간을 채점한다. 토큰 모드는 `key`와 `length`다. 초기화 30초·문서당 5초, 좌표·기존 토큰 오류 0건, 019 10,000자 warm P95 ≤3초·피크 RSS ≤1.5 GiB를 적용한다. v4 입력·규약·공식 실행 총 상한은 독립 채점자가 관제 LOCK에 연결한다.

## 설치 파일과 공개 계획 SHA-256

| 바이트 또는 계획 | SHA-256 |
| --- | --- |
| 6차 소스 tar (Git 2.50.0) | `7b997c5220934d162f6887a6cd38c89aa26fced5de9c7d84e9add0315b467e12` |
| tar 내부 `round6_smoke.py` | `1954427bb941974200bb0ff58f9304605f2254296a5fcaf779cb7133be57c4ab` |
| 스모크 입력 | `75f3d5f676560e0d2723c229e891bbc060292471585caf106fab868eac3b6f1d` |
| 스모크 계획 (2회 일치) | `f8e6e374ab73c99b4b5f3b11818d35b5eb9616057df88fc089cd00a5154c88b1` |
| r3-off 공개 check | `4da370adaeeffd2512c74557c1d8a4df9ad16cc81ba3007f40762256bdf557e2` |
| r4 공개 check | `e810e3454aba8ae468bb6377f9d279a266d05312ef96f1c4a021acca0703e650` |
| r5 공개 check | `f6bf4f0ef5d592a2e3f870bd3940e395693e8c3ee13faf8dd70b2ebc034206e3` |
| r6 공개 tune | `995822c5a1d0a0993e6f66cf9279da3620677579ea2d8ea1ea66db41b55e2348` |
| r6 공개 check (tar 재현) | `157b80c4fa4e158d35c3528da42f7f8c4818593bae6670fbfe2421d3dbe652f6` |

## 격리 실행 및 공개 회귀 재현

깨끗한 동결 커밋 체크아웃의 루트에서 실행한다. `LOCK_BUNDLE`, `LOCK_NER_SITE`, `LOCK_PYTHON`은 공통 LOCK의 바이트를 가리키는 절대 경로다. `E0_CORPUS`의 기본값은 공개 후보 배포 디렉터리에서 복구한 실제 파일명이다. 전체 2,304문서 원본의 해시를 검증한 뒤 한국어 holdout을 선택한다.

```sh
set -eu
source_sha=15f31f7881c127cb1924b29fd815b7ef6b77a6cc
[ "$(git rev-parse HEAD)" = "$source_sha" ]
repo=$PWD
run_dir=$(mktemp -d)
mkdir "$run_dir/home" "$run_dir/tmp" "$run_dir/src"
p=benchmarks/ko_prose/person_fp
sh "$p/round6_archive.sh" "$source_sha" > "$run_dir/candidate-r6.tar"
expected=7b997c5220934d162f6887a6cd38c89aa26fced5de9c7d84e9add0315b467e12
(cd "$run_dir" && echo "$expected  candidate-r6.tar" | shasum -a 256 -c -)
tar xf "$run_dir/candidate-r6.tar" -C "$run_dir/src"

run_offline() (
  cd "$run_dir"
  env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 HOME="$run_dir/home" \
    TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 PYTHONPATH="$path_set" \
    sandbox-exec -p '(version 1) (allow default) (deny network*)' "$LOCK_PYTHON" -B -S "$@"
)
archive_path="$run_dir/src/packages/veilkit/src:$run_dir/src"
path_set="$archive_path:$LOCK_NER_SITE"
run_offline -m benchmarks.ko_prose.address_start.verify_runtime \
  --site-packages "$LOCK_NER_SITE" --veilkit-source "$run_dir/src/packages/veilkit/src"
run_offline -m benchmarks.ko_prose.person_fp.round6_smoke \
  --bundle "$LOCK_BUNDLE" --veilkit-root "$run_dir/src/packages/veilkit/src"

# 점검 실행자와 공개 자료를 추가하고 후보는 tar에서 로드한다.
path_set="$archive_path:$repo:$repo/benchmarks/ko_prose:$LOCK_NER_SITE"
run_compare() {
  run_offline -m benchmarks.ko_prose.person_fp.round6_compare \
    --bundle "$LOCK_BUNDLE" --source "$source_sha" "$@"
}
E0_CORPUS=${E0_CORPUS:-"$(dirname "$LOCK_BUNDLE")/public/E0-corpus.jsonl"}
expected=3ea9e25312593d10af2c4aa08ef9e1ed550fb5e6af2a9ad6ca42af632116476f
echo "$expected  $E0_CORPUS" | shasum -a 256 -c -
run_compare --split check --output "$run_dir/check.json"
run_compare --split check --e0-corpus "$E0_CORPUS" --output "$run_dir/legacy.json"
run_offline -m benchmarks.ko_prose.person_fp.round6_performance \
  --source "$source_sha" --bundle "$LOCK_BUNDLE" --wait-seconds 900 \
  --output "$run_dir/performance.json"
run_offline -m benchmarks.ko_prose.person_fp.round6_dense > "$run_dir/dense.json"
```

기존 LOCK의 `run_locked r6-public-institution "$archive_path:$LOCK_NER_SITE" v4` 형식으로 공식 채점기를 실행한다. 공개 자료와 회귀 실행자는 공식 후보 tar에서 제외했다.

## 제외 후보와 성능 확인

r5는 민간 ORG·인명·주소를 삭제하는 사례가 있어 공개 진단 대조로만 기록한다. 앞선 후보의 제외 근거는 [r5 LOCK](ROUND5-LOCK.ko.md)을 승계한다. r6 공개 check에서 r4 대비 FP는 161→155이고, 1만 자 NER의 warm P95는 748.68→871.68 ms(+16.43%), 피크 RSS는 212.94 MiB였다. [실행별 표본과 계획](round6-results.json)
