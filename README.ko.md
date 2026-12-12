# Veilkit

[English](README.md) | [한국어](README.ko.md)

Veilkit은 GPU 없이 CPU만으로 텍스트·문서·이미지의 민감한 값을 로컬에서 가리는 Python 라이브러리입니다. 키셋으로 원래 값이나 파일을 복원합니다.

초기 개발 단계(`0.x`)로 공개 API는 바뀔 수 있습니다.

## 설치

Python 3.11 이상을 사용합니다. 저장소를 체크아웃했다면 루트에서 다음 명령을 실행합니다.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install './packages/veilkit[encryption]'
```

Windows PowerShell에서는 `.\.venv\Scripts\Activate.ps1`로 환경을 활성화합니다.

필요한 포맷의 옵션을 추가합니다. 예: `'./packages/veilkit[encryption,docx,image]'`, 전체는 `[all]`. [버전별 설치](RELEASING.md#build-and-release-on-github)

## 성능

macOS ARM64(Apple M2 Pro), CPython 3.12.7, CPU만 사용해 측정한 P95입니다. 왕복 시간은 암호화 키셋 저장과 복원을 포함합니다.

| 작업 | P95 |
| --- | ---: |
| 탐지, 약 1 MiB 텍스트(탐지 대상 없음) | 0.38 ms |
| DOCX 왕복, 200문단 | 31.8 ms |
| PPTX 왕복, 25슬라이드 | 35.1 ms |
| XLSX 값 전용 내보내기, 20,000행(Rust) | 1.38 s |
| CSV 왕복, 20,000행(Rust) | 77.4 ms |
| 이미지 영구 가림, 1080p(Rust) | 12.7 ms |

GPU 없는 1 GB·2코어 컨테이너에서 100,000행 XLSX 값 전용 내보내기 1건의 최대 메모리는 242 MB(Rust)입니다. [전체 성능 보고서](PERFORMANCE.md)

## 실행

### 텍스트

`quickstart.py`로 저장하고 `python -X utf8 quickstart.py`로 실행합니다.

```python
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory

from veilkit import Policy, SQLiteKeysetStore, detect, unveil, veil

source = "Call +1 202-555-0134 or demo@example.com. 연락처 010-0000-0000"
assert [match.kind for match in detect(source)] == ["PHONE", "EMAIL"]
# 기본 규칙은 Universal입니다. Policy.kr()는 한국 전화번호와 식별자 형식을 더합니다.
policy = Policy.kr()
assert [match.kind for match in detect(source, policy=policy)] == ["PHONE", "EMAIL", "PHONE"]
key = token_bytes(32)

with TemporaryDirectory() as directory:
    db = Path(directory) / "keysets.sqlite3"
    masked = veil(source, SQLiteKeysetStore(db, key=key), policy=policy)
    assert "010-0000-0000" not in masked.text and "demo@example.com" not in masked.text
    print(masked.text)

    reopened = SQLiteKeysetStore(db, key=key)
    assert unveil(masked.text, masked.keyset_id, reopened) == source
    print("Exact restoration verified")
```

가린 결과, 키셋 ID, DB 파일을 보관합니다. 키는 OS 키체인 등에 따로 보관합니다.

### 문서

`[docx]`가 필요합니다. `store`는 `SQLiteKeysetStore("keysets.sqlite3", key=key)`처럼 열어 둔 키셋 저장소입니다. XLSX·PPTX·HWPX·PDF·CSV·Markdown 어댑터도 같은 `veil` / `unveil` 방식을 따릅니다. 어댑터의 기본값은 Universal 규칙이며, 한국 전화번호와 식별자 형식도 가리려면 `policy=Policy.kr()`를 전달합니다.

```python
from pathlib import Path

from veilkit.documents import docx

masked = docx.veil(Path("input.docx").read_bytes(), store)
Path("masked.docx").write_bytes(masked.data)
restored = docx.unveil(masked.data, masked.keyset_id, store)
```

### 이미지

`[image]`가 필요합니다. 같은 `store`로 지정한 픽셀 영역을 가리고 복원합니다.

```python
from pathlib import Path

from veilkit import image

source_image = Path("input.png").read_bytes()
regions = [image.Region(left=20, top=30, right=120, bottom=60)]
masked = image.veil(source_image, store, regions=regions)
assert image.unveil(masked.data, masked.keyset_id, store) == source_image
```

## 지원 포맷

| 포맷 | 옵션 |
| --- | --- |
| 텍스트 | 없음 |
| DOCX, PPTX, HWPX, XLSX | `[docx]`, `[pptx]`, `[hwpx]`, `[xlsx]` |
| PDF(이미지 전용 출력) | `[pdf]` |
| CSV, Markdown | `veilkit-native-formats`(Veilkit과 같은 버전) |
| PNG, JPEG, WebP | `[image]` |

탐지 정책, 길이 기반 방식, LLM 요청, OCR 등 세부 옵션은 [가이드](GUIDE.ko.md)에 있습니다.

## 개발

```sh
uv run --locked --package veilkit --all-extras python scripts/test_python.py
uv build --package veilkit
```

자세한 내용은 [가이드](GUIDE.ko.md#개발), 배포는 [릴리즈 안내](RELEASING.md)를 참고하세요.

## 라이선스

[MIT](LICENSE). [제3자 라이선스](THIRD_PARTY_NOTICES.md)
