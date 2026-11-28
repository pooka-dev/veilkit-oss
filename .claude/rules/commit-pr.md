# Commit & PR

커밋과 PR에는 변경 목적과 검증 근거가 보여야 한다. 커밋, 푸시, PR 생성은 사용자가 승인한 범위에서 수행한다.

## 커밋

[Conventional Commits](https://www.conventionalcommits.org/) 형식을 사용한다. 적용할 범위가 있으면 scope를 쓰고, 공개 계약이 깨지면 `!` 또는 `BREAKING CHANGE:`로 알린다.

```text
fix(config): keep the previous value after a failed reload

Refs: <task-id>
Spec: <docs/specs 경로 또는 none>
ADR: <ADR 번호 또는 none>
```

- `Refs:`에는 작업 ID를 기록한다. `Spec:`과 `ADR:`에는 출고 기록을 연결한다. 변경이 없는 경우에는 `none`을 쓸 수 있다.
- 승인된 커밋에는 관련 코드, 현행 사양과 결정을 함께 넣고 스테이징된 diff를 확인한다. squash할 때도 해당 기록의 참조를 남긴다.
- 로컬 검사를 우회하거나 공유 브랜치의 이력을 재작성하지 않는다.

## PR

- 브랜치와 머지 방식은 적용 대상 저장소의 정책에 따른다. PR 제목에는 커밋과 같은 형식을 적용한다.
- [.github PR 템플릿](../../.github/pull_request_template.md)에 변경 내용, 작업 ID, 해당 사양·ADR 링크, 검증 결과와 남은 확인 항목을 기록한다.
