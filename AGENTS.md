# 프로젝트 공용 지침

프로젝트의 실행과 검증 명령은 `README.md`와 적용 범위 안의 추가 지침에서 확인한다. 명령이 문서에 없다면 저장소의 CI와 빌드 설정에서 해당 작업에 쓰는 명령을 찾는다.

## 공용 규칙

Codex와 Claude Code는 [`.claude/rules/`](.claude/rules/)의 같은 문서를 적용한다. 새 세션에서 프로젝트 작업을 시작하기 전에 아래 규칙 본문을 읽는다. 프로젝트가 그 디렉터리에 규칙을 추가했으면 함께 확인하고, `paths`로 적용 범위를 지정한 규칙은 작업 경로가 일치할 때 적용한다.

| 적용 상황 | 공용 규칙 |
| --- | --- |
| 열린 작업과 완료 처리 | [Agent Work](.claude/rules/agent-work.md) |
| 독립 리뷰 | [Adversarial Review](.claude/rules/adversarial-review.md) |
| 사용자 동작, 인터페이스, 계약 변경 | [Current Spec](.claude/rules/current-spec.md) |
| 아키텍처, 의존성, 운영에 영향을 주는 결정 | [ADR](.claude/rules/adr.md) |
| 코드 수정 | [Code Style](.claude/rules/code-style.md) |
| 검증 명령 선택, 테스트 작성 및 수정 | [Testing](.claude/rules/testing.md) |
| 민감정보, 권한, 외부 입력과 서비스 | [Security](.claude/rules/security.md) |
| 커밋, PR, 릴리스 변경 기록 | [Commit & PR](.claude/rules/commit-pr.md) |

## 작업 체크포인트

공개 체크아웃에서는 README의 설치·실행·검증 방법을 사용한다. 작업 기록과 내부 사양이 준비된 유지보수 환경에서는 다음 절차도 적용한다.

1. [`start-task`](.agents/skills/start-task/SKILL.md)로 로컬 `agent-work/`의 작업 상태와 체크포인트를 확인한다.
2. 로컬 `docs/specs/`와 `docs/adr/`에서 해당 동작을 확인한다. 검증 근거를 남기고 `sh agent-work/checkpoint.sh <task-file>`로 상태를 검사한다.
3. [`ship-task`](.agents/skills/ship-task/SKILL.md)로 검증과 독립 리뷰를 마치고 완료한 작업 파일을 정리한다. 커밋, 푸시, PR 생성은 사용자 요청 범위 안에서 수행한다.
