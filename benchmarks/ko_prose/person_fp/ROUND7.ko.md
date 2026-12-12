# 024 7차 초기 공개 개발 결과

> 0.4부터 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match`)을 쓴다. 이 기록의 tune 재현은 `round7_compare`의 `verify_checkout`이 HEAD를 고정 후보 커밋 `c731fc6`으로 요구하므로 `git worktree add <경로> c731fc61ca95f13ce8e1c265ff64bf48f4353c4a` 체크아웃에서 실행한다.

이 문서는 독립 리뷰 전 실험을 보존한다. 현재 후보와 보류 판정은 [리뷰 1차 반영 결과](ROUND7-REVIEW-R1.ko.md)에 있다.

`r7-public-administration`은 011 검토 후보에만 적용하는 실험 정책이다. 기준은 [동결 r6](ROUND6-LOCK.ko.md)이다. 공개 tune에서 근거가 확인된 기관·코드 구간 안에 완전히 포함된 제안을 제외한다. 기관명과 별개로 이어진 인명에는 적용하지 않는다. 011이 공통 정책으로 생성하는 내장 탐지와 라이브러리 기본 동작에는 변경이 없다. [후보 코드](../generalization/round7_policy.py) · [tune 집계](round7-tune.json)

**판정 보류.** tune의 FP 합계는 20.9% 감소했고 exact 정탐 손실은 0건이다. 018의 저부하 30쌍을 확보하지 못해 후보 동결 및 r7 공개 check·legacy 비교는 보류했다.

## 기준선과 tune 결과

r6 원래 커밋 `15f31f7881c127cb1924b29fd815b7ef6b77a6cc`에서 재생성한 tar SHA-256은 `7b997c5220934d162f6887a6cd38c89aa26fced5de9c7d84e9add0315b467e12`로 LOCK과 일치했다. 공개 tune 81문서 및 기존 공개 check 112문서의 전체 비교 결과, 계획 SHA, 규칙별 기여와 paired 구간이 기존 JSON과 일치했다. 이 기존 check는 이전 라운드에서 이미 사용된 공개 회귀 자료다.

| 지표 | tune r6 | tune r7 | 기존 check r6 |
| --- | ---: | ---: | ---: |
| 전체 exact FP | 110 | 87 | 155 |
| 문서당 중앙값/P90 | 1/3 | 1/3 | 1/3 |
| 양성 없는 문서 exact FP | 5 (11문서) | 3 (11문서) | 16 (12문서) |
| 1,000자 이상 exact FP 및 P90 | 11 / 7 (2문서) | 9 / 7 (2문서) | — |
| PERSON exact P/R | 301/353 (85.3%) / 301/325 (92.6%) | 301/353 (85.3%) / 301/325 (92.6%) | 398/458 (86.9%) / 398/426 (93.4%) |
| ORG exact P/R | 16/67 (23.9%) / 16/64 (25.0%) | 16/46 (34.8%) / 16/64 (25.0%) | 48/133 (36.1%) / 48/101 (47.5%) |
| ADDRESS exact P/R | 24/30 (80.0%) / 24/28 (85.7%) | 24/28 (85.7%) / 24/28 (85.7%) | 49/59 (83.1%) / 49/57 (86.0%) |
| PUBLIC_BODY 구간 적중 | 26/122 (21.3%) | 7/122 (5.7%) | 49/147 (33.3%) |
| CODE 구간 적중 | 2/39 (5.1%) | 0/39 | 0/29 |
| COMMON_NOUN / TITLE 구간 적중 | N/A / N/A | N/A / N/A | N/A / N/A |

tune에서 r4 또는 r6가 맞힌 정확 구간의 손실, 신규 FP, 신규 정탐은 각각 0건이다. FP 감소는 최종 계획의 custom 출처 ORG 21건, ADDRESS 2건이었다. PUBLIC_BODY의 ≤2% 기준까지는 3.7%p가 남았다. P90은 유지됐고 1,000자 이상 분모는 2문서다. CODE 39구간의 관측 적중은 0건이지만 이 분모만으로 새 자료에서 적중률 ≤2%를 확인할 수 없다.

## 규칙별 tune 비교

tune의 r6 FP 110건을 우선 겹침 기준으로 분류했다. 공개 PB는 27제안, CODE는 2제안이었다. 보호값과 일부 겹친 오류는 PERSON 18, ORG 20, ADDRESS 7제안이었다. 나머지 36제안은 양쪽 라벨에 겹치지 않았다. 공개 적중은 gold 구간 기준이라 제안 수와 다를 수 있다. 이 중 ADDRESS 경계 오류 1건은 내장 출처였다.

| 규칙 | 활성 제안 및 제거 exact FP | PB 적중 감소 | CODE 적중 감소 |
| --- | ---: | ---: | ---: |
| 행정구역 또는 명시 공공 법인과 하위 부서 | 7 | 6 | 0 |
| 행정구역과 농업·지적·의회 기관 | 4 | 4 | 0 |
| 시군구와 읍면동 행정복지센터 | 1 | 1 | 0 |
| 시군구와 지방 관서 | 1 | 1 | 0 |
| 공공 법인에 붙은 지점 자체 | 1 | 1 | 0 |
| 열거한 기관명과 시도 교육감 표기 | 7 | 6 | 0 |
| 문서번호 또는 관련 항목의 부서·일련번호 | 2 | 0 | 2 |
| 조합 | 23 | 19 | 2 |

모든 규칙은 독립 실행과 조합에서 신규 FP·신규 FN·정확 정탐 손실 0건이었다. 별도로 시험한 학교 접미사 일반화는 tune에서 4건을 줄였으나 민간 학교를 구별하는 근거가 없어 제외했다. 표 상태 셀과 영문 메일 직함 실험은 각각 1건에만 적용됐고 대조 분모가 없어 보류했다. 보호값에 걸친 경계 오류는 별도로 검증할 문제로 남았다. 공개 문서 본문과 예측은 저장소에 추가하지 않았다.

## 검증 환경

CPython 3.12.7, macOS arm64, 임시 HOME·TMPDIR, `ORT_DISABLE_TELEMETRY=1`, Seatbelt `(deny network*)`를 사용했다. 011 비교기는 실제 IPv4 loopback connect 차단도 확인한다. 고정 모델의 다섯 파일과 numpy·onnxruntime·tokenizers 설치 트리 해시는 [공통 LOCK](LOCK.ko.md)과 일치했다.

`key`와 `length` 합성 회귀에서 EMAIL·PHONE·ACCOUNT·RRN, 민간 ORG·PERSON·ADDRESS, 기존 VeilKit 토큰 및 원문·출력 Python/UTF-16 좌표와 복원을 확인했다. 공개 벤치·보정·주소·줄바꿈 및 011 API 관련 pytest 108건과 262 subtest가 통과했다. 이 체크아웃에는 `agent-work/`와 로컬 spec·ADR 트리가 없었다.

## 재현

> 아래 명령은 `c731fc6` 체크아웃의 저장소 루트에서 실행한다. 0.4 작업 트리에서는 `person_fp/compare.py`가 새 이름을 가져와 기록 당시 소스와 맞지 않는다.

`LOCK_BUNDLE`, `LOCK_NER_SITE`, `LOCK_PYTHON`에 위 고정 자산을 지정한다. 아래는 tune 원자료를 기록한 개발 소스의 재연이다. 네트워크를 차단한 새 임시 경로에서 압축을 풀고 후보 import가 그 경로를 향하는지 확인한다.

```sh
set -eu
repo=$PWD
candidate_source=c731fc61ca95f13ce8e1c265ff64bf48f4353c4a
p=benchmarks/ko_prose/person_fp
run_dir=$(mktemp -d)
mkdir "$run_dir/home" "$run_dir/tmp" "$run_dir/src"
git show "$candidate_source:$p/round7_archive.sh" | sh -s "$candidate_source" > "$run_dir/r7.tar"
expected=41fdd1f1299360ff372712638266bb4d6dbb653bf5477faf7da40a5bd1f49824
(cd "$run_dir" && echo "$expected  r7.tar" | shasum -a 256 -c -)
tar xf "$run_dir/r7.tar" -C "$run_dir/src"

run_offline() (
  cd "$run_dir"
  env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 HOME="$run_dir/home" \
    TMPDIR="$run_dir/tmp" ORT_DISABLE_TELEMETRY=1 PYTHONPATH="$path_set" \
    sandbox-exec -p '(version 1) (allow default) (deny network*)' "$LOCK_PYTHON" -B -S "$@"
)
path_set="$run_dir/src/packages/veilkit/src:$run_dir/src:$repo:$repo/benchmarks/ko_prose:$LOCK_NER_SITE"
run_offline -m benchmarks.ko_prose.address_start.verify_runtime \
  --site-packages "$LOCK_NER_SITE" --veilkit-source "$run_dir/src/packages/veilkit/src"
run_offline -m benchmarks.ko_prose.person_fp.round7_compare \
  --split tune --source "$candidate_source" --bundle "$LOCK_BUNDLE" --output "$run_dir/tune.json"
```

`round7_performance`의 `korean_10000_chars`는 실제 추론을 측정한다. `korean_mixed_1mib --replay`는 동일한 NER 점수와 복원 후보를 한 번 계산하고 두 경로에 재생해 011과 후처리만 비교한다. 018과 같은 부하 상한 4.0, 예열 2쌍, 교대 30쌍, 반복 측정의 역순 옵션 `--reverse`를 사용한다. 전체 추론·재생·기본 규칙 경로의 수치는 각각 별도 판정 대상으로 기록한다.

## 018 계측 상태

> 0.4에서 `benchmarks/ko_prose/person_fp/review.py`의 `PiiMatch`→`Match` 이름을 바꿔 이 절에서 그 파일의 SHA-256 고정 값은 작업 트리 파일과 다르다. 그 고정 값은 `dc0ee24`의 같은 경로 파일과 일치한다(`git show dc0ee24:<경로> | shasum -a 256`). 이 절의 다른 고정 값은 바뀌지 않았다. 실행 재현은 `## 재현` 절의 고정 커밋 절차를 따른다.

한국어 혼합 10,000자 실제 추론을 우선 계측했다. 부하 4.0 이하를 요구하는 선별 실행은 300초 및 180초 창에서 각각 종료됐고 완료된 30쌍 결과가 없다. 차단된 창에서 성능 합격을 판정할 수 없다. 참고 실행은 부하 선별을 해제하고 2쌍 예열 뒤 8쌍을 측정했다. 채택 문턱을 넘는 부하 4.65–4.83에서 r6→r7 warm P95는 924.63→900.11 ms(−2.65%), 두 경로를 담은 프로세스의 피크 RSS는 199.19 MiB였다. 두 계획의 해시는 같았고 참고 표본은 예산 판정에서 제외했다.

1 MiB 한국어 혼합 표준 부하도 2쌍 예열 뒤 고부하에서 4쌍을 진단했다. 양쪽에 같은 결과를 재생하기 위한 CPU NER 추론은 51.31초였다. 추론을 제외한 011 warm P95는 1,645.83→1,792.68 ms(+8.92%), 피크 RSS는 554.86 MiB, 1분 부하는 17.68–19.88이었다. 두 출력 해시는 같았다. 이 표본도 예산 판정에서 제외했다. 1 MiB 무매칭·밀집 이메일 및 독립 반복은 미측정이다. [부하·샘플·입출력 해시](round7-performance-diagnostic.json)

개발 실행 tar와 정책 바이트는 다음과 같이 고정해 재현할 수 있다. 이 해시는 후속 동결 기록에 연결할 개발 자료다.

| 실행 바이트 | SHA-256 |
| --- | --- |
| 개발 tar | `41fdd1f1299360ff372712638266bb4d6dbb653bf5477faf7da40a5bd1f49824` |
| `round7_policy.py` | `82090eed591eec72132823bc3fe8fd7e9b51a2deb76a7ef04fdf3f2c87e0369d` |
| `review.py` | `a6025269e21178287b31d3c58466afaf108b49e0686d076014da63a47c2027a1` |

공개 기존 check는 r6만 재현했다. 준수 부하에서 한국어 혼합의 지연을 먼저 확인한 뒤 r7을 동결하고, 기존 공개 check·legacy는 회귀로 실행한다. 고정 공개 E0 코퍼스가 준비되면 `--split legacy --e0-corpus`로 구조형 회귀를 포함한다. COMMON_NOUN·TITLE과 장문·표 혼합에 대한 새 독립 자료도 필요하다.
