# KDPII 외부 기준선

VeilKit의 한국어 대화 개인정보 탐지를 공개 고정 데이터에서 측정한다. 초안 개발은 dev만 사용하고 test는 후보를 동결한 뒤 측정한다. 33개 원본 라벨 중 VeilKit 종류와 의미가 대응하지 않는 항목은 N/A와 분모를 보고한다.

## 재현

저장소 루트에서 VeilKit을 설치한 Python으로 평가기를 실행한다.

```sh
python benchmarks/datasets/fetch.py fetch kdpii
python benchmarks/kdpii/evaluate.py --profile default --split all --json-out /tmp/kdpii-all.json
python benchmarks/kdpii/evaluate.py --profile default --split dev --json-out /tmp/kdpii-dev.json
python benchmarks/kdpii/evaluate.py --profile default --split test --json-out /tmp/kdpii-test.json
python -m unittest discover -s benchmarks/kdpii
```

다른 저장 경로에서는 `VEILKIT_BENCH_DATA` 또는 `--input`을 지정한다. 평가기는 레지스트리의 파일 크기와 SHA-256을 대조한다. `--profile kr`은 `regions=("KR",)`을 지정하고 `korean-prose`는 그 정책에 한국어 등록형 인명·주소·기관 후보를 추가한다. `ko-pii`가 설치돼 있으면 버전이 표시된 비교 행을 추가한다. 비교에는 `Anonymizer(strategy="redact")`의 실제 차단(BLOCK) 탐지를 쓴다. VeilKit만 비교하려면 `--without-ko-pii`를 붙인다.

## 채점

- 각 문장 ID의 마지막 마침표 앞부분이 대화 ID다. SHA-256의 정수 값을 5로 나눈 나머지가 0이면 dev다. 같은 대화의 모든 문장이 같은 분할에 남는다.
- 정확 일치는 같은 종류의 양쪽 경계가 모두 일치하는 경우다. 계좌와 카드의 핵심 일치는 정답과 탐지 구간에서 가장 많은 ASCII 숫자를 포함한 연속 번호 구간의 경계를 비교한다. 하이픈과 공백을 보존하며 다른 유형의 핵심 일치는 정확 일치와 같다.
- 겹침은 동일 종류의 구간이 한 글자 이상 겹치는 경우다. 세 지표 모두 문장 내부에서 각 탐지와 정답을 한 번만 짝짓는다. JSON의 `any_kind_overlap`은 기존 탐색 값과 대조하기 위한 진단으로 종류를 구분하지 않는다.
- 라벨별 구간 재현율과 Wilson 95% 구간을 보고한다. JSON은 라벨별 문장 분모와 한 건 이상 맞힌 문장 수도 기록한다. 오탐 지표는 PNE 주석이 비어 있는 문장 1,000개당 탐지 건수다. 주석 누락 여부를 독립 검토한 전수 오탐률과는 다르다.
- 구간 원문과 오프셋이 일치하지 않는 6건은 제외한다. 평가기와 보고서는 집계만 출력한다.

## 기준선

`develop`의 `41b0adc`, VeilKit 0.1.0, 기본 정책. 전체 4,981대화·53,778문장 중 dev는 959대화·10,336문장, test는 4,022대화·43,442문장이다.

| 라벨 | 전체 구간 | 정확 일치 | 핵심 일치 | 동일 종류 겹침 | 종류 무관 겹침 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 계좌 | 804 | 0.25% | 28.86% | 28.86% | 28.86% |
| 카드 | 805 | 5.59% | 11.30% | 11.30% | 12.80% |
| 여권 | 200 | 22.00% | 22.00% | 22.00% | 22.00% |
| 휴대폰 | 608 | 100.00% | 100.00% | 100.00% | 100.00% |
| 유선전화 | 713 | 93.55% | 93.55% | 93.55% | 93.55% |
| 이메일 | 618 | 99.68% | 99.68% | 100.00% | 100.00% |

탐색 기록의 카드 겹침 12.8%는 종류 무관 진단에 해당한다. dev 정확 일치 기준선은 계좌 0/150, 카드 8/134다. test 기준선은 계좌 2/654, 카드 37/671이다. 전체의 미주석 문장 34,741개에서 기본 정책의 탐지는 0건이었다.

## 데이터 출처

KDPII DATASET REVISED는 Yonsei University HamSaeM Kim's Lab과 TSCIENTIFIC Co.,Ltd 등이 공개했다. Zenodo 16759166, CC BY 4.0. 코퍼스에는 유해 대화가 포함될 수 있다. 재현에는 원본 데이터만 사용하고 원문과 구간 정보는 저장소에 기록하지 않는다. [Zenodo 데이터](https://doi.org/10.5281/zenodo.16759166) · [데이터셋 출처 안내](../datasets/README.ko.md)
