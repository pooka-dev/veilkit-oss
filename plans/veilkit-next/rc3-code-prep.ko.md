# D4 릴리스 후보 코드 준비

2026-11-30 macOS arm64에서 검증했다. develop 병합 기준은 `8dd79a70986f6e15f5db8ddc2a92af869746e9ff`이고, 이번 로컬 검증 배포물은 후속 코드 `36ac9edb239fa649553a6332bdd56d6f7c2658aa`에서 빌드한 `0.1.0`이다. [발행 승인안](rc3-release.ko.md)의 `0.1.1rc3`은 제안 번호다. 아래 해시는 로컬 검증에 사용한 바이트를 식별한다.

## 기능 기준에서 달라진 부분

`git diff --stat 002043b..8dd79a7`에서 변경 파일 47개를 확인했다. 기존 canary.7의 검증 기준은 `002043b`다. `78fdb0f`는 D4의 이전 측정 기준이었다. 해당 산출물 해시와 018 자료는 당시 기준으로 보존한다. [이전 018 스모크](../../benchmarks/ko_prose/cpu-candidate-perf/macos-arm64-78fdb0f-smoke.json)

| 분류 | 병합 및 후속 변경 | 릴리스에 미치는 영향 |
| --- | --- | --- |
| 제품 기능 | PR #7 `9fcb92e`, 리팩터 `ecf7e9f`, 링크 후속 `e383005` | N-A의 DOCX·HWPX·XLSX 문서 전체 일관 치환과 후보 사본 잔류 검사를 포함한다. 링크 인코딩 거절·복원 규칙은 [README](../../README.ko.md)에 기록했다. |
| FP 정책 | `15f31f7` 합성 벤치와 공개 tune/check | 벤치 전용 r6에서 공공기관·학교·공고 경계를 조정했다. 공개 check의 exact FP 합은 r4 161 → r6 155다. 제품 설치 경로에는 들어가지 않는다. [공개 검증](../../benchmarks/ko_prose/person_fp/ROUND6.ko.md) |
| 배포 | PR #8 `8dd79a7`, 후속 `3e1848f`·`53559fb` | 버전 8개 대조, 빌드 백엔드 고정, sdist 메타데이터 정규화, 설치 배포물 검사와 018 wheel 식별을 포함한다. 버전 하향에는 명시 옵션이 필요하고 Linux 릴리스 검사에서 합성 코퍼스 10,000건을 실행한다. |

외부 링크 반복 검사는 각 계층의 퍼센트 바이트가 UTF-8로 해석될 때만 계속한다. CP949·EUC-KR·Latin-1 등의 추정 디코딩은 바이트만으로 문자셋을 확정할 수 없어 사본 발급을 거절하는 쪽을 택했다. 퍼센트 인코딩된 NUL과 레거시 `%uXXXX`도 거절한다. `+`를 공백으로 읽는 표기는 원래 표기와 함께 검사하며 경로와 프래그먼트에도 적용한다. 정상 링크는 기존 키셋 형식을 사용하고 원문 URI 표기로 복원한다. 키셋 저장 전 가림·사본 검증 양쪽에서 같은 조건을 확인했다.

## 버전 8개 대조

| 대상 | 비교한 항목 | 현재 값 |
| --- | --- | --- |
| `packages/veilkit/pyproject.toml`, `native/formats/pyproject.toml`, `native/xlsx/pyproject.toml` | 각 `[project].version` | 모두 `0.1.0` |
| `uv.lock` | editable `veilkit`의 `[[package]].version` | `0.1.0` |
| `native/{formats,xlsx}/Cargo.toml` | 각 `[package].version` | 모두 `0.1.0` |
| `native/{formats,xlsx}/Cargo.lock` | `veilkit-native-formats`, `veilkit-native-xlsx`의 자체 항목 | 모두 `0.1.0` |

불일치 0건. `uv lock --check --offline`과 두 crate의 `cargo metadata --locked --offline`이 통과했다. 아래 명령은 제안 번호를 Python 표기와 Cargo 표기(`0.1.1-rc.3`)로 변환해 8개 파일의 패치를 출력한다. 현재 버전은 빈 패치를 출력한다. 하위 버전과 동일한 안정판의 RC는 `--allow-downgrade`가 필요하다.

```sh
python3 scripts/release/bump_version.py --dry-run 0.1.1rc3 > proposal.patch
git apply --check proposal.patch
```

## 오프라인 빌드와 SHA-256

macOS arm64, Apple M2 Pro, CPython 3.12.7, uv 0.9.26, setuptools 84.2.1과 `SOURCE_DATE_EPOCH=1796042281`을 사용했다. 별도 디렉터리 두 곳에 같은 Git 객체를 풀어 빌드했다. wheel 및 정규화된 sdist 해시는 각각 일치했다. 두 native wheel도 같은 환경에서 `maturin build --offline --locked --release`로 빌드해 설치했다. 코어 두 자산과 macOS native 두 자산은 `twine check --strict`를 통과했다.

| `0.1.0` 코어 자산 | SHA-256 |
| --- | --- |
| `veilkit-0.1.0-py3-none-any.whl` | `788ca82d69a31567fda7ea32091c241437c2e0ef69481a48cdc5c9b13f4f4eca` |
| `veilkit-0.1.0.tar.gz` | `06cadd84af3987258e96cb096c4f264471f033c369d634e4c6723842513f9e32` |

### 코어 두 번 빌드하기

체크아웃 루트에서 실행한다. `VEILKIT_BUILD_PYTHON`에는 로컬 빌드용 Python을 지정한다. 승인된 버전 커밋에서 반복할 때는 `source_ref`를 해당 SHA로 바꾼다.

```sh
set -eu
root=$PWD
source_ref=36ac9edb239fa649553a6332bdd56d6f7c2658aa
work=$(mktemp -d)
mkdir "$work/home"
epoch=$(git show -s --format=%ct "$source_ref")
uv_cache=$(uv cache dir)
offline() {
  sandbox-exec -p '(version 1)(allow default)(deny network*)' env \
    HOME="$work/home" UV_CACHE_DIR="$uv_cache" \
    UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never CARGO_NET_OFFLINE=true \
    SOURCE_DATE_EPOCH="$epoch" ORT_DISABLE_TELEMETRY=1 "$@"
}
for run in a b; do
  mkdir "$work/$run"
  git archive "$source_ref" packages/veilkit pyproject.toml uv.lock > "$work/source.tar"
  tar -xf "$work/source.tar" -C "$work/$run"
  (cd "$work/$run"
   offline uv build --no-config --python "${VEILKIT_BUILD_PYTHON:?}" \
     --package veilkit --out-dir dist \
     --build-constraints "$root/scripts/release/build-constraints.txt"
   offline python3 "$root/scripts/release/normalize_sdist.py" dist/*.tar.gz
   cd dist && shasum -a 256 *.whl *.tar.gz > SHA256SUMS)
done
diff -u "$work/a/dist/SHA256SUMS" "$work/b/dist/SHA256SUMS"
```

## 시험과 018

임시 HOME과 Seatbelt 네트워크 차단을 사용했고 loopback 연결도 `EPERM`으로 거부됐다. 시험 입력은 합성 데이터다.

- Python 3.12.7에서 코어와 두 native wheel의 설치본으로 `VEILKIT_FULL_CORPUS=1 python scripts/test_python.py -v`를 실행했다. 303개가 통과했고 스킵은 0개다. 읽기 전용 고정 CPU NER을 `VEILKIT_NER_MANIFEST`로 지정했다. manifest SHA-256 `61b55b92854ab1742bb3770ba47caf073ec20db1e2177020d09e9c809544a2c0`과 모델·토크나이저 해시를 대조했다. `test_pinned_cpu_ner`가 통과했다. native XLSX Rust 시험 7개가 통과했고 formats crate의 Rust 시험은 0개다.
- r1 보고서의 분기 설명을 기준으로 A1–A18, B1–B17, P1–P10을 임시 소스 사본에 한 건씩 재구성했다. 변경 파일에 대응하는 시험을 실행해 45개를 검출했다. 추가로 잘못된 UTF-8·NUL·`%u`의 거절 무력화와 경로·프래그먼트의 `+` 해석 누락 5개를 모두 검출했다. A17도 기본 ASCII 문자가 든 대문자 퓨니코드 레이블로 본문과 같은 토큰이 발급되는지 확인했을 때 검출됐다.
- macOS의 Python 3.12.7과 3.14.7 각각에서 `python scripts/check_core_distribution.py <dist> 0.1.0` 전체 모드가 통과했다. 로컬 캐시에 풀린 의존 배포물로 오프라인 wheelhouse를 구성했다. 새 venv의 코어 설치, pickle·텍스트 투영, Office extras의 CPU 의존성 해결, wheel·sdist의 암호화 SQLite 재개방·잘못된 키 거절·원문 복원과 README 예제를 확인했다.
- 018 스모크의 A는 `a96cf10` 기본 정책과 로컬 후보 wheel 기본 정책을, B는 후보의 다중 지역 정책 off/on을 비교했다. 버전·전체 소스 SHA·wheel SHA-256을 지정해 설치본과 Git 소스의 패키지 바이트를 확인했다. 두 비교 × 네 부하 × warm/cold에서 16개 측정 쌍과 예열을 완료했다. 총 96회 기대 출력이 일치했다. 스모크의 예산 판정값은 모두 null이다. [018 환경 설정](../../benchmarks/ko_prose/cpu-candidate-perf/README.ko.md)

### Office 반복 원문 벤치마크

`python benchmarks/office_repeats/measure.py`로 `8dd79a7`과 후속 코드의 가림·직렬화·키셋 저장을 각각 10회 계측했다. 같은 Python과 의존성을 사용하고 버전 순서가 앞뒤로 바뀌도록 5회씩 두 차례 실행했다. 이 부하에는 외부 링크와 내장 XLSX가 없다.

| 입력 | `8dd79a7` 중앙값 | 후속 중앙값 | 증감 |
| --- | --- | --- | --- |
| DOCX 6,000문단 | 0.1695초 | 0.1675초 | −1.18% |
| XLSX 20,000행 | 0.7975초 | 0.7950초 | −0.31% |

## 남은 검증과 발행 판단

- 관제에서 동일 리뷰어에게 병합 후속 diff를 전달해 r2를 진행한다. 두 음절 일반어 충돌은 [기존 합성 대조 결과](../../benchmarks/office_repeats/README.ko.md)에 범위와 한계가 적혀 있다. 실제 문서 발생률은 별도 검증 항목이다.
- 릴리스 CI의 Linux Python 3.13과 OS별 Python 3.14 `core-smoke`를 확인한다. Python 3.13 로컬 인터프리터가 없었고, 3.14는 위 macOS 설치 검사까지 완료했다. Linux와 Windows에서 같은 sdist에 같은 epoch로 정규화를 적용해 SHA-256을 비교한다. 로컬 Seatbelt는 Docker 소켓 연결도 차단했다.
- 최종 번호를 승인하면 버전과 lock 8개를 대조하고 실제 버전 커밋의 코어 재현 빌드, native 포함 3플랫폼 자산 8개, 새 canary·리허설 및 018 정식 계측을 검증한다. 018은 1분 load ≤ 4에서 30쌍을 측정해 1 MiB warm P95 증가율 ≤ +20%를 판정한다.
- 현재 POOKA D2는 `8dd79a7` wheel 핀으로 진행 중이다. 후속 변경이 병합되면 관제가 병합본과 실제 D2 wheel의 SHA-256을 확정해 재고정한다. 버전·채널·발행은 관제와 사용자가 결정한다.
