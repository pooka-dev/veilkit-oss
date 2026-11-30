# D4 릴리스 후보 코드 준비

2026-11-30, macOS arm64. 제품 소스는 `78fdb0f3fd49c148ef1d837e7f04a61e93f8dd43`, 시험 배포물 버전은 기존 `0.1.0`이다. [발행 승인안](rc3-release.ko.md)의 `0.1.1rc3`은 제안이다. 번호·채널·발행, N-A 포함 여부는 사용자 결정 사항이다. 이 기록의 해시는 로컬 검증에 사용한 바이트를 식별한다.

## 기능 기준에서 달라진 부분

`git diff --stat 002043b..78fdb0f`에서 변경 파일 13개를 확인했다. 기존 canary.7이 검증한 SHA는 `002043b`다.

| 분류 | 변경 근거 | 릴리스에 미치는 영향 |
| --- | --- | --- |
| 제품 기능 | `packages/`, `native/` diff 0개 | 010 기본 off, 011 수동 승인·공개 투영, 017의 정책 읽기 계약 유지 |
| FP 정책 | `15f31f7`, `generalization/round6_policy.py` | 벤치 전용 r6에서 공공기관·학교·공고 경계를 조정했다. 공개 check의 exact FP 합은 r4 161 → r6 155다. 제품 설치 경로에는 들어가지 않는다. [공개 검증](../../benchmarks/ko_prose/person_fp/ROUND6.ko.md) |
| 벤치 | `15f31f7`, `cd89d21` | r6 비교·고밀도·성능·스모크·테스트 및 공개 tune/check 결과, 동결 실행 스크립트 추가 |
| 문서 | `b8a6cd6`, `15f31f7`, `cd89d21`, `f4203fa` | rc3 승인안, r6 사전 등록·동결 기록·공개 결과와 v4 기대치. `c8f893b`와 `78fdb0f`는 두 작업의 develop 병합이다. |
| 빌드 | manifest·lock·워크플로 diff 0개 | 이 구간에는 빌드 변경이 없다. 아래 재현 빌드·검증 도구는 D4 브랜치에서 추가했다. |

## 버전 8개 대조

| 대상 | 비교한 항목 | 현재 값 |
| --- | --- | --- |
| `packages/veilkit/pyproject.toml`, `native/formats/pyproject.toml`, `native/xlsx/pyproject.toml` | 각 `[project].version` | 모두 `0.1.0` |
| `uv.lock` | editable `veilkit`의 `[[package]].version` | `0.1.0` |
| `native/{formats,xlsx}/Cargo.toml` | 각 `[package].version` | 모두 `0.1.0` |
| `native/{formats,xlsx}/Cargo.lock` | `veilkit-native-formats`, `veilkit-native-xlsx`의 자체 항목 | 모두 `0.1.0` |

불일치 0건. `uv lock --check --offline`, 두 crate의 `cargo metadata --locked --offline`이 통과했다. 아래 명령은 제안 번호를 Python 표기와 Cargo 표기(`0.1.1-rc.3`)로 변환해 8줄을 바꾸는 패치를 출력한다. 작업 트리에는 쓰지 않는다. 현재 버전을 입력하면 출력이 비고, 잘못된 형식은 오류로 종료한다.

```sh
python3 scripts/release/bump_version.py --dry-run 0.1.1rc3 > proposal.patch
git apply --check proposal.patch
```

## 오프라인 빌드와 SHA-256

macOS 26.5.2, Apple M2 Pro, uv 0.9.26, 빌드 CPython 3.12.12, setuptools 84.2.1, `SOURCE_DATE_EPOCH=1796027493`(소스 커밋 시각). 두 개의 빈 디렉터리에 같은 Git 객체를 풀었다. 원래의 `uv build`로 생성한 wheel은 동일했지만, sdist의 디렉터리 및 생성된 PKG-INFO에 PAX mtime이 남았다. 원래 두 sdist의 해시는 각각 `ca106d22609c4e3d4a1f53e2ba18ba4f46908da1b6013c14a431885ae25ab478`, `bb2ba86244f91b761dd7019c5a8c3c9b675232d78ab5aff5b5d887a2a61625d1`이었다.

D4의 release workflow는 빌드 백엔드를 고정하고, 검사·서명용 해시를 만들기 전에 gzip 시각, tar 멤버의 순서·시각·소유자·권한을 정규화한다. 원본 두 개와 정규화본 두 개에서 73개 멤버의 이름·종류·파일 내용이 일치했다. 빈 디렉터리 두 개에서 최종 절차로 다시 만든 wheel과 sdist가 각각 아래 값과 일치했다.

| 릴리스 자산 (8개) | 플랫폼 | D4 결과 또는 SHA-256 |
| --- | --- | --- |
| `veilkit-0.1.0-py3-none-any.whl` | 공통 | `eac712b6a1686fae55d2fd1602e3cd08cd2a038eee707e7bad6b25f78727a7c5` |
| `veilkit-0.1.0.tar.gz` | 공통 | `9904a38d74dc396253f53fa9e8d9252d6a8dfab0da254c0010efbb7483212307` |
| `veilkit_native_formats-0.1.0-cp311-abi3-macosx_11_0_arm64.whl` | macOS arm64 | `274ac83f0a169c820c874f9b980c142fb012d5aa9592d29e98b483323e89c264` |
| `veilkit_native_xlsx-0.1.0-cp311-abi3-macosx_11_0_arm64.whl` | macOS arm64 | `38d57723ad21b21e68712063f7c761ec45564dae25bd967f754e614ce6df69e8` |
| `veilkit_native_formats-0.1.0-cp311-abi3-manylinux*x86_64.whl` | Linux x64 | CI 대상 |
| `veilkit_native_xlsx-0.1.0-cp311-abi3-manylinux*x86_64.whl` | Linux x64 | CI 대상 |
| `veilkit_native_formats-0.1.0-cp311-abi3-win_amd64.whl` | Windows x64 | CI 대상 |
| `veilkit_native_xlsx-0.1.0-cp311-abi3-win_amd64.whl` | Windows x64 | CI 대상 |

로컬 네 파일과 SHA256SUMS는 이 작업 트리의 `dist/d4-78fdb0f/`에 있다. 두 native wheel은 maturin 1.13.3, rustc/cargo 1.97.1에서 `maturin build --offline --locked --release`로 각각 한 번 빌드해 설치와 import를 확인했다. CI의 Rust는 1.94.1이다. `twine check --strict`는 네 파일 모두 통과했다.

### 코어 두 번 빌드하기

D4 도구가 있는 체크아웃 루트에서 실행한다. 아래는 이번 측정의 macOS 예다. 지정된 Python과 빌드 의존성은 로컬에 있어야 한다. 승인된 버전 커밋에서 반복할 때는 `source_ref`를 해당 SHA로 바꾼다.

```sh
set -eu
root=$PWD
source_ref=78fdb0f3fd49c148ef1d837e7f04a61e93f8dd43
work=$(mktemp -d)
mkdir "$work/home"
epoch=$(git show -s --format=%ct "$source_ref")
offline() {
  sandbox-exec -p '(version 1)(allow default)(deny network*)' env \
    HOME="$work/home" UV_CACHE_DIR="$HOME/.cache/uv" \
    UV_PYTHON_INSTALL_DIR="$HOME/.local/share/uv/python" \
    UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never CARGO_NET_OFFLINE=true \
    SOURCE_DATE_EPOCH="$epoch" ORT_DISABLE_TELEMETRY=1 "$@"
}
for run in a b; do
  mkdir "$work/$run"
  git archive "$source_ref" packages/veilkit pyproject.toml uv.lock > "$work/source.tar"
  tar -xf "$work/source.tar" -C "$work/$run"
  (cd "$work/$run"
   offline uv build --no-config --python 3.12.12 --package veilkit --out-dir dist \
     --build-constraints "$root/scripts/release/build-constraints.txt"
   offline python3 "$root/scripts/release/normalize_sdist.py" dist/*.tar.gz
   cd dist && shasum -a 256 *.whl *.tar.gz > SHA256SUMS)
done
diff -u "$work/a/dist/SHA256SUMS" "$work/b/dist/SHA256SUMS"
```

## 설치 계약 및 018

- CPython 3.11.14·3.12.12·3.14.7 각각에서 새 venv에 코어 wheel만 설치했다. 실제 설치 경로·버전·PHONE/EMAIL 탐지, 017 pickle 테스트 4개, 승인된 텍스트 투영 테스트 5개가 각 버전에서 통과했다. 기본 `Requires-Dist`는 0개, NER extra는 없고 wheel의 패키지 payload 56개는 모두 Python 소스다. 3.13은 로컬 인터프리터가 없어 릴리스 CI에 Linux 3.12·3.13을 명시했다.
- `2c1c5c5`의 여섯 필드 정책 두 개로 protocol 0~5의 신뢰된 합성 pickle 12개를 생성했다. 세 Python 설치본에서 각각 필드·동등성·해시·기본 off 및 탐지 12건, key/length 검토 24건이 일치했다. [017 생성·대조 코드](../../benchmarks/ko_prose/cpu-candidate-261130/check_pickle.py)
- 3.12.12에서 정규화된 sdist의 `[encryption]`을 오프라인 설치하고 SQLite를 다시 열어 원문 복원과 잘못된 키 거부를 확인했다. 코어 wheel의 `[all,docx,hwpx,pptx,xlsx]`는 캐시에서 12개 배포물로 해결됐고 의존성 검사도 통과했다.
- 018의 A는 `a96cf10` 기본 정책과 시험 wheel 기본 정책을, B는 시험 wheel의 다중 지역 정책 off/on을 비교한다. 후보 버전·전체 SHA·wheel digest를 명시하면 설치본, Git 소스의 패키지 파일, manifest를 대조한 후 측정을 시작한다. macOS에서 Seatbelt의 loopback 연결 거부(errno 1)를 확인했다.
- 두 비교 × 네 부하 × warm/cold를 스모크 모드로 끝냈다. 각 단계 예열 2쌍·측정 1쌍으로 총 96회 기대 출력과 일치했다. 시작 1분 load가 8을 넘었다. 스모크의 예산 판정값은 모두 null이다. 승인된 후보에서는 `--smoke`를 빼고 1분 load ≤ 4에서 30쌍을 측정해 1 MiB warm P95 증가율 ≤ +20%를 판정한다. 10,000자 부하는 참고값이다. [실측 원자료](../../benchmarks/ko_prose/cpu-candidate-perf/macos-arm64-78fdb0f-smoke.json) · [018 기존 환경 설정](../../benchmarks/ko_prose/cpu-candidate-perf/README.ko.md)

```sh
offline python3 scripts/check_core_distribution.py "$work/a/dist" 0.1.0 --core-only

# 같은 CPython의 별도 seed 없는 venv에 기준·후보 wheel을 각각 설치한 뒤 실행
offline python3 benchmarks/ko_prose/cpu_candidate_perf.py \
  --base-python "$base_python" --base-wheel "$base_wheel" \
  --candidate-python "$candidate_python" --candidate-wheel "$candidate_wheel" \
  --candidate-version "$version" --candidate-source "$source_ref" \
  --candidate-sha256 "$expected_wheel_sha256" --cpu "$cpu" \
  --smoke --output "$work/018-smoke.json"
```

## N-A 및 발행 판단

N-A(`doooss/fix-context-dependent-masking`)의 문서 전체 일관 치환은 이번 기준에 포함하지 않았다. 사용자가 포함을 선택하면 N-A 독립 리뷰를 마친 커밋을 반영한 전체 SHA를 기록하고, 위 표의 제품·FP 정책 차이를 다시 분류한다. 선택한 SHA에서 문서 내 여러 위치·문맥의 동일 값 치환, 기존 토큰·승인 범위·복원 회귀를 확인한다. 번호 승인 후 해당 버전 커밋에서 8개 메타데이터와 lock을 다시 검사하고, 두 번의 코어 빌드, 설치·017, 018 정식 측정, 3플랫폼 CI의 자산 8개 및 새 canary/리허설을 검증한다. N-A 제외를 선택해도 번호가 바뀌면 최종 바이트와 해시는 새로 검증한다. 독립 리뷰·버전·채널·발행은 관제와 사용자가 후속 결정한다.
