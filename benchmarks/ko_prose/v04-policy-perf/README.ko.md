# 0.4 정책 탐지 성능 재측정

0.4 릴리스 후보 작업 트리와 `v0.3.0` 패키지를 `benchmarks/ko_prose/benchmark.py`의 네 프로필(`default`, `kr`, `us`, `multi`)로 번갈아 4회 비교한 원시 결과다. 결과 표와 해석은 [PERFORMANCE](../../../PERFORMANCE.md#policy-detection-pre-scans)에 있다.

| 파일 | 내용 |
| --- | --- |
| `results.json` | `runs`(유효 실행 32개), `excluded`(종료 부하 기준을 넘어 다시 잰 시도), `load`(시도별 시작·종료 UTC와 `uptime`), `tree`(HEAD, 임시 인덱스로 만든 작업 트리 해시, 탐지 파일·`benchmark.py` blob 해시, `packages/veilkit/src/veilkit` 하위 트리 해시, 측정 뒤 바뀐 파일), `first_attempt_end_gate_2_0`(종료 기준 2.0으로 시작했다가 멈춘 첫 시도) |
| `results.json` `supplement_us` | 본 측정 약 12분 뒤 `detect()`가 호출하지 않는 모듈만 바뀐 트리에서 US 프로필만 같은 기준으로 4회 더 잰 보충 결과. 실행 명령은 `command`, 트리는 `tree`에 있다. `aggregate.py --supplement-us`로 요약한다. |
| `run.sh` | 측정 스크립트. 저장소 루트에서 `V030=<v0.3.0 worktree> OUT=<빈 디렉터리> sh benchmarks/ko_prose/v04-policy-perf/run.sh` |
| `aggregate.py` | 회차별 p95 비율과 PERFORMANCE 표 행을 출력하고, 각 실행이 측정한 API(`DetectionPolicy` 또는 `Policy`)를 확인한다. `.venv/bin/python benchmarks/ko_prose/v04-policy-perf/aggregate.py` |

## 측정 조건

- 2026-12-11 18:57–19:30 UTC, macOS arm64(Apple M2 Pro), CPython 3.12.7.
- 회차 1·3은 0.3.0 → 0.4, 회차 2·4는 0.4 → 0.3.0 순서로 프로필마다 별도 프로세스를 띄웠다.
- 각 프로세스 시작 전 1분 load가 2.0 이하가 될 때까지 5초마다 기다렸다. 한 회차의 두 프로세스 중 하나라도 종료 때 1분 load가 2.5를 넘으면 그 회차를 `excluded`에 남기고 같은 순서로 다시 쟀다. 벤치마크가 한 코어를 쓰며 연달아 돌아 자체로 1분 load를 약 1 올리므로, 종료 기준 2.0으로 시작한 첫 시도는 약 23분(18:32–18:56 UTC) 동안 기록한 15쌍 중 14쌍이 제외되어 멈췄다.
- 커밋이 승인되지 않은 상태라 깨끗한 커밋 대신 커밋하지 않은 작업 트리를 쟀다. `tree`의 패키지 하위 트리 해시와 blob 해시로 측정한 코드를 확인한다. 측정 뒤에는 `detect()`가 호출하지 않는 `_review_plan.py`, `llm/_conversation.py`, `llm/_requests.py`만 바뀌었다.
