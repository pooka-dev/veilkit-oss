# D4 릴리스 후보 코드 준비

2026-11-30 macOS arm64에서 검증했다. develop 병합 기준은 `8dd79a70986f6e15f5db8ddc2a92af869746e9ff`이고, 이번 로컬 검증 배포물은 r3 후속 코드 `e2f59f64fe5295672800d317615c56234af8d6e6`에서 빌드한 `0.1.0`이다. [발행 승인안](rc3-release.ko.md)의 `0.1.1rc3`은 제안 번호다. 아래 해시는 로컬 검증에 사용한 바이트를 식별한다.

## 기능 기준에서 달라진 부분

`git diff --stat 002043b..8dd79a7`에서 변경 파일 47개를 확인했다. 기존 canary.7의 검증 기준은 `002043b`다. `78fdb0f`는 D4의 이전 측정 기준이었다. 해당 산출물 해시와 018 자료는 당시 기준으로 보존한다. [이전 018 스모크](../../benchmarks/ko_prose/cpu-candidate-perf/macos-arm64-78fdb0f-smoke.json)

| 분류 | 병합 및 후속 변경 | 릴리스에 미치는 영향 |
| --- | --- | --- |
| 제품 기능 | PR #7 `9fcb92e`, 리팩터 `ecf7e9f`, 링크 후속 `e383005`·`eb4e2f9`·`e2f59f6` | N-A의 DOCX·HWPX·XLSX 문서 전체 일관 치환과 후보 사본 잔류 검사를 포함한다. 링크 인코딩 거절·복원 규칙은 [README](../../README.ko.md)에 기록했다. |
| FP 정책 | `15f31f7` 합성 벤치와 공개 tune/check | 벤치 전용 r6에서 공공기관·학교·공고 경계를 조정했다. 공개 check의 exact FP 합은 r4 161 → r6 155다. 제품 설치 경로에는 들어가지 않는다. [공개 검증](../../benchmarks/ko_prose/person_fp/ROUND6.ko.md) |
| 배포 | PR #8 `8dd79a7`, 후속 `3e1848f`·`53559fb`·`f0c2470` | 버전 8개 대조, 빌드 백엔드 고정, sdist 메타데이터 정규화, 설치 배포물 검사와 018 wheel 식별을 포함한다. 버전 하향에는 명시 옵션이 필요하고 Linux 릴리스는 합성 코퍼스 실행 건수가 10,000건 미만이면 실패한다. |

외부 링크 반복 검사는 각 퍼센트 인코딩 계층을 UTF-8, CP949(EUC-KR 포함), Latin-1, Windows-1252로 대조한다. 예를 들어 `%C1ngel+Ruiz`는 CP949로도 읽히지만 Latin-1에서 `Ángel Ruiz`가 된다. 알려진 값이 한 해석에서만 나와도 본문 토큰으로 치환한다. Latin-1 또는 Windows-1252로만 해석되는 구간에 탭과 줄바꿈 이외의 제어 문자가 있으면 거절한다. 퍼센트 인코딩된 NUL, 레거시 `%uXXXX`, 겹친 치환 범위의 의미를 확정할 수 없는 경우도 거절한다. `+`는 경로와 프래그먼트에서도 공백으로 읽은 표기를 검사한다. 키셋 저장 전 가림과 사본 검증에 같은 규칙을 적용하고, 복원할 때는 원래 퍼센트 바이트 표기를 되살린다.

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

macOS arm64, Apple M2 Pro, CPython 3.12.7, uv 0.9.26, setuptools 84.2.1과 `SOURCE_DATE_EPOCH=1796044549`를 사용했다. 별도 디렉터리 두 곳에 같은 Git 객체를 풀어 빌드했다. wheel 및 정규화된 sdist 해시는 각각 일치했다. 이전 라운드에서 같은 환경의 `maturin build --offline --locked --release`로 빌드해 설치한 두 native wheel을 사용했다. 코어 두 자산과 macOS native 두 자산은 `twine check --strict`를 통과했다.

| `0.1.0` 코어 자산 | SHA-256 |
| --- | --- |
| `veilkit-0.1.0-py3-none-any.whl` | `e40736d4b2ee1f5eeda3671e35bb662f111a26b9fe3c339f43b072205ab08075` |
| `veilkit-0.1.0.tar.gz` | `be6c69661b823aa8021e723cddfc41d4551042d2d92f9ade109a038b2c1b9e5d` |

### 코어 두 번 빌드하기

체크아웃 루트에서 실행한다. `VEILKIT_BUILD_PYTHON`에는 로컬 빌드용 Python을 지정한다. 승인된 버전 커밋에서 반복할 때는 `source_ref`를 해당 SHA로 바꾼다.

```sh
set -eu
root=$PWD
source_ref=e2f59f64fe5295672800d317615c56234af8d6e6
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

- Python 3.12.7에서 코어와 두 native wheel의 설치본에 `VEILKIT_FULL_CORPUS=1 VEILKIT_MIN_CORPUS_CASES=10000 python scripts/test_python.py -v`를 실행했다. 경계 시험을 포함해 307개가 통과했고 스킵은 0개다. 읽기 전용 고정 CPU NER을 `VEILKIT_NER_MANIFEST`로 지정했다. manifest SHA-256 `61b55b92854ab1742bb3770ba47caf073ec20db1e2177020d09e9c809544a2c0`과 모델·토크나이저 해시를 대조했다. `test_pinned_cpu_ner`가 통과했다. 이전 라운드에서 10,000건 하한만 유지하고 전체 코퍼스 설정을 빼면 탐지와 암호화 시험이 500건에서 모두 실패하는 것을 확인했다. native XLSX Rust 시험 7개가 통과했고 formats crate의 Rust 시험은 0개다.
- Latin-1·Windows-1252 DOCX 링크 22개를 본문과 동일한 토큰으로 치환했고 원래 표기로 복원했다. `6eeb199`에서는 r3 반례 3개와 추가 17개가 가려지지 않았고 2개는 거절됐다. openpyxl·umya의 XLSX도 4개씩 동일한 왕복을 확인했다.
- 재구성한 기존 변이 59개와 이번에 추가한 7개를 모두 검출했다. R13과 UTF-8 뷰만 생략한 변이는 UTF-8과 CP949 양쪽에서 유효한 `%C3%81ngel+Ruiz`를 가리지 못해 실패했다. 새 경계 시험은 `%5BJos%E9%5D`에서 이름 양옆의 이스케이프를 보존하며, 바이트 위치를 잘못 계산하는 변이는 이 시험에서 실패했다. [외부 링크 회귀 시험](../../packages/veilkit/tests/test_external_link_views.py)
- macOS의 Python 3.12.7과 3.14.7 각각에서 `python scripts/check_core_distribution.py <dist> 0.1.0` 전체 모드가 통과했다. 로컬 캐시에 풀린 의존 배포물로 오프라인 wheelhouse를 구성했다. 새 venv의 코어 설치, pickle·텍스트 투영, Office extras의 CPU 의존성 해결, wheel·sdist의 암호화 SQLite 재개방·잘못된 키 거절·원문 복원과 README 예제를 확인했다.
- 018 스모크의 A는 `a96cf10` 기본 정책과 로컬 후보 wheel 기본 정책을, B는 후보의 다중 지역 정책 off/on을 비교했다. 버전·전체 소스 SHA·wheel SHA-256을 지정해 설치본과 Git 소스의 패키지 바이트를 확인했다. 두 비교 × 네 부하 × warm/cold에서 16개 측정 쌍과 예열을 완료했다. 총 96회 기대 출력이 일치했다. 스모크의 예산 판정값은 모두 null이다. [018 환경 설정](../../benchmarks/ko_prose/cpu-candidate-perf/README.ko.md)

### 공개 링크 거절 재측정

r2 보고서의 일곱 범주를 따라 합성 링크 24개를 각각 DOCX에 넣었다. 공개 링크와 별도로 본문에 합성 이름을 탐지시켰다. 보고서에 개별 값이 생략된 사례에는 같은 범주의 합성 값을 썼다.

| 링크 범주 | `a8f2320` 거절 | `6eeb199` 거절 | r3 후속 거절 |
| --- | --- | --- | --- |
| UTF-8·ASCII | 0/7 | 0/7 | 0/7 |
| EUC-KR | 7/7 | 0/7 | 0/7 |
| Latin-1 | 3/3 | 3/3 | 0/3 |
| UTF-16 | 1/1 | 1/1 | 1/1 |
| 바이너리·추적 | 2/2 | 2/2 | 1/2 |
| NUL·레거시 `%u` | 2/2 | 2/2 | 2/2 |
| 리터럴 퍼센트 | 0/2 | 0/2 | 0/2 |
| 합계 | 15/24 | 8/24 | 4/24 |

통과한 링크의 대상 문자열은 모두 원래 표기와 일치했다. 추적 파라미터 `%A3%B5%C9`도 Latin-1 텍스트로 유효하고 알려진 원문이 없어 통과했다. 남은 네 건은 서유럽 인코딩으로 해석해도 제어 문자가 있는 UTF-16 표본, NUL이 있는 두 표본, 레거시 `%u` 표본이다. 알려진 원문을 수집하지 않은 문서는 세 버전에서 각각 0/24가 거절됐다.

### Office 반복 원문 벤치마크

`python benchmarks/office_repeats/measure.py`로 같은 Python과 의존성에서 가림·직렬화·키셋 저장을 버전별로 10회 계측했다. 실행 순서를 뒤집어 5회씩 두 차례 실행했다. 기존 DOCX·XLSX 부하에는 외부 링크와 내장 XLSX가 없다. 별도 DOCX 부하에는 본문에서 한 번 탐지한 `John Smith`를 `/contact/{i}?q=John+Sm%2569th&lang=%C8%AB`로 300개 링크에 반복했다. 두 버전 모두 300개 이름을 치환하고 공개 질의값 `lang`을 보존했다.

| 입력 | `8dd79a7` 중앙값 | r3 리뷰 기준 `6eeb199` 중앙값 | r3 후속 중앙값 | r3 리뷰 기준 대비 |
| --- | --- | --- | --- | --- |
| DOCX 6,000문단 | 0.1730초 | 0.1685초 | 0.1760초 | +4.45% |
| XLSX 20,000행 | 0.8015초 | 0.8205초 | 0.8125초 | −0.98% |
| DOCX 외부 링크 300개 | — | 0.1184초 | 0.1560초 | +31.76% |

## 남은 검증과 발행 판단

- 최종 확인에서 리뷰어는 `6eaf261`의 develop 병합이 가능하다고 판정했다. blocking·major는 0건이었다.
- 후속 시험은 세 인코딩 해석이 동시에 일치할 때 입력 순서와 무관하게 UTF-8 토큰을 사용하는지, 미정의 Windows-1252 바이트가 C1 제어 문자로 해석될 때 키셋 저장 전에 거절하는지 확인했다. W6·W12 변이를 각각 검출했고, 설치본 전체 시험 308개가 고정 NER과 합성 코퍼스 10,000건을 포함해 통과했다. [외부 링크 회귀 시험](../../packages/veilkit/tests/test_external_link_views.py)
- 릴리스 CI의 Linux Python 3.13과 OS별 Python 3.14 `core-smoke`를 확인한다. Python 3.13 로컬 인터프리터가 없었고, 3.14는 위 macOS 설치 검사까지 완료했다. Linux와 Windows에서 같은 sdist에 같은 epoch로 정규화를 적용해 SHA-256을 비교한다. 로컬 Seatbelt는 Docker 소켓 연결도 차단했다.
- 최종 번호를 승인하면 버전과 lock 8개를 대조하고 실제 버전 커밋의 코어 재현 빌드, native 포함 3플랫폼 자산 8개, 새 canary·리허설 및 018 정식 계측을 검증한다. 018은 1분 load ≤ 4에서 30쌍을 측정해 1 MiB warm P95 증가율 ≤ +20%를 판정한다.
- D2에는 [r3 보고서의 D2 주의사항 요약](#pooka-d2-주의사항-r3-요약)을 전달한다. 버전·채널·발행은 관제와 사용자가 결정한다.

## POOKA D2 주의사항 r3 요약

`review-followup-r3.md`의 “POOKA D2 주의사항 (병합과 분리)”를 요약했다. 보고서의 판정은 당시 검토한 `6eeb199` 기준이다.

- 레거시 링크의 미지원 표기나 안전하지 않은 치환은 `ValueError`가 될 수 있다. D2에선 링크를 UTF-8로 변환하는 안내를 연결한다. 이번 후속으로 Latin-1·Windows-1252도 확인하며, 다른 인코딩으로 우연히 해석된 문자가 알려진 원문과 일치하면 추가 가림이 생길 수 있다. 가려진 링크는 원래 표기로 복원한다. [Office 반복 원문 계약](../../README.md#repeated-originals-in-office-documents)
- 최종 확인에서 Shift_JIS·GBK·Big5·KOI8-R·Latin-1 이외의 ISO-8859로 쓴 이름이 경고 없이 링크에 남을 수 있음을 확인했다. 리뷰 표본에서 ISO-8859-7만 `6eeb199`의 거절에서 `6eaf261`의 통과로 바뀌었다. [지원 인코딩과 잔류 위험](../../README.md#repeated-originals-in-office-documents)
- 두 음절 원문은 `이사`가 `이사회`에 포함된 경우처럼 탐지 유형 전반에서 과가림이 가능하다. PPTX와 XLSX bulk는 문서 전체 일관 치환 범위 밖이다. 내장 객체를 확인하는 범위는 `embeddings/`의 한 단계 `.xlsx`이며, 다른 내장 문서와 OLE·미리보기 이미지는 평문을 포함할 수 있다. [반복 원문 대조 결과](../../benchmarks/office_repeats/README.ko.md)
- 실제 릴리스 CI에서 `checked: 10000`, Python 3.13과 Linux·Windows 경로, OS별 sdist 바이트를 확인한다. D2는 `8dd79a7` wheel 핀으로 진행 중이며 병합 후 실제 병합본 wheel SHA-256으로 재고정한다. [POOKA pin 갱신 절차](rc3-release.ko.md#pooka-010--rc3-pin-pr)
