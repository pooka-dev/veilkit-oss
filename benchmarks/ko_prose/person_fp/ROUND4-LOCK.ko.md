# 024 4차 후보 실행 LOCK

### v3 실행 선택

독립 리뷰와 관제 승인 후 **`RC2-OFF` → `B-public-r3-off` → `B-public-r3-weighted` → `B-public-r3-full` → `r4-public-body`**를 v3 한 회차에서 비교한다. 앞의 네 경로는 [기존 LOCK](LOCK.ko.md#3차-후보)의 wheel·tar를 사용한다. 관제와 독립 채점자가 v3 자료·규약·채점기·실행 상한을 공식 LOCK에 연결한다.

### 후보 목록과 실행 경로

[공통 정책](LOCK.ko.md#1차-참고-후보와-공통-정책), [NER 번들 및 설치 트리 해시](LOCK.ko.md#ner-번들과-런타임), [격리 실행](LOCK.ko.md#격리-실행과-시간-상한)을 승계한다.

| 후보 ID | 소스 전체 SHA | 실행 바이트 | 정책과 011에 제공할 후보 | 모델 | 실행 상한 |
| --- | --- | --- | --- | --- | --- |
| `r4-public-body` | `b027d6c88f7a90e78a557bea3755b47ebc37368a` | 024 4차 소스 tar | `Round4Candidate(bundle)`에 공통 정책 적용. `B-public-r3-full`의 비내장 후보에 공개 행정기관 위치 필터를 적용하고 `review_plan`으로 전달한다. | 고정 CPU NER | 공통 + NER |

`Round4Candidate`는 `benchmarks.ko_prose.generalization.round4_policy`에서 읽고 `benchmarks.ko_prose.person_fp.review.review_plan(candidate, text, policy_version=revision, token_mode=token_mode)`을 호출한다. `revision`에 공식 LOCK 정책 버전과 후보 ID를 담는다. 좌표는 `plan.candidates`의 Python 원문 반개구간이다. 초기화 30초·문서당 분석 5초, 좌표·토큰 오류 허용 0건을 적용한다. NER 검증 기준은 한국어 10,000자 warm P95 ≤3초, 피크 RSS ≤1.5 GiB다.

### 설치 파일과 아카이브 고정

| 실행 바이트 | SHA-256 | 생성·출처 |
| --- | --- | --- |
| 024 4차 소스 tar `candidate-r4.tar` | `3c84669aa7e2e7959d8938e87c8071d359e45ab438c24df97a68126e57feec0c` | Git 2.50.0에서 동결 커밋과 아래 경로 순서로 생성. |

```sh
source_sha=b027d6c88f7a90e78a557bea3755b47ebc37368a
p=benchmarks/ko_prose
git archive --format=tar "$source_sha" \
  packages/veilkit/src "$p/generalization/candidates.py" \
  "$p/generalization/improved_rules.py" "$p/generalization/fp_reduction.py" \
  "$p/generalization/ranked_prose.py" "$p/generalization/round3_policy.py" \
  "$p/generalization/round4_policy.py" "$p/person_fp/review.py" \
  "$p/address_start/verify_runtime.py" > candidate-r4.tar
shasum -a 256 candidate-r4.tar
```

`PYTHONPATH` 순서는 푼 tar의 `packages/veilkit/src`, tar 루트, 고정 NER 런타임의 `site-packages`다. 같은 검색 경로로 `verify_runtime.py`를 실행해 import 원점과 설치 트리 해시를 먼저 확인한다. 기존 LOCK의 `run_locked r4-public-body "$LOCK_R4_PYTHONPATH" v3`에 이 검색 경로를 바인딩한다.

### 공개 재점검 다이제스트

공개 보정 점검 82문서를 코퍼스 순으로 처리해 `[doc_id, [[start, end, kind, sources], ...]]`를 UTF-8 JSONL로 직렬화한 011 계획 SHA-256이다. 기존 계획 회귀는 [집계](round4-results.json)의 세트별 `plan_sha256`에 있다. tar를 분리한 환경에서 후보·VeilKit import 원점과 고정 설치 트리를 검증하고 82문서의 4차 계획 해시를 재현했다.

| 후보 | 공개 보정 점검 011 계획 SHA-256 |
| --- | --- |
| `B-public-r3-off` | `d89d93cea760b9bb5c58b5d328fe0a37c8952c6e3c88702849ecdcb679a8285b` |
| `B-public-r3-full` | `7798bceaf34712ce3097bafd6d9fb2541ed7aca2a20c6ac633e41889270c8be3` |
| `r4-public-body` | `1fc3be21dbf1f5d16f147ce4ef70c88683100d612a43fb91b73bf2b754bde39b` |

### 제외 후보와 근거

| 후보 | 제외 근거 |
| --- | --- |
| 기존 1~3차 제외 경로 | [기존 LOCK의 제외 기준](LOCK.ko.md#제외-후보와-근거)을 적용한다. |
| 튜닝의 초기 기관 문형 | 최종 정책 전 문형 범위를 확인한 진단 경로다. 독립 점검에는 최종 동결 경로 하나를 사용했다. |

### 사전 등록

1. **PERSON 재현율.** `r4-public-body`의 정확 인명 재현율은 `B-public-r3-off`와 유사할 것으로 예상한다. 독립 공개 점검의 정확 PERSON 정탐 집합은 기준과 같았다(204/225, paired 95% CI [0, 0]%p). 공식 v3에서는 절대 재현율 ≥80%와 문서당 전체 exact FP 중앙값 ≤2·P90 ≤5를 확인한다.
2. **PB.** 공개 행정기관 문형의 추가 적용으로 `B-public-r3-full`보다 PB 적중이 감소할 것으로 예상한다. 관측 폭은 v3의 기관 문형에 의존한다. 공개 점검에서는 기준 80/103, 3차 전체 72/103, 4차 38/103이다. 기관과 형태가 유사한 민간 조직의 정확 탐지도 함께 비교한다.
3. **공개 근거의 범위.** 독립 보정 자료의 점검은 7군집이고 작성자 한 명, 짧은 문서가 중심이다. 튜닝의 드문 성 비중은 68%, 점검은 24%다. 기존 공개·개발 세트 9종에서 4차 계획이 3차 전체 계획과 일치했다.
4. **성능.** 10,000자 실제 추론 warm P95 949.85 ms, 프로세스 피크 RSS 186.48 MiB다. 1 MiB에서 같은 NER 출력과 복원 후보를 양쪽에 재생했을 때 3차 전체 대비 4차의 warm P95는 +31.75%였다. 이 증분은 기존 규칙 경로의 +20% 예산을 넘으며, 019에서 이 NER 후보에 적용하는 10,000자 절대 상한은 충족했다. [4차 점검 및 성능 근거](ROUND4.ko.md)
