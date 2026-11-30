# 024 한국어 검토 후보 오탐 감소

**024 종료 결정 · 2026-11-30.** 한국어 자유문 검토 후보의 선택은 `r6-public-institution`으로 확정했다. 실행 바이트·모델·공개 재현은 [r6 LOCK](ROUND6-LOCK.ko.md)을 따른다. r7은 공개 tune에서 r6 대비 exact FP 110→107, P90 3→3이었고, 최종 명칭 목록의 추가 효과는 한 문서에서 1건이었다. 후보 동결은 보류했고 r7을 채택하지 않았다. [r7 최종 실험](ROUND7-OFFICIAL-NAMES.ko.md)

r6 선택은 024의 011 검토 후보 범위에 적용한다. v4 공식 자동 적용 및 011 승격 조건은 충족되지 않았고 기존 사용자 수동 확인 계약과 라이브러리 기본 탐지 동작을 유지한다. [v4 결과와 종료 결정](../../../plans/veilkit-next/v4-next-phase.ko.md)

이 문서는 1차 측정이다. 신뢰도 가중·후보 상한·합의는 [2차 비교](ROUND2.ko.md)에 있다. 재분할과 비열등 판정은 [3차 비교](ROUND3.ko.md)를 따른다.

**v3 추가 실행 후보는 0개다.** `person-context`는 점검 분할에서 같은 경로의 정확 인명 구간을 유지하면서 E0 한국어 PERSON 오탐을 각 664→639건, 015 PERSON 오탐을 17→9건(`B-public`), 18→10건(`C-plus`)으로 줄였다. 011의 전체 유형 문서당 FP 중앙값은 E0 한국어에서 여전히 3이며, 015 점검 인명 재현율은 각각 46.3%, 61.1%다. 공개 기관명 효과를 판정할 분모도 확보하지 못했다. 재현·독립 검토를 위해 [실행 바이트와 대조군](LOCK.ko.md)을 동결했다.

## 변경 전 오탐

탐지기를 변경하기 전에 CP-04와 015의 튜닝 분할 192문서에서 011 계획의 정확 오탐을 각각 읽었다. 두 기준 경로의 PERSON 오탐 위치와 분류가 같았다. 공개·보호 정답과 겹친 위치는 라벨로 분류했고, 미표시 8건은 공개 합성 원문에서 직접 읽어 일반 명사로 분류했다.

| PERSON 오탐 유형 | CP-04 튜닝 | 015 튜닝 | 합계 (`B-public` / `C-plus`) |
| --- | ---: | ---: | ---: |
| 공개 기관명 | 0, 라벨 0 | 0, 라벨 0 | 판정 불가 |
| 보호 기관명의 일부를 인명으로 분류 | 1 | 3 | 4 / 4 |
| 공개 직함 또는 호칭 결합 | 2 | 2 | 4 / 4 |
| 일반 명사 또는 일반 명사 안의 한 음절 | 0 | 8 | 8 / 8 |
| 공개 지명·주소 | 0 | 0 | 0 / 0 |
| 비인명 고유명사 | 1 | 0 | 1 / 1 |
| 인명 경계, 앞 음절 분리 | 1 | 0 | 1 / 1 |
| 인명 경계, 뒤 조사 포함 | 0 | 0 | 0 / 0 |
| **합계** | **5** | **13** | **18 / 18** |

## 결정

실험에 쓰는 `benchmarks.ko_prose.generalization.candidates.Candidate`에만 `fp_reduction`을 추가했다. 옵션 생략 시 종전 후보를 반환한다. `korean_prose`, `Detector`, `analyze_text`의 패키지 인터페이스와 모델 바이트는 그대로다. 후보와 기존 토큰의 겹침 처리는 기존 범위 검사와 011 경로를 사용한다.

| 옵션 | 동작 | 제약 |
| --- | --- | --- |
| `public-context` | 제한 목록에 있는 공공 기관명 또는 같은 줄에서 `공개 기관명`·`공공기관명` 필드로 명시된 기관 구간에 완전히 포함된 NAME·ORG 후보를 생략한다. | 목록과 명시된 필드만 다룬다. 약칭의 기관 여부, 민간 조직의 공개 여부, 검토자가 실제로 보존하려는지는 판정하지 않는다. |
| `person-context` | 직함·호칭 문맥과 한글 어절 내부의 고립된 한 음절 후보를 줄인다. `서명한`·`기록한`·`확인한` 뒤 서술격으로 끝나는 한글 인명에 늦게 시작한 NAME 모델 증거가 있을 때, 완전히 포함된 NAME·ORG 조각을 하나의 NAME으로 보정한다. 어절 첫 음절에서 조사·호칭만 뒤따르는 경우와 독립된 성은 보존한다. | 사전에 없는 직함, 명사와 이름이 같은 경우, 늦은 시작 증거가 없는 이름은 남는다. 붙어 있는 직함을 실제 개인 이름으로 쓰는 입력은 오탐 억제에 영향을 받을 수 있다. |
| `combined` | 두 옵션을 순서대로 적용한다. | 비교에서 공개 기관명 필터의 추가 효과가 관측되지 않았다. |

범용 동음어 사전과 일괄 NER 신뢰도 임계값은 채택하지 않았다. 문맥 없이 같은 표면형을 억제하면 실제 이름이 함께 빠질 수 있고, 모델에는 이 경로의 검토 문서에서 보정된 신뢰도 기준이 없다. 세 옵션은 공개·개발 검토에 유지하며, 추가 동결 후보 선정에는 같은 경로 대비 정확 재현율과 공개 적중을 함께 비교한다.

## 분할과 지표

- **튜닝.** CP-04 회의록·메일 63문서. 015는 `exhibit-intake`, `enrollment-docket`, `access-audit` 세 문서 계열과 `roles-index`, `glossary-card`, `inventory-help`, `public-tour` 네 공개 대조군 계열 129문서다. 문서 계열을 기준으로 배정했다.
- **점검.** CP-04 계약·민원 57문서와 나머지 015 문서 계열·대조군 141문서다. 두 옵션의 구현과 합성 단위 테스트를 고정한 뒤 점검 출력으로 비교했다. E0의 기존 홀드아웃 2,160문서, 021 합성 개발·리뷰 70문서, 022 LF·CRLF 회귀 42문서도 점검 전용으로 사용했다. 021·022는 주로 주소의 라벨을 담고 있어 해당 문서의 모든 인명 또는 기관을 채점하는 데 쓸 수 없다.
- **011 게이트.** 예측과 정답의 유형·시작·끝이 같을 때 TP로 센다. 부분 일치는 FP와 FN이다. 문서당 FP는 모든 유형에 대해 집계하고, PERSON만의 분포도 따로 보존한다. 후보가 없는 문서도 포함한다. P90은 nearest rank다. 공개 적중은 유형과 무관하게 한 코드 포인트 이상 겹친 공개 구간 수다. 022의 금지 줄 연결은 그 범위의 개행을 양쪽에서 가로지른 후보만 별도로 센다.

각 셀은 `PERSON 정확 탐지/정답 · PERSON FP · 전체 FP 중앙값/P90`이다. `public-context`는 아래 모든 개발 세트에서 off와, `combined`는 `person-context`와 정확히 같은 범위를 반환했다.

| 분할과 문서 수 | B-public off | B-public person-context | C-plus off | C-plus person-context |
| --- | --- | --- | --- | --- |
| 튜닝 CP-04 (63) | 15/16 · 5 · 0/1 | 16/16 · 4 · 0/1 | 15/16 · 5 · 0/1 | 16/16 · 4 · 0/1 |
| 튜닝 015 (129) | 40/54 · 13 · 0/1 | 40/54 · 5 · 0/1 | 48/54 · 13 · 0/1 | 48/54 · 5 · 0/1 |
| 점검 CP-04 (57) | 12/14 · 3 · 0/1 | 12/14 · 3 · 0/1 | 12/14 · 3 · 0/1 | 12/14 · 3 · 0/1 |
| 점검 015 (141) | 25/54 · 17 · 0/2 | 25/54 · 9 · 0/1 | 33/54 · 18 · 0/1 | 33/54 · 10 · 0/1 |
| 점검 E0 한국어 전체 (360) | 273/320 · 664 · 3/4 | 273/320 · 639 · 3/4 | 273/320 · 664 · 3/4 | 273/320 · 639 · 3/4 |
| 점검 E0 한국어 무표식 (192) | 160/192 · 421 · 3/4 | 160/192 · 410 · 3/4 | 160/192 · 421 · 3/4 | 160/192 · 410 · 3/4 |

E0 혼용 1,080문서에서 두 경로의 인명 TP는 599/960으로 같고, PERSON 오탐은 각각 1,456→1,437건, 전체 FP P90은 4→3이었다. 영어 720문서의 출력 차이는 0건이다. 점검 전건에서 기존 exact TP의 소실과 새 공개 적중은 0건이었다. 015·CP-04 점검의 공개 코드 적중은 없고, 021 주소형 코드 적중은 각 경로 4/5로 유지됐다. 015 튜닝의 직함 적중은 2/48→1/48, 점검은 4/60으로 같았다. CP-04 점검은 관측값이 문턱을 넘지만 PERSON 분모 14개로 024의 최소 20개에 미달한다.

[개발 점검 집계](development-results.json)에 모든 옵션의 문서당 전체·PERSON FP 히스토그램, 문형·원문 길이별 전체 FP, 유형별 TP/FP/FN, 공개 적중, 금지 연결 및 전후 변화가 있다. E0 한국어 전체에서 PERSON FP가 3개인 문서는 두 경로 각각 78→76건, 2개인 문서는 186→166건, 1개인 문서는 58→79건, 0개인 문서는 38→39건이었다. 개발 입력은 한두 유형의 짧은 합성 문서 비중이 높아 긴 혼합 문서의 FP 감소 폭은 추정할 수 없다.

## 회귀와 성능

- 현재 소스에서 오프라인으로 빌드한 macOS arm64 native formats·XLSX wheel을 설치하고 `scripts/test_python.py` 전체 10,263건을 통과했다. 신규 검토 옵션과 기존 022 검토·투영 테스트 33건도 통과했다.
- E0 전체의 EMAIL·PHONE·ACCOUNT·RRN 범위는 동일 정책 off와 일치했고 한국어에서 유형별 320/320을 유지했다. 모든 공개 실행의 원문 Python·UTF-16 좌표, 정렬·비겹침, 기존 토큰 침범 오류는 0건이었다. 신설 테스트에서 `key`·`length` 적용 결과의 원문·출력 UTF-16과 복원을 확인했다. 아카이브를 별도 위치에 푼 공개 스모크에서 후보 8개를 모두 실행했다.
- 패키지의 규칙 경로 소스는 `86d6712`와 바이트 차이가 없다. 018 규칙 경로와 별도로 018의 1 MiB 한국어 혼합 입력에서 모델 결과를 고정 재생해 선택 옵션의 011 처리 비용을 교차 측정했다. 1 MiB NER 추론은 한 번 생성한 결과를 재사용하므로 아래 1 MiB 비교는 필터를 포함한 후처리 비용이다. 10,000자는 매 호출 CPU 추론을 포함했다.

| 입력 | 경로 | 평가 쌍 | off → on warm P95 | 벽시계 변화 | 프로세스 CPU 변화 | 피크 RSS |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 10,000자 전체 분석 | B-public | 20 | 988 → 1,010 ms | +2.24% | +3.28% | 204 MiB |
| 10,000자 전체 분석 | C-plus | 20 | 917 → 972 ms | +6.01% | +3.10% | 193 MiB |
| 1 MiB 혼합, NER 결과 재생 | B-public | 30 | 1,840 → 1,752 ms | −4.78% | −1.62% | 482 MiB |
| 1 MiB 혼합, NER 결과 재생 | C-plus | 30 | 2,094 → 2,092 ms | −0.06% | +0.56% | 497 MiB |

측정은 Apple M2 Pro, macOS 26.5.2 arm64, CPython 3.12.7에서 했다. 018과 같은 입력, 2쌍 예열, 교대 순서 및 nearest-rank P95를 사용했다. 1 MiB 증분은 두 경로 모두 +20% 이내였지만 공유 호스트의 1분 부하가 7.34–19.38로 018의 선별 조건 ≤4를 충족하지 못했다. 10,000자 전체 분석은 3초·1.5 GiB 기준 이내였다. 1 MiB 재생 준비의 단독 NER 추론은 각각 49.2초와 49.5초 걸렸다. [페어별 시간과 입력·출력 SHA-256](performance-results.json)

## 재현

저장소 루트에서 `lock_python`에 개발 검증 CPython, `ner_bundle`에 모델 파일 디렉터리, `ner_site`에 NER 런타임 `site-packages`, `e0_corpus`에 공개 E0 `corpus.jsonl` 경로를 지정한다. 아티팩트 해시는 [LOCK](LOCK.ko.md)과 [각 입력 로더](compare.py)에 있다. `out`은 비교 결과를 보존할 디렉터리다.

```sh
mkdir -p "$out"
run_offline() (
  set -eu
  run_dir=$(mktemp -d)
  trap 'rm -r -- "$run_dir"' EXIT
  mkdir "$run_dir/home" "$run_dir/tmp"
  /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 \
    HOME="$run_dir/home" TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 \
    PYTHONPATH="$PWD/packages/veilkit/src:$PWD/benchmarks/ko_prose:$ner_site" \
    /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' \
    "$lock_python" -B -S "$@"
)
run_offline -m benchmarks.ko_prose.address_start.verify_runtime \
  --veilkit-source packages/veilkit/src --site-packages "$ner_site"
for profile in B-public C-plus; do
  for split in tune check; do
    for option in off public-context person-context combined; do
      set --
      if [ "$option" != off ]; then set -- --fp-reduction "$option"; fi
      run_offline -m benchmarks.ko_prose.person_fp.compare \
        --profile "$profile" "$@" --split "$split" --bundle "$ner_bundle" \
        --e0-corpus "$e0_corpus" --output "$out/$profile-$option-$split.json"
    done
  done
  run_offline -m benchmarks.ko_prose.person_fp.performance \
    --profile "$profile" --fp-reduction person-context --bundle "$ner_bundle" \
    --workload korean_10000_chars --pairs 20 --output "$out/perf-$profile-10k.json"
  run_offline -m benchmarks.ko_prose.person_fp.performance \
    --profile "$profile" --fp-reduction person-context --bundle "$ner_bundle" \
    --workload korean_mixed_1mib --replay --pairs 30 --output "$out/perf-$profile-1mib.json"
done
run_offline -m unittest benchmarks.ko_prose.person_fp.test_person_fp \
  benchmarks.ko_prose.line_breaks.test_candidates \
  benchmarks.ko_prose.line_breaks.test_span_projection
```

전체 suite는 README의 `uv sync --locked --offline --package veilkit --all-extras`로 준비했다. 고정 NLTK 모델 ZIP을 `.venv/share/veilkit/nltk_data/taggers/`에 넣고 이 체크아웃에서 빌드한 native wheel 두 개를 `uv pip install --offline --no-index --no-deps`로 설치한 뒤, 같은 오프라인 환경에서 `.venv/bin/python -B scripts/test_python.py`를 실행했다.
