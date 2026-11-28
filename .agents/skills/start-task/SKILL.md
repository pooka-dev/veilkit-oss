---
name: start-task
description: 열린 작업을 등록하거나 같은 기록에서 이어가고 체크포인트를 확인한다.
---

# Start Task

1. [작업 규칙](../../../.claude/rules/agent-work.md)을 읽고 현재 저장소 변경과 열린 작업을 확인한다.
2. 로컬 `agent-work/`가 있으면 같은 목표의 파일과 ID를 재사용한다. 새 작업은 로컬 `agent-work/_templates/`의 양식으로 시작한다. 착수하면 같은 파일의 `status`와 해당하는 에픽 표를 `progress`로 갱신한다. 공개 체크아웃에서는 [README](../../../README.md)의 검증 절차를 기준으로 작업한다.
3. `## 재개 메모`, 실제 변경, 현행 사양, ADR과 기존 체크포인트를 대조한다. 달라진 조건에 해당하는 체크포인트를 다시 열고 `sh agent-work/checkpoint.sh <task-file>`로 확인한다. 부족한 단계부터 진행한다.
