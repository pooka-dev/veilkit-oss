# HWPX 가역 가림의 잔존 기준선

261130_012 · macOS arm64, CPython 3.12.7, lxml 6.1.3. `origin/develop`의 `2c1c5c5fd91f9d01a6f4fd8132df2cd593dd61c1`에 있는 `veilkit.documents.hwpx.veil`을 기본 탐지 정책, `mode="pii"`, `token_mode="key"`로 실행했다. 원본과 가림본, 키 기반 복원본을 별도 ZIP/XML 리더로 검사했다. 두 원본 SHA-256은 실행 전후 같았다.

## 재현

저장소 루트에서 합성 파일과 결과를 임시 디렉터리에 만든다. 생성기는 `clean-control.hwpx`, `seeded-surfaces.hwpx`, `embedded-image.hwpx`와 표식 목록을 만든다. 입력 두 건의 ZIP/XML 구조는 각 표면을 분리해 검사할 수 있도록 최소화했다. 한컴에서 저장한 입력과 실제 열기 검증은 수동 검증 항목이다. [한컴 HWPX 구조](https://tech.hancom.com/hwpxformat/) · [한컴 OWPML 모델](https://github.com/hancom-io/hwpx-owpml-model)

```sh
fixture=packages/veilkit/tests/fixtures/hwpx_reviewed_share
out=$(mktemp -d)
python3 "$fixture/generate.py" "$out"
uv run --locked --package veilkit --extra hwpx python "$fixture/replay_legacy.py" "$out"
python3 -I -S "$fixture/check_residue.py" "$out/clean-control.hwpx" "$out/markers.json"
python3 -I -S "$fixture/check_residue.py" "$out/seeded-surfaces.legacy-veiled.hwpx" "$out/markers.json"
python3 -I -S "$fixture/check_residue.py" "$out/embedded-image.legacy-veiled.hwpx" "$out/markers.json"
```

`legacy-baseline.json`에는 단계별 표식 ID와 위치, 검사 불가 멤버, 공개 값·구조 관찰이 들어간다. 독립 검사기의 기대 종료 코드는 위 순서대로 `0`, `1`, `1`이다. `0`은 검사한 표면에서 알려진 표식이 없다는 뜻이다. `1`은 잔존이나 검사 불가 표면이 있다는 뜻이다. `2`는 잘못된 ZIP/XML 또는 표식 목록 등 입력 오류다.

검사기는 멤버 이름과 ZIP 주석, XML 텍스트·속성·주석·처리 명령·네임스페이스, 같은 OWPML 문단의 연속 텍스트 런, UTF-8/UTF-16 BOM 텍스트를 검색한다. 유니코드 NFKC와 casefold를 적용하고 속성값과 멤버 이름의 URL 이스케이프 변형도 검사한다. PNG에는 압축하지 않은 `tEXt` 청크에 표식을 심었다. 불투명 멤버에서 찾은 평문 바이트는 별도 잔존으로 내보내며, 그 멤버는 검사 불가 목록에도 남긴다. 픽셀·내장 개체·임의 인코딩 분석, ZIP/XML 컨테이너의 모든 바이트에 대한 검증, HWPX 스키마 및 참조 적합성 확인은 이후 공유 검증에서 다룬다.

## 위치별 관찰

| 표면과 위치 | develop 가림본 | 키 기반 복원본 |
| --- | --- | --- |
| 본문 분할 런 `Contents/section0.xml`, `p[1]/run` | 표식 없음 | 본문 문단에서 복원 |
| 표 셀 `section0.xml`, `tbl/tr/tc/subList` | 표식 없음 | 같은 셀에서 복원 |
| 머리말 `section0.xml`, `ctrl/header/subList` | 표식 없음 | 복원 |
| 꼬리말 `section0.xml`, `ctrl/footer/subList` | 표식 없음 | 복원 |
| 각주 `section0.xml`, `ctrl/footNote/subList` | 표식 없음 | 복원 |
| 메모 본문 `section0.xml`, `fieldBegin/subList` | 표식 없음 | 복원 |
| 메모 작성자 속성 `section0.xml`, `fieldBegin/parameters/stringParam` | **잔존** | 그대로 유지 |
| 삭제 이력 텍스트 `section0.xml`, `t/deleteBegin`의 뒤 텍스트 | 표식 없음 | 삭제 이력 내에서 복원 |
| 변경 이력 작성자 `Contents/header.xml`, `trackChangeAuthor/@name` | **잔존** | 그대로 유지 |
| 문서 작성자 `Contents/content.hpf`, `metadata/meta[1]`의 XML 문자 참조 | **잔존** | 그대로 유지 |
| 문서 분류 `Contents/content.hpf`, `metadata/meta[2]/@content`의 NFD 표식 | **잔존** | 그대로 유지 |
| 미리보기 텍스트 `Preview/PrvText.txt` (UTF-16 LE BOM) | 멤버 제거 | 제거 유지 |
| 미리보기 PNG `Preview/PrvImage.png` | 멤버 제거 | 제거 유지 |
| `container.xml`, `manifest.xml`, `content.hpf`의 프리뷰 경로·spine 참조 | 5개에서 0개 | 제거 유지 |
| ZIP 아카이브 주석과 `Contents/header.xml` 멤버 주석 | 2개 제거 | 제거 유지 |
| 별도 fixture의 `BinData/image1.png` | **`tEXt` 잔존**, 바이트 동일, 본체 검사 불가, 출력 생성 | 그대로 유지 |

`seeded-surfaces`는 입력 15개 표식 중 가림본에서 4개, 복원본에서 11개가 검출됐다. 공개 문장, 본문의 문단·문자 스타일 참조 (`2`, `4`, `5`), `(0, 0)` 표 셀 주소는 보존됐다. 한컴 페이지·서식 판정은 수동 검증에 남아 있다. 입력 SHA-256은 `seeded-surfaces`가 `1de3420ce50958476e402db8075d1c956a754a223fc183d00dfe4b19dc45ac5c`, `embedded-image`가 `5849f6e31d726554027f34e3c665e8240caaf353dbb4b8312224f5e0b78c09a4`다.

기존 004의 `office-residue.py`를 같은 develop 소스에서 임시 디렉터리로 다시 실행했다. 새 검사기로 그 HWPX 가림본에서도 `Contents/content.hpf`의 작성자 및 `BinData/a.png`의 `tEXt` 표식을 관찰했다. 본문·표 값의 복원과 생성 프리뷰·ZIP 주석 제거 결과가 004와 일치했다.

## 어댑터 통합 조건

- 검토된 greenling HWPX·공용 미리보기 커밋과 010·011 탐지 및 구간 계약을 먼저 확정한다. 실제 한컴 문서의 파트와 위치에 후보와 승인을 대응시킨다. 머리말·꼬리말, 각주, 메모, 변경 이력은 각각 실제 지원과 차단 경로를 확인한다.
- strict 공유본에서 작성자와 선택 메타데이터, 생성 프리뷰·참조와 ZIP 주석의 제거를 검증한다. 메모 속성, 이력 속성·삭제 텍스트 등은 문서 가시성과 승인 범위를 확인한다. 레거시의 일반 문단 탐색이 해당 텍스트를 바꾼다는 관찰만으로 지원 여부를 결정할 수 없다.
- 검사 불가 내장 미디어·객체, 미지원·알 수 없는 멤버, 서명·외부 참조와 구조 오류를 사전 차단한다. 출력과 키셋을 임시 상태에서 독립 재검사하고, 오류·취소·재시도 뒤 공유본·고아 키셋·중복이 없는지 확인한다.
- macOS·Windows 한컴에서 공개 값, 글꼴·표·페이지, 합성 응답의 로컬 복원을 확인한다. 012 실기기 합격 판정과 013 CPU 후보 평가는 별도의 인계 항목이다.
