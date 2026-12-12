# 024 한국어 검토 후보 실행 바이트

> 0.4부터 이 기록이 실행한 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match` 등)을 쓴다. 기록 당시의 커밋·wheel로 재현할 때는 절의 안내와 기록에 적힌 고정 커밋·tar 절차를 먼저 따르고, 그런 안내나 절차가 없으면 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

[2차 후보](#2차-후보)도 같은 정책·모델·격리 명령을 사용한다. 후보 선정 근거는 [2차 점검](ROUND2.ko.md)에 있다.
[3차 후보](#3차-후보)는 [3차 판정과 수치](ROUND3.ko.md)를 따른다.

## 1차 참고 후보와 공통 정책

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

### v3 실행 선택

관제의 승인 순서는 **`RC2-OFF` → `B-public-r3-off` → `B-public-r3-weighted` → `B-public-r3-full`**이다. `RC2-OFF`는 배포 기준, `B-public-r3-off`는 모델 기준, `B-public-r3-weighted`는 2차 정책, `B-public-r3-full`은 PB 문맥을 추가한 비교 후보로 사용한다. 관제와 독립 채점자가 v3 자료·규약·채점기·실행 상한을 별도 LOCK에 연결한다.

### 후보 목록과 실행 경로

공통 VeilKit 정책과 옵션은 위와 같다. `RC2-OFF`는 해당 wheel의 `analyze_text`에 공통 정책을 전달한다. 모델 경로는 tar에 담긴 `review_plan`을 사용한다. 이 실행자는 같은 정책의 내장 후보와 위치·유형이 같은 항목을 뺀 추가 후보를 `analyze_text`에 넘기고 실제 011 계획을 반환한다. 샘플 `policy_version`에는 후보 ID와 관제 LOCK 정책 버전을 포함한다.

| 후보 ID | 소스 전체 SHA | 실행 바이트 | 정책과 011에 제공할 후보 | 모델 | 실행 상한 |
| --- | --- | --- | --- | --- | --- |
| `RC2-OFF` | `da40500172f5410915a5a7b45bdba6ced5aedd55` | 019 rc2 wheel | 공통 정책의 내장 탐지 | 해당 없음 | 공통 |
| `B-public-r3-off` | `e8d9563891bc67047765285c123be8407e37eb43` | 024 v3 소스 tar | `Candidate("B-public", bundle)`, 기존 모델 후보 | 고정 CPU NER | 공통 + NER |
| `B-public-r3-weighted` | `e8d9563891bc67047765285c123be8407e37eb43` | 024 v3 소스 tar | `Candidate("B-public", bundle, fp_reduction="weighted")` | 고정 CPU NER | 공통 + NER |
| `B-public-r3-full` | `e8d9563891bc67047765285c123be8407e37eb43` | 024 v3 소스 tar | `Candidate("B-public", bundle, fp_reduction="r3-full")` | 고정 CPU NER | 공통 + NER |

### 설치 파일과 아카이브 고정

> 0.4에서 `benchmarks/ko_prose/person_fp/v3_freeze_smoke.py`의 `DetectionPolicy`→`Policy` 이름을 바꿔 이 절에서 그 파일의 SHA-256 고정 값은 작업 트리 파일과 다르다. 그 고정 값은 `dc0ee24`의 같은 경로 파일과 일치한다(`git show dc0ee24:<경로> | shasum -a 256`). 이 절의 다른 고정 값은 바뀌지 않았다. 재현에는 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

| 실행 바이트 | SHA-256 | 생성·출처 |
| --- | --- | --- |
| 019 rc2 wheel `veilkit-0.1.1rc2-py3-none-any.whl` | `2173fa05150d4e6ae26194c38965ccab8f889c3908e868d0e364b8a114983a95` | 013의 `da40500`과 `SOURCE_DATE_EPOCH=1795983719`로 오프라인 재빌드했고 고정 SHA와 일치했다. [013 빌드 절차](../cpu-candidate-261130.ko.md) |
| 024 v3 소스 tar | `78fcef4a4bd22efcb7c7cca96b99782ed4c179e581fef7dc1fb7e311d589b723` | Git 2.50.0으로 아래 순서의 경로를 보관했다. |
| 공개 계획 스모크 실행자 | `b1a50c4b4a831e2633183c35f4fe57d88da7fadec0a411f5a53e0cc3b8ddc008` | [`v3_freeze_smoke.py`](v3_freeze_smoke.py) |

각 모델 파일·런타임·CPython의 SHA는 이 문서 위 표의 기존 고정값을 사용한다. 세 모델 경로의 `PYTHONPATH`는 타르의 `packages/veilkit/src`, 타르 루트, 잠긴 NER 런타임의 `site-packages` 순이다. RC2의 `PYTHONPATH`는 잠긴 wheel만 설치한 별도 venv의 `site-packages`다. [격리 실행](#격리-실행과-시간-상한)의 `run_locked`에 후보별 검색 경로와 suite `v3`를 바인딩한다. 공통 상한은 초기화 30초·문서당 분석 5초이고 범위·토큰 관련 허용 오류는 0건이다. 후보별 전체 실행 총 상한은 v3 분모와 함께 관제가 확정한다.

```sh
source_sha=e8d9563891bc67047765285c123be8407e37eb43
p=benchmarks/ko_prose
git archive --format=tar "$source_sha" \
  packages/veilkit/src "$p/generalization/candidates.py" \
  "$p/generalization/improved_rules.py" "$p/generalization/fp_reduction.py" \
  "$p/generalization/ranked_prose.py" "$p/generalization/round3_policy.py" \
  "$p/person_fp/review.py" "$p/address_start/verify_runtime.py" > candidate-v3.tar
shasum -a 256 candidate-v3.tar
```

### 공개 스모크와 재점검 다이제스트

> 이 절의 실행자 `benchmarks/ko_prose/person_fp/v3_freeze_smoke.py`는 0.4에서 `DetectionPolicy`→`Policy` 이름을 바꿨다. 기록 당시 대상으로 실행할 때는 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 파일을 쓴다. 그 파일은 위 절의 실행자 SHA-256과 일치한다. 이 절의 입력·계획·코퍼스 다이제스트는 바뀌지 않았다.

공개 스모크 입력 SHA-256은 `96f711e3222d329b7a8b7dfba539634e491882fffb8be888e07694da0d15e9d6`다. 세 합성 문서를 `key`·`length`로 각각 계획해 원문 반개구간·유형·출처를 UTF-8 JSONL에 기록하고 SHA-256을 구했다. 네 후보에서 네트워크를 끄고 임시 HOME·`-B -S`로 두 번 실행했을 때 다음 값이 일치했다.

| 후보 | 공개 011 계획 SHA-256 |
| --- | --- |
| `RC2-OFF` | `2260f6e8e297b47ecc2d26a7218c71e4cd900bb49cc43fecdf3c2963da013c56` |
| `B-public-r3-off` | `2aecc8cfeef1d53d1ddaccb27d8ad1940707cf21244157e4a2a2bf5adbda6320` |
| `B-public-r3-weighted` | `729769f3c8772cc675fd65e20edf0075131b78a151ef1130cab94e4e5de4c357` |
| `B-public-r3-full` | `9da9d619e798f7bf801b2fd455803f4c8e252a5110e694337b44e5f4bdf0c40f` |

[`v3_freeze_smoke.py`](v3_freeze_smoke.py)는 `--candidate`, `--veilkit-root`, 모델 경로에서만 `--bundle`을 받는다. 위 검색 경로와 격리 환경에서 실행한다. `--veilkit-root`에는 RC2 venv의 `site-packages` 또는 tar의 `packages/veilkit/src`를 전달한다. [개발 재점검](round3-freeze-results.json)은 각 후보·세트의 `plan_sha256`과 집계를 담는다. 동결 후 튜닝·점검을 실행한 원본 JSON의 SHA도 거기에 기록했다.

| 공개 비교 입력 | SHA-256 |
| --- | --- |
| E0 전체 원본 | `3ea9e25312593d10af2c4aa08ef9e1ed550fb5e6af2a9ad6ca42af632116476f` |
| CP-04 원본 | `cb96a5fcc2628739b8c901c0e6b21a3187c6a03e556c6c89837cdd2333234de8` |
| 015 원본 | `eb9a75f2e29abc1b1c9488a363079eac118568410cea3eaf4c73f54159bfa30a` |
| 015 조사 교정 파생본 | `f0ee5e0a1e9e73a92049ef640beb872262e0567a12fe899c05c69d030093405f` |
| PB 튜닝 대조쌍 48문서 compact UTF-8 JSONL | `600087eaf4b7b3cbc2a5cb019c64179b515316856c4a86f44118c6d35d6b9d4f` |

### 제외 후보와 근거

| 후보 | 제외 근거 |
| --- | --- |
| `C-plus-r3-full` | 021 개발에서 공개 지명 1→2·이웃 기관 2→3, 리뷰 입력에서 주소 앞부분 0→5를 적중했다. E0 한국어와 PB 대조쌍에서 B-public `r3-full`과 같은 성적이었다. |
| `B-public-r3-person` | 기관 경계 보정을 끈 진단 경로다. E0 한국어의 모든 유형 문서당 FP 중앙값 3으로 개발 기준을 넘었다. |
| 1·2차 `public-context`, `person-context`, `combined`, `bounded`, `agreement` 및 그 밖의 참고 경로 | 이전 공개 실험·진단 경로다. v3는 배포 기준, 모델 기준, PB 절제 대조와 전체 후보 네 역할을 비교한다. |

### 사전 등록

1. **PERSON 재현율.** `B-public-r3-full`이 `B-public-r3-off`와 같은 정확 인명 재현율을 낼 것으로 예상한다. 공개 재점검 9개 세트에서 `r3-full`의 011 계획 SHA는 2차 `weighted`와 모두 같았다. runner-up 구제가 점검 성적에 기여한 효과는 관측되지 않았다. 복성 수정과 015 가족 이관 뒤에도 이 결과가 유지됐다.
2. **PB.** `r3-full`과 `weighted`의 공개 기관 적중 차이는 v3에 합성 대조쌍의 네 문형과 유사한 사례가 얼마나 있는지에 의존할 것으로 예상한다. 24/24→0/24는 같은 작성자의 튜닝 문형에서 확인한 동작이다. 독립 자료의 개선 폭은 공식 채점으로 확인한다.
3. **E0.** 한국어 점검은 두 군집이다. 문서 가중 PERSON 재현율은 83.3%(160/192), 군집 동일 가중은 75.4%다. 이 수치는 문형 구성에 민감하다.
4. **성능.** `ef58199`의 10,000자 실제 추론은 warm P95 941.25 ms, 피크 RSS 220 MiB로 NER 상한을 충족했다. 같은 소스의 1 MiB 재생 관측 −6.47%는 ranked 쪽만 내장 범위를 재사용한 비교다. 리뷰어가 양쪽 내장 범위를 같은 방식으로 재사용한다고 가정한 동등 비용 추정은 약 **+29%**다. 019의 1 MiB +20% 문턱은 규칙 경로에 적용한다. [소스별 성능 원자료](round3-performance.json)
