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

from veilkit import SQLiteKeysetStore, detect_pii, pseudonymize, restore

source = "연락처 010-0000-0000, demo@example.com"
assert [match.kind for match in detect_pii(source)] == ["PHONE", "EMAIL"]
key = token_bytes(32)

with TemporaryDirectory() as directory:
    db = Path(directory) / "keysets.sqlite3"
    masked = pseudonymize(source, SQLiteKeysetStore(db, key=key))
    print(masked.text)

    reopened = SQLiteKeysetStore(db, key=key)
    assert restore(masked.text, masked.keyset_id, reopened) == source
    print("Exact restoration verified")
```

```sh
python quickstart.py
```

SQLite 키셋은 기본적으로 AES-256-GCM을 사용합니다. `[encryption]`을 설치하고 32바이트 무작위 키를 전달하세요. 나중에 복원하려면 가명처리한 텍스트, 키셋 ID, DB 파일을 보관하세요. 키는 OS 키체인이나 비밀 관리 서비스에 따로 보관합니다.

평문은 `SQLiteKeysetStore(path, plaintext=True)`로 명시적으로 선택합니다. 기존 평문 파일도 이 방식으로 열 수 있습니다. `migrate_keyset_store(old_path, new_path, key=key)`를 사용하면 키셋 ID를 유지하면서 기존 DB를 암호화한 새 파일로 복사합니다.

`[rocksdb]`는 디렉터리당 한 인스턴스를 쓰는 암호화 저장소를 추가합니다. 복원 위치는 `restore_with_spans`, 편집된 산문의 조사·관사 보정은 `veilkit.prose.ProsePolisher`로 선택합니다.

## 지원 포맷과 옵션

| 포맷 | 설치 | 범위 |
| --- | --- | --- |
| XLSX | `[xlsx]` | 셀 범위 편집. 네이티브 휠 설치 시 `engine="umya"`와 값 전용 `veilkit.xlsx_bulk` 사용 가능 |
| PDF | `[pdf]` | PyMuPDF 기반 텍스트 처리와 지정 스캔 영역 가림. 단순 디지털 PDF에는 `[pdf-oxide]` 선택 가능 |
| DOCX | `[docx]` | 지원하는 문단·표·머리글·바닥글의 텍스트. `[docx-oxide]` 설치 후 `engine="office-oxide"` 선택 가능 |
| HWPX | `[hwpx]` | OWPML 섹션 텍스트와 미리보기 제거 |
| CSV·Markdown | 네이티브 포맷 휠 | CSV 지정 필드와 CommonMark 리터럴 산문 |
| 이미지 | `[image]` | 지정 영역 영구 가림. `[ocr]` 자동 탐지는 개발 중 |

`[dictionary]`는 리터럴 사전 탐지, `[polish-ko]`는 로컬 한국어 조사 분석을 추가합니다. OCR은 macOS에서 Apple Vision, Windows·Linux에서 RapidOCR ONNX를 사용합니다. RapidOCR은 로컬에 준비한 탐지 모델과 한국어 인식 모델을 사용합니다. PPTX와 바이너리 HWP는 미지원입니다. [네이티브 XLSX 빌드](native/xlsx/README.md) · [네이티브 CSV·Markdown·PNG 빌드](native/formats/README.md)

`from veilkit import docx`로 DOCX 어댑터를 불러온 뒤 `docx.pseudonymize(path.read_bytes(), store)`로 가명처리합니다. `result.data`와 `result.keyset_id`를 보관하고, 복원할 때는 같은 저장소와 엔진을 사용해 `docx.restore(result.data, result.keyset_id, store)`를 호출합니다.

### DOCX 성능

macOS ARM64(Apple M2 Pro)에서 200문단 합성 문서를 왕복 처리한 P95는 기본 python-docx **31.81ms**, 선택형 Office Oxide **38.69ms**였습니다. 각 경로는 출력 검증 20회를 통과했습니다. 측정에는 암호화 SQLite 키셋 저장과 복원이 포함됩니다.

## 개발

```sh
uv run --locked --package veilkit --extra all python -m unittest discover -s packages/veilkit/tests
uv build --package veilkit
```

합성 키셋으로 지원 저장소를 재검증하려면 SQLite와 RocksDB 경로를 지정합니다.

```sh
uv run --locked --package veilkit --extra rocksdb python -m benchmarks.local_keysets \
  --backend sqlite-current --backend rocks-veilkit --sizes 100 --samples 3 --warmups 1 \
  --out /tmp/veilkit-keysets.json
```

## 라이선스

Veilkit은 [MIT 라이선스](LICENSE)를 따릅니다. `[pdf]`, `[pdf-oxide]`, `[all]`로 설치되는 PyMuPDF에는 AGPL-3.0 또는 Artifex 상용 조건이 적용됩니다. [PyMuPDF 라이선스](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)
