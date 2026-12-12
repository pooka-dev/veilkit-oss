# 한국어 자유문 일반화 비교

> 0.4부터 이 기록이 실행한 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match` 등)을 쓴다. 기록 당시의 커밋·wheel로 재현할 때는 절의 안내와 기록에 적힌 고정 커밋·tar 절차를 먼저 따르고, 그런 안내나 절차가 없으면 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

015의 최초 A/B/C 비교에서 자동 적용 기준을 충족한 유형은 0/3이었다. PERSON·ORG·ADDRESS 모두 **수동 검토 필요**다. B는 015에서 A보다 exact TP가 165개 많았고, 공개 코드 36/108와 직함 22/108에도 적중했다. C는 015의 exact·공개 적중에서 B와 같았다. 010의 기본 off 및 검토 범위를 유지하고, 선택 extra·오프라인 번들 도입을 보류하는 안을 제안한다. [개선 규칙 개발 결과](REFINED.ko.md) · [사양 초안](SPEC-DRAFT.ko.md) · [ADR 초안](ADR-DRAFT.ko.md)

## 비교 조건

- `2494053`의 VeilKit에서 A는 기존 opt-in 규칙이다. B는 Pooka 고정 CPU NER의 `PER`/`ORG`/`ADDR`만 `Detector`로 연결한다. C는 B 우선에 비겹침 A 추가, 시작이 같은 주소의 끝 경계 확장만 허용한다. B/C 모두 해당 모델의 구조형 라벨은 사용하지 않고 기존 정책 탐지와 겹치는 모델 후보를 제외한다. A/B/C는 다중 지역 `KR, US, UK`와 `ko, en`이다. 기본·문서 지역 명시·다중 지역 옵션 끔도 별도 실행했다.
- 015 합성 데이터는 규칙과 모델 구현을 읽거나 실행하기 전에 `0a7b2d3`으로 고정했다. 최초 A/B/C 비교는 해당 결과로 후보를 튜닝하지 않았고, E0의 튜닝 144건을 점수에 포함하지 않았다. 사후 비교에서 NFKC와 공백을 정규화한 문서, 정답 세 유형의 값, 라벨 구간을 가린 문자열은 E0 전체 2,304건·CP-04 120건·Pooka 005 발췌 46건과 정확히 중복된 항목이 각각 0개였다. 문형의 의미나 모델의 학습 데이터와의 중복은 확인하지 못했다. 최초 비교가 끝난 뒤 015와 E0·CP-04는 후속 A′/C′의 개발용으로 사용했다. [분할·정답·상한](holdout/PROTOCOL.ko.md)
- 코퍼스 작성과 하니스 구현을 순차로 진행한 동일 담당자의 합성 비교다. 별도 평가 담당이 작성하고 구현자에게 정답을 숨긴 표본은 추가로 필요하다. 015의 반복 문형 때문에 점수와 구간을 운영 문서의 빈도나 정확도로 해석하기 어렵다.
- 정확도는 유형과 원문 구간이 모두 일치하는 TP/FP/FN이다. 괄호는 같은 유형이 겹친 FN의 수다. 부분 일치는 FP와 FN으로 각각 계산한다. 공개 값은 어느 유형이든 겹치는 한 글자부터 적중이다. [수치와 95% 구간](results.json)

## 세트별 정확도

E0는 홀드아웃 2,160건 중 KR·한국어 비정형 구간을 표시한다. CP-04와 015는 각 전체 세트다. 기본 호출·지역 명시·다중 지역 옵션 끔의 아래 세 유형은 exact TP와 FP 모두 0이고, FN은 각 분모와 같다.

| 세트 | 경로 | PERSON TP/FP/FN (부분) | ORG TP/FP/FN (부분) | ADDRESS TP/FP/FN (부분) |
| --- | --- | ---: | ---: | ---: |
| E0 | A 규칙 | 160/0/32 (0) | 192/0/0 (0) | 192/0/0 (0) |
| E0 | B NER | 160/421/32 (31) | 27/170/165 (165) | 191/38/1 (1) |
| E0 | C 혼합 | 160/421/32 (31) | 27/170/165 (165) | 191/38/1 (1) |
| CP-04 | A 규칙 | 4/1/26 (0) | 7/2/23 (0) | 8/5/20 (5) |
| CP-04 | B NER | 27/9/3 (1) | 18/7/12 (2) | 16/16/12 (10) |
| CP-04 | C 혼합 | 27/9/3 (1) | 18/8/12 (2) | 16/16/12 (10) |
| 015 | A 규칙 | 0/0/108 (0) | 0/0/108 (0) | 6/34/102 (30) |
| 015 | B NER | 65/46/43 (9) | 33/35/75 (24) | 73/85/35 (34) |
| 015 | C 혼합 | 65/46/43 (9) | 33/35/75 (24) | 73/85/35 (34) |

| 015 | 목표 precision·F1 ≥85% | A precision/recall/F1 | B·C precision/recall/F1 |
| --- | --- | ---: | ---: |
| PERSON | **수동 검토 필요** | —/0.0/0.0% | 58.6/60.2/59.4% |
| ORG | **수동 검토 필요** | —/0.0/0.0% | 48.5/30.6/37.5% |
| ADDRESS | **수동 검토 필요** | 15.0/5.6/8.1% | 46.2/67.6/54.9% |

E0의 KR·한국어 EMAIL, PHONE, ACCOUNT, RRN은 지역 명시·다중 지역 off·A/B/C에서 각각 `320/0/0`으로 보존됐다. 기존 기본 호출은 EMAIL·PHONE 각각 `256/0/64`, ACCOUNT·RRN 각각 `320/0/0`이었다. 위치 검사에서 모든 후보의 원문 Python 반개구간·정렬·비겹침 및 UTF-16 슬라이스 교차 확인을 통과했다. 세 세트에서 A/B/C 각 2,550건을 처리했고 실행·위치 오류는 0이었다.

E0 전체 영어에서 A 대비 B/C의 PERSON TP는 128→185, FP는 0→672였다. 혼용 PERSON은 TP 285→599, FP 0→1,456, ORG는 TP 480→45, FP 0→439였다. 혼용 ADDRESS는 `543/0/417`이 동일했다. 영어·혼용 개선도 별도 문서로 검증해야 한다. 문서 계열·언어·지역·표식 분모와 사례별 예측 위치는 재현 시 생성되는 JSON에 있다.

## 공개 대조군

| 세트 | 대조군 | A | B | C |
| --- | --- | ---: | ---: | ---: |
| E0 | 전체 혼동 음성 | 80/14,400 | 233/14,400 | 233/14,400 |
| CP-04 | 공개 직함 | 1/13 | 3/13 | 3/13 |
| CP-04 | 일반 명사 | 2/8 | 4/8 | 5/8 |
| CP-04 | 공개 코드 | 0/15 | 0/15 | 0/15 |
| CP-04 | 공개 지명·주소 | 0/16 | 2/16 | 2/16 |
| CP-04 | 비인명 고유명사 | 0/4 | 3/4 | 3/4 |
| 015 | 공개 직함 (≤2%) | 0/108 | **22/108** | **22/108** |
| 015 | 일반 명사 (≤2%) | 0/108 | 0/108 | 0/108 |
| 015 | 공개 코드 (0건) | **4/108** | **36/108** | **36/108** |
| 015 | 공개 장소 | 0/108 | 0/108 | 0/108 |

015에서 A의 공개 코드 적중은 `channel-banner-01/12`와 `threshold-note-01/12`다. B/C는 두 계열 및 `inventory-help`의 각 12개 공개 코드를 모두 적중했다. A/B/C의 015 공개 코드 적중률은 3.7% / 33.3% / 33.3%다. 95% Wilson 구간은 A 1.4–9.1%, B/C 25.2–42.7%다. 공개 음성은 문형별로 값의 형식이 고정됐고 양성 문서와 별도로 등장했다. 일반 명사·공개 장소의 0/108은 해당 고정 예시의 관측값이다. 보호 값과 공개 주소가 섞이는 문맥이나 다른 값 형식에서의 과탐률은 이 세트로 추정할 수 없다. 95% 부트스트랩은 문형 군집을 재표본화한다. 공개 구간의 Wilson 수치는 각 구간을 독립으로 놓았을 때의 참고값이다.

Pooka 005 앱의 실제 한국어 발신은 동일 계열 NER을 포함해 인명 3/3·기관 2/2·주소 2/2를 모두 가렸고 해당 한국어 공개 코드 두 건에 과탐이 있었다. 015는 호출자 `Detector` 실험으로 다른 병합 경로를 사용한다. 앱의 형태별 잔존·미승인 외부 수신·동의 확인, Pooka 008의 공개 대조군 신규 과탐 0건은 이 실험으로 판단하지 않는다.

## CPU 지연과 메모리

Apple M2 Pro, macOS 26.5.2 arm64, CPython 3.12.7에서 네트워크를 차단했다. 기존 한국어 성능 합성 문자열을 10,000자 및 UTF-8 1 MiB로 반복했다. 각 행은 새 프로세스에서 초기화, 첫 탐지, 예열, warm 측정 순으로 실행했다. 초기화는 프로세스 시작 및 VeilKit 모듈 import 이후부터 모델·정책 준비까지다. 10,000자는 예열 2회·warm 20회, 1 MiB는 예열 1회·warm 5회다. nearest-rank P95는 5회 조건에서 최댓값이다. 공유 호스트에서 측정했고 C 장문 실행 중 시스템 절전 후 재개가 한 차례 있었다. 측정 배열은 [결과 JSON](results.json)에 보존했다.

| 입력 | 경로 | 초기화 ms | 첫 탐지 ms | warm P50 / P95 ms | 피크 RSS MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 10,000자 | off | 0.03 | 5.98 | 5.95 / 6.01 | 28.8 |
| 10,000자 | A | 0.02 | 11.29 | 7.76 / 7.92 | 28.4 |
| 10,000자 | B | 163.85 | 881.36 | 881.43 / 891.08 | 167.9 |
| 10,000자 | C | 195.71 | 922.08 | 872.17 / 915.02 | 169.7 |
| 1 MiB | off | 0.02 | 253.08 | 260.53 / 269.13 | 29.1 |
| 1 MiB | A | 0.02 | 345.32 | 346.18 / 347.56 | 43.2 |
| 1 MiB | B | 256.68 | 36,419.15 | 38,198.24 / 38,715.74 | 380.2 |
| 1 MiB | C | 159.70 | 38,820.88 | 38,502.18 / 41,271.21 | 458.4 |

10,000자 warm P95 3초와 피크 RSS 1.5 GiB 기준은 세 경로 모두 충족했다. A의 1 MiB 한국어 P95는 off 대비 +29.1%여서 증가 상한 20%를 넘었다. 같은 프로세스에서 호출 순서를 매 쌍 바꾼 재측정은 한국어 20쌍에서 `262.54 → 354.79 ms`(+35.1%)였다. 같은 방식의 1 MiB ASCII 무일치·끝 이메일·밀집 이메일에서는 각각 `+2.17%`, `+0.03%`, `−0.61%`였다. C의 1 MiB 측정은 41초였으며 10,000자 결과만으로 장문 지연이나 Pooka의 앱 필수 검사 1.5초를 판정할 수 없다.

## 로컬 모델과 배포 조사

- Pooka macOS arm64 qualification 앱의 `Contents/Resources/runtime/korean-ner`를 읽기 전용으로 사용했다. 리비전 `1e75c01e707232401883cf364151bbe2e560c708`, 매니페스트 SHA-256 `61b55b92854ab1742bb3770ba47caf073ec20db1e2177020d09e9c809544a2c0`을 확인했다. 다섯 파일 총 `15,512,081 B` 중 INT8 가중치는 `14,684,670 B`, 토크나이저는 `814,948 B`다. 고정된 바이트 수와 SHA-256은 [로더](candidates.py)와 [결과](results.json)에 기록했다. 가중치와 런타임은 내려받지 않았다.
- 고정본의 모델 카드는 INT8 산출물을 포함한 가중치의 Apache-2.0 및 두 학습 데이터의 CC BY 4.0을 표시한다. 베이스는 `monologg/koelectra-small-v3-discriminator`이고 원 프로젝트 저장소에는 Apache-2.0 고지가 있다. 토크나이저 어휘의 개별 고지, 베이스 체크포인트와 양자화 산출물 전체의 최종 재배포 조건은 배포 후보에 대해 확인해야 한다. [모델 카드](https://huggingface.co/atonlee/koelectra-ko-pii-ner) · [KoELECTRA 라이선스](https://github.com/monologg/KoELECTRA/blob/master/LICENSE) · [BC Card 데이터 카드](https://huggingface.co/datasets/BCCard/privacy-filter-openpii-masking) · [townboy 데이터 카드](https://huggingface.co/datasets/townboy/korean-pii-dataset)
- 번들에 설치된 ONNX Runtime 1.32.0은 MIT, Tokenizers 0.23.3은 Apache-2.0 고지다. NumPy 2.5.5는 BSD-3-Clause이고 macOS 번들 메타데이터에 0BSD·MIT·Zlib·CC0-1.0 구성요소도 명시돼 있다. 설치 디렉터리와 메타데이터 합계는 각각 `83,324,822 B`, `10,051,510 B`, `22,860,851 B`였다. 이 크기는 의존성 전체나 압축 wheel 다운로드 크기를 포함하지 않는다. macOS arm64 외 플랫폼 및 최종 배포물의 의존성·SBOM·고지는 미검증이다.
- 이미 설치된 CPU 런타임에서 네트워크 시스템 호출을 막고 실행했다. ONNX는 한 intra-op 스레드와 한 inter-op 스레드로 실행했다. 256 토큰, 32 토큰 겹침을 사용하며 겹침에서 각 토큰에 문맥이 더 넓은 창을 선택한다. BIO와 WordPiece를 원문 오프셋에서 연결한다. 다중 창의 오프셋은 잘림 없는 토크나이저 결과와 일치했다. 모델 파일 누락·해시 변조는 오류를 반환했다. 신규 배포 경로의 사전 번들 또는 수동 설치는 미검증이다.

## 검토와 호환성

- `2494053`의 Python 전체 테스트 10,195건 실행, 선택 기능 36건 스킵. 오프라인에서 빌드한 로컬 wheel을 `--no-deps`로 설치해 core 테스트 25건 및 A 스모크를 통과했다. 이 wheel은 013 인계 후보와 별도다.
- 011의 `f735f8faa8cafe180fb0cf91ada85b1d0660f5c6`와 `8f2c1e9e27ab4da711ce246af7a2b558f16c23b7` 중 최종 커밋에서 리뷰 관련 세 소스 파일과 테스트 한 파일을 읽어 임시로 합쳤다. 011 테스트 8건, 기존 검토 스모크, A/B/C의 원문 범위·출처·기존 토큰 및 key/length 복원이 통과했다. 이 결과는 임시 소스 조합의 비교 기록이다. 017 구형 pickle과 013의 macOS·Windows 설치 wheel은 각 작업에서 검증한다.

## 재현

> 0.4부터 이 디렉터리의 스크립트는 새 공개 이름(`Policy`, `Match`)을 쓴다. 0.4 이전 소스나 wheel을 대상으로 한 아래 명령은 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트로 실행한다.

저장소 루트에서 실행한다. 로컬 E0와 Pooka runtime 경로를 지정한다. 새 하니스는 E0·CP-04·015 코퍼스의 해시를 대조한다. E0·CP-04의 A 수치는 기존 하니스에서도 확인했다.

```sh
uv sync --locked --offline --python 3.12 --package veilkit --all-extras
out="$PWD/experiments/generalization"
pooka_runtime="${pooka_runtime:?Set the pinned Pooka CPU runtime path}"
mkdir -p "$out/input" "$out/score" "$out/e0-reference"
cp "${veilkit_e0_corpus:?Set the E0 corpus.jsonl path}" "$out/input/corpus.jsonl"
cp "${veilkit_e0_evaluator:?Set the E0 evaluator path}" "$out/input/detection-baseline.py"
chmod a-w "$out/input/corpus.jsonl" "$out/input/detection-baseline.py"
core_python() {
  /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' .venv/bin/python -B "$@"
}
ner_python() {
  PYTHONPATH="$PWD/packages/veilkit/src:$pooka_runtime/python/lib/python3.12/site-packages" core_python "$@"
}
.venv/bin/python benchmarks/ko_prose/generalization/holdout/build.py --check
core_python benchmarks/ko_prose/evaluate.py --profile ko-prose-multi \
  --e0 "$out/input/detection-baseline.py" --corpus "$out/input/corpus.jsonl" --output "$out/e0-reference"
core_python benchmarks/ko_prose/cp04/evaluate.py > "$out/e0-reference/cp04.json"
for profile in default region off A B C; do
  ner_python -m benchmarks.ko_prose.generalization.compare --profile "$profile" \
    --e0-corpus "$out/input/corpus.jsonl" --bundle "$pooka_runtime/korean-ner" --output "$out/score"
done
ner_python -m benchmarks.ko_prose.generalization.smoke --bundle "$pooka_runtime/korean-ner"
for profile in off A B C; do
  for workload in korean_1mib korean_10000_chars; do
    ner_python -m benchmarks.ko_prose.generalization.latency --profile "$profile" --workload "$workload" \
      --bundle "$pooka_runtime/korean-ner" > "$out/$profile-$workload.json"
  done
done
```

각 `*-summary.json`은 계열·언어·지역·표식별 분모를, `*-cases.jsonl`은 부분 일치 및 공개 과탐의 사례 ID와 원문 범위를 제공한다. 011을 재현할 때는 `git archive 2494053 packages/veilkit/src`를 임시 디렉터리에 푼 뒤 `git archive 8f2c1e9 packages/veilkit/src/veilkit/{__init__,masking,review}.py packages/veilkit/tests/test_text_review.py`를 같은 디렉터리에 풀어 `PYTHONPATH`의 VeilKit 경로로 지정한다. 그 상태에서 `smoke --review` 및 `review_smoke.py`, 011 테스트를 실행한다.
