# 한국어 자유문 후보 평가

> 0.4부터 이 기록이 실행한 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match` 등)을 쓴다. 기록 당시의 커밋·wheel로 재현할 때는 절의 안내와 기록에 적힌 고정 커밋·tar 절차를 먼저 따르고, 그런 안내나 절차가 없으면 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

이 디렉터리의 문서가 인용한 커밋 중 병합 전에 작성자 정보를 바꾼 커밋은 [커밋 대응표](COMMIT-MAP.md)에서 현재 SHA를 확인한다.

`DetectionPolicy(korean_prose=True)`는 `KR`과 `ko`가 선택된 정책에 한국어 검토 후보를 추가한다. 라이브러리 라벨은 `NAME`·`ADDRESS`·`ORG`이며 E0 채점에서 `NAME`은 `PERSON`으로 집계한다. E0의 기관 항목은 미지원이다. 평가 기준 소스는 `2c1c5c5`고 후보는 `0314ddf`의 동작을 `ddea9ac`의 포맷 적용 후 재확인했다.

## 정확도

시드 `261130`의 E0 합성 코퍼스 2,304건을 사용했다. 튜닝 144건으로 후보를 확인하고, 홀드아웃 2,160건(양성 문서 1,920건, 음성 전용 240건)을 따로 채점했다. E0 기본·단일 지역 예측의 바이트 일치를 먼저 확인했다. 단일 지역 정책은 각 케이스의 지역을 주입한다. 다중 지역 정책은 모든 케이스에 `("KR", "US", "UK")`를 적용한다. Pooka의 현재 한 인자 호출에는 기본 정책이 적용된다.

### 자유문 exact TP / FP

| 언어 | 유형 | 정답 수 | E0 기본 | E0 단일 지역 → 후보 | 다중 지역 → 후보 |
| --- | --- | ---: | ---: | ---: | ---: |
| 한국어 | PERSON | 192 | 0 / 0 | 0 / 0 → **160 / 0** | 0 / 0 → **160 / 0** |
| 한국어 | ADDRESS | 192 | 0 / 0 | 0 / 0 → **192 / 0** | 0 / 0 → **192 / 0** |
| 한국어 | ORG | 192 | 0 / 0 | 0 / 0 → **192 / 0** | 0 / 0 → **192 / 0** |
| 영어 | PERSON | 384 | 0 / 0 | 0 / 0 → 0 / 0 | 0 / 0 → 0 / 0 |
| 영어 | ADDRESS | 384 | 0 / 0 | 0 / 0 → 0 / 0 | 0 / 0 → 0 / 0 |
| 영어 | ORG | 384 | 0 / 0 | 0 / 0 → 0 / 0 | 0 / 0 → 0 / 0 |
| 혼용 | PERSON | 642 | 0 / 0 | 0 / 0 → 42 / 0 | 0 / 0 → 126 / 0 |
| 혼용 | ADDRESS | 642 | 0 / 0 | 0 / 0 → 128 / 0 | 0 / 0 → 384 / 0 |
| 혼용 | ORG | 642 | 0 / 0 | 0 / 0 → 128 / 0 | 0 / 0 → 384 / 0 |

한국어 자유문의 exact precision·recall·F1은 PERSON에서 `1.000 / 0.833 / 0.909`, ADDRESS와 ORG는 `1.000 / 1.000 / 1.000`이었다. PERSON의 overlap recall은 `0.833`이고 미커버 구간은 32개다. ADDRESS와 ORG의 overlap recall은 각각 `1.000`, 미커버는 각각 0개다. 템플릿 계열을 재표집한 PERSON의 95% 구간은 precision `[1.000, 1.000]`, recall `[0.500, 1.000]`, F1 `[0.667, 1.000]`이었다. ADDRESS와 ORG의 세 구간은 모두 `[1.000, 1.000]`이었다. 이 구간은 합성 템플릿의 반복에 대한 민감도를 보여준다.

### 전체 홀드아웃 exact TP / FP

같은 코드에서 후보 옵션을 끄면 기본·단일 지역·다중 지역의 예측이 모두 before와 일치한다.

| 언어 | 유형 | 정답 수 | E0 단일 지역 → 후보 | 다중 지역 → 후보 |
| --- | --- | ---: | ---: | ---: |
| 한국어 | PERSON | 320 | 64 / 0 → 224 / 0 | 64 / 0 → 224 / 0 |
| 한국어 | ADDRESS | 320 | 64 / 0 → 320 / 0 | 64 / 0 → 320 / 0 |
| 한국어 | ORG | 320 | 0 / 0 → 320 / 0 | 0 / 0 → 320 / 0 |
| 한국어 | EMAIL · PHONE · ACCOUNT · RRN | 각각 320 | 각각 320 / 0 → 320 / 0 | 각각 320 / 0 → 320 / 0 |
| 영어 | PERSON · ADDRESS | 각각 640 | 각각 128 / 0 → 128 / 0 | 각각 128 / 0 → 128 / 0 |
| 영어 | ORG | 640 | 0 / 0 → 0 / 0 | 0 / 0 → 0 / 0 |
| 영어 | EMAIL · PHONE | 각각 640 | 각각 640 / 0 → 640 / 0 | 각각 640 / 0 → 640 / 0 |
| 영어 | US_SSN · UK_NINO | 각각 320 | 각각 320 / 0 → 320 / 0 | 각각 320 / 0 → 320 / 0 |
| 영어 | IBAN | 320 | 320 / 4 → 320 / 4 | 320 / 4 → 320 / 4 |
| 혼용 | PERSON | 960 | 159 / 0 → 201 / 0 | 159 / 0 → 285 / 0 |
| 혼용 | ADDRESS | 960 | 159 / 0 → 287 / 0 | 159 / 0 → 543 / 0 |
| 혼용 | ORG | 960 | 0 / 0 → 160 / 0 | 0 / 0 → 480 / 0 |
| 혼용 | EMAIL · PHONE | 각각 960 | 각각 960 / 0 → 960 / 0 | 각각 960 / 0 → 960 / 0 |
| 혼용 | ACCOUNT · RRN · US_SSN · UK_NINO | 각각 320 | 각각 320 / 0 → 320 / 0 | 각각 320 / 0 → 320 / 0 |
| 혼용 | IBAN | 320 | 320 / 4 → 320 / 4 | 320 / 4 → 320 / 4 |

두 후보에서 새 오탐·회귀 미탐·혼동 음성 적중은 각각 0건이다. 지역 정책의 전 종류 혼동 음성 적중은 80/14,400건을 유지했다. 두 후보 모두 2,160/2,160건을 완료했고 오프셋·실행 오류는 0건이었다. E0 매핑 밖의 `CARD` 72건과 `POSTCODE` 395건도 동일했다. 이전에 보관한 영어 POS 참고 실행은 1,800건에서 `PROPER_NOUN` 제안 32,663개를 냈다. 이 수는 인명·기관 TP에 포함하지 않았다.

| 케이스 ID | 관찰 |
| --- | --- |
| `26`, `27`, `29` | 한국어 회의록·계약·OCR 자유문에서 세 유형 모두 exact 증가 |
| `28`, `33` | 한국어 표에서 ADDRESS·ORG exact 증가 |
| `31`, `42`, `48` | 한국어 자유문 PERSON 미탐 예시 |
| `1179`, `1181`, `1565`, `1949` | 혼용 문서에서 범위 내 한글 후보 증가 |
| `835`, `944`, `1053`, `1054`, `1987`, `2096`, `2205`, `2206` | 기존 단일·다중 지역 IBAN FP |
| `792`, `795`, `796` | 기존 기본 정책의 ACCOUNT FP 예시 |

E0 밖의 별도 합성 음성 문장에서 다음 오탐을 재현했다. 보강 규칙의 적용은 검토 단계로 제한한다.

| 케이스 ID | 합성 문장 | 새 오탐 |
| --- | --- | --- |
| `PROBE-PERSON-01` | 신제품은 출고 전 확인했다. | `NAME` 신제품 |
| `PROBE-ORG-01` | 각 소규모연구소는 비영리 여부를 따로 표시한다. | `ORG` 소규모연구소 |
| `PROBE-ADDRESS-01` | 서울시 발표로 2026 수치가 정정됐다. | `ADDRESS` 서울시 발표로 2026 |

E0 양성 기관명은 한 종류의 연구소 접미사 계열을 공유한다. 실제 기관명·약어와 여러 단어 기관명, 다양한 인명과 주소 형식의 검토는 별도 문서 계열에 사람 라벨을 붙여 수행해야 한다. 사람 라벨의 독립 양성·음성 수가 자동 적용 기준에 이르지 않아 세 유형 모두 검토용이다.

독립 CP-04 합성 평가 120건에서는 exact recall이 PERSON 13.3%, ORG 23.3%, ADDRESS 28.6%였고 직함·일반 명사 오탐이 재현됐다. [CP-04 평가와 판정](cp04/README.ko.md)

## CPU 성능

Apple M2 Pro, macOS 26.5.2 arm64, CPython 3.12.7에서 네트워크를 OS 수준으로 차단했다. 기존 [성능 표](../../PERFORMANCE.md)와 같은 1 MiB 무일치·끝 이메일과 밀집 이메일 부하를 새 합성 문자열로 고정했다. 보관된 E0 밀집 부하와 바이트 수 및 일치 수(34,952건)가 같다. 보관 자료에는 원래 문자열이 없어 이번 전후 비교는 하니스에 포함된 동일 새 문자열로 수행했다. P95는 nearest rank다. 무일치·끝 이메일은 10회 예열 후 60회, 나머지는 2회 예열 후 20회 실행했다.

| 부하 | 기본 P95 ms (`2c1c5c5` → 후보 소스 기본) | 후보 소스 다중 지역 P95 ms (옵션 끔 → 켬) | 옵션 켬 변화 |
| --- | ---: | ---: | ---: |
| 1 MiB 무일치 | 5.32 → 5.28 | 206.09 → 201.74 | −2.1% |
| 1 MiB 끝 이메일 | 5.35 → 5.25 | 204.88 → 205.27 | +0.2% |
| 1 MiB 밀집 이메일 | 323.06 → 324.09 | 582.09 → 580.49 | −0.3% |
| 한국어 10,000자 | 2.80 → 2.78 | 5.84 → 7.88 | +34.8% |

1 MiB 부하에서 기본 경로 최대 증가는 0.32%, 다중 지역에서 후보를 켤 때 최대 증가는 0.19%였다. 후보를 켠 다중 지역 프로세스 피크 RSS는 56.3 MiB(옵션 끔 56.8 MiB)였다. 한국어 10,000자 후보 호출은 첫 요청 10.83 ms, warm P50/P95 7.58/7.88 ms였고 후보 612개를 반환했다. 같은 호스트의 샘플 변동과 분리하기 위해 옵션 켜기/끄기 비교에는 동일 후보 소스의 연속 실행을 사용했다. 고정 부하별 시작 시간·분위수·해시·RSS는 하니스 JSON에 있다.

## 검토 API와 배포 범위

- 원문 Python `str`을 그대로 자른 반개구간을 반환한다. `mode="pii"`에서는 기존 토큰을 사이에 두고 양옆을 분석한다. 주입 탐지기가 기존 토큰 경계를 넘으면 오류를 반환하며 `mode="all"`은 탐지기를 호출하지 않는다. 일반 수치·날짜, 결합 문자·이모지, UTF-16 강조와 key/length 복원은 `test_korean_prose.py`에서 확인했다.
- 011 커밋 `f735f8f`의 소스(`review.py` SHA-256 `d779b0294a89eb7c9a28cacac322412c43829be85d2308ad735f1dcb4fcad96e`)를 임시 디렉터리에 결합해 합성 스모크와 011 테스트 5개를 통과했다. 프로필을 `analyze_text`의 `policy`로 전달하고 `policy_version`을 프로필 설정 변경 시 갱신한다. 내장 규칙 `builtin`, 호출자가 전달한 검출 `custom`, 수동 추가 `manual`의 기여 출처가 보존된다. 같은 옵션의 `detect`와 검토 결과 범위가 같았고, 기존 토큰이 있는 입력에서 4개 후보 분석, 1개 유지, 1개 수동 추가, 최종 5개 위치 및 정확 복원을 key/length 각각 확인했다. 013 통합 wheel에서 이 스모크를 다시 실행한다.
- 네트워크 차단 전체 Python 테스트에서 10,195건을 실행했다(선택 기능·모델 36건 스킵). 무의존 로컬 wheel 설치에서 core 25개와 후보 7개 테스트가 통과했다. 모델 및 새 의존성은 없다.
- 013의 고정 wheel과 Pooka 제품 평가는 별도다. Pooka `detect_pii(text)` 한 인자 대체 호출은 기존 결과를 반환하므로 008은 기본 pin 효과와 후보 정책 연동 효과를 따로 검증한다. 005와 동일한 CPU NER·정책·발신 입력, 제품 부하, 실제 Mac/Windows 번들 검증이 남아 있다.

## 재현

> 0.4부터 이 디렉터리의 스크립트는 새 공개 이름(`Policy`, `Match`, `BUILTIN_KINDS`)을 쓴다. 0.4 이전 소스나 wheel을 대상으로 한 아래 명령은 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트로 실행한다.

E0 평가기와 합성 JSONL의 경로를 `veilkit_e0_evaluator`, `veilkit_e0_corpus`로 지정한다. 하니스가 각각의 SHA-256을 대조한다. `--compare` 결과에는 케이스 ID별 새 TP, 사라진 TP, 새 FP, 사라진 FP, 혼동 음성 변화가 들어간다. 평가기는 유형·언어·지역·표식·슬라이스별 TP/FP/FN, 정밀도·재현율·F1, 겹침·미커버·음성 분모, 템플릿 계열 bootstrap 구간, 도구 상태와 성능을 별도 JSON에 쓴다.

```sh
uv sync --locked --offline --package veilkit --all-extras
mkdir -p "$PWD/experiments"
e1_output="$(mktemp -d "$PWD/experiments/e1-ko-prose.XXXXXX")"
mkdir -p "$e1_output/base-source" "$e1_output/before" "$e1_output/after" "$e1_output/input"
e1_evaluator="$e1_output/input/detection-baseline.py"
e1_corpus="$e1_output/input/corpus.jsonl"
cp "${veilkit_e0_evaluator:?Set the E0 evaluator path}" "$e1_evaluator"
cp "${veilkit_e0_corpus:?Set the E0 corpus.jsonl path}" "$e1_corpus"
chmod a-w "$e1_evaluator" "$e1_corpus"
git archive 2c1c5c5 packages/veilkit/src | tar -xf - -C "$e1_output/base-source"

e1_python() {
  /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' .venv/bin/python "$@"
}
for e1_profile in default region multi; do
  PYTHONPATH="$e1_output/base-source/packages/veilkit/src" e1_python benchmarks/ko_prose/evaluate.py \
    --e0 "$e1_evaluator" --corpus "$e1_corpus" --output "$e1_output/before" --profile "$e1_profile"
done
e1_python benchmarks/ko_prose/evaluate.py \
  --e0 "$e1_evaluator" --corpus "$e1_corpus" --output "$e1_output/after" --profile ko-prose-region \
  --compare "$e1_output/before/veilkit-predictions.jsonl"
e1_python benchmarks/ko_prose/evaluate.py \
  --e0 "$e1_evaluator" --corpus "$e1_corpus" --output "$e1_output/after" --profile ko-prose-multi \
  --compare "$e1_output/before/veilkit-multi-predictions.jsonl"
PYTHONPATH="$e1_output/base-source/packages/veilkit/src" e1_python benchmarks/ko_prose/benchmark.py --profile default
for e1_profile in default multi ko-prose-multi; do
  e1_python benchmarks/ko_prose/benchmark.py --profile "$e1_profile"
done
e1_python -m unittest discover -s packages/veilkit/tests
```

튜닝을 재현할 때는 `--split tuning`을 추가하고 다른 출력 디렉터리를 사용한다. POS 참고 실행은 이미 오프라인 설치된 모델로 `--profile pos`에서 재현할 수 있다.

010과 011이 들어간 설치본에서는 같은 Python으로 `benchmarks/ko_prose/review_smoke.py`를 실행한다.
