# 024 5차 공개 문맥 오탐 점검

## 입력과 판정 기준

공개 보정 자료 두 파일을 `doooss/024-v3-dev-calibration`의 `aae56709c63ec1a743485f5663c52c8b18c3fbe4`에서 `calibration_v3dev/expanded/`로 가져왔다. SHA-256은 코퍼스 `b7e1e7c0e5a48d95094c25e0f5349e78feb74f06e9fc6fed8a428b1b0d8a39f3`, 라벨 `65372db8ff55625fcb708076693616ee025f6741464246c8b65c2ba10fdcc778`다. 기존 4차 입력과 고정 실행 소스는 보존했다.

독립 언어 모델 작성자 두 명이 193문서·1,407구간을 16군집으로 작성했다. 튜닝 81문서·7군집, 점검 112문서·9군집이고 보호값 공유는 0건이다. 점검에 장문 9건, 중간 길이 16건, 보호값 없는 문서 12건이 있다. 점검 분모는 PERSON 426, ORG 101, ADDRESS 57, PB 147, CODE 29, 기존 토큰 12다. 별도 라벨러의 판정 전 전체 exact F1은 작성자 A 표본 0.930, B 표본 1.000이다. A 표본의 ADDRESS 차이는 경계에서 발생했다. 주소·PB 지점·공고번호의 판정이 반영된 입력을 사용한다. PUBLIC_PLACE·CONTEXT·ADDRESS_LIKE_ID는 독립 유형 라벨이 없어 유형별 오적중률은 N/A다. 코드 적중과 라벨 없는 본문의 exact FP는 집계한다.

- 011 계획에서 문서당 전체 exact FP 중앙값 ≤2, nearest-rank P90 ≤5를 확인한다.
- PERSON 정확 재현율의 `B-public-r3-off` 대비 paired 군집 bootstrap 95% CI 하한이 −3%p 이상이어야 한다. `r4-public-body` 대비 정확 정탐 손실, PB·CODE 및 보호값 없는 문서의 오탐도 함께 보고한다.
- 기존 공개·개발 세트와 공개 스모크에서 정확 정탐, 좌표 및 기존 토큰을 점검한다. 019 NER 상한은 한국어 10,000자 warm P95 ≤3초, 피크 RSS ≤1.5 GiB다.

기존과 같은 011 `review_plan`, 유형 및 시작·끝 exact 채점, 같은 유형의 완전 포함에만 적용하는 `dont_care` 제외를 사용한다. 군집 bootstrap 10,000회, 시드 261130이다. 기준과 후보를 고정한 뒤 점검 분할을 실행한다.

## 후보와 튜닝

`r5-public-context`는 `r4-public-body`의 제안에서 장소 문맥, 공립·국립 기관, 공공 기관의 지점·부서 문형, 명시된 코드와 인명으로 오인된 머리말을 처리한다. 장소 규칙은 장소 형태와 위치 조사 또는 인근 표현을 요구한다. 인접 주소·민간 학교·개인 이름 입력 칸을 보존한다. 코드 규칙은 명시 문서 표지와 형식을 사용한다. 영어 인명의 분리된 호칭과 행 머리말 침범은 좌표를 좁힌다. 011의 공통 내장 후보를 유지한다. 문서당 후보 상한은 적용하지 않는다.

튜닝에서 4차의 전체 FP 134건은 5차에서 98건으로 줄었다. 중앙값/P90은 1/5→1/3, PERSON 정확 정탐은 297/325→301/325, PB 적중은 42/122→26/122, CODE 적중은 3/39→1/39였다. 보호값 없는 11문서에서 전체 FP는 10→3건이었다. 학교·코드·지명 규칙의 적용 조건을 좁혀 민간 학교, 명시적 인명, 주소·생활 방 번호를 보존하는 경로를 고정했다.

## 동결 이후 112문서 점검

자료 반입은 `a3060d6`이다. 최종 튜닝 실행은 06:09:24 UTC, 후보 동결 `f9a980d`는 06:10:14 UTC, 점검과 회귀 시작은 같은 날 06:10:33 UTC였다. 동결 후 튜닝 집계도 일치했다. [v4 후보 실행 LOCK](ROUND5-LOCK.ko.md) · [실행별 계획·집계 원자료](round5-results.json)

| 후보 | PERSON P/R | 전체 exact FP 합 | 전체 FP 중앙값/P90 | PB 적중 | CODE 적중 | 보호값 없는 12문서 FP |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `B-public-r3-off` | 85.6/93.4% | 236 | 2/4 | 114/147 | 0/29 | 26 |
| `r4-public-body` | 86.9/93.4% | 161 | 1/3 | 55/147 | 0/29 | 17 |
| `r5-public-context` | 87.1/93.4% | 154 | 1/3 | 49/147 | 0/29 | 16 |

- **PERSON 비열등 충족.** 세 경로의 정확 인명 정탐은 398/426이고 정탐 집합이 일치했다. 기준 대비 차이 0%p, paired 95% CI [0, 0]%p이다. 재현율 자체의 95% CI는 [89.6, 96.2]%다.
- **전체 FP 기준 충족.** 중앙값 1(95% CI [1, 1]), P90 3(95% CI [3, 4]). 4차와 중앙값·P90이 같고 FP 합은 7건 줄었다. 세부 감소는 ORG 6건과 PERSON 1건이다. FP가 0인 문서는 33→36건, 보호값 없는 문서의 FP 1건 이상은 8→7문서였다.
- **다른 보호 유형.** ORG 정확 정탐 48/101, ADDRESS 정확 정탐 49/57을 유지했다. ORG P/R은 4차 34.5/47.5%에서 5차 36.1/47.5%다. 기존 토큰 12개 적중은 0건이다.
- **기존 회귀.** E0·CP-04·015·021·022 9개 세트와 4차 추가 공개 스모크의 계획 해시가 모두 4차와 같았다. 별도의 5차 공개 스모크는 두 토큰 모드에서 변경된 계획을 검증했다.

| 문서당 전체 FP | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `r4-public-body` | 33 | 36 | 21 | 12 | 5 | 3 | 2 |
| `r5-public-context` | 36 | 34 | 22 | 10 | 6 | 2 | 2 |

공개 점검에는 이전 공개 보정 자료를 확장한 문서가 포함된다. 튜닝에서 P90 개선이 관측됐고 공개 점검에서는 두 후보가 이미 기준을 충족했다. 유형별 공개 장소·문맥 라벨과 v4 결과가 있어야 해당 유형의 개선 폭과 공식 P90을 판단할 수 있다.

## 검증과 재현

전체 Python 테스트 10,263건과 공개 벤치마크 단위 테스트 64건이 통과했다. 네트워크 차단, 임시 HOME, `ORT_DISABLE_TELEMETRY=1` 환경을 사용했다. 격리한 tar에서 고정 런타임의 import 및 설치 트리 해시를 확인했고, 스모크를 두 번 실행해 같은 계획을 얻었다. 공개 점검 112문서의 계획도 tar에서 재현했다.

10,000자 실제 추론에서 같은 NER를 공유하는 4차와 5차를 비교했다. 공개 스모크 문장 두 개를 묶어 반복한 입력의 계획 해시가 두 경로에서 달랐다. 예열 두 쌍 뒤 채택 표본 20쌍의 1분 부하는 3.27~3.81이었다. 부하가 4를 넘은 한 쌍을 버리고 다시 측정했다. warm P95는 546.59→563.73 ms(+3.14%), 피크 RSS는 192 MiB로 019 기준을 충족했다.

아래 명령을 저장소 루트에서 실행한다. `LOCK_PYTHON`, `LOCK_NER_SITE`, `LOCK_BUNDLE`은 [공통 LOCK](LOCK.ko.md)의 고정 바이트를, `E0_CORPUS`는 공개 E0 원본을 가리킨다.

```sh
source_sha=f9a980d8111d9463dccfafe6dbc496efc8563979
run_dir=$(mktemp -d)
trap 'rm -r -- "$run_dir"' EXIT
mkdir "$run_dir/home" "$run_dir/tmp"
run_offline() {
  /usr/bin/env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 \
    HOME="$run_dir/home" TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 \
    PYTHONPATH="$PWD/packages/veilkit/src:$PWD:$PWD/benchmarks/ko_prose:$LOCK_NER_SITE" \
    /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' \
    "$LOCK_PYTHON" -B -S "$@"
}
run_compare() {
  run_offline -m benchmarks.ko_prose.person_fp.round5_compare \
    --source "$source_sha" --bundle "$LOCK_BUNDLE" "$@"
}
run_compare --split tune --output tune.json
run_compare --split check --output check.json
run_compare --split check --e0-corpus "$E0_CORPUS" --output legacy.json
run_offline -m benchmarks.ko_prose.person_fp.round5_performance \
  --source "$source_sha" --bundle "$LOCK_BUNDLE" --wait-seconds 600 \
  --output performance.json
```
