# v3-dev 공개 보정 세트

한국어 자유문 PERSON·ORG·PB 오탐 개선(024)의 반복 튜닝과 점검에 쓰는 **공개(비블라인드)** 합성 세트다. 024 개발 브랜치의 규칙·대조쌍·후보 코드와 블라인드 v2·v3 보관본을 열람하지 않은 별도 작성자가 만들었다. 참고한 것은 저장소의 라벨 스키마와 기존 공개 세트의 파일 형식뿐이고, 기존 세트의 문장은 가져오지 않았다. 공개 세트이므로 자동 적용 판정이나 블라인드 인수 평가를 대신하지 않는다.

## 파일

| 파일 | 내용 |
| --- | --- |
| `source.txt` | 사람이 쓴 원문. 구간 표식 `⟦T|구간⟧`·`⟦T|구간|사유,사유⟧`을 포함한다. |
| `build.py` | 표식을 걷어 내고 오프셋을 계산해 `corpus.jsonl`·`labels.jsonl`을 만든다. 문장을 생성하지 않는다. |
| `corpus.jsonl` | 문서 1건이 1줄. 정답 정보는 담지 않는다. |
| `labels.jsonl` | 구간 1개가 1줄. |
| `check.py` | 스키마·오프셋·분할·자동 사유·안전 패턴·최소 요건 점검, 다양성 지표, 아래 통계 블록 생성. |
| `test_check.py` | 점검 스크립트 테스트. |

```sh
cd benchmarks/ko_prose/calibration_v3dev
python3 build.py                 # source.txt 수정 후에만
python3 check.py                 # 오류나 미충족 요건이 있으면 종료 코드 1
python3 check.py --write-readme  # 아래 통계 블록 갱신
python3 -m unittest -v test_check
```

### `corpus.jsonl`

```json
{"doc_id": "V3D-GOV1-04", "split": "tune", "cluster": "GOV1", "genre": "official", "lang": "ko",
 "length_bin": "S", "char_len": 172, "newline": "LF", "text": "..."}
```

- `doc_id`는 `V3D-<군집>-<번호>`다. `split`은 `tune`·`check`, `cluster`는 문서 군집이다.
- `genre`: `official`(공문·공고), `minutes`(회의록), `complaint`(민원·상담), `roster`(표·명단), `message`(메일·메신저), `contract`(계약·합의), `press`(보도·공시).
- `lang`: `ko`(한국어 중심), `mixed`(한·영 혼용). `mixed` 문서는 라틴 문자 단어를 포함해야 한다.
- `length_bin`: `S` 60–299자, `M` 300–799자, `L` 800–2,000자. Python `len(text)` 기준이며 CRLF의 `\r`도 1자다.
- `newline`: `LF` 문서는 `\n`만, `CRLF` 문서는 `\r\n`만 쓴다. JSON 안에서는 이스케이프로 보존한다.

### `labels.jsonl`

블라인드 v2의 라벨 키를 그대로 쓴다. 키 이름과 형식이 같으므로 같은 로더로 읽을 수 있다. 유형 이름과 `dont_care` 역할은 024 라벨 요약을 따른다.

```json
{"doc_id": "V3D-GOV1-04", "span_id": "V3D-GOV1-04#003", "type": "PERSON", "role": "protect",
 "confuses_with": null, "reasons": ["pb_near", "rare_surname", "title_attached"], "pair_id": null,
 "line": "inline", "newline": "LF", "start": 35, "end": 38, "text": "봉서연", "components": []}
```

| 역할 | 유형 | 의미 | `confuses_with` |
| --- | --- | --- | --- |
| `protect` | `PERSON` | 보호 인명(성명·이름만·영문 표기) | `null` |
| `protect` | `ORG` | 사설 기관·업체·단체명 | `null` |
| `protect` | `ADDRESS` | 도로명·지번·상세 주소 | `null` |
| `preserve` | `PB` | 공공기관 공식명(실제 명칭 사용). 가리면 안 된다 | `ORG` |
| `preserve` | `CODE` | 문서번호·사건번호·법령명·행정코드·품목 코드 | `ADDRESS`(기본)·`ORG`·`PERSON` |
| `preserve` | `EXISTING_TOKEN` | `[PERSON_N]`·`[ORG_N]`·`[ADDRESS_N]` 기존 토큰. 침범하면 안 된다 | 토큰 종류 |
| `dont_care` | `PERSON` | 성만(`김 과장`의 `김`)·가린 이름(`이○○`, `김모`, `J. Kim`) | `null` |
| `dont_care` | `ORG_PUBLIC_CONTEXT` | 공시·공개 목록 등 공공 문맥에서만 언급된 사설 기관 | `ORG` |

- `start`·`end`는 코드 포인트 기준 반열린 구간이고 `text == corpus.text[start:end]`다. 구간은 앞뒤 공백이 없고 서로 겹치지 않는다. `span_id`는 문서 안 순서대로 `#001`부터 매긴다.
- `pair_id`는 항상 `null`이다. 이 세트에는 의도적으로 만든 대조쌍이 없다. `components`는 주석하지 않아 항상 빈 배열이다.
- 한 문서에서 같은 문자열이 다시 나오면 같은 유형으로 다시 라벨한다. 길이 2 이상 PERSON·ORG·ADDRESS·PB·EXISTING_TOKEN의 반복 누락은 `check.py`가 오류로 잡는다.

## 라벨 규칙

- **PERSON**: 이름 부분만 잡는다. 직함·호칭·조사는 넣지 않는다(`봉서연 주무관입니다` → `봉서연`, `채린아` → `채린`, `소담이가` → `소담`). 이름만 부르는 경우도 보호한다(`given_only`). 영문 표기는 성과 이름을 함께 잡고 `Mr.`·`Ms.`·`Dr.`·`Prof.`는 넣지 않는다. 줄바꿈으로 잘린 이름은 줄바꿈을 포함한 한 구간이다.
- **ORG**: 법인 형태 표기가 이름에 붙어 있으면 넣는다(`주식회사 라온에듀`, `가온누리정밀 주식회사`). 뒤에 붙는 부서명(`정보보호팀`)은 넣지 않는다.
- **PB**: 기관 공식명만 잡고 부서·직위는 넣지 않는다(`고령군청 홍보팀` → `고령군청`). 지자체명(`정선군`), 기관장 명의(`예산군수`), 국공립 학교·병원, 영문 공식명(`Korea Customs Service`)을 포함한다. 사람 이름처럼 읽히는 지명 기관(정선·고령·강진·옥천·진안·임실·예산·장성·서천·영동·안성)을 일부러 넣었다.
- **ADDRESS**: 도로명 또는 지번과 번지, 이어지는 동·호·층까지 잡는다. 시·군·구·동만 있는 지역 언급(`서울 강서구 거주`, `상촌면`)은 라벨하지 않는다. 시·군·구와 도로명은 실제 이름을 쓰기도 했지만 번지와 일부 도로명은 지어냈다.
- **CODE**: 사유로 `doc_code`·`case_code`·`law_ref`·`admin_code`·`item_code` 중 하나를 단다. 법령명은 `「」` 안쪽만 잡는다.
- 라벨이 없는 문자열(직함, 부서명, 지역명, 일반 명사)은 중립 본문이다. 그 위의 후보는 오탐이다.

### 사유

수동 사유는 `source.txt` 표식에 적는다: `given_only`, `surname_only`, `masked`, `public_context`, CODE 사유 다섯 가지.

자동 사유는 `check.derive_reasons`가 원문과 이웃 라벨에서 계산하고 `check.py`가 기록값과 대조한다. 손으로 고치지 않는다.

| 사유 | 조건 |
| --- | --- |
| `compound_surname` | 복성(남궁·제갈·선우·독고·황보·사공·서문·동방)으로 시작하는 한글 3–5자, 또는 영문 복성 표기 |
| `rare_surname` | 한글 이름의 첫 글자가 상위 30개 성(김이박최정강조윤장임한오서신권황안송전홍유고문양손배백허남심) 밖 |
| `single_given` | 이름이 한 글자(외자) |
| `title_attached`·`honorific_attached`·`particle_attached` | 구간 바로 뒤(공백 1칸 허용)에 직함·호칭이 오거나, 공백 없이 한글이 이어짐 |
| `title_before` | 구간 앞에 직함·역할어(`주무관`, `담임`, `신청인` 등)가 옴 |
| `pb_near` | 같은 줄 20자 이내에 PB 구간 |
| `address_near`·`person_near` | 같은 줄 8자 이내에 ADDRESS(PERSON 쪽)·PERSON(ADDRESS 쪽), PB 쪽은 20자 이내 PERSON |
| `table_cell` | 줄에 세로줄 문자·탭·2칸 이상 정렬 공백 |
| `list_item` | 줄이 목록 기호(`-`, `·`, `○`, `1.`, `1)`, `가.` 등)로 시작 |
| `cross_line` | 구간 안에 줄바꿈 |
| `english_notation` | 구간에 라틴 문자 |

이름 기반 사유는 `given_only`가 없는 보호 PERSON에만 붙는다.

## 분할

분할은 **문서 군집 단위**로 정했고, 탐지기를 실행하기 전에 `build.py`의 `CLUSTERS`에 고정했다. 군집은 문서 유형과 작성 묶음의 조합이다. 다섯 유형은 두 묶음으로 나눠 한 묶음씩 tune과 check에 넣었다. 계약·합의(`CON`)와 보도·공시(`PRS`)는 check에만 있어 tune에 없는 문서 유형을 점검한다. 한 군집의 문서는 한 분할에만 있고, tune과 check는 PERSON·ORG·ADDRESS 보호 값을 공유하지 않는다. PB 공식명은 수가 적어 두 분할에 함께 나올 수 있다.

- **tune**(GOV1·MIN1·CMP1·LST1·MIX1): 규칙과 임곗값을 조정하는 데 쓴다. 문서별 결과를 봐도 된다.
- **check**(GOV2·MIN2·CMP2·LST2·MIX2·CON·PRS): 반복마다 후보를 고정한 뒤 점검한다. 결과를 보고 check 문서나 라벨을 고치지 않는다. 점검에서 발견한 문제를 고치려면 tune에 새 문서를 추가한다. check를 여러 번 보면 공개 보정 세트로 쓰는 셈이므로 최종 판정은 블라인드 세트로 한다.

## 채점 권장

015와 같이 유형과 범위가 모두 같으면 TP로 센다. 라벨 없는 본문 위의 후보와 PB·CODE·EXISTING_TOKEN에 한 글자라도 겹친 후보는 오탐으로 세고, 보존 구간 적중은 유형별로 따로 보고한다. `dont_care` 구간과 겹친 후보는 TP나 FP로 세지 않고, 그 구간도 FN으로 세지 않는다. 같은 유형의 부분 일치는 따로 보고한다. 분할별·군집별로 분모를 보존하고, 군집이 12개뿐이므로 신뢰 구간은 군집 단위 bootstrap으로 낸다.

## 작성 방법

- 작성자 1인이 문서를 하나씩 직접 썼다. 생성기나 문장 템플릿, 시드는 쓰지 않았다. `build.py`는 표식만 처리한다.
- 인명·사설 기관명·주소·번호는 모두 지어냈다. 유명인 이름과 겹치지 않게 골랐지만 같은 이름의 실존 인물이나 업체와 우연히 일치할 수 있다. 공공기관명은 실제 명칭을 썼지만 그 기관의 활동은 허구다. 전화·주민등록·카드 번호, 이메일, URL은 넣지 않았고 `check.py`가 해당 패턴을 막는다.
- 사람 이름과 일반 명사가 겹치는 경우(`이나라`, `한도경`, `감지원`, `이로운`, `부지훈`, `함수정`, `선우미래`, `인재경`)를 넣었다.
- 저장소의 다른 공개 세트와 공백을 정규화한 10자 이상 문장이 똑같은 경우는 0건이다. 015(`generalization/holdout/corpus.jsonl`), CP-04(`cp04/corpus.txt`), `address_start/corpus.jsonl`, `line_breaks/corpus.jsonl`·`corpus.v2.jsonl`과 비교했다(`python3 check.py --against <파일>...`). 015와 같은 유형·같은 문자열인 보호 값도 0개다. E0와 블라인드 세트는 저장소에 없어 비교하지 않았다.

## 한계

- 작성자가 한 명이고 문서 대부분이 S 길이다. 실제 운영 문서의 빈도나 정확도를 추정하는 데 쓸 수 없다.
- tune에는 드문 성·복성·외자 이름이 많고 check에는 흔한 성이 많다. tune에서 고친 규칙이 흔한 성에 미치는 영향은 check에서 확인해야 한다.
- `rare_surname` 같은 자동 사유는 근사다. 상위 30개 성 목록과 직함 사전에 기대므로 `서문영`처럼 성 경계가 모호한 이름도 복성으로 센다.
- 기관 공식명의 정확성은 작성자의 지식에 따른다. 명칭이 바뀌었을 수 있다.

## 통계

<!-- stats:begin (python3 check.py --write-readme 가 생성) -->

문서 137건, 구간 764개.

### 군집과 분할

| 군집 | 분할 | 문서 유형 | 문서 | 구간 |
| --- | --- | --- | ---: | ---: |
| CMP1 | tune | 민원·상담 | 11 | 48 |
| CMP2 | check | 민원·상담 | 12 | 61 |
| CON | check | 계약·합의 | 12 | 55 |
| GOV1 | tune | 공문·공고 | 12 | 71 |
| GOV2 | check | 공문·공고 | 12 | 68 |
| LST1 | tune | 표·명단 | 11 | 76 |
| LST2 | check | 표·명단 | 11 | 75 |
| MIN1 | tune | 회의록 | 10 | 54 |
| MIN2 | check | 회의록 | 11 | 70 |
| MIX1 | tune | 메일·메신저 | 11 | 60 |
| MIX2 | check | 메일·메신저 | 11 | 64 |
| PRS | check | 보도·공시 | 13 | 62 |

### 유형별 분모

| 역할 | 유형 | tune | check | 합계 |
| --- | --- | ---: | ---: | ---: |
| protect | PERSON | 153 | 225 | 378 |
| protect | ORG | 33 | 56 | 89 |
| protect | ADDRESS | 16 | 29 | 45 |
| preserve | PB | 72 | 103 | 175 |
| preserve | CODE | 18 | 18 | 36 |
| preserve | EXISTING_TOKEN | 7 | 7 | 14 |
| dont_care | PERSON | 9 | 12 | 21 |
| dont_care | ORG_PUBLIC_CONTEXT | 1 | 5 | 6 |

### 중점 분포

| 항목 | tune | check |
| --- | ---: | ---: |
| PB(공공기관 공식명) 구간 | 72 | 103 |
| PB 20자 이내 PERSON | 20 | 36 |
| 드문 성·복성·외자 PERSON | 104 | 53 |
| 주소 8자 이내 PERSON(주소 옆 주어) | 9 | 11 |
| 조사·호칭·직함 결합 PERSON | 87 | 116 |
| 영문 표기 구간 | 49 | 48 |
| 표·목록·줄 걸침 구간 | 88 | 107 |
| 문서 | 55 | 82 |
| 한·영 혼용 문서 | 11 | 11 |
| CRLF 문서 | 2 | 5 |
| 보호 구간 없는 문서 | 9 | 10 |
| 길이 S 문서 | 53 | 79 |
| 길이 M 문서 | 2 | 3 |
| 길이 L 문서 | 0 | 0 |

### 문장 틀 다양성

구간을 `<유형>`으로 가리고 숫자를 0으로 바꾼 뒤 문장(마침표·줄바꿈 단위, 6자 이상)을 센다.

| 지표 | tune | check | 전체 |
| --- | ---: | ---: | ---: |
| 문장 | 293 | 465 | 758 |
| 고유 문장 틀 | 292 | 455 | 741 |
| 고유 문장 틀 비율 | 0.997 | 0.978 | 0.978 |
| 최다 반복 틀 횟수 | 2 | 3 | 3 |
| 고유 어절 3-gram 비율 | 0.993 | 0.987 | 0.986 |
| PERSON 앞뒤 4자 문맥 | 162 | 237 | 399 |
| 고유 PERSON 문맥 비율 | 0.944 | 0.954 | 0.942 |

### 최소 요건

| 구분 | 항목 | 기준 | 실제 | 충족 |
| --- | --- | --- | ---: | --- |
| 분할 | 총 문서 | ≥120 | 137 | 예 |
| 분할 | 문서 군집 | ≥8 | 12 | 예 |
| 분할 | 점검 분할 문서 비율(%) | ≥50 | 60 | 예 |
| 분할 | tune 군집 | ≥3 | 5 | 예 |
| 분할 | check 군집 | ≥3 | 7 | 예 |
| 분할 | tune·check 공유 보호 값(PERSON·ORG·ADDRESS) | =0 | 0 | 예 |
| 중점 분포 | tune PB(공공기관 공식명) 구간 | ≥15 | 72 | 예 |
| 중점 분포 | tune PB 20자 이내 PERSON | ≥10 | 20 | 예 |
| 중점 분포 | tune 드문 성·복성·외자 PERSON | ≥10 | 104 | 예 |
| 중점 분포 | tune 주소 8자 이내 PERSON(주소 옆 주어) | ≥6 | 9 | 예 |
| 중점 분포 | tune 조사·호칭·직함 결합 PERSON | ≥20 | 87 | 예 |
| 중점 분포 | tune 영문 표기 구간 | ≥8 | 49 | 예 |
| 중점 분포 | tune 표·목록·줄 걸침 구간 | ≥10 | 88 | 예 |
| 중점 분포 | tune 한·영 혼용 문서 | ≥8 | 11 | 예 |
| 중점 분포 | tune 보호 구간 없는 문서 | ≥5 | 9 | 예 |
| 유형 | tune PERSON 보호 | ≥40 | 153 | 예 |
| 유형 | tune ORG 보호 | ≥15 | 33 | 예 |
| 유형 | tune ADDRESS 보호 | ≥10 | 16 | 예 |
| 유형 | tune CODE 보존 | ≥8 | 18 | 예 |
| 유형 | tune EXISTING_TOKEN 보존 | ≥5 | 7 | 예 |
| 유형 | tune don't-care | ≥5 | 10 | 예 |
| 다양성 | tune 고유 문장 틀 비율(%) | ≥90 | 100 | 예 |
| 중점 분포 | check PB(공공기관 공식명) 구간 | ≥15 | 103 | 예 |
| 중점 분포 | check PB 20자 이내 PERSON | ≥10 | 36 | 예 |
| 중점 분포 | check 드문 성·복성·외자 PERSON | ≥10 | 53 | 예 |
| 중점 분포 | check 주소 8자 이내 PERSON(주소 옆 주어) | ≥6 | 11 | 예 |
| 중점 분포 | check 조사·호칭·직함 결합 PERSON | ≥20 | 116 | 예 |
| 중점 분포 | check 영문 표기 구간 | ≥8 | 48 | 예 |
| 중점 분포 | check 표·목록·줄 걸침 구간 | ≥10 | 107 | 예 |
| 중점 분포 | check 한·영 혼용 문서 | ≥8 | 11 | 예 |
| 중점 분포 | check 보호 구간 없는 문서 | ≥5 | 10 | 예 |
| 유형 | check PERSON 보호 | ≥40 | 225 | 예 |
| 유형 | check ORG 보호 | ≥15 | 56 | 예 |
| 유형 | check ADDRESS 보호 | ≥10 | 29 | 예 |
| 유형 | check CODE 보존 | ≥8 | 18 | 예 |
| 유형 | check EXISTING_TOKEN 보존 | ≥5 | 7 | 예 |
| 유형 | check don't-care | ≥5 | 17 | 예 |
| 다양성 | check 고유 문장 틀 비율(%) | ≥90 | 98 | 예 |

### SHA-256

| 파일 | SHA-256 |
| --- | --- |
| `corpus.jsonl` | `ab112cd71a1b4cf6addf0632b06bd049be8b8a4ce7dbd91f678f66446d232d20` |
| `labels.jsonl` | `99d88a2d2c2c61d6adacd34ade5bbb2239c0df3aeaddd2a7fc044538d5de7f1f` |
| `source.txt` | `dcf9872cfbd6caffbb3cccd65a95a572912332ac9042f4ca6f33569ca93dbd9a` |
| `build.py` | `ba192843fe9a6bf5c0d5cc307765499ad1e9d88313592ff48ab46ba414be77e1` |

<!-- stats:end -->
