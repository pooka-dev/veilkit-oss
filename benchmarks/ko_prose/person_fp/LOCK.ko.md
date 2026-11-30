# 024 한국어 검토 후보 실행 바이트

[2차 후보](#2차-후보)도 같은 정책·모델·격리 명령을 사용한다. 후보 선정 근거는 [2차 점검](ROUND2.ko.md)에 있다.
[3차 후보](#3차-후보)는 [3차 판정과 수치](ROUND3.ko.md)를 따른다.

## 후보 목록과 실행 경로

공통 정책은 `DetectionPolicy(regions=("KR", "US", "UK"), languages=("en", "ko"), kinds=None, word_level="none", numbers=False, sensitive_fields=None, korean_prose=False)`다. `analyze_text`의 `mode="pii"`, `dictionary=None`, `nouns=False`, `numbers=False`로 실행한다. `PERSON`의 VeilKit 유형은 `NAME`이다. 지역과 대상 유형은 문서별로 바꾸지 않는다.

아래 변경 후보의 실행자 인터페이스를 고정했다. v3 후보 목록에 추가하려면 [공개·개발 판정](README.ko.md)을 먼저 적용한다. `RC2-OFF`는 019의 배포 기준이다.

| 후보 ID | 전체 소스 SHA | 실행 바이트 | 공통 정책에서의 호출 | 모델 | 시간 상한 |
| --- | --- | --- | --- | --- | --- |
| `RC2-OFF` | `da40500172f5410915a5a7b45bdba6ced5aedd55` | 019 rc2 wheel | `analyze_text`, 내장 탐지 | — | 공통 |
| `B-public` | `41f309561dc9f845ba510861f3173e6a4c284ae5` | 024 소스 tar | `Candidate("B-public", bundle)` | NER 번들 | 공통 + NER |
| `C-plus` | 같은 SHA | 024 소스 tar | `Candidate("C-plus", bundle)` | NER 번들 | 공통 + NER |
| `B-public-person-context` | 같은 SHA | 024 소스 tar | `Candidate("B-public", bundle, fp_reduction="person-context")` | NER 번들 | 공통 + NER |
| `C-plus-person-context` | 같은 SHA | 024 소스 tar | `Candidate("C-plus", bundle, fp_reduction="person-context")` | NER 번들 | 공통 + NER |
| `B-public-public-context` / `C-plus-public-context` | 같은 SHA | 024 소스 tar | 동일 경로의 `fp_reduction="public-context"` | NER 번들 | 공통 + NER |
| `B-public-combined` / `C-plus-combined` | 같은 SHA | 024 소스 tar | 동일 경로의 `fp_reduction="combined"` | NER 번들 | 공통 + NER |

모델 경로는 `benchmarks.ko_prose.person_fp.review.review_plan(candidate, text, policy_version=revision, token_mode=token_mode)`을 호출한다. `revision`에는 LOCK의 정책 버전과 표의 후보 ID를 포함한다. 리뷰 계획은 후보 결과에서 공통 정책의 내장 범위를 뺀 `PiiMatch`만 `analyze_text`의 `detector=`로 넘긴다. 채점 원점은 `plan.candidates`의 Python 원문 반개구간이다. 규약은 exact TP/FP/FN과 후보가 0개인 문서, 공개 적중 전체 분모 및 부분 일치를 별도로 처리한다. 문서당 exact FP의 P90은 nearest rank이고 중앙값은 가운데 두 값의 산술 평균을 허용한다.

## 설치 파일과 아카이브 고정

| 실행 바이트 | SHA-256 | 비고 |
| --- | --- | --- |
| 019 rc2 wheel | `2173fa05150d4e6ae26194c38965ccab8f889c3908e868d0e364b8a114983a95` | 019 고정값. 024의 개발 점검은 통합 소스에서 실행했다. |
| 024 소스 tar | `74116340c9935b27f9468517d19568e47511ad3b104ef77600257bc1033325fd` | Git 2.50.0. 아래 경로 순서. |
| 개발 검증 CPython 3.12.7 실행 파일 | `8aa50c1a2f9965ac8c7dcc7fe82b5b450b8187a0d024fb8cd654d6ee846a2fa5` | macOS 26.5.2 arm64. 다른 공급본을 쓰면 런타임을 다시 대조한다. |
| 공개 E0 전체 코퍼스 | `3ea9e25312593d10af2c4aa08ef9e1ed550fb5e6af2a9ad6ca42af632116476f` | 2,304문서. 이 가운데 E0 홀드아웃 2,160문서를 점검에 사용했다. |

```sh
source_sha=41f309561dc9f845ba510861f3173e6a4c284ae5
p=benchmarks/ko_prose
git archive --format=tar "$source_sha" \
  packages/veilkit/src "$p/generalization/candidates.py" \
  "$p/generalization/improved_rules.py" "$p/generalization/fp_reduction.py" \
  "$p/person_fp/review.py" "$p/address_start/verify_runtime.py" > candidate.tar
shasum -a 256 candidate.tar
```

아카이브를 풀기 전에 해시를 대조한다. `RC2-OFF` wheel은 깨끗한 venv에 네트워크를 차단하고 `python -I -m pip install --no-index --no-deps "$LOCK_WHEEL"`로 설치한다. 모델 경로는 아카이브의 `packages/veilkit/src`, 아카이브 루트, 아래 NER `site-packages`를 순서대로 검색한다. 실행 전 [`verify_runtime.py`](../address_start/verify_runtime.py)로 `veilkit`과 NER import 원점 및 세 설치 트리를 대조한다. `RC2-OFF`의 검색 경로는 wheel 설치 venv의 `site-packages`다.

## NER 번들과 런타임

KoELECTRA-small-v3 INT8 `atonlee/koelectra-ko-pii-ner@1e75c01e707232401883cf364151bbe2e560c708`을 CPU provider에서 실행한다. intra-op과 inter-op 스레드는 각각 1개, 창 256토큰에 중첩 32토큰이다. 모델의 `PER`, `ORG`, `ADDR`만 사용한다. 실행자가 구성할 모델 디렉터리는 다음 5개 파일을 그대로 제공해야 한다. 설치 트리의 해시 계산은 상대 경로와 개별 SHA-256을 사용하며 `__pycache__`와 `.pyc`를 제외한다.

| 파일 또는 설치 트리 | 고정 SHA-256 |
| --- | --- |
| `manifest.json` | `61b55b92854ab1742bb3770ba47caf073ec20db1e2177020d09e9c809544a2c0` |
| `model.onnx` | `53cd2da73867d0a66ea2bec70b582d164115803788438bd63fd8a9ed365868e7` |
| `tokenizer.json` | `9bc85a2412ae3694bffac69cb152a9aafd59fd0357e540a343fa9daa62099c38` |
| `config.json` | `65b1c2e17c4eb6d4f5be29e4374784a03c7b886229af948757e55f3b79444a23` |
| `model-card.md` | `fdf555f378262369d4f6477e3f2f7a07d4b4404bcbbc65e88c73031c92f21597` |
| ONNX Runtime 1.32.0 | `a2692eab19a3688d62f2d4678722c4362c54a91c8aaac4322841bf5ef06a646d` |
| Tokenizers 0.23.3 | `e8fdcb74e5f9208ea2a766a608113268875d27f74fbaee9de38e0b0e2c940ca9` |
| NumPy 2.5.5 | `57e02ad305c792e2fc3f0ece249917860f160a5613a53fa8847a9d1171906285` |

## 격리 실행과 시간 상한

아래는 관제가 승인된 후보를 채점기에 연결할 때 사용할 argv 형식이다. 공식 채점기의 실제 인자, 정책 버전, 자료·규약·채점기 해시와 시간 상한을 관제가 최종 확인한다. 코드와 번들은 읽기 전용으로 전달한다. 이 작업에서 실행한 [개발 점검 명령](README.ko.md#재현)을 먼저 같은 환경에서 스모크한다.

```sh
run_locked() (
  set -eu
  run_dir=$(mktemp -d)
  trap 'rm -r -- "$run_dir"' EXIT
  mkdir "$run_dir/home" "$run_dir/tmp"
  cd "$run_dir"
  /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 \
    HOME="$run_dir/home" TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 \
    PYTHONPATH="$2" /usr/bin/sandbox-exec \
    -p '(version 1) (allow default) (deny network*)' \
    "$LOCK_PYTHON" -B -S "$LOCK_SCORER" \
    --lock "$LOCK_MANIFEST" --candidate "$1" --suite "$3"
)
```

| 적용 범위 | 019에서 승계한 검증 상한 |
| --- | --- |
| 공통 | 초기화 30초, 문서당 분석 5초. 후보별 v3 실행 총 상한은 관제가 v3 분모에 맞춰 명시한다. 구조형 E0는 35분. 실행·좌표·기존 토큰 침범 오류 허용 0건. |
| 규칙 경로 | 동일 정책 off 대비 1 MiB warm P95 증가 ≤20%. 예열 2쌍, 평가 30쌍. |
| NER | 한국어 10,000자 warm P95 ≤3초, 피크 RSS ≤1.5 GiB. 예열 2회, 평가 20회. |

## 2차 후보

공통 정책, 011 실행자, `RC2-OFF`, NER 아티팩트와 상한은 위와 같다. `RC2-OFF`는 위 wheel에서 읽는다. 2차 신설 및 대조 경로는 소스 `beefd11dea47be9e4e9ec8e69282ef2ebae9a62c`의 2차 tar를 사용한다.

| 후보 ID | 실행 바이트 | `Candidate` 설정 | 모델·상한 |
| --- | --- | --- | --- |
| `B-public-r2-off` / `C-plus-r2-off` | 2차 소스 tar | 각각 `B-public` / `C-plus`, `fp_reduction` 생략 | 위 NER·공통 상한 |
| `B-public-weighted` / `C-plus-weighted` | 2차 소스 tar | 같은 기준 경로에 `fp_reduction="weighted"` | 위 NER·공통 상한 |
| `B-public-bounded` / `C-plus-bounded` | 2차 소스 tar | 같은 기준 경로에 `fp_reduction="bounded"` | 위 NER·공통 상한 |
| `B-public-agreement` / `C-plus-agreement` | 2차 소스 tar | 같은 기준 경로에 `fp_reduction="agreement"` | 위 NER·공통 상한 |

**2차 소스 tar SHA-256** `001008dec2bdb4ea294c56730f053387eeddf46a00982bdf33e90058cd435530`. Git 2.50.0에서 다음 순서로 생성했다.

```sh
source_sha=beefd11dea47be9e4e9ec8e69282ef2ebae9a62c
p=benchmarks/ko_prose
git archive --format=tar "$source_sha" \
  packages/veilkit/src "$p/generalization/candidates.py" \
  "$p/generalization/improved_rules.py" "$p/generalization/fp_reduction.py" \
  "$p/generalization/ranked_prose.py" "$p/person_fp/review.py" \
  "$p/address_start/verify_runtime.py" > candidate-r2.tar
shasum -a 256 candidate-r2.tar
```

archive SHA와 `verify_runtime.py`의 import 원점을 먼저 확인한다. `revision`은 `024-r2`와 표의 후보 ID, 관제 LOCK 정책 버전을 포함한다. `run_locked` 명령의 검색 경로를 2차 타르의 `packages/veilkit/src`, 타르 루트와 NER 런타임에 연결한다. [공개 입력 재현](ROUND2.ko.md#재현)은 이 소스의 구현·점검 증거이며 관제의 공식 실행을 대체하지 않는다.

## 3차 후보

공통 VeilKit 정책, `analyze_text` 실행자, CPU 모델과 런타임, `RC2-OFF` wheel과 격리 명령은 위 값을 사용한다. 개발 기준은 `B-public-r3-off`다. 3차 후보 ID 및 정책 결합을 아래처럼 고정한다.

| 후보 ID | 전체 소스 SHA | `Candidate` 정책 | 모델·상한 |
| --- | --- | --- | --- |
| `B-public-r3-off` | `ef581997f2874a23ad5b2b415f7b1dcc63c987ca` | `B-public`, 옵션 생략 | 위 NER·공통 상한 |
| `B-public-r3-weighted` | 같은 SHA | `B-public`, `fp_reduction="weighted"` | 위 NER·공통 상한 |
| `B-public-r3-person` | 같은 SHA | `B-public`, `fp_reduction="r3-person"` | 위 NER·공통 상한 |
| `B-public-r3-full` | 같은 SHA | `B-public`, `fp_reduction="r3-full"` | 위 NER·공통 상한 |
| `C-plus-r3-full` | 같은 SHA | `C-plus`, `fp_reduction="r3-full"` | 위 NER·공통 상한 |

3차 tar SHA-256은 `2431241bd5333c36ff7a2a877bad0ccff28c59fb89e307ac76484d10e29254cb`다. Git 2.50.0에서 아래 순서로 생성했다. Python 검색 경로는 아카이브의 `packages/veilkit/src`, 아카이브 루트, 검증된 NER `site-packages`다. `revision`에 `024-r3`, 후보 ID, 관제 LOCK 정책 버전을 포함한다. 후보 도입 여부와 공식 독립 채점 절차는 관제가 결정한다.

```sh
source_sha=ef581997f2874a23ad5b2b415f7b1dcc63c987ca
p=benchmarks/ko_prose
git archive --format=tar "$source_sha" \
  packages/veilkit/src "$p/generalization/candidates.py" \
  "$p/generalization/improved_rules.py" "$p/generalization/fp_reduction.py" \
  "$p/generalization/ranked_prose.py" "$p/generalization/round3_policy.py" \
  "$p/person_fp/review.py" "$p/address_start/verify_runtime.py" > candidate-r3.tar
shasum -a 256 candidate-r3.tar
```

동일 경로의 이전 타르 SHA-256은 `25a1a65`의 `7fdb0ed569de7807272837d665c7725009af4752a0aa1d72a615aabfd7e2ed13`, `c514451`의 `339ffae45446fd741486a648ae354e8aba332ca911b280f8b46f17779856ac74`, `4e8370f`의 `74dcff84babb14473f8cf1dfb4f18b12cf13bc0158f3e81df99cf5e38db4dfcd`다. [성능 원자료](round3-performance.json)에서 각 시점과 측정을 연결한다.
