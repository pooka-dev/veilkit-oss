# VeilKit 0.1.1rc3 발행 승인안

2026-11-30 제안 번호는 **`0.1.1rc3`**, 태그는 **`v0.1.1rc3`**다. 기능 기준은 develop의 `002043b707199eb6d4580616e25793ce08355d9f`다. 이 커밋을 검증한 `v0.1.1-canary.7`의 Sandbox Release가 성공했고 공개 자산 `verified-source.txt`도 같은 SHA다. 이때 매니페스트는 `0.1.0`이었다. 정식 rc3 설치 검증과 배포 승인은 버전 변경 후의 커밋·CI 산출물에 부여한다. [canary 실행](https://github.com/pooka-dev/veilkit-oss/actions/runs/46369696091) · [canary 릴리스](https://github.com/pooka-dev/veilkit-oss/releases/tag/v0.1.1-canary.7)

## 버전 이력과 승인할 변경

| 이력 | 확인 근거 |
| --- | --- |
| `0.1.1rc2` | 공개 저장소의 `98ff3f9`에서 CPU 후보에 번호를 부여했다. 로컬 배포물 해시는 013에 있다. 조회 시점에 GitHub의 같은 이름 태그·Release와 PyPI 프로젝트 발행 기록은 확인되지 않았다. |
| `0.1.1rc3.dev1` | `e4b20a1`에서 공개 투영 API 개발 빌드를 구분했다. `8be846a`에서 develop 매니페스트를 `0.1.0`으로 되돌렸다. |
| `0.1.1rc3` | Python `packaging.version.Version`으로 `0.1.1rc2 < 0.1.1rc3.dev1 < 0.1.1rc3 < 0.1.1`을 검증했다. 원격 태그와 Release 목록에 rc3가 없고 PyPI 프로젝트 및 TestPyPI rc3 버전 조회는 HTTP 404였다. 내부 배포 이력은 담당자가 승인 직전에 대조한다. |

승인 후 새 버전 커밋에 적용할 코어 diff는 아래와 같다. 같은 커밋에서 두 native `pyproject.toml`도 `0.1.1rc3`, 두 `Cargo.toml`은 `0.1.1-rc.3`로 맞추고 `uv.lock`과 두 `Cargo.lock`을 갱신한다. 기능 기준과의 전체 diff를 확인한다. 태그나 인덱스에서 이미 같은 번호에 다른 바이트가 확인되면 새 번호를 승인받는다. [버전 동기화 절차](../../RELEASING.md#choose-a-version) · [013 배포물 이력](../../benchmarks/ko_prose/cpu-candidate-261130.ko.md)

```diff
--- a/packages/veilkit/pyproject.toml
+++ b/packages/veilkit/pyproject.toml
@@ -6,3 +6,3 @@
 name = "veilkit"
-version = "0.1.0"
+version = "0.1.1rc3"
 description = "Local, reversible pseudonymization of sensitive text"
```

## 포함 범위와 기본값

| 항목 | rc3에서 소비자가 사용할 계약 |
| --- | --- |
| 한국어 자유문 | 새 후보 자동 적용과 011 `review-candidate` 기본 off. 011은 수동 선택·승인을 유지한다. 010은 `DetectionPolicy(korean_prose=True)`와 KR·ko를 명시해야 내장 NAME·ORG·ADDRESS 후보를 추가한다. 기존 구조형 탐지는 기존 정책대로 동작한다. `ORG`가 공개 종류에 추가돼 off에서도 호출자 탐지기의 ORG를 정책으로 선택할 수 있다. |
| 011 위치별 검토 | `analyze_text` → `approve_text_review`에서 발생 위치별 keep/add를 승인하고 `apply_text_review`가 승인된 구간에 key 또는 length 모드를 적용한다. 오래된 원문·정책 승인은 쓰기 전에 거절한다. |
| 키셋 없는 공개 투영 | `veilkit.project_text_review(text, approval, policy_version=…, replace=…)`가 승인 검증 뒤 원문 순서로 호출자의 치환 함수를 호출한다. `TextReviewProjection`에 출력과 원문·출력 코드 포인트 구간을 반환하며 순번은 `None`이다. 키셋 쓰기는 없고 복원과 콜백 부작용은 호출자가 관리한다. |
| 파일 처리 | DOCX·HWPX·XLSX의 키셋 없는 preview, PDF·이미지의 OCR 영역 preview, 선택적 PDF 어댑터를 포함한다. OCR에는 별도 엔진·언어 자료가 필요하다. 실험적 `veilkit.acceleration` 장치 점검은 명시 호출로만 실행한다. |
| 017 정책 호환 | 신뢰된 0.1.0의 6필드 `DetectionPolicy` pickle과 기존 6개 위치 인수를 지원한다. 구형 pickle을 읽으면 여섯 값과 해시가 유지되고 추가 필드는 False다. 현행 7필드 왕복은 저장한 off/on을 보존한다. 지원 방향은 이전 정책을 rc3에서 읽는 경우다. |

[공개 API와 예제](../../README.md#review-text-before-veiling) · [변경 내역](../../CHANGELOG.md) · [017 호환 검증](../../packages/veilkit/tests/test_detection_policy_pickle.py)

**블라인드 판정(관제 집계)**. 공식 v2·v3·v4 모두 자동 적용 게이트와 011 검토 후보 게이트를 통과한 후보가 0개다. r4-public-body의 공개 기관명 오탐 감소는 v3에서도 확인됐다. r4-public-body와 r5-public-context는 명시 실행하는 벤치마크 후보로 둔다. 021 주소 경계·줄바꿈 022 보정, 024의 나머지 후보와 보정 세트도 제품 기본 경로에서 제외한다. NER extra·런타임·가중치 번들, HWPX strict 인수는 이번 승격 범위 밖이다. v4는 소진됐으며 rc3 발행의 필수 조건에 포함되지 않는다. 024 r7 공개 개발은 rc3 검증과 병행한다. [v4 공식 집계와 r7 계획](v4-next-phase.ko.md)

## 최종 후보 검증표

각 항목에 최종 버전 커밋 SHA, 실행 환경·링크, 통과·스킵·실패 수와 wheel SHA-256을 기록한다. 아래 항목은 rc3에 대해 열려 있다.

- [ ] 태그·GitHub Releases·TestPyPI·PyPI·내부 저장소의 번호 충돌을 재조회한다. `python .github/scripts/release_version.py --tag v0.1.1rc3`, `uv lock --check`, 두 native의 잠금 빌드를 확인한다.
- [ ] `uv run --locked --package veilkit --all-extras python scripts/test_python.py`로 전체 suite를 실행한다. 최종 wheel·native 설치본에서도 전체 suite와 공개 예제를 실행하고 스킵 사유를 확인한다. 설치 코어는 Python 3.11·3.12·3.13·3.14를 모두 검증한다. 기본 CI의 Linux x64·macOS arm64·Windows x64 코어 매트릭스는 3.11·3.14이고, native는 3.12이므로 중간 버전 코어 검증 결과도 별도로 남긴다.
- [ ] 같은 SHA를 두 빈 디렉터리에 풀어 Python·uv·빌드 백엔드와 `SOURCE_DATE_EPOCH`을 고정하고 `uv build --package veilkit`을 각각 실행한다. wheel·sdist 양쪽의 SHA-256을 비교하고 `twine check --strict`를 통과시킨다. rc2에서는 sdist PAX mtime 차이로 해시가 달랐다. rc3에서도 다르면 항목·내용·메타데이터 차이를 기록하고 재현성 승인 전에 해결하거나 예외를 명시적으로 승인받는다.
- [ ] CI 번들의 코어 wheel·sdist 2개와 두 native × 3플랫폼 wheel 6개를 `SHA256SUMS`로 검증한다. 최종 Release의 해시와 설치·배포에 쓸 파일의 해시를 대조한다. `python scripts/check_core_distribution.py <dist> 0.1.1rc3`와 별도로, 빈 venv에서 코어 wheel을 `pip install --no-index --no-deps`로 설치한다. sdist 빌드 백엔드와 encryption 의존 wheel을 먼저 확보해 오프라인 wheelhouse만으로 sdist 설치·암호화 SQLite 재개방·잘못된 키 거절·정확 복원을 확인한다.
- [ ] wheel METADATA의 기본 의존성 0개, extras 목록과 `[all]`·Office resolve 결과, 설치 목록·SBOM·파일 내용을 검사한다. NER extra, ML/GPU 런타임 또는 모델 가중치의 유입이 없어야 한다. 공개 E0·CP-04에서 010 off와 opt-in을 분리하고, 011 keep/add·기존 토큰 보존, 017 protocol 0~5, 키셋 없는 투영의 stale 승인·콜백 예외·UTF-16 변환을 설치본에서 검증한다.
- [ ] **018 성능 예산**은 1 MiB 부하의 warm P95 증가율 +20%다. rc2의 macOS 기본 경로 최대 증가는 선별 2회에서 +0.58%, +5.17%였다. 한국어 혼합 opt-in은 +21.65%, +18.90%, +18.39%로 한 번 초과했다. Windows x64와 최종 rc3는 미검증이다. 기존 하니스에 고정된 rc2 해시·버전을 rc3 측정용으로 명시해 macOS·Windows에서 같은 부하로 기본 대비와 off/on 대비를 각각 재측정한다. 예산 초과 또는 미측정 항목은 발행 승인자에게 남긴다. [018 실행 조건과 수치](../../benchmarks/ko_prose/cpu-candidate-perf/README.ko.md)
- [ ] canary의 성공 실행·태그·검증 SHA를 확인하고 기능 기준에서 변경된 파일을 검토한다. 버전을 반영한 SHA로 Release 리허설을 통과시킨 뒤 독립 리뷰와 사용자 발행 승인을 기록한다. 기존 canary.7의 성공은 기능 기준에만 해당한다.

## 운영자 명령 — 승인 후 단계별 실행

**1. Canary와 리허설.** `RELEASE_ENABLED=true`일 때 develop push 또는 아래 수동 dispatch가 sandbox 빌드를 실행한다. 기능 기준의 canary.7은 이미 성공했다. 새 develop 커밋을 채택할 때만 sandbox를 다시 실행하고 실제 생성된 `vX.Y.Z-canary.N`·검증 SHA를 새로 고정한다. docs/ci 변경만으로는 태그가 생략될 수 있다. 승인 후 버전을 반영한 원격 브랜치에서 Release를 수동 실행하면 번들을 만들며, 그 실행 자체는 GitHub Release를 발행하지 않는다. [Sandbox](../../.github/workflows/sandbox-release.yml) · [빌드 매트릭스](../../.github/workflows/build-release.yml)

```sh
# 새 기능 기준을 채택한 경우에만
gh workflow run sandbox-release.yml --ref develop
```

```sh
# RC_BRANCH는 승인한 버전 커밋이 있는 원격 브랜치
gh workflow run release.yml --ref "${RC_BRANCH:?}"
```

**2. rc3 GitHub prerelease.** 권한자의 검토·통상 병합 절차로 버전 커밋을 main에서 도달 가능하게 한다. squash 등으로 SHA가 바뀌면 실제 태그 대상에서 검증하고 승인을 갱신한다. 아래는 그 SHA를 checkout한 VeilKit 저장소에서 실행한다. `release.yml`은 태그 push 시 다시 빌드하며 성공한 번들을 prerelease에 붙인다. 태그 후 실패하면 같은 태그의 실패한 Actions 실행을 재실행한다. [Release](../../.github/workflows/release.yml)

```sh
set -eu
git fetch origin main
test "$(git rev-parse HEAD)" = "${RC_SHA:?승인한 전체 SHA}"
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$RC_SHA" origin/main
python .github/scripts/release_version.py --tag v0.1.1rc3
git tag -a v0.1.1rc3 "$RC_SHA" -m "VeilKit 0.1.1rc3"
git push origin refs/tags/v0.1.1rc3
```

**3. 배포 대상 선택.** 내부 한정이면 태그 push 전에 멈추고 승인된 SHA의 리허설 번들을 내부 저장소에 원본 그대로 보관한다. 이 저장소의 GitHub prerelease는 공개된다. 공개 경로에서는 tag run의 최종 자산과 `SHA256SUMS`를 다시 확인한다. 인덱스 단계는 각각 별도 승인으로 같은 코어 wheel·sdist만 Trusted Publishing 한다. native wheel은 GitHub 자산에서 받는다. [PyPI 워크플로](../../.github/workflows/pypi.yml)

```sh
# TestPyPI를 승인한 경우
gh workflow run pypi.yml --ref develop -f tag=v0.1.1rc3 -f registry=testpypi
```

```sh
# 실제 PyPI를 승인한 경우
gh workflow run pypi.yml --ref develop -f tag=v0.1.1rc3 -f registry=pypi
```

**4. 이후 stable 승격.** Production Release는 patch/minor/major만 받으며 `vX.Y.Z`를 만든다. rc3에는 위 수동 RC 태그 경로를 사용한다. stable 발행을 별도 승인할 때는 최신 stable에서 계산되는 번호와 선택한 canary에 rc3 범위 및 main 변경분이 포함되는지 다시 확인한다. 워크플로가 검증 SHA를 대조하고 버전 커밋·태그를 만든 뒤 main에 force-with-lease로 반영한다. main 전용 변경 보호를 유지한다. App 권한과 `RELEASE_ENABLED` 설정이 필요하다. 태그 push가 패키지 Release 빌드를 시작하고 production 작업은 사용한 범위의 canary 릴리스·태그를 정리하므로 근거를 미리 보관한다. [Production Release](../../.github/workflows/prod-release.yml)

```sh
# rc3 이후 stable 발행을 별도로 승인한 경우
gh workflow run prod-release.yml --ref develop -f bump=patch -f base="${STABLE_CANARY:?검증한 canary 태그}"
```

## POOKA 0.1.0 → rc3 pin PR

1. 기존 0.1.0의 source pin·OS별 bundle manifest와 wheel SHA를 롤백용으로 보관한다. 013에 기록된 기존 소스는 `7b319f1c8e42866a6da25e860f037b8df1818f21`이다. POOKA에서 실제 pin 선언을 찾아 버전·전체 소스 SHA·배포 경로·해시를 함께 갱신한다. 같은 숫자의 canary 번들과 혼용하지 않는다. OS별로 wheel을 자체 빌드한다면 CI 원본 SHA와 자체 빌드 SHA를 각각 기록한다.
2. macOS arm64와 Windows x64에서 `stage-veilkit.cjs`로 번들을 만들고 `verify_bundle.py`와 앱의 sidecar 진입점으로 설치 버전 및 오프라인 실행을 확인한다. 동일 005 입력·CPU NER·정책에서 기존 pin, rc3 기본 off, 011 수동 승인 경로를 비교한다. 실제 작업 금고와 007-C 발신 보호를 거쳐 승인 전 원문 유출·미승인 수신·새 누락·새 과탐 여부를 점검한다.
3. 기존 문서 사본·키셋·암호화 금고를 열어 정확 복원, 잘못된 키 거부, 기존 토큰 보존을 확인한다. projection 사용 시 자체 토큰·UTF-16 위치·복원을 검증한다. 010 opt-in 실험은 분리한다. 이전 pin·해시로 되돌린 번들에서도 저장 자료를 확인하고 OS별 결과와 롤백 방법을 PR에 첨부한다.

POOKA의 깨끗한 checkout에서 기준 브랜치를 지정해 아래 두 블록을 순서대로 사용한다. 첫 블록 이후 pin과 해당 lock·bundle 입력을 편집하고 위 인수를 수행한다.

```sh
git switch -c deps/veilkit-0.1.1rc3 "${POOKA_BASE:?POOKA PR 기준 브랜치}"
git grep -n -E '7b319f1c|veilkit.{0,60}0\.1\.0|0\.1\.0.{0,60}veilkit'
```

```sh
set -eu
git add -p
git diff --cached --check
git commit -m "build(deps): pin VeilKit 0.1.1rc3"
git push -u origin deps/veilkit-0.1.1rc3
gh pr create --base "${POOKA_BASE:?}" --head deps/veilkit-0.1.1rc3 \
  --title "build(deps): pin VeilKit 0.1.1rc3" --body-file "${PIN_REPORT:?인수 결과와 롤백 절차를 담은 파일}"
```

**승인 요청**. 기능 기준 `002043b`에 위 버전 변경을 얹어 `0.1.1rc3` 검증을 진행할지, 검증 통과 후 배포를 내부 한정·공개 GitHub prerelease·TestPyPI·PyPI 중 어디까지 허용할지 결정한다. POOKA pin PR 승인은 두 OS의 소비자 인수 결과에 연결한다.
