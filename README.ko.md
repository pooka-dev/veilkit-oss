# Veilkit

[English](README.md) | [한국어](README.ko.md)

Veilkit은 텍스트와 문서를 로컬에서 가명처리하고 복원하는 Python 라이브러리입니다. 한국형 식별자를 포함한 정형 개인정보를 토큰으로 치환하고, 로컬 키셋에서 원문을 복원합니다. 이미지 가림은 지정한 픽셀을 덮어씁니다.

초기 개발 단계(`0.x`)로 공개 API는 바뀔 수 있습니다.

## 설치

Python 3.11 이상을 사용합니다. 저장소를 체크아웃한 뒤 루트에서 실행합니다.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install './packages/veilkit[encryption]'
```

Windows PowerShell에서는 `.\.venv\Scripts\Activate.ps1`로 환경을 활성화합니다. `./packages/veilkit`은 표준 라이브러리만 사용하는 텍스트 코어를, `./packages/veilkit[all]`은 기본 문서·이미지 어댑터와 키셋 암호화를 설치합니다. `./packages/veilkit[encryption,docx,hwpx]`처럼 필요한 옵션을 조합할 수 있습니다.

## 실행

아래 코드를 `quickstart.py`로 저장합니다.

```python
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory

from veilkit import SQLiteKeysetStore, detect, unveil, veil

source = "연락처 010-0000-0000, demo@example.com"
assert [match.kind for match in detect(source)] == ["PHONE", "EMAIL"]
key = token_bytes(32)

with TemporaryDirectory() as directory:
    db = Path(directory) / "keysets.sqlite3"
    masked = veil(source, SQLiteKeysetStore(db, key=key))
    print(masked.text)

    reopened = SQLiteKeysetStore(db, key=key)
    assert unveil(masked.text, masked.keyset_id, reopened) == source
    print("Exact restoration verified")
```

```sh
python quickstart.py
```

SQLite 키셋은 기본적으로 AES-256-GCM을 사용합니다. `[encryption]`을 설치하고 32바이트 무작위 키를 전달하세요. 나중에 복원하려면 가명처리한 텍스트, 키셋 ID, DB 파일을 보관하세요. 키는 OS 키체인이나 비밀 관리 서비스에 따로 보관합니다.

평문은 `SQLiteKeysetStore(path, plaintext=True)`로 명시적으로 선택합니다. 기존 평문 파일도 이 방식으로 열 수 있습니다. `migrate_keyset_store(old_path, new_path, key=key)`를 사용하면 키셋 ID를 유지하면서 기존 DB를 암호화한 새 파일로 복사합니다.

`[rocksdb]`는 디렉터리당 한 인스턴스를 쓰는 암호화 저장소를 추가합니다. 복원 위치는 `unveil_with_spans`, 편집된 산문의 조사·관사 보정은 `veilkit.prose.ProsePolisher`로 선택합니다.

`detect_pii`, `pseudonymize`, `restore`, `restore_with_spans`는 호환용 이름으로 계속 쓸 수 있습니다. 복원 가능한 파일 어댑터도 두 이름을 모두 제공하며, 새 `unveil`에서 기존 키셋을 열 수 있습니다.

## 가릴 범위 선택

기본 탐지 대상은 이메일, 한국 전화번호, 주민등록번호, 사업자등록번호, 카드번호, IPv4 주소입니다. 한국 계좌번호와 여권번호는 주변 키워드를 함께 확인합니다.

- 이름, 주소, 사번처럼 미리 아는 값은 `dictionary=DictionaryMatcher([...])`로 지정합니다. `veilkit[dictionary]`를 설치하세요.
- `nouns=True`는 Kiwi가 분류한 한국어 일반명사·고유명사·의존명사를 가립니다. 로컬 분석에 필요한 `kiwipiepy`를 별도로 설치하세요. [Kiwi 문서](https://bab2min.github.io/kiwipiepy/v0.24.0/kr/)
- `numbers=True`는 유니코드 십진 숫자로 적은 값을 가립니다. 부호, 천 단위 구분, 소수, 지수 표기를 지원합니다.

옵션을 함께 켤 수 있으며 파일 어댑터의 탐지 모드에서도 지원하는 텍스트에 적용됩니다. AI가 내용을 요약하거나 금액을 비교·합산해야 한다면 기본 탐지에 사전이나 필요한 열 범위를 더하는 편이 적합합니다. 명사와 숫자를 넓게 가리면 분석에 필요한 문맥과 값도 함께 사라집니다.

주소·우편번호, 생년월일, 사번·고객번호, 개인과 연결되는 건강·금융 기록도 가림 대상이 될 수 있습니다. 미리 아는 값은 사전에 넣고 구조화된 자료는 해당 필드를 지정하세요. [NIST 개인정보 식별 가이드](https://csrc.nist.gov/pubs/sp/800/122/final)

## 지원 포맷과 옵션

| 포맷 | 설치 | 범위 |
| --- | --- | --- |
| XLSX | `[xlsx]` | 셀 범위 편집. 네이티브 휠 설치 시 `engine="umya"`와 값 전용 `veilkit.xlsx_bulk` 사용 가능 |
| DOCX | `[docx]` | 지원하는 문단·표·머리글·바닥글의 텍스트 |
| HWPX | `[hwpx]` | OWPML 섹션 텍스트와 미리보기 제거 |
| CSV·Markdown | 네이티브 포맷 휠 | CSV 지정 필드와 CommonMark 리터럴 산문 |
| 이미지 | `[image]` | 지정 픽셀 영역 영구 가림 |

한국어 조사 보정에도 Kiwi를 사용합니다. PDF와 자동 OCR은 개발 중입니다. PPTX와 바이너리 HWP는 미지원입니다. [네이티브 XLSX 빌드](native/xlsx/README.md) · [네이티브 CSV·Markdown·PNG 빌드](native/formats/README.md)

`from veilkit import docx`로 DOCX 어댑터를 불러온 뒤 `docx.veil(path.read_bytes(), store)`로 가립니다. `result.data`와 `result.keyset_id`를 보관하고, 복원할 때는 같은 저장소를 사용해 `docx.unveil(result.data, result.keyset_id, store)`를 호출합니다.

### XLSX 데이터 행 가리기

```python
from veilkit import xlsx

masked = xlsx.veil(source_xlsx, store, mode="all_cells", header_rows=1)
restored = xlsx.unveil(masked.data, masked.keyset_id, store)
```

기본 openpyxl 엔진에서 `mode="all_cells"`는 헤더 아래에 값이 있는 셀을 모두 가립니다. 숫자, 날짜, 불리언, 오류 값, 수식도 포함합니다. `unveil`은 셀 전체의 토큰을 값과 타입으로 복원하며 필요하면 타입을 유지할 수 있는 숫자 서식을 적용합니다. `sheet`, `rows`, `columns`로 범위를 좁힐 수 있습니다. 공유 전에는 주석, 링크, 드롭다운 목록, 차트 캐시, 기타 통합 문서 메타데이터도 별도로 확인하세요.

`mode="all"`은 텍스트 셀 전체를 가립니다. 기본 탐지 모드에서 `numbers=True`를 쓰면 openpyxl의 숫자 셀도 가립니다. 선택형 umya와 bulk 엔진은 텍스트 셀에 탐지 옵션을 적용합니다.

## 성능

합성 워크로드별 macOS P95 지연시간과 macOS 호스트의 Linux 컨테이너에서 측정한 CPU 전용 메모리 사용량은 [성능 보고서](PERFORMANCE.md)에서 확인할 수 있습니다.

## 개발

```sh
uv run --locked --package veilkit --all-extras python -m unittest discover -s packages/veilkit/tests
uv build --package veilkit
```

## 릴리즈

GitHub 릴리즈와 TestPyPI·PyPI의 버전별 배포 방법은 [릴리즈 안내](RELEASING.md)에 정리되어 있습니다.

## 라이선스

Veilkit은 [MIT 라이선스](LICENSE)를 따릅니다. 선택형 Python 의존성은 각 라이선스에 따라 별도 설치됩니다. 네이티브 휠에는 Rust 의존성 고지가 포함됩니다. [제3자 라이선스](THIRD_PARTY_NOTICES.md)
