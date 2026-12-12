# 024 3차 검토 후보 검증

> 0.4부터 이 기록이 실행한 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match` 등)을 쓴다. 기록 당시의 커밋·wheel로 재현할 때는 절의 안내와 기록에 적힌 고정 커밋·tar 절차를 먼저 따르고, 그런 안내나 절차가 없으면 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

독립 리뷰 후 관제가 v3 후보 네 개를 선택했다. [동결 후보와 사전 등록](LOCK.ko.md#3차-후보)과 [동결 전 수정 재점검](#조건부-동결과-재점검)에 최종 범위가 있다. 아래는 3차 개발 비교와 성능 원자료다.

**B-public과 C-plus의 `r3-full`이 개발 단계 세 조건을 충족했다.** B-public을 우선 후보로 제시한다. C-plus는 같은 자격을 충족했으나 021에서 기존 B-public보다 공개 지명·이웃 기관과 주소 앞부분을 더 가렸다. [실행 바이트](LOCK.ko.md#3차-후보)는 공식 검토에 인계할 고정본이다.

## 판정과 자료 동결

관제가 승인한 개발 단계 기준을 적용한다. 015·CP-04 점검 각각에서 B-public off 대비 PERSON exact recall 차이의 문형 군집 부트스트랩 95% 하한은 −3%p 이상이어야 한다. E0 한국어 템플릿 점검에서 PERSON exact recall 점추정 ≥80%, 모든 유형의 문서당 exact FP 중앙값 ≤2, P90 ≤5를 확인한다. 합성 PB 대조쌍의 공개 구간 적중이 감소해야 한다. 실제 v3의 절대 PERSON 재현율 게이트는 독립 공식 판정이다.

- **015.** 1·2차 튜닝에 `incident-ledger-1`과 `custody-log-1` 전건을 옮긴다. 나머지 기존 점검 문형만 평가한다. A′의 이전 015 사용 이력이 있어 공개 스트레스·회귀 값으로 해석한다. 기본 비교에는 원본을 사용한다. 조사 일치 파생본은 원본과 분리하고 민감도 확인에 사용한다.
- **E0 한국어.** 원래 튜닝의 구조화 서식만 3차 튜닝에 쓴다. `prose-1-lines`, `prose-2-lines`는 원래 holdout의 템플릿 단위로 3차 점검에 예약하고, `prose-2-lines-corrupted`를 같은 `prose-2-lines` 군집에 묶는다. 서식 레이아웃 변형끼리도 한 군집이다. 양성 없는 문서도 배정된 템플릿에 남긴다. 기존 한국어 holdout 서식은 구조형 회귀로 따로 보고한다. 1·2차에 알려진 점수와 구조가 있으므로 완전히 새로운 독립 표본으로 해석할 수는 없다.
- **CP-04.** 회의록·메일은 튜닝, 계약·민원은 점검이다. 동일 문체 내 문서를 한 군집으로 사용한다.
- **PB.** 기관명처럼 읽히는 공공 접미사와 인명처럼 읽히는 한글 표면형을 가진 이름 24개를 합성했다. 공개 디렉터리, 배포 기관, 명칭 공개, 자료 제공의 4개 문형에 6쌍씩 둔다. 각 쌍에서 같은 표면형 하나를 공개 기관 위치에, 하나를 보호할 사람 위치에 놓고 라벨만 달리한다. 실제 인물·기관을 가리키는 데이터와 모델 출력 없이 작성했다. 네 문형은 군집 단위이며 이 자료는 튜닝 전용이다. 이 점수에 재사용한 공개 검증이므로 별도 독립 공개 보정본을 대체하지 않는다.
- **021·022.** 주소·CODE·줄바꿈·토큰 회귀로 사용한다. PERSON 재현율을 판정할 라벨이 없다.

점검 명령을 실행하기 전에 후보 코드와 설정을 별도 커밋에 고정한다. 점검에서는 집계만 읽고 후보·분할·임계값을 변경하지 않는다.

## 후보 정책과 구간 계산

`r3-person`은 2차 가중 점수에서 기관 경계 보정만 끄고, 공개 기관과 인명 구제 규칙을 적용한다. `r3-full`은 같은 경로에 `_ORG_WORD` 기관 경계 보정을 포함한다. B-public에서 이 두 옵션을 짝지어 비교해 기관 경계 효과를 따로 계산한다. 적용하지 않은 B-public은 모든 비교의 기준선이다. C-plus는 같은 `r3-full` 선택으로 실행한다.

- 공개 명칭을 나타내는 문맥과 공공 기관 접미사가 모두 성립할 때, 그 안의 NAME·ORG 점수를 4점 낮춘다. 보호 인명 문맥에서는 해당 감점을 적용하지 않는다. 기존 2차의 일반 기관 감점은 2.5점이며 이름 조각·직함 감점은 1.8점이다. 모델 점수의 logit 차이 기준으로 각각 `m < 10`, `m < 3`에서 후보가 빠진다. 기호 및 명시적 공개 목록 감점은 모델 최대 점수에서 적용해도 후보를 남기지 않는다.
- 명시적 이름 구간의 앞부분만 모델이 찾았을 때, 그 부분이 알려진 복성과 정확히 일치하고, 나머지가 조사만으로 이뤄지지 않은 한글 1–2음절일 때 확장한다. 원문 반개구간, 내장 탐지, 토큰 보호는 기존 경로를 유지한다.
- 모델 2순위가 `B-PER`, 상위 두 logit 차이가 `1.0` 이하일 때만 추가 후보를 검토한다. `…에서` 직후, 받침에 맞는 주격·보조사와 사람의 행위가 이어지는 구간이며 기존 후보와 비겹침이어야 한다. 2차와 동일한 4점 하한을 통과하는 추가 후보만 제공한다.

모든 exact P/R/F1, 문서당 FP 중앙값·P90·평균, 공개 종류별 적중률과 금지 연결 비율에 군집 percentile 95% 구간을 붙인다. 문서별 정확 후보는 유형과 위치를 기준으로 계산한다. PERSON 재현율 및 공개 적중의 기준선 차이는 같은 군집을 같은 횟수로 재표집한다. 원점은 해당 분할/군집을 모두 포함한 집계다. `B=10,000`, 시드 `261130`, 끝점 nearest rank 2.5%·97.5%, 분모 없는 draw는 지표별 제외다. 군집이 한 개거나 분모가 없으면 CI 또는 지표를 N/A로 표기한다. 부하가 다른 성능 실행에는 문형 군집 CI를 적용할 표본이 없다.

## 결과

괄호 안은 군집 95% CI이며, Δ는 B-public off와의 PERSON 재현율 차이다. PB는 합성 튜닝 대조쌍의 위치 적중이다. 모든 지표와 분포, 원분모는 [집계 JSON](round3-results.json)에 포함했다.

| 경로 | 015 점검 PERSON, Δ %p | CP-04 점검 PERSON, Δ %p | E0 한국어 PERSON, 문서당 전체 FP 중앙값/P90 | PB 적중 | 개발 단계 |
| --- | --- | --- | --- | --- | --- |
| B-public off | 18/36, 0 [0, 0] | 12/14, 0 [0, 0] | 160/192, 3/4 | 24/24 | 비교 기준 |
| B-public `weighted` | 18/36, 0 [0, 0] | 12/14, 0 [0, 0] | 160/192, 1/3 | 24/24 | PB 미충족 |
| B-public `r3-person` | 18/36, 0 [0, 0] | 12/14, 0 [0, 0] | 160/192, 3/4 | 0/24 | E0 FP 중앙값 미충족 |
| B-public `r3-full` | 18/36, 0 [0, 0] | 12/14, 0 [0, 0] | 160/192, 1/3 | 0/24 | 충족 |
| C-plus `r3-full` | 19/36, +2.8 [0, +5.6] | 12/14, 0 [0, 0] | 160/192, 1/3 | 0/24 | 충족 |

- 015 점검은 123문서, 인명 양성 36개다. 양성이 있는 세 문형 가족과 공개 대조군 한 군집으로 표집했다. PERSON 재현율의 절대 구간은 두 `r3-full` 모두 11.1–88.9%다. 조사 일치를 수정한 파생본에서도 기준선 18/36, B-public 18/36, C-plus 19/36이며 비열등 판정은 같다. CP-04 점검은 57문서, 양성 14개, 두 문체 군집이며 절대 구간은 71.4–100%다.
- E0 한국어 점검 216문서에는 `prose-1-lines`, `prose-2-lines` 두 군집이 있다. 양성 192개 중 160개를 정확 탐지했다(83.3%, CI 51.6–99.2%). 두 `r3-full`의 전체 FP 중앙값은 1 [1, 2], P90은 3 [1, 4]다. 소수 템플릿의 결과이며 83.3%의 하한이 공식 80%를 보장하지 않는다.
- E0에서 B-public off → `r3-person`은 PERSON FP 423→327, ORG exact TP 27건과 ORG FP 170건 유지였다. 기관 경계 보정을 켜면 PERSON FP 327→193, ORG exact TP 27→169, ORG FP 170→27로 변했다. PERSON FP 감소 230건 중 134건은 기관 경계 보정을 켠 비교에서 나왔고, 두 단계 모두 PERSON TP는 160건이었다.
- PB는 `r3-full` 두 경로에서 24/24→0/24(−100%p [−100, −100]), 같은 이름의 보호 위치는 23/24→24/24(+4.2%p [0, +12.5])였다. 각 문형에서 방향은 같았다. 대조쌍 작성에 사용한 문맥 규칙의 확인이며, 다른 공공 기관 문형의 미공개 성능으로 외삽할 수 없다.
- E0의 두 한국어 슬라이스를 합쳐 각 구조형 네 유형의 정확 탐지 320/320을 유지했다. B-public `r3-full`의 021 주소형 코드 적중은 기준선과 같은 4/5이고 022의 금지 줄 연결도 동일했다. C-plus `r3-full`은 021 개발에서 공개 지명 1→2, 이웃 기관 2→3, 리뷰 세트에서 주소 앞부분 적중 0→5였다. 두 후보의 좌표·기존 토큰 침범과 실행 오류는 0건이다.

## 성능 측정

B-public off와 `r3-full`을 같은 Apple M2 Pro·CPython 3.12.7에서 교대로 실행했다. 10,000자는 PB 대조쌍을 반복해 실제 CPU 추론을 포함했다. 1 MiB는 같은 대조쌍에 중립 영문 줄을 섞고 UTF-8 바이트 크기를 맞췄다. 모델 출력과 두 번째 라벨 자료를 한 번 얻고 재생해 011 후처리의 선택 옵션 비용을 측정했다. 각 부하에서 off와 on의 011 출력 SHA가 달랐다. 018의 1분 load ≤4를 양쪽 호출 시작·종료에 적용해 두 쌍 예열하고 10,000자 20쌍, 1 MiB 30쌍을 채택했다. 같은 호스트에서 부하가 높으면 해당 쌍을 폐기하고 낮아질 때 다시 시작했다.

| 동결 소스·부하 | off → on warm P95 | 벽시계 변화 | CPU P95 변화 | 피크 RSS |
| --- | ---: | ---: | ---: | ---: |
| `25a1a65` 1 MiB 재생 | 709.07 → 878.47 ms | +23.89% | +22.33% | 490 MiB |
| `c514451` 1 MiB 재생 | 696.83 → 836.22 ms | +20.0025% | +19.21% | 504 MiB |
| `4e8370f` 1 MiB 재생 | 719.64 → 876.33 ms | +21.77% | +18.17% | 452 MiB |
| **`ef58199` 1 MiB 재생** | **724.25 → 677.36 ms** | **−6.47%** | **−6.77%** | 491 MiB |
| **`ef58199` 10,000자 추론** | **946.64 → 941.25 ms** | **−0.57%** | **−0.75%** | 220 MiB |

`ef58199`는 10,000자 3초·1.5 GiB NER 예산을 충족했다. 채택한 1 MiB 쌍의 load는 3.11–3.85, 10,000자 쌍은 2.67–3.27이었다. 1 MiB 실행에서는 두 쌍을 제외하고 네 차례 대기했다. 모든 소스의 off/on 출력 해시는 부하별로 같은 값을 재현했다. 1 MiB 값은 모델 결과 재생 후 후처리다. −6.47%는 ranked 쪽에만 내장 범위 재사용을 적용한 관측이며, 독립 리뷰가 같은 방식으로 두 경로의 내장 범위를 재사용한다고 가정해 추정한 증분은 약 +29%다. 019의 1 MiB +20%는 규칙 경로 예산이다. [쌍별 측정, 소스 SHA 및 입출력 SHA](round3-performance.json)

## 실행 기준과 재현

선행 커밋 `1b474f6`은 015 조사 교정과 분할·PB 대조쌍을 기록했다. 후보와 분석기는 `25a1a653876c44c64b4a28b34673b328adc2f7e2`(03:48:47 UTC)에 동결했고, 첫 `--split check`는 03:50:35 UTC에 시작했다. 1 MiB 비용을 줄이기 위해 기관 경계 탐색을 기존 ORG 후보 주변으로 제한하고, 이미 검사한 NAME과 내장 범위를 재사용했다. 보정 결과가 비어 있을 때 정렬을 생략한다. 모델 추가 후보의 검증·토큰 보호·병합에는 기존 VeilKit 함수를 계속 사용한다. 최종 실행 바이트는 `ef581997f2874a23ad5b2b415f7b1dcc63c987ca`(04:03:22 UTC)에 다시 동결했고, 다시 동결한 점검은 04:03:47 UTC에 시작했다. 첫 동결과 최종 동결 사이에서 튜닝 25개, 점검 45개 후보×세트의 문서별 011 계획 다이제스트와 집계가 모두 같았다. 점검 출력은 집계와 계획 다이제스트만 보존했다. 3차부터 `Refs: 261130_024_fp-reduction-and-v3`, `ADR: none`을 사용했다.

PB 48문서의 SHA-256은 `600087eaf4b7b3cbc2a5cb019c64179b515316856c4a86f44118c6d35d6b9d4f`이며 `pb_pairs()`의 레코드를 순서대로 compact UTF-8 JSONL로 만든 값이다. 015 조사 교정 파생본의 SHA-256은 `f0ee5e0a1e9e73a92049ef640beb872262e0567a12fe899c05c69d030093405f`다. 동결한 015 원본의 SHA는 변하지 않았다.

[1차 재현](README.ko.md#재현)의 네트워크 차단·임시 HOME `run_offline`과 입력 변수들을 사용한다. 최신 체크아웃에서 성능 하니스로 재현할 때 후보 코드가 `<freeze>`와 같은지 먼저 대조한다.

```sh
freeze=$(git rev-parse 'ef58199^{commit}')
git diff --exit-code "$freeze" -- '*.py' packages/veilkit/src
run_offline -m benchmarks.ko_prose.generalization.holdout.build --check
run_offline -m benchmarks.ko_prose.generalization.holdout.build \
  --correct-particles --output "$out/015-corrected.jsonl"
for split in tune check; do
  run_offline -m benchmarks.ko_prose.person_fp.round3_compare \
    --source "$freeze" --split "$split" --bundle "$ner_bundle" \
    --e0-corpus "$e0_corpus" --output "$out/r3-$split.json"
done
run_offline -m unittest benchmarks.ko_prose.person_fp.test_ranked_prose \
  benchmarks.ko_prose.person_fp.test_person_fp \
  benchmarks.ko_prose.line_breaks.test_candidates \
  benchmarks.ko_prose.line_breaks.test_span_projection
run_offline -m benchmarks.ko_prose.person_fp.performance --profile B-public \
  --fp-reduction r3-full --bundle "$ner_bundle" --workload pb_korean_10000_chars \
  --pairs 20 --wait-seconds 600 --output "$out/r3-perf-10k.json"
run_offline -m benchmarks.ko_prose.person_fp.performance --profile B-public \
  --fp-reduction r3-full --bundle "$ner_bundle" --workload pb_korean_mixed_1mib \
  --replay --pairs 30 --wait-seconds 600 --output "$out/r3-perf-1mib.json"
```

오프라인 VeilKit 전체 10,263건, cryptography를 제공한 벤치마크 테스트 46건을 통과했다. 선택 의존성을 빼면 암호화 저장소 왕복 1건을 건너뛰어 45건이 통과한다. 별도 위치에 푼 최종 tar에서 검토 계획 5개, 모델 창을 넘는 입력의 기존 argmax 범위, PB 감점에 따른 출력 변화와 토큰 보존을 확인했다.

## 조건부 동결과 재점검

관제는 `RC2-OFF`, `B-public-r3-off`, `B-public-r3-weighted`, `B-public-r3-full`을 선택했다. C-plus는 021 공개 구간 회귀로 제외했다. 동결 전 허용된 코드 수정은 복성 이름 확장에서 뒤 조사가 들어가던 경계 버그 한 건이다. 같은 시작의 복성 모델 후보를 한 음절 이름까지 확장할 때, 받침과 일치하는 조사 뒤에 문장이 이어지면 조사를 원문 범위에서 뺀다. 별도 조사·호칭·문장 끝이 실제 두 음절 이름을 구분해 주는 경우는 그대로 둔다. NFD와 성·이름 사이 공백의 원문 위치도 확인했다. 정책 옵션, 임곗값, 모델·PB 규칙은 동일하다.

`b239064`에 버그 수정과 회귀 테스트를 커밋한 뒤, `e8d9563`에 고정한 분할에서 튜닝(04:24:06 UTC)과 점검(04:24:15 UTC)을 실행했다. 015는 두 개 군집만 옮겼던 초기 3차 분할을 정정해 `incident-ledger`와 `custody-log`의 **모든 문서 가족**을 튜닝으로 이관했다. 2차 리뷰에 언급된 runner-up 위치 문형도 여기 포함된다. 점검은 87문서이며 인명 양성 18개는 모두 `field-dispatch`다. 공개 대조군을 포함한 두 군집 중 인명 양성이 있는 군집은 하나라 CI가 통계적 검정력을 추가하지 않는다.

| 버그 수정 뒤 공개 재점검 | B-public off | B-public weighted | B-public r3-full |
| --- | ---: | ---: | ---: |
| 015 점검 PERSON | 9/18 | 9/18 | 9/18 |
| 015 조사 교정본 점검 PERSON | 9/18 | 9/18 | 9/18 |
| CP-04 점검 PERSON | 12/14 | 12/14 | 12/14 |
| E0 한국어 PERSON | 160/192 | 160/192 | 160/192 |
| E0 한국어 전체 FP 중앙값/P90 | 3/4 | 1/3 | 1/3 |
| PB 튜닝 위치 적중 | 24/24 | 24/24 | 0/24 |

점검 9개 세트 모두 `r3-full`과 `weighted`의 계획 SHA가 같았다. runner-up 구제의 추가 탐지 효과는 관측되지 않았다. E0 한국어는 군집 동일 가중으로 75.4%다. PB는 같은 작성자의 튜닝 문형에서만 확인했다. [재점검 원분모·군집 CI·계획 SHA](round3-freeze-results.json)

최종 동결 패키지로 RC2 wheel의 원래 SHA를 오프라인 재빌드에서 재현했고, 네 후보 공개 스모크를 두 번 실행해 모두 같은 계획 SHA를 얻었다. 전체 VeilKit 10,263건과 벤치마크 48건을 통과했다. 첫 동결 뒤의 성능 수치는 해당 측정 커밋에 연결했다. [후보별 바이트·공개 스모크·사전 등록](LOCK.ko.md#3차-후보)

동결 재점검에는 위 `run_offline`과 같은 환경에서 다음 소스를 사용한다.

```sh
freeze=$(git rev-parse 'e8d9563^{commit}')
git diff --exit-code "$freeze" -- '*.py' packages/veilkit/src
for split in tune check; do
  run_offline -m benchmarks.ko_prose.person_fp.round3_compare \
    --source "$freeze" --split "$split" --bundle "$ner_bundle" \
    --e0-corpus "$e0_corpus" --output "$out/v3-freeze-$split.json"
done
```
