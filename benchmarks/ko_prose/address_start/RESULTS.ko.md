# 021 한국어 주소 시작 경계 개발 세트 결과

**개발 세트에서 시작 경계 누락 감소 미입증(inconclusive).** B 기준은 정답 주소 45개 중 시작만 늦은 사례가 2개였다. 최초 B 확장은 그중 1개를 정확히 잡았지만 이웃 기관 1개를 새로 포함했다. 최초 A′의 exact 5건 증가는 지나치게 앞에서 시작하던 주소의 교정이었다. 리뷰 반영 뒤 B 확장은 개발 세트에서 기준과 같았고, A′는 시·도가 생략된 일부 주소에서 하위 행정 계층을 놓쳤다. 일반화 판정에는 별도 작성자의 새 블라인드가 필요하다.

## 개발 세트 결과

합성 문서 52건에 보호 주소 45개가 있다. 지번·도로명 각 16문서, 경계 대조 12문서, 주소 음성 전용 8문서다. 대조 구간은 공개 지명 10, 이웃 기관 3, 주소형 식별자 5개다. 기존 보호 토큰 4개를 별도로 표시했다. 합성 세트 동결은 `87828f6`, 최초 하니스는 `7880648`, 최초 결과는 `3a36167`이다. 실험 출발점은 B의 주소 부분 일치 67건 중 57건이 늦은 시작이었다는 집계였다. [세트·좌표 절차](PROTOCOL.ko.md)

| 경로 | 부분 / 늦은 시작만 / 분할 | exact ADDRESS TP/FP/FN | exact P/R | 비겹침 FP 전체 / 신규 | 대조 구간 적중 전체 / 신규 | 모의 보정 (`keep`+`add`) | 새 계획 필요 문서 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A′ 기준 | 7 / 0 / 0 | 38/11/7 | 77.6% / 84.4% | 4 / — | 7 / — | 18 (11+7) | 7 |
| A′ 최초 보정 | 2 / 0 / 0 | 43/6/2 | 87.8% / 95.6% | 4 / 0 | 6 / 0 | 8 (6+2) | 2 |
| A′ 리뷰 반영 | 15 / 14 / 0 | 30/19/15 | 61.2% / 66.7% | 4 / 0 | 5 / 0 | 20 (5+15) | 2 |
| B 기준 | 8 / 2 / 3 | 35/14/10 | 71.4% / 77.8% | 3 / — | 4 / — | 17 (4+13) | 2 |
| B 최초 확장 | 8 / 1 / 3 | 35/14/10 | 71.4% / 77.8% | 3 / 0 | 5 / 1 | 18 (5+13) | 3 |
| B 리뷰 반영 | 8 / 2 / 3 | 35/14/10 | 71.4% / 77.8% | 3 / 0 | 4 / 0 | 17 (4+13) | 2 |

부분은 exact 후보가 없고 ADDRESS 후보가 한 글자 이상 겹친 정답 주소의 수다. 겹치는 후보가 하나이고 끝은 같으나 시작이 늦으면 `늦은 시작만`, 여러 개면 `분할`로 센다. exact FP에는 부분 후보가 포함된다. 신규 비겹침 FP와 신규 대조 구간 적중은 각 변형을 대응 기준과 비교한다. 대조 구간 적중의 탐지 유형은 ADDRESS다.

모의 보정은 019 확정 전의 값이다. 011의 가리지 않기 `keep` 한 구간과 수동으로 가리기 `add` 한 구간을 각각 한 번으로 센다. 정답에 포함된 주소 후보는 기본 가림에 두고 빈 구간을 `add`한다. 정답 밖을 침범한 주소 후보에는 `keep`을 지정한다. 011은 `keep` 대상과 겹치는 `add`도 같은 계획에서 거절한다. 필요한 `add`가 어떤 후보와든 겹친 문서는 `새 계획 필요`에 적었으며 합계에는 의도한 `add`만 포함했다. 같은 계획으로 실행 가능한 경우 실제 승인·적용 후 ADDRESS 가림 좌표의 합집합을 정답과 대조했다.

## 리뷰어 유래 회귀 사례 결과

독립 리뷰가 재현에 사용한 합성 입력 18개와 정답 원문 좌표를 별도 파일로 보존했다. 공개 지명 및 이름·기관·시각·일반어 등의 선행 구간에는 주소가 침범하면 안 된다는 기대값을 표시했다. 이 수치는 리뷰 대응에 사용한 사례의 측정값이다. [리뷰어 유래 사례 및 기대값](reviewer_cases.jsonl)

| 경로 | 부분 / 늦은 시작만 / 분할 | exact ADDRESS TP/FP/FN | exact P/R | 비겹침 FP 전체 / 신규 | 대조 구간 적중 전체 / 신규 | 모의 보정 (`keep`+`add`) | 새 계획 필요 문서 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A′ 기준 | 7 / 0 / 0 | 11/7/7 | 61.1% / 61.1% | 0 / — | 7 / — | 14 (7+7) | 7 |
| A′ 최초 보정 | 9 / 2 / 0 | 9/9/9 | 50.0% / 50.0% | 0 / 0 | 7 / 0 | 16 (7+9) | 7 |
| A′ 리뷰 반영 | 0 / 0 / 0 | 18/0/0 | 100% / 100% | 0 / 0 | 0 / 0 | 0 (0+0) | 0 |
| B 기준 | 4 / 2 / 2 | 14/7/4 | 66.7% / 77.8% | 1 / — | 1 / — | 7 (1+6) | 1 |
| B 최초 확장 | 8 / 1 / 2 | 10/11/8 | 47.6% / 55.6% | 1 / 0 | 6 / 5 | 16 (6+10) | 6 |
| B 리뷰 반영 | 4 / 2 / 2 | 14/7/4 | 66.7% / 77.8% | 1 / 0 | 1 / 0 | 7 (1+6) | 1 |

| 사례 | 기대하는 ADDRESS 시작 | 최초 A′ → 리뷰 반영 | 최초 B 확장 → 리뷰 반영 |
| --- | --- | --- | --- |
| `review-alias-seoul` | `서울` | `종로구` → `서울` | `서울` → `서울` |
| `review-alias-gyeonggi` | `경기` | `수원시` → `경기` | `경기` → `경기` |
| `review-time-10` · `review-time-3` | 도로명 | 시각 → 도로명 | 시각 → 도로명 |
| `review-verb-ending` | `아홉돛대로` | `끝나면` → `아홉돛대로` | `끝나면` → `아홉돛대로` |
| `review-common-friend` | `해솜다리로` | `친구` → `해솜다리로` | `친구` → `해솜다리로` |
| `review-common-we` | `해솜다리로` | `우리` → `해솜다리로` | `로` + `8-72` 분할 유지 |
| `review-move` | `해솜다리로` | `이동` → `해솜다리로` | `이동` → `418-72` |
| `review-neighbor-name` | `해솜다리로` | `김민구` → `해솜다리로` | `솜다리로` + `418-72` 분할 유지 |

- 최초 A′는 `서울`·`경기`처럼 정식 접미사가 없는 일부 시·도 약칭을 누락했다. 최초 B 확장은 `10시`, `3시`, `친구`, `이동`, `끝나면`을 주소에 붙였다. 개발 세트에 최초 규칙이 누락한 시·도 약칭 양성이나 숫자 시각 선행 대조군이 없었다. 독립 지명 `부산`을 먼저 표시한 한 사례에서 얻은 개선도 그 경계 라벨에 민감했다.
- 리뷰 반영 규칙은 시·도 약칭을 한 목록과 같은 문맥 요건으로 처리한다. 숫자만 앞선 행정 토큰을 제외하며, 형태만으로 판별하는 하위 행정 계층은 명시된 시·도와 같은 줄에서 순서대로 붙은 경우에 사용한다. `명동2가`처럼 숫자와 `가`가 붙는 하위 지명도 이 조건을 따른다. A′에선 끝이 같은 레거시 주소 후보의 앞 범위가 보정 결과를 덮어쓰지 못하게 했다. `review-neighbor-name`에서 주소와 분리된 `NAME` 후보가 다시 나타났다. 리뷰 사례의 A′ exact는 9→18건, B 확장의 신규 대조 구간 적중은 5→0건이다.
- 이 조건은 실제 지명 관계를 검증하지 않으며, 시·도가 생략된 주소도 줄일 수 있다. 리뷰 반영 A′는 개발 세트에서 기존 exact 11건을 잃고 3건을 얻었다. B는 오른쪽 끝이 같은 번호 포함 주소 본문을 요구하고 앞 후보·기존 토큰을 넘지 않는다. 기존의 번호만 적중, 끝 절단, 분할 및 이미 과하게 시작하는 예측은 이 시작 확장으로 해결되지 않았다. A′가 재사용하는 지번 자격 판정은 `담당자가 솔바퀴동 681로`와 `그는 솔바퀴동 681로`에서 앞 단어의 어미에 따라 후보 생성이 달라질 수 있다.

## 회귀 확인과 022 경계

- 개발 52문서와 리뷰어 18문서 각각에서 4경로·2모드로 011을 실행했다. 원문·출력 코드 포인트를 UTF-16으로 왕복하고 각 문자열의 슬라이스를 대조했으며 `key`·`length` 가림을 원문으로 복원했다. 기존 토큰 양쪽에 붙은 콜백·수동 추가는 허용됐고, 토큰 내부 콜백은 제외됐다. 토큰 경계를 건너는 콜백과 토큰 내부·교차 수동 추가는 거절됐다. 두 변형의 보호 토큰 침범은 0건이었다.
- 두 세트에서 각 기준과 변형의 주소 끝 위치 목록은 같았다. 개발 세트의 비주소 후보도 같았으며 리뷰어 사례 한 건에서 A′의 `NAME` 후보가 되살아났다. 기본 호출과 명시적 기본 정책에서 EMAIL·PHONE·ACCOUNT·RRN·IP·CARD 6종의 실제 탐지·적용·복원을 확인했다. 선택형 4경로도 구조형 좌표를 보존했다. 실험을 추가한 Git 범위의 `packages/` 차이는 0개다. 최초 실행과 독립 리뷰에서 저장소 테스트 10,195건 실행(36건 스킵), 고정 011 테스트 8건과 기존 검토 스모크가 통과했다.
- 021은 한 텍스트 단위에서 주소 앞의 스페이스·탭을 다룬다. LF·CRLF 두 경계에서 앞 행정구역을 건너지 않는지 확인했다. 022는 의도한 줄바꿈 연결과 원문 좌표 역매핑, 문단·표 구획 및 가림·복원을 맡는다. 결합 실험에서는 022가 만든 원문 좌표에서 후보·구조형 탐지·토큰의 겹침을 다시 확인한다. HWPX 단위 연결은 012 범위다.
- 독립 리뷰는 `3a36167` 기준 blocking 0·major 3·minor 4를 보고했다. 유지관리자 결정에 따라 주소 시작 경계 누락 감소는 미입증으로 기록했고 리뷰 반영 뒤 두 세트를 다시 측정했다.

## 새 블라인드 범위

019에서 021과 분리된 작성자가 새 입력·구간을 만든다. 시·도 단독 약칭 양성, 시·도를 생략한 계층, 지번·도로명과 상세 주소, 시각·동사·일반어와 구분 기호 없이 붙은 인명·기관·공개 지명 음성, 주소형 코드 및 토큰 인접을 포함한다. 늦은 시작·끝 동일, 분할, 번호만 적중, 끝 절단을 따로 태깅하고 최소 분모·허용 오탐 상한과 후보·코퍼스·채점기 SHA를 채점 전에 고정한다. 022와 결합한 LF·CRLF 슬라이스는 별도로 채점한다. 011 모의 보정과 재분석·사용자 검토 시간도 따로 측정한다.

## 재현

> 0.4부터 이 디렉터리의 스크립트는 새 공개 이름(`Policy`, `Match`)을 쓴다. 0.4 이전 소스나 wheel을 대상으로 한 아래 명령은 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트로 실행한다.

macOS arm64 26.5.2, Python 3.12.7, NumPy 2.5.5, ONNX Runtime 1.32.0, Tokenizers 0.23.3에서 실행했다. 고정 Pooka CPU 번들의 런타임을 읽기 전용으로 사용했다. 모델 로더는 리비전 `1e75c01e707232401883cf364151bbe2e560c708`과 번들 파일 5개의 크기·SHA-256을 대조한다. 런타임 검사기는 가져오는 패키지 3개의 설치 트리 SHA-256(파일 경로·바이트 기준, 바이트코드 캐시 제외)을 고정한다. [모델 해시](../generalization/candidates.py) · [런타임 해시](verify_runtime.py)

`df42657` 패키지를 단독으로 가져오면 `analyze_text`에서 `ImportError`가 난다. 재현은 011 브랜치의 `8f2c1e9`에서 공개 API 구현 3파일과 테스트를 아카이브 소스 위에 올린다. 오버레이를 `PYTHONPATH`의 첫 경로로 두어 런타임에 설치된 Veilkit 0.1.0보다 먼저 불러오고, 검사기가 실제 모듈 경로를 확인한다. `-S`는 호스트 Python의 자동 사이트 경로 추가와 `.pth` 처리를 건너뛴다.

```sh
out="$PWD/experiments/address-start"
pooka_runtime="${pooka_runtime:?Set the pinned Pooka CPU runtime path}"
site_packages="$pooka_runtime/python/lib/python3.12/site-packages"
veilkit_source="$out/source/packages/veilkit/src"
mkdir -p "$out/source"
git archive df42657 packages/veilkit/src | tar -xf - -C "$out/source"
git archive 8f2c1e9 packages/veilkit/src/veilkit/__init__.py \
  packages/veilkit/src/veilkit/masking.py packages/veilkit/src/veilkit/review.py \
  packages/veilkit/tests/test_text_review.py | tar -xf - -C "$out/source"
export PYTHONPATH="$veilkit_source:$site_packages"
python3 -S -B -m benchmarks.ko_prose.address_start.verify_runtime \
  --site-packages "$site_packages" --veilkit-source "$veilkit_source"
for suite in development reviewer; do
  /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' \
    python3 -S -B -m benchmarks.ko_prose.address_start.compare --suite "$suite" \
    --bundle "$pooka_runtime/korean-ner" --output "$out/$suite-after-review.json" || break
done
python3 -S -B -m unittest discover -s "$out/source/packages/veilkit/tests" -p test_text_review.py
python3 -S -B benchmarks/ko_prose/review_smoke.py
```

리뷰 전 수치는 아래처럼 후보와 비교 의존 모듈을 `3a36167`에서 가져와 같은 채점기로 재현한다. 위 명령의 환경 변수를 그대로 사용한다.

```sh
before="$out/before-review"
mkdir -p "$before/benchmarks/ko_prose/address_start"
git archive 3a36167 benchmarks/ko_prose/address_start/candidates.py \
  benchmarks/ko_prose/generalization/candidates.py \
  benchmarks/ko_prose/generalization/compare.py \
  benchmarks/ko_prose/generalization/improved_rules.py \
  benchmarks/ko_prose/cp04/evaluate.py benchmarks/ko_prose/evaluate.py | tar -xf - -C "$before"
cp benchmarks/ko_prose/address_start/compare.py benchmarks/ko_prose/address_start/review_checks.py \
  benchmarks/ko_prose/address_start/corpus.jsonl benchmarks/ko_prose/address_start/reviewer_cases.jsonl \
  "$before/benchmarks/ko_prose/address_start/"
(
  cd "$before" || exit 1
  for suite in development reviewer; do
    /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' \
      python3 -S -B -m benchmarks.ko_prose.address_start.compare --suite "$suite" \
      --bundle "$pooka_runtime/korean-ner" --output "$out/$suite-before-review.json" || exit
  done
)
```

| 결과 JSON | 리뷰 전 SHA-256 | 리뷰 반영 SHA-256 |
| --- | --- | --- |
| 개발 세트 | `25ac2e33fb1cb9ac8a817b1f75cce50f518c4da0d993eb4495fe88a4af48240f` | `ad60e9c767618053a090648589f29a73ba43fd90045af7142fcf6522bfaf1a58` |
| 리뷰어 사례 | `b49e37995a9be78d16cbb894cf194c710c16e41b51f618e77a0ee4daf6568998` | `ef634db0d7c88fcae034e34bd917d0862dfb0d9eb73530d8d128c8e62bbc2ab0` |
