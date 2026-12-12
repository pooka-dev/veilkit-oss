# Veilkit 가이드

[English](GUIDE.md) | [한국어](GUIDE.ko.md) · [README](README.ko.md)

세부 옵션과 동작을 설명합니다. 설치와 실행 예시는 [README](README.ko.md)를 먼저 확인하세요.

## 키셋

SQLite 키셋은 기본적으로 AES-256-GCM을 사용합니다. `[encryption]`을 설치하고 32바이트 무작위 키를 전달하세요. 나중에 복원하려면 가명처리한 텍스트, 키셋 ID, DB 파일을 보관하세요. 키는 OS 키체인이나 비밀 관리 서비스에 따로 보관합니다.

평문은 `SQLiteKeysetStore(path, plaintext=True)`로 명시적으로 선택합니다. veilkit 0.3 이하에서 만든 키셋 저장소는 0.4에서 열 수 없습니다. 열면 `ValueError`가 발생하며 저장된 키셋은 바뀌지 않습니다.

키를 바꾸거나 평문 저장소를 암호화하거나 SQLite와 RocksDB 사이에서 키셋을 옮기려면 두 0.4 저장소를 열고 `copy_keysets(source, destination)`를 호출하세요. 예: `copy_keysets(SQLiteKeysetStore(old_path, key=old_key), SQLiteKeysetStore(new_path, key=new_key))`. 대상 저장소는 비어 있어야 합니다. 복사는 전부 되거나 하나도 되지 않고, 이미 발급한 토큰은 그대로 복원되며, 만료된 키셋은 건너뛰고, 복사한 키셋 수를 돌려줍니다. 암호화 저장소를 평문 저장소로 복사하려면 `allow_plaintext=True`가 필요합니다.

`[rocksdb]`는 디렉터리당 한 인스턴스를 쓰는 암호화 저장소를 추가합니다. 복원 위치는 `unveil_with_spans`, 편집된 산문의 조사·관사 보정은 `veilkit.prose.ProsePolisher`로 선택합니다.

`unveil_with_spans(...).report.unrestored`는 복원 후에도 남은 토큰을 복원된 문자열의 위치와 이유로 알려 줍니다. 이유는 이 키셋이 텍스트로 복원할 수 없는 `missing`, 다른 키셋의 `other_keyset`, 손상된 `malformed`입니다. 보고에는 원래 값이 들어가지 않습니다. 남은 토큰이 없으면 `report.complete`가 참입니다. 0.4에서 0.3 이름 `detect_pii`, `pseudonymize`, `restore`, `restore_with_spans`, `PiiMatch`, `DetectionPolicy`, `PII_KINDS`, `PseudonymizedText`/`PseudonymizedFile`과 `mode="pii"`를 제거했습니다.

### 키 기반과 길이 기반 방식

`token_mode`는 `veil`이 값을 어떻게 가리고 `unveil`이 어떻게 복원할지 선택합니다. 가릴 대상은 `mode`와 `policy`로 정합니다.

| `token_mode` | 가림과 복원 |
| --- | --- |
| `"key"` (기본값) | 가릴 값을 키셋에 연결된 토큰으로 바꿉니다. 주변 문장을 수정하거나 옮겨도 토큰을 보존하면 복원할 수 있습니다. |
| `"length"` | 가리기 대상마다 원문과 같은 문자 수의 `X`를 넣습니다. 가린 텍스트나 파일 바이트를 그대로 보관하고, 복원할 때 같은 키셋 ID와 `token_mode="length"`를 전달합니다. |

```python
text = "연락처: demo@example.org"
masked = veil(text, store, token_mode="length")
assert len(masked.text) == len(text)
assert unveil(masked.text, masked.keyset_id, store, token_mode="length") == text
```

길이는 Python 문자열의 `len`으로 계산합니다. 가린 결과에는 가려진 내용의 길이 정보가 남습니다. 두 방식 모두 같은 키셋 저장소와 암호화 설정을 사용합니다.

길이 기반 방식은 `unveil_with_spans`와 CSV, DOCX, ENV, HWPX, JSON/JSONL, Markdown, PPTX, XLSX, XLSX Bulk에서 지원합니다. 문서는 메타데이터를 포함한 원본 파일 전체를 키셋에 저장하고 바이트 단위로 복원합니다. XLSX의 숫자·날짜·수식 등은 파서가 읽은 값의 문자열 표현 또는 수식의 길이를 사용합니다.

Markdown은 가린 결과가 기존 참조 링크를 새로 활성화하는 등 CommonMark 문서 구조를 바꾸면 오류를 반환합니다. 이 경우에는 키 기반을 사용할 수 있습니다. 선택형 조사·관사 보정도 키 기반에서 지원합니다. 이미지는 아래의 픽셀 영역 API를 사용합니다.

## LLM 텍스트 요청

`veilkit.llm.ConversationVeil`과 `veil_request`로 Anthropic Messages, OpenAI Responses, Chat Completions의 텍스트를 가립니다. 같은 대화에서 토큰을 재사용하며 스트리밍 응답은 `StreamUnveiler`로 복원합니다. `ConversationVeil()`은 Universal 규칙을 쓰며, 지역 형식을 더하려면 `ConversationVeil(policy=Policy.kr())`처럼 정책을 전달합니다.

`python -m veilkit.gateway --help`에서 루프백 게이트웨이 설정을 확인할 수 있습니다. 클라이언트 인증을 공급자에게 전달하고 VeilKit 탐지 정책으로 텍스트를 가립니다. 기본은 Universal 규칙이며 `--regions KR,US`나 `Gateway(..., policy=Policy.kr())`로 지역을 더합니다. 이미지·PDF·파일·오디오 블록은 기본적으로 `[VeilKit: image omitted]` 같은 텍스트 안내로 바꿔 모델이 첨부가 빠졌다는 것을 알 수 있게 합니다. `--attachments reject`를 지정하면 이전 버전처럼 요청을 거부합니다. `--attachments mask`는 `image`, `pdf` extras가 필요하며 인라인 PNG·JPEG·WebP·PDF에 Tesseract OCR을 실행해 텍스트에서 가릴 값을 덮고 새 PNG나 이미지 전용 PDF를 보냅니다. 검사할 수 없는 첨부와 가리기에 실패한 첨부는 생략합니다. `veil_request`도 `attachments=`와 OCR `recognizer=`로 같은 동작을 선택합니다. Claude Code가 도구를 쓸 때 덧붙이는 `caller`(`{"type": "direct"}`만), 정해진 형태의 `tool_addition`·`tool_removal` 블록, 도구 검색 결과의 `tool_reference`, Anthropic 웹 검색 도구와 같은 대화에서 업스트림이 발급한 검색 결과를 허용합니다. Claude Code는 표시 복원이 기본이며, 로컬 훅이 표시 묶음 경계에서 잘린 토큰도 복원합니다. OpenAI 기본값은 `tools`입니다. 모델 텍스트에는 토큰이 남고 함수 호출 인수는 복원되어 Codex가 원래 값으로 로컬 도구를 실행합니다. `--mode none`은 모든 곳에 토큰을 남기고 `--mode full`은 텍스트도 복원합니다.

`ConversationVeil(numeric_mode="preserve_type", numeric_keys=("amount", "*_id"))`와 `--numeric-args preserve_type --numeric-keys amount,*_id`는 도구 호출 데이터의 민감한 숫자와 일치하는 키 아래 숫자를 요청 실패 대신 대화 범위의 합성 숫자로 보냅니다. 합성 숫자는 타입·부호·자릿수·소수 자릿수를 유지하며, 도구 호출 입력의 JSON 숫자로만 복원하고 텍스트에서는 복원하지 않습니다. 합성 숫자로 계산한 값과 모델이 셸 명령 같은 문자열에 옮겨 적은 숫자는 복원되지 않으므로, JSON 숫자 인수를 받는 도구에 이 모드를 씁니다. 이미 가린 값은 `repeat_kinds`의 종류만 이후 대화 텍스트에서 반복해 가리며, 기본값은 `CURRENCY`, `DATE` 같은 `veilkit.llm.CONTEXTUAL_KINDS`를 제외합니다. 게이트웨이는 `--packs`, `--glossary PATH`(줄마다 `용어` 또는 `용어<TAB>종류`), `--allow PATH`, `--token-mode semantic`, `--repeat-kinds EMAIL,DATE`(또는 `none`)도 받습니다. 토큰에서 복원한 값은 클라이언트가 다시 보내면 종류와 관계없이 이후 요청 텍스트에서 다시 가립니다. `ConversationVeil.restore_with_report(text)`는 복원되지 않은 대화 토큰과 텍스트에 남은 합성 숫자(`synthetic_number`)를 원문 없이 보고합니다. API 키 예시와 모의 테스트를 제공하며, 기존 구독 로그인 연동은 실제 클라이언트에서 확인해야 합니다. [Claude Code](integrations/claude-code/README.md) · [Codex](integrations/codex/README.md)

## AI 채팅용 로컬 키셋

`veilkit[encryption]`을 설치하고 사용자 컴퓨터의 앱에서 채팅방마다 `LocalKeysetSession`을 하나 만듭니다. 가리기 코드에는 `task.writer`, 로컬 복원 코드에는 `task.reader`를 전달합니다. 모델에 보낼 데이터는 가린 결과입니다. 작업마다 별도의 AES-256-GCM 키를 임의로 생성하며, 키와 암호문은 세션을 만든 프로세스의 메모리에 둡니다. 이 핸들은 신뢰하는 앱 구성 요소에 작업 단위 권한을 부여합니다. 신뢰하지 않는 코드는 별도의 프로세스 권한으로 격리합니다. [OWASP 암호화 저장 가이드](https://cheatsheetseries.owasp.org/cheatsheets/Cryptographic_Storage_Cheat_Sheet.html)

```python
from veilkit import LocalKeysetSession, unveil, veil

room = LocalKeysetSession()

async def complete_turn(prompt, ask_model):
    with room.task(ttl_seconds=180) as task:
        masked = veil(prompt, task.writer)
        reply = await ask_model(masked.text)
        return unveil(reply, masked.keyset_id, task.reader)

# 로컬 앱의 채팅방 종료 이벤트에 room.close를 연결합니다.
```

| 앱에서 일어난 일 | 키셋 처리 |
| --- | --- |
| 작업 성공 후 결과 복원 완료 | 작업 컨텍스트가 `finish()`를 호출합니다. 기본값 `retention="task"`는 즉시 파기합니다. `retention="room"`은 쓰기 권한을 회수하고 방 종료나 만료 시까지 복원을 허용합니다. |
| 요청 실패 또는 취소 | 작업 컨텍스트가 예외가 발생한 작업의 키셋을 즉시 파기합니다. 별도 취소 처리기에서는 `task.destroy()`를 호출합니다. |
| 채팅방 종료 | `room.close()`가 진행 중인 작업과 보관 중인 작업의 키셋을 모두 파기합니다. 방 컨텍스트를 벗어날 때도 같은 처리가 이루어집니다. |
| 유효 시간 만료 | 프로세스가 실행될 때 로컬 타이머가 정리하며 읽기와 쓰기 시에도 기한을 검사합니다. `ttl_seconds`는 작업 생성부터 적용되며 기본값은 900초입니다. 앱 재개 이벤트에는 `room.purge_expired()`를 연결해 지난 기한을 확인합니다. |

파기하면 이후 읽기와 쓰기 권한을 회수하고 메모리의 키와 암호문 참조를 해제합니다. 취소 시점에 복원 값이 이미 읽혔다면 앱에서 진행 중이던 응답도 버립니다. Python `fork` 훅을 지원하는 환경에서는 자식 프로세스가 상속된 키셋 참조를 정리합니다. 이미 복원한 값·채팅 기록·기존 영구 저장소 사본과 OS 스왑·덤프는 앱과 OS에서 별도로 관리합니다. [NIST 매체 소거 가이드](https://csrc.nist.gov/pubs/sp/800/88/r2/final)

기본값으로는 골라 가린 텍스트나 셀 값, 길이 기반 텍스트의 구간 위치, `image.veil(..., restore_mode="pixels")`에서 가린 픽셀만 저장합니다. 파일 전체가 필요한 문서 길이 기반과 `image.veil(..., restore_mode="original")`은 `room.task(allow_file_snapshots=True)`로 작업별 허용이 필요합니다. 종료됐거나 만료된 작업에 접근하면 `KeysetClosedError`가 발생합니다.

## 가릴 범위 선택

정책을 생략하거나 `Policy()`를 주면 Universal 규칙을 적용합니다. 이메일, IPv4·IPv6, MAC 주소, Luhn을 통과하고 2–6·9로 시작하는 카드번호, EU·EEA·영국 IBAN, `+` 국가번호로 쓴 전화번호, `account`·`acct`·`계좌` 같은 단서 뒤 24자 안의 계좌번호, `passport`·`여권` 뒤의 한국 `M12345678` 형식 여권번호, 한국어·영어 필드명이 여기에 속합니다. 다른 형식의 여권번호는 `Passport:` 같은 필드명이 필요합니다. 지역의 국가 식별자와 국내 전화 형식은 `Policy.kr()`, `Policy.us()`, `Policy.uk()`, `Policy.eu()`, `Policy.ca()`, `Policy.au()` 또는 `Policy.for_regions("KR", "US")`로 더합니다. 프리셋은 `Policy.kr(korean_prose=True)`처럼 다른 `Policy` 옵션을 함께 받습니다.

`KR` 규칙은 `070` 인터넷전화와 하이픈을 넣은 `15xx·16xx·18xx` 전국 대표번호도 탐지합니다. [한국 번호 탐지 측정](PERFORMANCE.md#korean-phone-and-financial-detection)

```python
from veilkit import Policy, detect, unveil, veil

policy = Policy.for_regions(
    "KR", "EU", "US", "UK", "CA", "AU",
    languages=("en", "ko"),
    word_level="low",
)
text = "Name: Avery Example; 생년월일: 2000-02-29; Amount: 42.50"
matches = detect(text, policy=policy)
masked = veil(text, store, policy=policy)
assert unveil(masked.text, masked.keyset_id, store) == text
```

- `regions`는 Universal 규칙에 더할 지역 규칙을 고르며 기본값은 없음입니다. `languages`는 필드명, 단어 탐지, 이메일 앞뒤의 한국어 연락처 표기 처리 언어를 고르며 기본값은 영어와 한국어입니다. `Policy.eu(languages=("ko",))`로 EU 식별자 규칙과 한국어 필드명을 함께 사용할 수 있습니다. `korean_prose`와 `korean_finance`에는 `KR` 지역이, `korean_prose`에는 `ko` 언어도 필요합니다. 그렇지 않으면 `ValueError`가 발생합니다.
- `kinds`는 가릴 항목을 선택합니다. 내장 탐지기의 항목은 `BUILTIN_KINDS`에 있습니다. 사용자 탐지기는 `PROJECT_CODE` 같은 자체 이름을 쓸 수 있습니다. 이름은 영문 대문자로 시작하고 ASCII 대문자·숫자·밑줄만 쓰며 64자 이하입니다. 형식만 검사하므로 `EMIAL`처럼 내장 이름을 잘못 쓰면 아무것도 탐지하지 않습니다. 선택한 이름을 `BUILTIN_KINDS`와 사용자 탐지기의 종류와 대조하세요. 예를 들어 `kinds={"NAME", "ADDRESS", "DATE_OF_BIRTH"}`로 세 항목을 선택하며, 빈 컬렉션을 주면 탐지 모드에서 일치 항목이 없습니다.
- `builtins=False`는 내장 탐지기를 모두 끕니다. `dictionary=`와 `detector=`의 결과만 남습니다. 이 정책에 내장 탐지기가 필요한 옵션(`word_level`, `numbers`, `korean_prose`, `korean_finance`, `sensitive_fields=True`, 비어 있지 않은 `packs`)을 함께 주면 거부하며, `detect`도 `nouns=True`나 `numbers=True`를 거부합니다.
- `priority=("PROJECT_CODE", "EMAIL")`는 겹친 탐지 구간의 항목을 정합니다. 목록에 있는 항목이 없는 항목보다 우선하고 앞의 항목이 뒤의 항목보다 우선합니다. 목록에 없는 항목은 내장 순서를 따릅니다. 겹친 구간은 여전히 하나로 합쳐 가립니다. 내장 순서에서는 `사번:`·`Account number:` 같은 필드명 뒤의 값과, 한국 금융기관명이나 계좌 표기가 붙은 계좌번호가 같은 숫자에 맞는 형식 전용 규칙(미국 사회보장번호, 한국 주민등록번호 등)보다 항목 결정에서 앞섭니다. 미국 은행명과 `sort code` 같은 영어 라우팅 단서는 국가 식별자 형식에만 앞서며, 그 뒤의 전화번호 형식 숫자는 `PHONE`으로 가립니다. `account`·`acct` 바로 뒤 숫자는 `ACCOUNT`입니다. 유효한 카드번호도 이 필드명 값과 같은 단계에 있어 `Account number` 같은 필드명 뒤나 은행명 옆에서 `CARD`로 남습니다. 카드번호가 카드보다 앞선 종류(정책이 찾는 주민등록번호·사업자등록번호·국가 신분번호 형식, IBAN, 이메일 주소·`Email` 필드)의 결과와 한 구간으로 합쳐지면 카드번호는 물러나고, 합친 구간에 필드명 값이나 기관명·계좌 표기가 붙은 계좌번호가 있으면 그 종류, 없으면 앞선 종류가 됩니다. `Policy.kr()`에서 `Account number: 9001011234563`은 `ACCOUNT`, `9001011234563`만 있으면 `RRN`입니다.
- 정책이나 함수 호출에 `numbers=True`를 주면 유니코드 십진 숫자, 부호, 천 단위 구분, 소수, 지수 표기를 가립니다. 기본값에서는 분석에 필요한 일반 수치를 보존합니다.
- `packs`는 내장 옵트인 비PII 팩(`PACK_NAMES = ("secrets", "business_finance", "url", "date", "code")`, 기본값 `()`)을 켭니다. 예를 들어 `Policy(packs=("secrets", "business_finance"))`는 API 키·JWT·PEM 개인키·인증 URL·금액·비율·회계 분기·계약 ID를 Universal 규칙과 함께 탐지하며, `builtins=False`와는 함께 쓸 수 없습니다.
- 구조화·표·Markdown 확장: `veilkit.json`(JSON/JSONL, 하위 트리 매칭 `include_paths`/`exclude_paths`, `$["a.b"]` 인용 키, `numeric_mode="preserve_type"`)과 `veilkit.env`(`.env`, `include_keys`/`exclude_keys`)를 제공합니다. `veilkit.csv`는 `delimiter`, `preview()`, 열 이름, 비연속 `rows`/`columns`, `column_policies`를, `veilkit.xlsx`(`openpyxl`)는 열 이름·비연속 `rows`/`columns`·명시 `cells`(`$B$2`, `Sheet!A2` 포함)·`column_policies`·시트 범위 옵트인 `mask_charts=True`를 지원합니다. CSV·XLSX에서 2-튜플 `(start, end)`는 1-기반 포함 범위, 리스트·집합(`[1, 3]`)은 개별 1-기반 인덱스를 선택합니다. JSON과 `.env` 값은 필드 이름과 함께 탐지하므로 `secrets` 팩의 `password=`나 `SSN:` 같은 라벨 규칙이 적용되고, 바뀌는 것은 값뿐입니다. `veilkit.json`은 바꾼 리터럴만 교체해 `unveil` 뒤에도 서식과 숫자 표기가 바이트 단위로 같습니다. 기본 `numeric_mode="token"`에서 탐지된 숫자나 `mode="all"`의 선택 숫자는 문자열 토큰이 되고, `unveil`이 원래 숫자로 되돌립니다. 공유 `VeilSession`은 이런 숫자를 거부합니다. `veilkit.markdown`은 `code_blocks`, `inline_code`, `links`, `tables`, `frontmatter` 옵트인 플래그(기본 `False`)를 제공하며, 단발 키셋은 `unveil` 시 기록된 표면을 자동 복원하고 공유 `VeilSession`은 파일별 플래그를 명시합니다.
- 미리 아는 이름·주소·내부 식별자는 `dictionary=DictionaryMatcher([...])`로 지정할 수 있습니다. `veilkit[dictionary]`를 설치하세요. 기존 `nouns=True`는 한국어 명사 탐지를 추가합니다.

### 한국어 자유문 검토 후보

`detect(text, policy=Policy.kr(korean_prose=True))`는 공문과 회의록에서 검토할 `NAME`·`ORG`·`ADDRESS` 구간을 제안합니다. 기본값은 `False`이며 `KR` 지역과 `ko` 언어가 필요합니다. 문맥 단서가 있는 세 음절 인명, 지정 접미사가 붙은 한 단어 기관명, 행정구역과 번호가 있는 주소를 모델이나 추가 패키지 없이 찾습니다.

후보 위치는 원문 Python 문자열의 시작 포함·끝 제외 인덱스이며 기존 Veilkit 토큰을 경계로 삼습니다. 후보가 기존 필드·식별자와 겹치면 기존 범위를 우선합니다. 사용자 정의 탐지에는 기존 병합 규칙을 적용합니다. 모호한 이름과 기관, 주소는 직접 검토하세요. [합성 평가와 재현 방법](benchmarks/ko_prose/README.ko.md)

### 단어 가림 단계

| `word_level` | 추가로 가리는 범위 |
| --- | --- |
| `none` | 단어 단계로 추가하는 구간 없음 |
| `low` | `Dr. Avery Example`, `예시봄 씨`처럼 지원하는 호칭·소개 문맥의 이름 추가 |
| `medium` | `low`에 로컬 분석기가 분류한 고유명사 추가 |
| `high` | `medium`에 일반명사와 한국어 의존명사 추가 |
| `xhigh` | 선택한 언어에 해당하는 한글·라틴 문자 단어 전체 |

`medium`과 `high`는 선택한 언어를 로컬에서 품사 분석합니다. 한국어는 `veilkit[ko]`를, 영어는 `veilkit[en]`과 `python -m nltk.downloader averaged_perceptron_tagger_eng`로 설치하는 영어 모델을 사용합니다. 분류는 주변 문맥에 따라 달라집니다. AI가 내용을 요약하거나 계산해야 한다면 정형 필드나 `low`부터 적용하고 필요한 경우에만 단어·숫자 가림을 확대합니다. [Kiwi 문서](https://bab2min.github.io/kiwipiepy/) · [NLTK 품사 분석 문서](https://www.nltk.org/api/nltk.tag.html)

### 지원 지역과 개인정보 항목

| 지역 | 지원하는 주요 형식 |
| --- | --- |
| Universal(항상 적용) | 이메일, IPv4·IPv6, MAC, Luhn을 통과하고 2–6·9로 시작하는 카드번호, EU·EEA·영국 IBAN 길이·체크섬, `+` 국가번호 전화번호, 단서 기반 계좌·여권, 필드명, `주민등록번호:`·`사업자등록번호:`·`SSN:`·`NINO:`·`NHS number:`·`SIN:`·`TFN:`·`PPSN:`·`DNI:`·`NIE:`처럼 라벨이 붙고 형식이 맞는 국가 식별자(값의 첫 식별자 뒤에 다른 글이 이어져도 적용) |
| `KR` | 전화번호, 주민등록번호, 사업자등록번호, 한국 금융기관·카드사 문맥 |
| `EU` | 지원 국가번호의 유럽 전화번호, 스페인 DNI·NIE 체크섬 |
| `US` | 사회보장번호(SSN), 북미 전화번호, 미국 은행·신용협동조합 이름 |
| `UK` | 영국 전화번호·우편번호, 국민보험번호(NINO) |
| `CA` | 캐나다 우편번호, 북미 전화번호 |
| `AU` | 호주 전화번호 |

`+` 국가번호 전화번호는 숫자가 10–15자리가 되는 마지막 숫자 묶음에서 끝나며 `42.50` 같은 소수 안에서는 끝나지 않습니다. 공백으로 이어진 뒤쪽 숫자 묶음은 일부 지역 전화 형식에서도 같은 구간에 들어갈 수 있습니다. 전화번호와 주변 수치는 `;` 같은 필드 구분자로 나누세요.

`KR`에서는 한국 금융기관과 카드사 이름을 번호 앞과 뒤에서 문맥 단서로 씁니다. 강한 은행명이나 계좌 필드 라벨이 있으면 공백 구분 계좌도 탐지합니다. 번호와 붙은 기관명은 같은 구간에 넣고 조사는 남깁니다. `KR`에서 Luhn 검증에 실패한 16자리는 강한 카드 단서가 번호에 붙어 있을 때 탐지합니다. Luhn을 통과해도 카드 결제망이 쓰는 첫 자리 2–6, 9로 시작하지 않는 숫자(13자리 밀리초 타임스탬프 등)도 같은 조건을 적용합니다. `KR`이 없으면 두 경우 모두 카드로 보지 않습니다. [KDPII 기준선과 평가](benchmarks/kdpii/README.ko.md)

`Policy.kr(korean_finance=True)`를 지정하면 텍스트와 문서에 확장 계좌·카드 탐지를 적용합니다. 숫자 묶음과 인접 금융기관·결제망을 확인하고 명시된 계좌 필드를 보존합니다. 완전한 카드 번호 뒤에 명시된 유효기간이나 수량이 있고 전체 숫자열이 Luhn을 통과하지 않으면 뒤쪽 표기를 남길 수 있습니다. 이 옵션은 기본값이 `False`이며 별도 의존성 없이 동작합니다. [공개 API 정확도와 처리 시간](PERFORMANCE.md#korean-phone-and-financial-detection)

정책 지역에서 `US`를 선택하면 미국 은행·신용협동조합 이름을 계좌 탐지에 사용합니다. `UK`·`EU`·`CA`·`AU`에서는 `sort code`, `BSB`, `transit number` 같은 공통 계좌·라우팅 단서를 사용합니다. 영어 단서는 선택한 지역에만 적용합니다. 머리글자나 기관 단어가 없는 신용협동조합 이름처럼 일반 단어로 읽히는 이름은 계좌·기관 단서가 번호에 붙어 있을 때만 계좌 탐지를 뒷받침합니다. [어휘 출처와 재현](scripts/lexicons/README.md)

한국어·영어 필드명으로 이름, 주소, 생년월일·출생지, 계좌·사번·고객번호·환자번호, 위치, 쿠키와 기기 식별자 등을 가릴 수 있습니다. 값은 다음 필드나 레코드 구분자까지 이어지므로 주소에 들어간 쉼표는 값에 포함됩니다. 전화번호 옆에 다른 수치가 있으면 필드 구분자를 사용합니다. JSON 형식을 유지해야 한다면 레코드를 파싱한 뒤 선택한 필드의 값에 전체 가리기를 적용합니다.

EU 정책은 라벨이 붙은 건강·유전·생체정보, 인종·민족적 출신, 정치적 견해, 종교·철학적 신념, 노조 가입, 성생활·성적 지향, 범죄경력도 가립니다. 다른 지역에서도 `sensitive_fields=True`로 켤 수 있고 `False`로 끌 수 있습니다. GDPR은 다른 데이터와 연결해 개인을 식별할 수 있는 경우도 포함합니다. 가역 가명처리는 키셋을 통해 다시 식별할 수 있습니다. [GDPR 제4·9·10조 및 전문 30](https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng/) · [유럽위원회 개인정보 설명](https://commission.europa.eu/law/law-topic/data-protection/data-protection-explained_en)

탐지는 문서화된 형식과 필드명을 기준으로 합니다. 필드명 없이 들어오는 민감한 산문이나 업무 고유 식별자는 사전에 추가하거나 해당 내용을 전체 가리기로 처리할 수 있습니다. [NIST 개인정보 식별 가이드](https://csrc.nist.gov/pubs/sp/800/122/final)

기본 이메일 규칙은 점으로 구분된 유니코드 주소 일부를 DNS 조회 없이 탐지합니다. IPv6 주소를 가릴 때 대괄호, 포트, CIDR 접미사는 보존하고 유효한 영역 식별자(zone ID)는 IP 구간에 포함합니다. 단독 `::` 주소는 대괄호로 감싸고, 문장에 붙은 주소는 구분자를 쓰면 경계가 명확합니다.

`[phone]`을 설치하고 `detector=PhoneMatcher("GB")`를 전달하면 해당 지역의 국내 표기와 국제 표기를 추가로 탐지합니다. `PhoneMatcher()`는 `+`로 시작하는 국제 표기를 추가합니다. 기존 규칙도 함께 적용됩니다. libphonenumber 단독 검증에서 영국 지역 유선번호 표본은 모두 일치했고, Ofcom 드라마용 이동전화 번호는 제외됐습니다. [탐지 실측](PERFORMANCE.md#international-detection)

`detect`, `veil` 또는 텍스트 문서 어댑터의 `detector=`에 `Match(start, end, kind)`를 반환하는 함수를 전달할 수 있습니다. 함수는 셀이나 문단 등 원문 텍스트 단위를 받으며, 위치는 Python 문자열의 시작 포함·끝 제외 인덱스입니다. 정책에 `kinds`를 명시하면 사용자 정의 탐지에도 적용합니다. 겹치는 탐지 구간은 합치고 항목은 정책의 `priority`로 정하며, 제공한 구간이 기존 토큰의 경계를 넘으면 `ValueError`가 발생합니다.

### 프로젝트 DB에 저장한 가리기 규칙 사용

사용자·조직·문서 템플릿별로 정규식과 XLSX 범위를 DB에 저장할 수 있습니다. 가리기 요청에서 권한이 확인된 범위의 규칙을 읽고, 정규식을 한 번 컴파일해 탐지기로 넘깁니다. 아래 예시는 앱이 규칙을 이미 불러와 검증했고 VeilKit 키셋 저장소를 열었다고 가정합니다.

```python
import re

from veilkit import Match
from veilkit.documents import xlsx

# 프로젝트 DB에서 읽은 예시 레코드
rule = {
    "pattern": r"\bCUST-[0-9]{6}\b",
    "sheet": "고객",
    "rows": [2, 1000],
    "columns": [2, 2],
}
pattern = re.compile(rule["pattern"])

def detector(text):
    for match in pattern.finditer(text):
        if match.start() < match.end():
            yield Match(match.start(), match.end(), "CUSTOM")

scope = {
    "sheet": rule["sheet"],
    "rows": tuple(rule["rows"]),
    "columns": tuple(rule["columns"]),
}
preview = xlsx.preview(source_bytes, **scope, detector=detector)
result = xlsx.veil(source_bytes, store, **scope, detector=detector)
```

이 규칙은 `고객` 시트의 B2:B1000을 검사합니다. 미리보기로 셀 주소와 원문 구간을 확인할 수 있습니다. 지정 범위에서 값이 있는 모든 셀을 위치로 가리려면 기본 openpyxl 엔진에 `mode="all_cells"`를 지정합니다. PII 모드에서 범위 안에 탐지된 식별자는 통합 문서의 다른 위치에서도 같은 값이 가려질 수 있습니다.

프로젝트 DB에는 규칙과 버전을 저장합니다. 가린 결과와 `result.keyset_id`를 연결해 저장하고 복원에 필요한 키셋을 보관합니다. 규칙이 바뀐 후에도 이전 결과는 연결된 키셋으로 복원합니다. 사용자가 입력한 정규식은 문법을 검증하고 실행 시간을 제한합니다.

### 텍스트 가림 검토

`analyze_text(text, policy_version=...)`로 키셋 없이 후보를 얻습니다. `approve_text_review(text, plan, policy_version=..., keep=..., add=...)`에 유지할 후보의 정확한 `(start, end)`와 수동으로 가릴 `Match`를 전달합니다. 수동 구간은 유지한 후보와 겹칠 수 있어, 후보를 유지하고 더 넓거나 옮긴 구간을 추가하면 경계를 조정할 수 있습니다. 실제로 가릴 구간인 수동 구간과 유지하지 않은 후보끼리는 겹칠 수 없고, 끝과 시작이 맞닿을 수 있습니다. 수동 구간 아래의 유지 후보는 그 구간을 바꾼 토큰의 출력 위치를 보고합니다. `apply_text_review(text, approval, store, policy_version=...)`가 승인된 가림을 적용합니다.

결과의 `spans`는 각 구간의 원문과 출력 위치, 종류, 출처, 가림 또는 유지 결정, 키 방식의 순번을 제공합니다. 위치는 Python 문자열의 시작 포함·끝 제외 인덱스입니다. JavaScript에서 강조하려면 각각 원문과 출력의 UTF-16 인덱스로 변환합니다. 가린 구간이 없으면 `keyset_id`는 `None`입니다. 기본 `detect` 모드는 기존 토큰을 보호하고, `all` 모드는 기존 토큰을 포함한 전체 입력을 대상으로 합니다.

계획과 승인은 같은 로컬 프로세스에서 관리합니다. 탐지 설정·사전·모델이 바뀌면 앱의 `policy_version`을 바꿉니다. 원문이나 정책 버전이 바뀌면 다시 검토해야 합니다. [합성 사용 예제](GUIDE.md#review-text-before-veiling)

`project_text_review(text, approval, policy_version=..., replace=...)`는 아직 정식 배포 전이며 `develop` 체크아웃과 다음 canary 사전 배포에서 사용할 수 있습니다. 앱이 자체 치환 문자열이나 토큰을 관리할 때 사용합니다. `replace(original, candidate)`는 원문 순서대로 가리기로 승인된 구간에서 각각 한 번 호출되며, 빈 문자열을 포함해 문자열을 반환합니다. 유지 구간은 그대로 출력됩니다. `TextReviewProjection`의 `text`와 `spans`로 투영 결과와 원문·출력 좌표를 얻을 수 있습니다. 투영의 `ordinal`은 모두 `None`입니다.

투영은 콜백 실행 전에 원문·정책 버전·계획 형식·승인 무결성을 검사합니다. 빈 값이나 문자열이 아닌 `policy_version`을 포함한 검증 실패는 `TextReviewValidationError`(`ValueError`의 하위 타입)입니다. `text`·`approval`·`replace` 인수 타입과 콜백 반환 타입 오류는 `TypeError`입니다. 콜백이 발생시킨 예외는 그대로 전달합니다. VeilKit은 투영을 메모리에서 처리하며 키셋이나 임시 파일을 생성하지 않습니다. 앱이 콜백에서 발생시킨 변경과 토큰 저장·복원을 관리합니다. [투영 예제](GUIDE.md#project-with-your-own-replacements)

### JSON 계획으로 문서 검토

`veilkit.review`의 `analyze`, `approve`, `apply`는 명령행 실행과 검토 화면처럼 서로 다른 프로세스 사이에서 검토를 이어 갑니다. 계획과 승인은 후보 ID, 위치나 영역, 종류, 출처를 담은 JSON으로 직렬화하며 원문은 넣지 않습니다. `plan.to_json()`과 `ReviewPlan.from_json(...)`, `approval.to_json()`과 `ReviewApproval.from_json(...)`을 사용합니다.

`media_type`은 `text`(`str` 입력), `docx`, `hwpx`, `pptx`, `xlsx`, `csv`, `markdown`, `json`, `env`, `pdf`, `image`입니다. 텍스트와 문서 후보는 텍스트 단위 `unit`(어댑터의 재작성 순서상 번호)과 그 단위 안의 시작 포함·끝 제외 범위를 가지며, 어댑터가 알려 주면 `part`와 `location` 표시도 붙습니다. JSON 키와 `.env` 변수 이름은 원문이므로 이 후보에는 `part`(`json`, JSONL 물리 줄 `line:N`, `env`)만 붙습니다. PDF와 이미지는 `recognizer=`가 필요하고 OCR 영역 후보를 만듭니다. 수동 추가는 `ReviewAddition(kind, region=ReviewRegion(...))`입니다. 후보 ID는 계획 순서대로 `c1`, `c2`…, 수동 추가는 승인 순서대로 `m1`, `m2`…입니다.

`apply`는 다시 탐지하지 않습니다. `analyze`와 같은 탐지 인수와 단위 옵션(`options=`)을 넘깁니다. 키셋을 쓰기 전에 입력 SHA-256, `policy_version`, 정책과 탐지 인수의 지문, 단위 옵션 다이제스트, 모든 후보와 추가 범위가 그 단위 안에 있는지, 가릴 범위끼리의 겹침, 기존 토큰 경계를 확인합니다. 사용자 탐지기와 매처는 타입만 지문에 들어가므로 규칙 내용이 바뀌면 `policy_version`을 바꿉니다. 다른 프로세스나 사용자가 JSON을 고칠 수 있으면 `analyze`, `approve`, `apply`(또는 `redact`)에 16바이트 이상의 `seal_key=`를 넘겨 HMAC-SHA256 서명을 붙이고 확인합니다.

`ReviewOutcome`의 결정은 `veil`, `keep`, `propagated` 중 하나입니다. DOCX·HWPX·PPTX·XLSX는 가린 값의 반복을 공백·전각·단어 경계 변형까지 문서 전체에서 가리므로, `apply`는 출력과 입력을 비교해 범위가 바뀐 유지 후보를 `propagated`로 보고합니다. 텍스트 결과에는 출력 위치와 키 방식 순번이 있습니다. 가린 항목이 없으면 입력을 그대로 돌려주고 `keyset_id`는 `None`입니다. `veilkit.review.redact(source, approval, policy_version=...)`는 같은 확인을 거친 뒤 키셋 없이 단방향으로 적용하며 결과의 `keyset_id`는 `None`입니다. 텍스트와 문서 단위는 `options=`에 `style`, `label`, `preserve_newlines`, `width`를, PDF와 이미지 영역은 각 어댑터 `redact`의 옵션을 받습니다. 이 함수들은 일반적인 이름이 다른 가져오기와 겹치지 않도록 `veilkit.review`에 있고, `Review*` 클래스는 `veilkit`에서도 가져올 수 있습니다. 검토는 `column_policies`, JSON `numeric_mode`, XLSX `numeric_mode`·`date_mode`, 숫자 셀이 텍스트 단위가 아니어서 `numbers`를 켠 XLSX를 지원하지 않습니다. PDF 검토는 승인한 영역만 덮은 래스터 PDF를 씁니다. [사용 예제](GUIDE.md#review-documents-with-a-json-plan)

## 지원 포맷과 옵션

| 포맷 | 설치 | 범위 |
| --- | --- | --- |
| XLSX | `[xlsx]` | 셀 범위 편집. `veilkit-native-xlsx` 설치 시 `engine="umya"`와 값 전용 `veilkit.documents.xlsx_bulk` 사용 가능 |
| DOCX | `[docx]` | 지원하는 문단·표·머리글·바닥글의 텍스트 |
| PPTX | `[pptx]` | 슬라이드 본문·표·발표자 노트의 편집 가능한 텍스트. |
| HWPX | `[hwpx]` | OWPML 섹션 텍스트와 미리보기 제거 |
| PDF | `[pdf]` | 지원하는 텍스트 페이지에서 자동 탐지하거나 지정 영역을 가림. 결과는 이미지 전용 PDF |
| CSV·Markdown | 코어 + 선택형 `veilkit-native-formats` | CSV/TSV 지정 필드(구분자·열 이름·비연속 행/열·열별 정책)와 CommonMark 산문 및 옵트인 코드 블록·인라인 코드·링크·GFM 표·Frontmatter |
| JSON / JSONL | 코어 (`veilkit.json`) | 키·구조 보존 JSON/JSONL 값 가림, 하위 트리 경로 필터, 선택형 숫자 타입 유지 변환 |
| `.env` | 코어 (`veilkit.env`) | 주석·인용·멀티라인·`export ` 보존 `KEY=VALUE` 가림 및 글롭 키 필터 |
| 이미지 | `[image]` | 지정 픽셀 영역을 복원 가능하게 가리거나 영구 가림 |

한국어 조사 보정에도 Kiwi를 사용합니다. PDF·이미지는 OCR로 검토할 가림 후보 영역을 찾을 수 있습니다. 바이너리 HWP는 미지원입니다. [네이티브 XLSX 빌드](native/xlsx/README.md) · [네이티브 CSV·Markdown·PNG 빌드](native/formats/README.md)

`from veilkit.documents import docx`로 DOCX 어댑터를 불러온 뒤 `docx.veil(path.read_bytes(), store)`로 가립니다. `result.data`와 `result.keyset_id`를 보관하고, 복원할 때는 같은 저장소를 사용해 `docx.unveil(result.data, result.keyset_id, store)`를 호출합니다. 기존 `from veilkit import docx`도 사용할 수 있습니다.

텍스트, DOCX, HWPX, CSV, Markdown, XLSX, XLSX bulk의 `mode="detect"`에서 같은 `policy`를 사용합니다. 탐지와 관계없이 가리려면 `mode="all"`을 선택합니다. 일반 텍스트는 입력이 비어 있지 않으면 `detect`가 `ALL` 구간을 반환하고 `veil`이 전체를 가립니다. DOCX·HWPX는 탭 등의 문서 제어 요소로 구분된 텍스트 구간에 적용됩니다. Markdown은 일반 산문을 가리며 마크업과 구간 경계의 구두점·기호·공백을 유지합니다. CSV·XLSX는 지정 범위의 필드·텍스트 셀에 적용됩니다. 복원에는 결과와 키셋을 사용합니다.

PowerPoint는 `veilkit.documents`에서 `pptx`를 불러와 키 기반 모드로 `pptx.veil(data, store)`과 `pptx.unveil(result.data, result.keyset_id, store)`을 사용합니다. 여러 서식으로 나뉜 한 문단의 문자열도 연결해 탐지하며 삽입 그림은 원본 바이트를 보존합니다. Office 수식이나 차트·SmartArt 등 표 이외의 그래픽 프레임이 있으면 `ValueError`가 발생합니다. 링크 대상·주석·설명 메타데이터에는 민감정보가 남을 수 있습니다. 파일 미리보기와 캐시된 제목 목록은 제거합니다.

Markdown은 정책 유무와 무관하게 인라인 강조 구간을 이어서 탐지하며 현재 네이티브 포맷 휠이 필요합니다. 단어 안 강조는 단어와 이어지므로 `prefix*user@example.org*suffix`는 세 부분을 모두 가리고 `*` 표시는 남깁니다. [네이티브 빌드 안내](native/formats/README.md)

### Office 문서의 반복 원문

DOCX·HWPX·XLSX는 처음 탐지한 원문을 문서 전체의 지원 텍스트에서 찾아 가립니다. 예를 들어 본문의 `담당자 정하늘에게`에서 탐지한 이름은 앞쪽 각주나 XLSX의 탐지 범위 밖 셀에서도 치환됩니다. HWPX의 미리보기는 제거합니다. 전체 셀·문단 선택 및 일반 숫자 선택으로 가린 값은 해당 범위에만 적용합니다. 식별자로 탐지된 숫자에는 반복 검사를 적용합니다. 사본을 다시 읽어 사용자 텍스트·검사 대상 수식·숫자 셀·외부 링크 대상에 탐지 원문이 남아 있으면 키셋을 저장하기 전에 `ValueError`를 발생시킵니다.

자체 금고를 쓰는 앱은 `KnownValueMatcher(values, normalization=ValueNormalization())`를 문서당 한 번 만들 수 있습니다. `spans(text)`는 치환 범위, `residues(text)`는 검증할 때 발견한 잔류 범위를 원본 문자열의 시작 포함·끝 제외 오프셋으로 돌려줍니다. `reject_residue(text)`는 잔류 시 예외를 발생시킵니다. 두 음절 한글 값의 문법 경계는 `spans`에 적용됩니다. `residues`는 알려진 두 음절 전체가 포함된 위치를 모두 찾아 `팀장김구`, `故김구`, `김구1`의 이름도 보고합니다. Office 치환은 탐지 유형에 관계없이 이 범위를 사용하므로 `이사`가 금고에 있으면 일반 단어 `이사회`, `상임이사`에 포함된 두 음절도 가려집니다. 새 위치의 토큰 복원에는 업데이트된 어댑터가 필요합니다. [매칭 규칙·호출 경로·검증 결과](benchmarks/office_repeats/README.ko.md)

문서 전체에서 반복 원문을 가릴 때 메일 주소와 HTTP(S) 경로·질의·프래그먼트에는 본문과 같은 토큰을 URI 형식으로 인코딩해 넣습니다. 원래 표기, 최대 네 단계의 퍼센트 인코딩, 퓨니코드 레이블의 유니코드 표기를 검사합니다. 퍼센트 바이트는 UTF-8, CP949(EUC-KR 포함), Latin-1, Windows-1252로 각각 대조합니다. 디코딩 단계마다 `+`를 그대로 둔 표기와 공백으로 바꾼 표기를 확인합니다. 지원 인코딩으로 해석할 수 있고 알려진 원문이 없는 링크는 그대로 둡니다. Latin-1 또는 Windows-1252로만 해석되는 구간에 탭이나 줄바꿈 이외의 제어 문자가 있으면 거절합니다. 퍼센트 인코딩된 NUL, 레거시 `%uXXXX` 표기, 다섯 단계 이상의 인코딩, 유효하지 않은 퓨니코드 레이블, 해석이 모호하게 겹치거나 레이블 또는 퍼센트 이스케이프 중간을 잘라야 하는 치환은 키셋 저장 전에 `ValueError`를 발생시킵니다. 같은 파트에서 관계 ID와 대상 문자열이 유지된 경우 복원 시 원래 퍼센트 바이트 표기를 되살립니다. 호스트 등 주소 권한부나 지원하지 않는 스킴에 원문이 있으면 해당 사본을 거절합니다.

Shift_JIS, GBK, Big5, KOI8-R, Latin-1을 제외한 ISO-8859 계열 등 미지원 문자셋으로 퍼센트 인코딩된 이름은 본문에서 탐지했더라도 경고 없이 링크에 남을 수 있습니다. 리뷰 표본에서 ISO-8859-7 링크는 서유럽 디코더 추가 후 거절에서 통과로 바뀌었습니다. 나머지 미지원 표본은 이전에도 통과했습니다.

차트에 직접 내장된 `embeddings/*.xlsx` 통합문서는 지원 셀·텍스트·외부 관계 대상에서 부모 문서가 탐지한 값의 잔류를 한 단계 검사한다. 내장 통합문서에만 있는 새 개인정보, 내부에 다시 내장된 파일, 내장 `.xlsm`과 `.docx`, OLE 개체, 임의 바이너리와 미리보기 이미지에는 사본 검증을 통과해도 평문이 남을 수 있다.

#### 선택 밖 반복값

`mode="all"`은 선택한 단위만 통째로 가립니다. `docx`, `hwpx`, `pptx`, `xlsx`(openpyxl, umya)의 `veil`이나 `redact`에 `repeat_all=True`를 더하면 선택하지 않은 셀·시트·슬라이드, 메모, 속성, 링크 대상, 차트 캐시처럼 파일의 다른 곳에 있는 같은 값도 같은 토큰으로 가립니다: `veilkit.xlsx.veil(data, store, columns=["Name"], mode="all", repeat_all=True)`. 가린 단위는 앞뒤 공백을 빼고 가리며, 문자나 숫자가 두 개 이상 있으면 알려진 값이 됩니다. 이 옵션은 `mode="all"`이 필요하고 `xlsx_bulk`는 받지 않습니다. 수식(조건부 서식 포함)·시트 이름·정의 이름·피벗 캐시·Word 필드 명령·차트 참조의 값은 바꾸지 않고 `ValueError`로 거부합니다. 큰 통합 문서에서는 시간이 두 배, 메모리가 세 배까지 늘 수 있습니다. DOCX·HWPX·PPTX의 `mode="all"`은 모든 문단을 가리므로 `Page` 같은 라벨도 알려진 값이 되어 거부될 수 있습니다. 좁힌 선택과 함께 쓰세요.

### 파일명 가리기

`veilkit.veil_filename(name, store)`는 파일명 하나의 값을 의미형 토큰으로 가리고 확장자(앞의 `.tar` 포함)는 둡니다. 탐지할 때 `_`는 공백으로 봅니다. `veil_filename("Minutes ann@example.org.pdf", store)`는 `Minutes VK_1a2b3c4d_EMAIL_1.pdf`를 담은 `VeiledText`를 돌려주고, `veilkit.unveil(result.text, result.keyset_id, store)`가 원래 이름을 돌려줍니다. 영문자·숫자·`_`에 붙은 값은 이어진 구간 전체가 토큰이 되므로, `Kim Minsu`를 찾는 탐지기를 넘기면 `Kim_Minsu_contract.docx`는 `VK_…_PERSON_1.docx`가 됩니다. 마지막 점부터는 항상 확장자로 보므로 `ann@example.co.uk`는 `ann@example.co`만 가리고 `.uk`는 남습니다. 경로 구분자, 제어 문자, `.`·`..`, 키 방식 토큰 프로필, 255 UTF-8 바이트를 넘는 결과는 `ValueError`입니다. 문서와 키셋을 공유하려면 의미형 `VeilSession`을 `store`로 넘깁니다.

### 편집 가능한 문서의 탐지 미리보기

`docx.preview(data)`, `hwpx.preview(data)`, `pptx.preview(data)`, `xlsx.preview(data)`, `csv.preview(data)`, `json.preview(data)`, `env.preview(data)`는 각 포맷의 텍스트를 읽고 `veil(..., mode="detect")`와 같은 탐지 옵션을 적용합니다. `TextMatch(part, unit, start, end, kind)`는 각 편집 단위의 시작을 포함하고 끝을 제외하는 Python 문자열 범위를 반환합니다. 파일 쓰기와 키셋 생성은 `veil`에서 수행합니다. 사용자 정의 탐지기의 `kind`도 미리보기에 표시되므로 원문 대신 고정된 유형 이름을 사용합니다.

DOCX의 `part`는 `body`, `header:N`, `footer:N`입니다. `N`은 패키지 안의 머리글·바닥글 파트를 1부터 센 순서이며 `headerN.xml` 파일 번호나 구역별 머리글 종류가 아닙니다. HWPX의 `part`는 섹션 파일 경로입니다. `p2.1`은 해당 파트 둘째 문단의 첫 편집 그룹입니다. XLSX는 기본 openpyxl로 읽어 `sheet:1`처럼 시트 순서와 `A2` 같은 셀 주소를 반환합니다. 기본 쓰기 경로와 같은 시트·행·열·헤더 범위를 지정할 수 있습니다.

### PDF 가리기

`./packages/veilkit[pdf,encryption]`을 설치하고 `veilkit.documents`에서 `pdf`를 불러옵니다. `pdf.page_kinds(data)`는 페이지별로 `"text"` 또는 `"no-text"`를 반환합니다. `pdf.redact(data)`는 텍스트를 자동 탐지하고, 필요하면 `policy` 또는 `detector`를 받습니다. 이미 탐지한 객체를 제거한 뒤 사용자 정의 탐지기를 다시 호출할 수 있습니다. 자동 가림은 지원하는 텍스트 객체로만 구성된 페이지에 적용됩니다. 스캔본이나 이미지·벡터 도형·태그가 섞인 페이지, 지원하지 않는 글꼴은 `regions=[pdf.Region(0, 40, 80, 240, 105)]`처럼 영역을 직접 지정합니다. 영역 좌표는 표시된 페이지 왼쪽 위를 기준으로 하며, 단위는 PDF 좌표 단위(보통 포인트)입니다. 첫 페이지 번호는 0입니다.

`pdf.redact`는 PDF 좌표 단위당 2픽셀(일반적으로 144 DPI)의 이미지 전용 PDF를 생성합니다. 원본 텍스트 레이어, 메타데이터, 대화형 폼, 주석, 첨부를 복사하지 않습니다. 자동 탐지는 추출된 문자가 화면의 글자와 일치해야 작동합니다. 글꼴의 유니코드 매핑이 화면과 다르거나 추출 과정에서 식별자가 분리되면 영역을 직접 지정합니다. 자동 가림은 탐지된 텍스트 객체 전체를 렌더링 전에 제거하므로, 같은 객체에 담긴 주변 텍스트도 사라질 수 있습니다. 공유 전에 가린 페이지를 확인하세요.

`pdf.veil(data, store, ...)`은 같은 방식으로 가리고 원본 전체를 파일 스냅샷을 허용한 키셋 저장소에 보관합니다. `pdf.unveil(result.data, result.keyset_id, store)`로 원본을 바이트 단위로 복원합니다. 암호화 PDF는 지원하지 않으며, 입력과 출력은 각각 16 MiB로 제한됩니다. 페이지 수, 텍스트 길이, 렌더링 픽셀 수에도 제한이 있습니다.

### OCR로 가릴 영역 찾기

이미지에는 `[image]`, PDF에는 `[pdf,image]`를 설치합니다. Tesseract 명령과 언어 데이터가 설치돼 있으면 `pdf.preview_ocr(data, recognizer=ocr.Tesseract())`나 `image.preview_ocr(data, recognizer=ocr.Tesseract())`로 후보를 찾습니다. `ocr`은 `veilkit`에서 불러옵니다. 한국어 양식은 한영 언어 데이터를 설치하고 `ocr.Tesseract(languages="eng+kor")`를 사용합니다. 한국어 항목명은 기본으로 인식합니다. 주민등록번호·사업자등록번호·한국 전화번호 형식도 찾으려면 `policy=Policy.kr()`를 전달합니다. 양식에 항목이 흩어져 있으면 인식기에 `page_segmentation=11`을 지정해 후보를 확인할 수 있습니다. 사용자 정의 인식기는 방향을 보정한 PNG를 받아 읽기 순서대로 `ocr.Word`를 반환합니다.

결과에 탐지 종류, 영역, 선택적인 0–1 신뢰도가 담깁니다. 사용자 정의 탐지기의 `kind`는 고정된 유형 이름을 사용합니다. PDF는 화면 기준 페이지 좌표와 0부터 시작하는 페이지 번호를, 이미지는 방향 보정 후 픽셀 좌표를 사용합니다. 후보를 검토하고 같은 원본의 `redact`나 `veil`에 선택한 영역을 전달합니다. PDF의 `pages`는 OCR 대상만 선택하며, 출력은 문서 제한을 적용해 전체 PDF를 처리합니다. 후보가 비어 있어도 OCR이 글자를 놓쳤을 수 있습니다. PDF 미리보기의 기본 여백은 렌더링 기준 4픽셀입니다. 글자 경계가 번진 경우 `padding`을 늘리고, 값과 항목명이 붙어 있으면 줄일 수 있습니다. 이미지 미리보기의 기본 여백은 2픽셀입니다. 이미지에서 확인한 경계를 그대로 적용하려면 가림 함수에 `padding=0`을 전달합니다.

### XLSX 데이터 행 가리기

```python
from veilkit.documents import xlsx

masked = xlsx.veil(source_xlsx, store, mode="all_cells", header_rows=1)
restored = xlsx.unveil(masked.data, masked.keyset_id, store)
```

기본 openpyxl 엔진에서 `mode="all_cells"`는 헤더 아래에 값이 있는 셀을 모두 가립니다. 숫자, 날짜, 불리언, 오류 값, 수식도 포함합니다. `header_rows=0`으로 설정하고 `sheet`, `rows`, `columns`를 생략하면 첫 행부터 모든 시트의 셀이 대상입니다. `unveil`은 셀 전체의 토큰을 값과 타입으로 복원하며 필요하면 타입을 유지할 수 있는 숫자 서식을 적용합니다. 공유 전에는 주석, 링크, 드롭다운 목록, 차트 캐시, 기타 통합 문서 메타데이터도 별도로 확인하세요.

`mode="all"`은 텍스트 셀 전체를 가립니다. 탐지 모드에서 `numbers=True`를 쓰고 정책에서 `NUMBER`를 선택하면 openpyxl의 숫자 셀도 가립니다. 선택형 umya와 bulk 엔진은 텍스트 셀에 탐지 옵션을 적용합니다. `xlsx_bulk.veil`은 텍스트 셀만 내보내 숫자 셀을 그대로 남기므로, 호출이나 정책이 숫자를 선택하면 `ValueError`가 발생합니다.

### 이미지 가리고 복원하기

`veilkit[image,encryption]`을 설치하고 [실행 예시](README.ko.md#실행)의 암호화 저장소를 사용합니다. 원본 이미지 바이트와 가릴 영역의 좌표를 전달합니다.

```python
from veilkit import image

regions = [image.Region(left=20, top=30, right=120, bottom=60)]
masked = image.veil(source_image, store, regions=regions)
assert image.unveil(masked.data, masked.keyset_id, store) == source_image
```

`image.parse(source_image)`는 표시 방향으로 보정한 RGB 이미지를 반환합니다. 좌표 원점은 왼쪽 위이며 오른쪽·아래쪽 경계 픽셀은 기본 좌표 범위에서 제외합니다. 가리기에는 기본으로 2픽셀 여백을 더합니다. 단일 프레임 PNG·JPEG·WebP를 최대 16 MiB, 2,000만 픽셀까지 입력할 수 있습니다. 선택형 Rust 엔진은 단일 프레임 8비트 RGB·RGBA PNG를 지원합니다. [Pillow 방향 보정 문서](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html#PIL.ImageOps.exif_transpose) · [네이티브 빌드](native/formats/README.md)

`image.veil`은 새로 생성한 PNG를 반환합니다. 기본값 `restore_mode="original"`은 메타데이터를 포함한 원본 파일을 바이트 단위로 복원합니다. `restore_mode="pixels"`는 여백을 포함해 가린 픽셀의 색상과 위치를 저장하고, `image.unveil`은 해당 픽셀을 복원한 RGB PNG를 반환합니다. 두 방식 모두 복원할 때 가린 PNG 바이트와 키셋 ID를 전달합니다. 영구 가림에는 `image.redact`를 사용합니다.

## 개발

```sh
uv run --locked --package veilkit --all-extras python scripts/test_python.py
uv build --package veilkit
```

테스트 명령은 Kiwi, NLTK, PowerPoint 검증용 리더를 포함한 개발 의존성을 잠금 파일 기준으로 설치합니다. 첫 실행에서 지정된 영어 품사 모델을 내려받아 SHA-256을 확인하고 현재 Python 환경에 저장합니다. 네이티브 어댑터까지 테스트하려면 [포맷 휠](native/formats/README.md)과 [XLSX 휠](native/xlsx/README.md)을 빌드하고 같은 환경에 `uv pip install`로 설치한 뒤 테스트를 다시 실행합니다.

기본 합성 개인정보 검사는 시나리오별로 모든 값 변형과 텍스트 문맥을 포함하는 500건을 사용합니다. `VEILKIT_FULL_CORPUS=1`을 설정하면 10,000개 조합 전체의 탐지와 설치된 어댑터의 암호화 왕복을 검사합니다. Linux 릴리스 작업은 빌드한 배포물을 설치한 상태에서 최소 10,000건을 검사했는지 확인합니다.

[한국어·영어 합성 테스트 세트](packages/veilkit/tests/fixtures/detection_policy.json)에 입력, 정책 옵션, 기대 탐지 범위를 담았습니다. 지역별 형식, 필드·단계 선택, 잘못된 식별자, 공개 수치 보존과 케이스별 가림·복원 결과를 테스트합니다. `requires_models` 케이스는 설치된 영어·한국어 품사 분석기를 사용합니다.

`uv run --locked --package veilkit --all-extras python scripts/review_pdf_corpus.py experiments/pdf-corpus`로 텍스트 PDF 50개와 이미지 전용 PDF 50개를 생성하고 검증할 수 있습니다.

Tesseract를 설치한 뒤 `uv run --locked --package veilkit --all-extras python scripts/review_ocr_corpus.py experiments/pdf-corpus --output experiments/pdf-corpus/ocr-review.json`으로 이미지 전용 50건의 가림 후 민감 픽셀 잔존과 공개 글자 변경을 측정합니다.

### 코드 구조

| 영역 | 시작할 코드 |
| --- | --- |
| 문서 파서 | [`veilkit.documents`](packages/veilkit/src/veilkit/documents)의 CSV·DOCX·ENV·HWPX·JSON/JSONL·Markdown·PDF·PPTX·XLSX 어댑터가 파일을 읽고 포맷에 맞춰 텍스트 편집을 적용합니다. XLSX 패키지 검증은 [`_xlsx_validation.py`](packages/veilkit/src/veilkit/documents/_xlsx_validation.py)에 있습니다. |
| 가명처리 | [`veilkit.masking`](packages/veilkit/src/veilkit/masking.py)이 탐지 범위에 토큰을 할당하고 원문을 저장합니다. 이미지 영역을 덮는 코드는 [이미지 가림 모듈](packages/veilkit/src/veilkit/image/masking.py)에 있습니다. |
| 텍스트·문서 복원 | [`veilkit.restoration`](packages/veilkit/src/veilkit/restoration.py)이 키셋을 조회해 토큰을 원문으로 복원합니다. 저장소의 키셋 인증·복호화는 [`_keyset_crypto.py`](packages/veilkit/src/veilkit/_keyset_crypto.py)에 있습니다. |
| 이미지 파서 | [`veilkit.image.parsing`](packages/veilkit/src/veilkit/image/parsing.py)이 이미지 디코딩과 방향 보정, 영역 좌표를 담당합니다. |
| 이미지 복원 | [`veilkit.image.restoration`](packages/veilkit/src/veilkit/image/restoration.py)이 가린 PNG를 키셋에 대조해 원본 파일 또는 가린 픽셀을 복원합니다. |
| 로컬 키셋 | [`veilkit.keyset_session`](packages/veilkit/src/veilkit/keyset_session.py)이 작업 수명과 접근 권한을 관리합니다. [`_memory_keysets.py`](packages/veilkit/src/veilkit/_memory_keysets.py)는 인증된 암호문을 메모리에 저장합니다. |

선택형 Rust 구현은 CSV·Markdown·PNG가 [`native/formats/src`](native/formats/src), XLSX가 [`native/xlsx/src`](native/xlsx/src)에 있습니다.
