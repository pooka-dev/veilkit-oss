# 021 한국어 주소 시작 경계 개발 세트 결과

A′ 행정 계층 순서 보정은 시작을 과하게 잡은 주소 5건을 바로잡았다. B 시작 확장은 늦은 시작 1건을 복구했지만 이웃 기관명 1건을 새로 포함해 exact가 늘지 않았다. 두 후보는 벤치마크에서 호출하는 선택형 경로다. 이 개발 세트는 구현 담당자가 작성했으므로 일반화 판정에 별도 작성자의 새 블라인드가 필요하다.

## 개발 세트 결과

합성 문서 52건에 보호 주소 45개가 있다. 지번·도로명 각 16문서, 경계 대조 12문서, 주소 음성 전용 8문서다. 공개 지명 10, 이웃 기관 3, 주소형 식별자 5, 기존 보호 토큰 4개를 표시했다. 개발 세트는 `87828f6`에서 동결했고 실험 하니스는 `7880648`이다. 실험의 출발점은 B의 주소 부분 일치 67건 중 57건이 늦은 시작이었다는 집계다. 이번 세트의 시작·분할 지표는 아래 방식으로 계산했다. [세트·좌표 절차](PROTOCOL.ko.md)

| 경로 | 부분 전체 / 늦은 시작만 / 분할 | exact ADDRESS TP/FP/FN | exact P/R | 정답과 비겹침 FP 전체 / 신규 | ADDRESS의 대조 구간 적중 전체 / 신규 | 모의 보정 합계 (`keep`+`add`) | 011 새 계획 필요 문서 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A′ 기준 | 7 / 0 / 0 | 38/11/7 | 77.6% / 84.4% | 4 / — | 7 / — | 18 (11+7) | 7 |
| A′ 행정 계층 순서 보정 | 2 / 0 / 0 | 43/6/2 | 87.8% / 95.6% | 4 / 0 | 6 / 0 | 8 (6+2) | 2 |
| B 기준 | 8 / 2 / 3 | 35/14/10 | 71.4% / 77.8% | 3 / — | 4 / — | 17 (4+13) | 2 |
| B 시작 확장 | 8 / 1 / 3 | 35/14/10 | 71.4% / 77.8% | 3 / 0 | 5 / 1 | 18 (5+13) | 3 |

- 부분은 exact 후보가 없고 ADDRESS 후보가 한 글자 이상 겹친 정답 주소의 수다. 부분 가운데 `늦은 시작만`은 겹치는 후보가 하나이고 끝은 같으나 시작이 늦은 경우다. 겹치는 후보가 여러 개면 `분할`로 센다. exact FP에는 부분 후보가 포함된다. 신규 비겹침 FP와 신규 대조 구간 적중은 각 변형의 짝인 기준 경로와 비교한다.
- A′는 기존 주소 본문·끝 판정과 지번 자격 조건을 사용하고, 실험 주소 규칙의 앞쪽만 시·도 → 시·군 → 구 → 읍·면·동 → 리 순서의 연속 토큰으로 정한다. 조사·어미가 붙은 일반어와 독립 공개 지명 `부산`까지 잘못 잡던 5건을 바로잡았다. 기존 규칙의 후보도 차선으로 남겨 선택하므로 `guard-public-order`와 `guard-organization-geo`에서는 각각 공개 지명·이웃 기관명의 침범이 남았다. 주소형 코드 적중도 4/5로 유지됐다.
- B는 기존 B의 CPU NER에 주소 후처리를 더한다. 기존 주소 후보와 오른쪽 끝이 같은 번호 포함 주소 형태를 확인한 뒤, 같은 토큰 비포함 구간 안에서 다른 후보를 건너지 않는 연속 행정 계층까지 시작을 민다. `road-001-2`의 면 이름을 복구했다. `guard-organization-geo`의 합성 기관 `가상자료구`도 행정구처럼 보여 기준에서 정확했던 주소 앞에 추가됐다. 독립 공개 지명 신규 침범은 0건이었고 기존 주소형 코드 적중은 3/5였다. 번호만 예측한 `lot-000-2`에는 붙일 상위 행정 계층이 없어 남았다. 분할 후보까지 연결하는 동작은 실험 범위에서 제외했다.
- 보정 합계는 019 확정 전의 모의 값으로, 011의 가리지 않기 `keep` 한 구간과 수동으로 가리기 `add` 한 구간을 각각 한 번으로 센다. 정답에 포함된 주소 후보는 기본 가림에 두고 빈 구간을 `add`한다. 정답 밖을 침범한 주소 후보에는 `keep`을 지정한다. 011에서는 `keep` 대상과 겹치는 `add`도 같은 계획에서 거절한다. 필요한 `add`가 어떤 후보와든 겹친 문서는 위 표의 마지막 열에 따로 세었다. 이 문서의 보정 합계에는 의도한 `add`가 들어가며 재분석 비용과 실제 시간은 포함되지 않는다. 나머지는 실제 승인·적용 후 ADDRESS 가림의 원문 좌표 합집합을 정답과 대조했다.

## 회귀 확인과 022 경계

- 52문서 × 4경로 × 2모드에서 011 분석과 검토를 실행했다. 원문·출력 코드 포인트를 UTF-16으로 왕복하고 각 문자열의 슬라이스를 대조했다. `key`·`length` 가림은 원문으로 복원했다. 기존 토큰과 맞닿는 콜백·수동 추가는 양쪽 모두 통과했고, 토큰 내부 콜백은 제외됐다. 토큰 교차 콜백과 토큰 내부·교차 수동 추가는 거절됐다. 두 변형 모두 보호 토큰 침범은 0건이었다.
- 두 변형 모두 기준과 주소의 끝 위치 목록 및 비주소 후보가 같았다. 기본 호출과 명시적 기본 정책의 EMAIL·PHONE·ACCOUNT·RRN·IP·CARD 6종을 실제 탐지·적용·복원했다. 선택형 4경로도 해당 구조형 좌표를 보존했다. VeilKit 패키지 소스의 변경은 없다. 저장소 테스트 10,195건 실행(36건 스킵), 고정 011 테스트 8건과 기존 검토 스모크, Ruff 검사·포맷 확인을 통과했다.
- 021의 변경은 한 텍스트 단위 안에서 주소 앞의 스페이스·탭을 다룬다. LF·CRLF 두 경계에서 앞 행정구역을 건너지 않는 회귀를 확인했다. 022는 의도한 줄바꿈 연결과 원문 좌표 역매핑, 문단·표 구획 및 가림·복원을 맡는다. 결합 실험에서는 022가 만든 원문 좌표를 전달하고 후보·구조형 탐지·토큰과의 겹침을 다시 확인한다. HWPX 단위 연결은 012 범위다.

## 새 블라인드 범위

019에서 규약을 고정하고 별도 작성자가 새 입력·구간을 만들면, 021의 구현 담당이 라벨을 열람하기 전에 후보·코퍼스·채점기 SHA와 분모, 허용 오탐 상한을 고정한다. 지번·도로명, 행정 계층 포함·생략과 번호·상세주소, 분할/늦은 시작, 독립 공개 지명·인접 기관·주소형 코드, 토큰 인접 및 보정 후 잔존을 구분한다. A′에서 남은 동형 표기와 B의 새 기관 침범을 판정할 수 있도록 문맥만으로 구분이 어려운 대조군도 포함한다. 022와 결합한 LF·CRLF 슬라이스는 일반 입력과 별도로 채점한다. 011의 모의 보정 횟수와 재분석·사용자 검토 시간은 별도 측정한다.

## 재현

macOS arm64 26.5.2, Python 3.12.7, ONNX Runtime 1.32.0, Tokenizers 0.23.3을 사용했다. `pooka_runtime`은 기존 015 로더가 해시를 검증하는 CPU 번들과 설치 런타임을 가리킨다. `df42657`에 없는 011 공개 API와 테스트는 `8f2c1e9`의 지정 파일만 임시 검증 경로에 합쳤다. 같은 환경에서 `PYTHONHASHSEED=17`로 반복한 두 결과는 바이트가 같았다. 결과 JSON SHA-256은 `1a40c2191da1c654d3e69a5b93d9c5abf34c1e2369447d421cf28a671a624a40`이다.

```sh
out="$PWD/experiments/address-start"
mkdir -p "$out/source"
git archive df42657 packages/veilkit/src | tar -xf - -C "$out/source"
git archive 8f2c1e9 packages/veilkit/src/veilkit/__init__.py \
  packages/veilkit/src/veilkit/masking.py packages/veilkit/src/veilkit/review.py \
  packages/veilkit/tests/test_text_review.py | tar -xf - -C "$out/source"
PYTHONPATH="$out/source/packages/veilkit/src:$pooka_runtime/python/lib/python3.12/site-packages" \
  /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' \
  python3 -B -m benchmarks.ko_prose.address_start.compare --bundle "$pooka_runtime/korean-ner" \
  --output "$out/results.json"
PYTHONPATH="$out/source/packages/veilkit/src" python3 -B -m unittest discover \
  -s "$out/source/packages/veilkit/tests" -p test_text_review.py
PYTHONPATH="$out/source/packages/veilkit/src" python3 -B benchmarks/ko_prose/review_smoke.py
uv run --locked --offline --package veilkit --all-extras python -B -m unittest discover \
  -s packages/veilkit/tests
```
