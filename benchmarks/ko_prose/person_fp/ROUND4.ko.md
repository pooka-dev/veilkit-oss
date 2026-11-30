# 024 독립 공개 보정 4차

## 입력과 동결 전 판정 기준

독립 작성 자료에서 `corpus.jsonl`과 `labels.jsonl`만 `doooss/024-v3-dev-calibration`의 `c8f4dc0cf86457993fb9966fd7e2368cdd9c2518`에서 가져왔다. 이 브랜치는 작성 작업트리 `skate`의 실제 브랜치다. SHA-256은 각각 `ab112cd71a1b4cf6addf0632b06bd049be8b8a4ce7dbd91f678f66446d232d20`, `99d88a2d2c2c61d6adacd34ade5bbb2239c0df3aeaddd2a7fc044538d5de7f1f`다. 137문서·764구간을 군집 단위로 튜닝 55문서/5군집과 점검 82문서/7군집으로 나눴다. 두 분할 사이 공유 보호값은 0개다. 작성자는 한 명이고 문서의 대부분이 S 길이다. 드문 성의 비중은 작성자 집계에서 튜닝 68%, 점검 24%다.

- **PERSON 비열등.** `B-public-r3-off` 대비 exact recall 차이의 paired 군집 bootstrap 95% CI 하한 ≥−3%p.
- **PB 보존.** 같은 기준보다 점검 PB 103구간의 한 코드 포인트 이상 적중이 감소해야 한다.
- **문서 FP.** 모든 유형 exact FP의 문서당 중앙값 ≤2, nearest-rank P90 ≤5. 후보가 0개인 문서도 포함한다.
- **기존 개발 회귀.** 015 및 조사 교정본, CP-04, E0 템플릿 점검·서식 회귀, 021·022에서 `B-public-r3-full` 대비 정확 정탐 손실, 새 공개 위치 적중, 금지 연결, FP 중앙값·P90 증가가 없어야 한다. E0 구조형 범위와 011 토큰 계약도 확인한다.

검증은 기존과 같은 실제 `analyze_text` 계획을 사용한다. 원문 반개구간의 유형·시작·끝이 모두 일치해야 TP다. `dont_care`는 지정 유형과 일치하고 위치가 완전히 포함되며 보호·공개 위치와 겹치지 않는 후보만 FP에서 제외한다. PB·CODE·기존 플레이스홀더 적중은 예측 유형과 무관하게 기록한다. 군집 재표집 10,000회, 시드 261130, percentile 95% 구간을 사용했다. 튜닝에서 옵션을 정한 뒤 소스 커밋을 고정하고 점검을 실행한다. 집계에는 문서별 계획을 연결한 세트 단위 다이제스트를 포함한다.

## 후보 정책

`r4-public-body`는 `B-public-r3-full` 후보에 공개 행정기관 위치 필터를 적용한다. 지방 관청과 교육·치안·세무·보건 기관, 국립·국가·중앙 기관, 정부 부처·위원회를 식별한다. 행정구역 접두어는 내장 주소 규칙의 광역 행정구역 목록을 사용하고, 접미사 앞에 인명 후보가 있으면 기관 본체에서 시작한다. 기관 뒤 부서는 한정된 문형과 별도 위치·소유 조사가 있을 때만 포함한다. ORG는 허용 기관 범위에 포함되고 본체와 겹칠 때 제외한다. NAME은 길이 5 이상 기관 본체에 포함된 후보만 제외한다. 011에서 공통 정책의 내장 후보를 포함한다.

기존 v3 네 경로의 소스와 해시는 `dc24100`의 [기존 실행 LOCK](LOCK.ko.md#3차-후보)에 있다. 4차는 별도 소스와 후보 이름을 사용한다.

`12d6cc8`에 대한 독립 리뷰의 두 회귀는 기관 앞 `이름+도/시`와 기관 뒤 `사설 조직명+과/와`에서 보호값을 제거했다. 리뷰 문장과 명시 부서 양성 예를 단위 테스트로 검증했다. 내장 탐지의 중복 호출을 제거하고, 기관명 형태의 내장 NAME이 필터를 거친 011 계획에서 복원되는 것도 확인했다. 수정 전 증거는 `12d6cc8`의 보고와 결과에 있다.

## 재동결과 공개 점검 재실행

독립 작성 보정 자료의 점검 분할을 안전 수정 후 재실행했다. 수정은 독립 리뷰의 공개 재현과 튜닝 분할로 검증했다. 튜닝 55문서에서는 세 경로의 정확 PERSON 정탐이 139/153으로 같았다. 수정본은 기준 대비 PB 61/72→22/72, 전체 exact FP 108→65건, 중앙값/P90 1/4→1/3이었다.

재동결 전 튜닝은 05:16:17 UTC에 시작했다. `6453a8b68cb9b5047d17188bd431332322fbf4ae`에 05:16:36 UTC에 후보·채점·스모크 하니스를 재동결했고, 같은 날 05:16:55 UTC에 점검과 회귀를 재실행했다. 재동결 후 튜닝의 집계와 계획 해시도 일치했다. [실행 바이트와 정책 사전 등록](ROUND4-LOCK.ko.md), [실행별 집계·계획 해시](round4-results.json)

| 후보 | PERSON 정확 재현율 | PB 적중 | 전체 exact FP 합계 | 전체 FP 중앙값/P90 | PERSON FP 중앙값/P90 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `B-public-r3-off` | 204/225 (90.7%) | 80/103 | 145 | 1/3 | 0/2 |
| `B-public-r3-full` | 204/225 (90.7%) | 72/103 | 132 | 1/3 | 0/2 |
| `r4-public-body` | 204/225 (90.7%) | 42/103 | 102 | 1/3 | 0/2 |

- **PERSON 비열등 충족.** 기준 대비 차이 0%p, paired 95% CI [0, 0]%p. 4차 재현율 자체의 95% CI는 [85.5, 95.1]%다.
- **PB 감소 충족.** 기준 대비 −36.9%p, paired 95% CI [−49.5, −23.1]%p. 3차 전체보다 30구간을 더 보존했다. CODE 18구간과 기존 토큰 7구간의 적중은 세 경로에서 0건이다.
- **전체 FP 문턱 충족.** 중앙값 1(95% CI [1, 1]), P90 3(95% CI [2, 4]). FP가 0건인 문서는 10→27건이다. 3차 전체 대비 PERSON FP는 43건, ADDRESS FP는 5건으로 같고 ORG FP는 84→54건으로 감소했다.
- **기존 회귀 없음.** 015 원본·조사 교정본, CP-04, E0 한국어 템플릿 점검·서식 점검, 021 개발·리뷰 입력, 022 LF·v2에서 4차와 3차 전체의 011 계획 해시가 9/9 일치했다. 독립 점검에서 3차 전체의 정확 정탐 손실은 0건이며 ORG 정탐 28/56, ADDRESS 정탐 25/29를 유지했다.
- **추가 공개 회귀.** 리뷰에서 받은 공개 문장 두 개와 기관·기존 토큰이 포함된 스모크 한 개를 따로 실행했다. 실제 NER로 3차 전체의 정탐 3개를 유지하면서 PB 적중 3→1건, 전체 FP 3→1건이었다. 세 경로에서 민간 조직명 정답 1개는 정확하게 탐지되지 않았다. 그 조직명 후보를 직접 주입한 단위 테스트에서는 제거되지 않았다.

| 문서당 전체 FP | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B-public-r3-off` | 10 | 33 | 16 | 17 | 2 | 3 | 1 |
| `B-public-r3-full` | 14 | 31 | 20 | 11 | 3 | 2 | 1 |
| `r4-public-body` | 27 | 29 | 14 | 7 | 2 | 2 | 1 |

## 검증과 재현

VeilKit 전체 Python suite 10,263건과 공개 벤치마크 단위 테스트 57건이 통과했다. 실행은 네트워크를 차단하고 임시 HOME·`ORT_DISABLE_TELEMETRY=1`을 적용했다. 격리한 tar에서 기존 LOCK의 ONNX Runtime·Tokenizers·NumPy 해시와 import 원점을 검증했다. 공개 점검 82문서의 계획 해시를 재현했고 공개 스모크 해시는 격리 실행 두 번에서 일치했다. `dc24100`의 기존 후보 LOCK 및 실행 소스에 변경이 없다.

10,000자 실제 추론에서는 `B-public-r3-full`과 `r4-public-body`가 고정 NER 하나를 공유한다. 공개 기관·인명·이메일이 있는 합성 한 줄을 반복하고 공백으로 남은 길이를 채웠다. 출력 해시가 다른 입력으로 두 쌍을 예열하고 순서를 교대해 20쌍을 측정했다. 채택 표본의 1분 부하는 3.46~3.88이다. warm P95는 1,048.54→993.53 ms(−5.25%), 피크 RSS는 217.55 MiB로 019 NER 상한을 충족했다. [원자료와 입력 생성 값](round4-results.json)

1 MiB 혼합문에서는 같은 줄과 영문 한 줄 30개를 한 블록으로 반복했다. 공백으로 남은 바이트를 채우고 고정 NER의 점수·복원 후보를 한 번 얻어 양쪽에 재생했다. 준비 추론 시간을 제외하고 두 쌍 예열 뒤 30쌍을 측정했다. 양쪽 출력 해시는 다르고 채택 표본의 1분 부하는 3.43~3.84였다. 3차 전체 대비 warm P95는 863.34→949.10 ms(+9.93%)로, 초기 4차 측정에서 관측한 +31.75%보다 낮다. 시간 표본은 011 계획과 후처리를 포함한다. 019의 +20% 요건은 규칙 경로에 적용한다. [1 MiB 표본·출력 SHA](round4-results.json)

아래는 저장소 루트에서 실행한다. `LOCK_PYTHON`·`LOCK_BUNDLE`·`LOCK_NER_SITE`는 [기존 LOCK](LOCK.ko.md)의 고정 바이트, `E0_CORPUS`는 기존 공개 E0 원본에 연결한다.

```sh
source_sha=6453a8b68cb9b5047d17188bd431332322fbf4ae
run_dir=$(mktemp -d)
trap 'rm -r -- "$run_dir"' EXIT
mkdir "$run_dir/home" "$run_dir/tmp"
run_offline() {
  /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 \
    HOME="$run_dir/home" TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 \
    PYTHONPATH="$PWD/packages/veilkit/src:$PWD:$LOCK_NER_SITE" \
    /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' \
    "$LOCK_PYTHON" -B -S "$@"
}
run_public() {
  run_offline -m benchmarks.ko_prose.person_fp.round4_compare \
    --source "$source_sha" --bundle "$LOCK_BUNDLE" "$@"
}
run_public --split tune --output tune.json
run_public --split check --output check.json
run_public --suite legacy --split check --e0-corpus "$E0_CORPUS" --output legacy.json
for workload in pb_korean_10000_chars pb_korean_mixed_1mib; do
  run_offline -m benchmarks.ko_prose.person_fp.round4_performance \
    --source "$source_sha" --bundle "$LOCK_BUNDLE" --workload "$workload" \
    --wait-seconds 600 --output "$workload.json"
done
```

성능은 별도 NER 후보 실행 경로의 측정값이다.
