# 024 2차 한국어 검토 후보 비교

> 0.4부터 이 기록이 실행한 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match` 등)을 쓴다. 기록 당시의 커밋·wheel로 재현할 때는 절의 안내와 기록에 적힌 고정 커밋·tar 절차를 먼저 따르고, 그런 안내나 절차가 없으면 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

이 문서는 2차 당시의 판정을 보존한다. 독립 리뷰 뒤 적용한 015·CP-04 비열등 기준과 E0 재분할은 [3차 비교](ROUND3.ko.md)에 있다.

**v3 추가 후보는 0개다.** `weighted`는 두 경로의 E0 한국어 정확 인명 273/320(85.3%)을 유지하며 문서당 전체 FP 중앙값/P90을 3/4에서 1/2로 줄였다. 015 점검에서 B-public은 25/54→32/54(59.3%)로 개선됐고 C-plus는 33/54(61.1%)를 유지했다. 015 두 경로 모두 80%에 미달한다. [2차 실행 바이트](LOCK.ko.md#2차-후보)는 재현과 검토에 사용한다.

## 판정과 입력 분리

019의 011 자동 집계는 `analyze_text` 계획의 **모든 유형**에 대해 문서당 exact FP 중앙값 ≤2 및 nearest-rank P90 ≤5를 요구한다. PERSON은 exact recall ≥80%를 적용한다. 후보 없는 문서도 FP 분모에 포함한다. PERSON 전용 FP는 진단으로 함께 기록한다. E0와 별도로 실제 v3의 생성·수작업 한국어 자료도 각각 판정한다. v3는 관제의 독립 채점 대상이다.

1차와 같은 CP-04·015 문형 분할을 유지하고, E0의 별도 기존 튜닝에서 한국어 24문서를 추가했다. 튜닝은 총 216문서다. 후보·상한·감점·경계 보정을 동결한 다음 같은 1차 점검 분할을 다시 실행했다. 점검 원문과 문서별 결과는 규칙·가중치 결정에 쓰지 않았다. 이미 알려진 1차 점검 집계 때문에 같은 분할은 반복 회귀 증거이며, 새로운 외부 평가와 같은 역할을 하지 않는다. E0·CP-04·015·021·022 입력은 [1차 기록](README.ko.md#분할과-지표)과 동일한 고정 파일에서 읽었다.

## 1차 인명 누락 원인

015 점검의 B-public 25/54(46.3%), C-plus 33/54(61.1%)는 각 기본 경로와 1차 `person-context`에서 같았다. 정확 TP가 사라진 점검 사례는 양쪽 0건이다. 아래 원인 표는 **튜닝 원문만** 사용하며, 기준 탐지 결과와 모델 원시 후보·A′ 규칙을 대조했다. 규칙에서 정확 구간을 찾은 사례를 우선 집계했다.

| 튜닝 누락 유형 | B-public | C-plus |
| --- | ---: | ---: |
| 기존 공개·직함 예외 또는 1차 억제가 정확 인명을 제거 | 0 | 0 |
| CP-04에서 성과 이름이 별도 유형·구간으로 나뉨 | 1 | 1 |
| 015에서 A′가 정확한 이름 구간을 만들었으나 기준 경로의 후보에 없음 | 11 | 3 |
| 015에서 분해 한글 이름과 겹치는 모델 후보가 없음 | 3 | 3 |
| **기준선 PERSON FN** | **15** | **7** |

B-public은 A′ 규칙을 사용하지 않는다. C-plus에서 A′의 정확 이름이 사라진 세 건은 ORG 조각과 겹쳐 기존 병합에서 이름을 채택할 수 없었다. 분해 한글은 데이터 손실 없이 원문 구간으로 되돌리는 경로가 필요했다. 튜닝에서 두 필터가 실제 인명을 지우는 경우는 관측되지 않았다. 직함과 같은 철자의 이름, 공개 문구가 인접한 문장, 이름에 붙은 기관 접미사 등은 별도의 합성 단위 테스트로 경계를 확인했다.

## 후보 정책

`fp_reduction` 생략 시 기존 동작을 유지한다. 2차는 벤치마크 호출자 `Detector`에서 실행하며 `DetectionPolicy`와 `analyze_text` 계약, 패키지 소스와 모델 바이트는 그대로다.

| 옵션 | 정책 |
| --- | --- |
| `weighted` | 모델 후보는 BIO 구간에 포함된 토큰 중 최소 상위 두 logit 차이 `m`을 구해 `4 + 3m/(2+m)`을 사용한다. 모델과 동일한 경계가 없는 규칙 후보는 4.8점이다. 명시적 이름 필드·역할 등을 근거로 조정한 NAME은 8점이다. `공개 항목`·`공개 목록`·`공개 예시` 안 −4점, 확인된 기관명 −2.5점, 기호가 포함된 NAME −3점, 직함·호칭 또는 한 음절 어절 조각 −1.8점을 적용해 4점 미만만 제외한다. 점수는 모델의 보정된 확률이 아니다. |
| `bounded` | `weighted` 후보를 같은 점수로 정렬하고 처음 5개를 유지한다. 동점은 앞선 원문 위치를 우선한다. 구조형을 포함한 기존 내장 후보는 상한에 포함하지 않는다. 여러 실제 대상이 있는 문서에서 정탐을 제거할 수 있다. |
| `agreement` | 동일 모델 호출의 B-public과 C-plus에서 정확한 유형·시작·끝이 모두 일치하는 추가 후보만 남긴다. 두 경로가 동일 모델을 쓰므로 독립 모델 교차 검증으로 해석하지 않는다. |

가중 후보의 이름 복구는 명시적인 이름 필드·역할 또는 인물을 가리키는 관계절에서만 시도한다. 조합 가능한 현대 분해 한글을 이름 규칙 적용 중에만 조합하고 Python 반개구간을 원문에 다시 대응한다. 구조형·주소·토큰과 충돌하거나 경계가 교차하면 보정을 적용하지 않는다. 기관명 접미사로 한 어절의 기관 경계를 보정할 때는 기존 ORG 조각이 필요하다. 공개 목록 문맥은 문장 끝과 개행을 넘지 않는다.

## 결과

셀 순서는 `PERSON 정확 탐지/정답 · PERSON FP · 모든 유형의 문서당 FP 중앙값/P90`이다. [전체 집계](round2-results.json)에 후보별 모든 계열의 TP/FP/FN과 문서당 전체·PERSON FP 히스토그램, 공개 적중, 기존 정확 구간 증감이 있다.

| 튜닝 후보 | E0 한국어 24문서 | CP-04 63문서 | 015 129문서 |
| --- | --- | --- | --- |
| B-public off | 24/24 · 20 · 1/3 | 15/16 · 5 · 0/1 | 40/54 · 13 · 0/1 |
| B-public weighted 또는 bounded | 24/24 · 6 · 0/1 | 16/16 · 4 · 0/1 | 54/54 · 5 · 0/1 |
| C-plus off | 24/24 · 20 · 1/3 | 15/16 · 5 · 0/1 | 48/54 · 13 · 0/1 |
| C-plus weighted 또는 bounded | 24/24 · 6 · 0/1 | 16/16 · 4 · 0/1 | 54/54 · 5 · 0/1 |
| agreement, 양쪽에서 동일 | 24/24 · 20 · 1/3 | 15/16 · 5 · 0/1 | 40/54 · 13 · 0/1 |

| 점검 후보 | E0 한국어 360문서 | E0 한국어 무표식 192문서 | 015 141문서 |
| --- | --- | --- | --- |
| B-public off | 273/320 · 664 · 3/4 | 160/192 · 421 · 3/4 | 25/54 · 17 · 0/2 |
| B-public weighted | 273/320 · 224 · 1/2 | 160/192 · 191 · 1/3 | 32/54 · 10 · 0/1 |
| B-public bounded | 273/320 · 223 · 1/2 | 160/192 · 190 · 1/3 | 32/54 · 10 · 0/1 |
| C-plus off | 273/320 · 664 · 3/4 | 160/192 · 421 · 3/4 | 33/54 · 18 · 0/1 |
| C-plus weighted | 273/320 · 224 · 1/2 | 160/192 · 191 · 1/3 | 33/54 · 10 · 0/1 |
| C-plus bounded | 273/320 · 223 · 1/2 | 160/192 · 190 · 1/3 | 33/54 · 10 · 0/1 |
| agreement, 양쪽에서 동일 | 273/320 · 664 · 3/4 | 160/192 · 421 · 3/4 | 25/54 · 17 · 0/1 |

두 `weighted` 경로에서 점검 분할 기존 정확 구간의 소실과 새 공개 적중은 0건이다. E0 한국어 전체에서 각 경로의 exact ORG는 239건 늘었다. `bounded`는 같은 분할에서 `weighted` 대비 오탐을 1건 더 줄이면서 정확 ORG 1건도 제거했다. `agreement`는 E0 한국어 FP 중앙값/P90을 개선하지 못했고 C-plus의 015 기준선에서 정확 인명 8건을 제거했다. E0 혼용의 `weighted` PERSON 재현율은 두 경로 모두 599/960으로 같고 오탐은 각각 1,456→717건이었다. E0 영어도 185/640을 유지하면서 인명 오탐은 672→569건이었다.

CP-04 점검은 인명 12/14로 024 최소 분모 20에 미달한다. 021·022에서 `weighted`·`bounded`의 공개 적중과 금지 연결 건수는 기준선과 같았다. E0 한국어의 EMAIL·PHONE·ACCOUNT·RRN은 유형별 320/320이며 전체 E0 구조형 범위가 기준선과 일치했다. 모든 실행에서 처리 실패, 원문 좌표 오류, 기존 토큰 침범은 0건이었다.

네이티브 어댑터를 포함한 VeilKit 전체 10,263건 및 리뷰 벤치마크 테스트 39건을 통과했다. 격리된 2차 아카이브에서 011 계획 8개와 기존 토큰 양쪽에 여러 추론 창이 있는 공개 합성 입력의 모델 후보 288개를 점검했다. 점수를 읽는 경로의 유형과 원문 구간은 기존 경로와 일치했다. 두 off 비교의 1차·2차 점검 상세 JSON도 바이트 단위로 같았다.

## 공개 보존과 성능

공개 기관명(PB) 지표는 N/A다. 승인된 점검 라벨에 공개 기관명 분모가 없다. 기존 테스트용 합성 기관명 예시는 동작 스모크에만 사용했다. 공개 코드와 직함의 적중은 기존 분모별로 보고한다.

018은 1분 load ≤4로 선별한다. 2차 하니스는 모델 로드 전, 재생 준비 전후, 각 예열·평가 측정의 시작과 종료에서 부하를 검사한다. 조건이 깨진 실행은 결과를 저장하기 전에 종료한다. 처음에는 시작 부하 13.93으로 보류했고, 이후 load 2.69–3.24인 창에서 C-plus `weighted`의 10,000자 실제 추론을 2쌍 예열 후 20쌍으로 측정했다. warm P95는 off 898.38→on 915.55 ms(+1.91%), 프로세스 CPU P95 변화는 +1.32%, 프로세스 피크 RSS는 181 MiB였다. 10,000자 한도 3초·1.5 GiB를 충족했다. [시행별 원자료](round2-performance.json)

B-public 10,000자 실행은 시작 부하 4.65로 중단했다. C-plus 1 MiB 재생은 부하 3.76에서 준비를 시작했으나 검사 시에는 8.00이어서 측정 결과를 폐기했다. B-public의 10,000자 상한과 두 모델 경로의 1 MiB 증분 +20% 예산은 미판정이다. 패키지의 규칙 경로 소스는 기준 커밋 `86d6712`와 동일하다.

## 재현

[1차 재현](README.ko.md#재현)의 `run_offline`, `ner_bundle`, `ner_site`, `e0_corpus`, `out`을 설정하고 2차 소스 `beefd11dea47be9e4e9ec8e69282ef2ebae9a62c`에서 실행한다. 잠금 바이트는 [2차 LOCK](LOCK.ko.md#2차-후보)에서 확인한다.

```sh
mkdir -p "$out"
run_offline -m benchmarks.ko_prose.address_start.verify_runtime \
  --veilkit-source packages/veilkit/src --site-packages "$ner_site"
for profile in B-public C-plus; do
  for split in tune check; do
    for option in off weighted bounded agreement; do
      set --
      if [ "$option" != off ]; then set -- --fp-reduction "$option"; fi
      run_offline -m benchmarks.ko_prose.person_fp.compare \
        --profile "$profile" "$@" --split "$split" --bundle "$ner_bundle" \
        --e0-corpus "$e0_corpus" --output "$out/$profile-$option-$split.json"
    done
  done
done
run_offline -m unittest benchmarks.ko_prose.person_fp.test_ranked_prose \
  benchmarks.ko_prose.person_fp.test_person_fp \
  benchmarks.ko_prose.line_breaks.test_candidates \
  benchmarks.ko_prose.line_breaks.test_span_projection
```

부하 ≤4인 창에서 `--profile`과 `--fp-reduction`을 시험 경로로 지정한다. `--workload korean_10000_chars --pairs 20`은 실제 추론을 포함한다. 1 MiB 경로의 증분은 `--workload korean_mixed_1mib --replay --pairs 30`으로 비교한다.

```sh
run_offline -m benchmarks.ko_prose.person_fp.performance \
  --profile C-plus --fp-reduction weighted --bundle "$ner_bundle" \
  --workload korean_10000_chars --pairs 20 --output "$out/performance.json"
```

전체 suite는 1차와 같은 네이티브 wheel·핀된 NLTK 모델로 `.venv/bin/python -B scripts/test_python.py`를 별도 임시 HOME에서 실행했다. 모델 실행, 문서 비교, 스모크 및 테스트에 macOS `sandbox-exec` 네트워크 차단과 `ORT_DISABLE_TELEMETRY=1`을 적용했다.
