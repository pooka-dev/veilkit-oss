# Agent Work

로컬 `agent-work/`에는 대기 중이거나 진행 중인 작업만 둔다. 같은 목표의 작업이나 검토 수정은 같은 파일과 ID로 이어간다.

## 작업 파일

- 에픽은 `agent-work/YYMM-<slug>/`에 둔다. `README.md`의 표에는 열린 작업을 연결한다. 단발 작업은 `agent-work/misc/`에 둔다.
- `agent-work/_templates/task.md`에 따라 목표, 범위, `## Acceptance`, `## 체크포인트`를 작성한다. 파일명은 `YYMMDD_NNN_<slug>.md` 형식이며 `id`와 일치시킨다. 같은 날짜의 순번은 열린 작업과 기존 Git·ADR 참조를 확인해 중복을 피한다.
- `status`는 `pending` 또는 `progress`다. 시작하거나 검토 결과를 반영할 때 같은 경로에서 갱신한다.
- 사람의 계정이나 권한이 필요한 작업은 `agent-work/_templates/manual-task.md`를 `agent-work/manual-task/`에 복사하고 `owner`를 지정한다. 담당자가 수행 결과와 근거를 확인하면 같은 완료 조건과 출고 절차를 적용한다.

## 체크포인트

- `CP-01`처럼 고유한 순번으로 확인 가능한 결과를 적는다. 확인한 항목은 `[x]`로 표시하고 다음 줄에 `  - 근거: ...`로 실행 결과나 관련 경로를 적는다.
- 시작·재개 시, 체크포인트 변경 후, 인계 전에는 `sh agent-work/checkpoint.sh <task-file>`을 실행한다. 변경으로 근거가 달라진 항목은 다시 연다. 인계 시 다음 단계와 대기 사유를 `## 재개 메모`에 적는다.
- 검증 기록에는 자격 증명이나 실제 개인정보를 남기지 않는다.

## 출고

[ship-task](../../.agents/skills/ship-task/SKILL.md)를 적용한다. 사용자 계약은 [현행 사양](current-spec.md)에, 유지할 기술 결정과 변경 이유는 [ADR](adr.md)에 반영한다. 원시 측정과 재현 명령은 해당 검증 문서에 연결한다. 이 문서 변경도 [독립 리뷰](adversarial-review.md)의 범위에 포함한다.

완료 조건을 확인하고 `sh agent-work/checkpoint.sh --ready <task-file>`이 통과하면 열린 작업 표에서 행을 빼고 작업 파일을 삭제한다. 중단하는 작업은 장기적으로 유효한 결정을 ADR에 남긴 뒤 표의 행과 작업 파일을 삭제한다. 열린 작업과 백로그가 없는 에픽은 작업 인덱스를 삭제한다. 커밋·푸시·PR은 [승인 범위](commit-pr.md)를 따른다.
