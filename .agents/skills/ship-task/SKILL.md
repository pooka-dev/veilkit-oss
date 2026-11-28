---
name: ship-task
description: 열린 작업의 검증과 독립 리뷰를 확인하고 결과를 현행 사양과 ADR에 통합한다.
---

# Ship Task

1. [작업 규칙](../../../.claude/rules/agent-work.md)을 확인한다. 현재 작업에 해당하는 검사를 실행한다. 로컬 작업 파일이 있으면 체크포인트를 갱신한다.
2. 사용자에게 보장하는 최종 동작과 예외를 [현행 사양](../../../.claude/rules/current-spec.md)에 반영한다. 유지할 결정과 결정 근거를 [ADR](../../../.claude/rules/adr.md)에 남긴다. 검증 결과는 해당 사양, ADR, 재현 가능한 측정 문서 또는 승인 범위의 PR에 연결한다.
3. 새 컨텍스트의 리뷰어에게 [리뷰 규칙](../../../.claude/rules/adversarial-review.md)에 따라 최종 사양과 ADR을 포함한 diff 본문 또는 읽을 수 있는 패치 파일, 신규 파일 경로, 변경 범위와 완료 조건을 전달한다. 차단 항목을 해결하고 영향받은 결과를 다시 검증한다. 열린 체크포인트나 검토가 남으면 같은 작업 파일을 유지한다.
4. 로컬 작업 파일이 있으면 `## Acceptance`와 근거를 확인하고 `sh agent-work/checkpoint.sh --ready <task-file>`을 실행한다. 영구 문서와 링크를 확인한 뒤 열린 작업 표에서 항목을 빼고 작업 파일을 삭제한다. 커밋·푸시·PR은 [승인 범위](../../../.claude/rules/commit-pr.md)를 따른다.
