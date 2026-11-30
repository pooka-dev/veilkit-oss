# 024 독립 공개 보정 4차

## 입력과 동결 전 판정 기준

독립 작성 자료에서 `corpus.jsonl`과 `labels.jsonl`만 `doooss/024-v3-dev-calibration`의 `c8f4dc0cf86457993fb9966fd7e2368cdd9c2518`에서 가져왔다. 이 브랜치는 작성 작업트리 `skate`의 실제 브랜치다. SHA-256은 각각 `ab112cd71a1b4cf6addf0632b06bd049be8b8a4ce7dbd91f678f66446d232d20`, `99d88a2d2c2c61d6adacd34ade5bbb2239c0df3aeaddd2a7fc044538d5de7f1f`다. 137문서·764구간을 군집 단위로 튜닝 55문서/5군집과 점검 82문서/7군집으로 나눴다. 두 분할 사이 공유 보호값은 0개다. 작성자는 한 명이고 문서의 대부분이 S 길이다. 드문 성의 비중은 작성자 집계에서 튜닝 68%, 점검 24%다.

- **PERSON 비열등.** `B-public-r3-off` 대비 exact recall 차이의 paired 군집 bootstrap 95% CI 하한 ≥−3%p.
- **PB 보존.** 같은 기준보다 점검 PB 103구간의 한 코드 포인트 이상 적중이 감소해야 한다.
- **문서 FP.** 모든 유형 exact FP의 문서당 중앙값 ≤2, nearest-rank P90 ≤5. 후보가 0개인 문서도 포함한다.
- **기존 개발 회귀.** 015 및 조사 교정본, CP-04, E0 템플릿 점검·서식 회귀, 021·022에서 `B-public-r3-full` 대비 정확 정탐 손실, 새 공개 위치 적중, 금지 연결, FP 중앙값·P90 증가가 없어야 한다. E0 구조형 범위와 011 토큰 계약도 확인한다.

검증은 기존과 같은 실제 `analyze_text` 계획을 사용한다. 원문 반개구간의 유형·시작·끝이 모두 일치해야 TP다. `dont_care`는 지정 유형과 일치하고 위치가 완전히 포함되며 보호·공개 위치와 겹치지 않는 후보만 FP에서 제외한다. PB·CODE·기존 플레이스홀더 적중은 예측 유형과 무관하게 기록한다. 군집 재표집 10,000회, 시드 261130, percentile 95% 구간을 사용했다. 튜닝에서 옵션을 정한 뒤 소스 커밋을 고정하고 점검을 실행한다. 집계에는 문서별 계획 다이제스트를 포함한다.

## 후보 정책

`r4-public-body`는 `B-public-r3-full` 후보에 공개 행정기관 위치 필터를 적용한다. 지방 관청과 교육·치안·세무·보건 기관, 국립·국가·중앙 기관, 정부 부처·위원회, 행정구역 접미사와 한정된 부속 부서 문형을 식별한다. ORG는 기관과 부속 부서 범위에 완전히 포함될 때 제외한다. NAME은 길이 5 이상 기관 본체에 완전히 포함된 조각만 제외한다. 기관에 인접한 인명과 내장 탐지 범위를 보존한다. 문형 밖의 공개 기관 후보는 남을 수 있다. 공공기관과 형태가 유사한 민간 법인도 있어 독립 점검의 정확 정탐 손실을 함께 검사한다.

기존 v3 네 경로의 소스와 해시는 `dc24100`의 [기존 실행 LOCK](LOCK.ko.md#3차-후보)에 있다. 4차는 별도 소스와 후보 이름을 사용한다.

튜닝에서 B-public off와 `r4-public-body`의 PERSON 정탐은 각각 139/153이었다. 새 경로는 기존 정탐을 모두 유지하면서 PB 적중 61/72→14/72, 전체 FP 중앙값/P90 1/4→1/3을 기록했다. 이 경로 하나를 점검 전에 고정한다.

## 동결 이후 독립 점검

동결 전 튜닝 실행은 04:52:17 UTC에 시작했다. 데이터 가져오기 `c9517efa4df4436f0a5759d49eb16a8f9c2f4e5f` 이후 후보·채점 규약을 `b027d6c88f7a90e78a557bea3755b47ebc37368a`에 04:53:06 UTC에 커밋했다. 같은 날 독립 점검과 기존 회귀를 04:53:28 UTC에 시작했다. 동결 후 튜닝 재실행에서도 세 경로의 집계와 계획 해시가 모두 일치했다. [실행 바이트와 정책 사전 등록](ROUND4-LOCK.ko.md), [실행별 집계·계획 해시](round4-results.json)

| 후보 | PERSON 정확 재현율 | PB 적중 | 전체 exact FP 합계 | 전체 FP 중앙값/P90 | PERSON FP 중앙값/P90 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `B-public-r3-off` | 204/225 (90.7%) | 80/103 | 145 | 1/3 | 0/2 |
| `B-public-r3-full` | 204/225 (90.7%) | 72/103 | 132 | 1/3 | 0/2 |
| `r4-public-body` | 204/225 (90.7%) | 38/103 | 96 | 1/3 | 0/2 |

- **PERSON 비열등 충족.** 기준 대비 차이 0%p, paired 95% CI [0, 0]%p. 4차 재현율 자체의 95% CI는 [85.5, 95.1]%다.
- **PB 감소 충족.** 기준 대비 −40.8%p, paired 95% CI [−52.6, −26.6]%p. 기존 3차 전체보다 34구간을 더 보존했다. CODE 18구간과 기존 토큰 7구간의 적중은 세 경로에서 0건이다.
- **전체 FP 문턱 충족.** 중앙값 1(95% CI [1, 1]), P90 3(95% CI [2, 4]). FP가 0건인 문서는 10→31건이다. 3차 전체 대비 PERSON FP 43건·ADDRESS FP 5건이 같고 ORG FP가 84→48건으로 감소했다. 4차의 추가 개선은 이 점검에서 모두 ORG FP 감소로 나타났다.
- **기존 회귀 없음.** 015 원본·조사 교정본, CP-04, E0 한국어 템플릿 점검·서식 점검, 021 개발·리뷰 입력, 022 LF·v2에서 4차와 3차 전체의 011 계획 해시가 9/9 일치했다. 독립 점검에서 3차 전체의 정확 정탐 손실도 0건이며 ORG 정탐 28/56, ADDRESS 정탐 25/29를 유지했다.

| 문서당 전체 FP | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B-public-r3-off` | 10 | 33 | 16 | 17 | 2 | 3 | 1 |
| `B-public-r3-full` | 14 | 31 | 20 | 11 | 3 | 2 | 1 |
| `r4-public-body` | 31 | 26 | 14 | 6 | 2 | 2 | 1 |

## 검증과 재현

VeilKit 전체 Python suite 10,263건과 공개 벤치마크 단위 테스트 54건이 통과했다. 실행은 네트워크를 차단하고 임시 HOME·`ORT_DISABLE_TELEMETRY=1`을 적용했다. 격리한 tar에서 기존 LOCK의 ONNX Runtime·Tokenizers·NumPy 해시와 import 원점을 검증하고 공개 점검 계획 해시를 재현했다. `dc24100`의 기존 후보 LOCK과 `packages/veilkit`의 변경은 0건이다.

10,000자 실제 추론에서는 `B-public-r3-full`과 `r4-public-body`가 고정 NER 하나를 공유한다. 공개 기관·인명·이메일이 있는 합성 한 줄을 반복하고 공백으로 남은 길이를 채웠다. 출력 해시가 다른 입력으로 2쌍 예열 후 순서를 교대해 20쌍을 측정했다. 채택 표본의 1분 부하는 2.78~3.09다. warm P95는 951.01→949.85 ms(−0.12%), 피크 RSS는 186.48 MiB였다. 이 표본은 019 NER 절대 상한을 충족한다. [원자료와 입력 생성 값](round4-results.json)

1 MiB 혼합문에서는 같은 줄과 영문 한 줄 30개를 한 블록으로 반복했다. 공백으로 남은 바이트를 채우고 고정 NER의 점수·복원 후보를 한 번 얻어 양쪽에 재생했다. 준비 추론 47.34초를 제외하고, 2쌍 예열 뒤 30쌍을 측정했다. 출력 해시가 다르고 채택 표본의 1분 부하는 1.92~2.41이었다. 3차 전체 대비 warm P95 805.28→1,060.94 ms(+31.75%)로, 참고로 대조한 +20% 규칙 경로 예산보다 크다. 시간 표본은 양쪽의 011 계획과 후처리를 포함한다. [1 MiB 표본·출력 SHA](round4-results.json)

아래는 저장소 루트에서 실행한다. `LOCK_PYTHON`·`LOCK_BUNDLE`·`LOCK_NER_SITE`는 [기존 LOCK](LOCK.ko.md)의 고정 바이트, `E0_CORPUS`는 기존 공개 E0 원본에 연결한다.

```sh
source_sha=b027d6c88f7a90e78a557bea3755b47ebc37368a
run_dir=$(mktemp -d)
trap 'rm -r -- "$run_dir"' EXIT
mkdir "$run_dir/home" "$run_dir/tmp"
run_public() {
  /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 \
    HOME="$run_dir/home" TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 \
    PYTHONPATH="$PWD/packages/veilkit/src:$PWD:$LOCK_NER_SITE" \
    /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' \
    "$LOCK_PYTHON" -B -S -m benchmarks.ko_prose.person_fp.round4_compare \
    --source "$source_sha" --bundle "$LOCK_BUNDLE" "$@"
}
run_public --split tune --output tune.json
run_public --split check --output check.json
run_public --suite legacy --split check --e0-corpus "$E0_CORPUS" --output legacy.json
```

성능은 별도 NER 후보 실행 경로의 측정값이다. 기본 라이브러리 탐지와 기존 v3 네 경로에는 새 필터를 연결하지 않는다.
