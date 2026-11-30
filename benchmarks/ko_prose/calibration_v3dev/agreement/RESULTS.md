# 일치도 결과

`python3 agreement.py --write`가 생성한다. 손으로 고치지 않는다. 판정은 [ADJUDICATION.md](ADJUDICATION.md)에 있다.

exact는 유형·역할·범위가 모두 같은 구간이다. overlap은 같은 유형·역할에서 한 글자 이상 겹친 작성자 구간 수다. F1은 2×일치÷(작성자 수+독립 라벨러 수)다. 둘 다 작성자 수정 전 고정본 기준이다.

## 작성자 A 대 독립 라벨러 C (문서 36건)

`sample_a_by_a.txt` 대 `sample_a_by_c.txt`

| 유형 | 역할 | 작성자 | 라벨러 | exact | exact F1 | overlap | overlap F1 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| PERSON | protect | 120 | 120 | 120 | 1.000 | 120 | 1.000 |
| ORG | protect | 26 | 26 | 26 | 1.000 | 26 | 1.000 |
| ADDRESS | protect | 12 | 12 | 0 | 0.000 | 12 | 1.000 |
| PB | preserve | 54 | 55 | 52 | 0.954 | 54 | 0.991 |
| CODE | preserve | 7 | 6 | 5 | 0.769 | 6 | 0.923 |
| EXISTING_TOKEN | preserve | 6 | 6 | 6 | 1.000 | 6 | 1.000 |
| PERSON | dont_care | 5 | 5 | 5 | 1.000 | 5 | 1.000 |
| 전체 | | 230 | 230 | 214 | 0.930 | 229 | 0.996 |

<details><summary>불일치 구간 목록</summary>

| 문서 | 쪽 | 유형 | 역할 | 구간 |
| --- | --- | --- | --- | --- |
| V3D-CMP1-01 | A만 | ADDRESS | protect | 인천광역시 연수구 갯벌로 214, 1102동 803호 |
| V3D-CMP1-01 | C만 | ADDRESS | protect | 갯벌로 214, 1102동 803호 |
| V3D-CMP1-01 | C만 | PB | preserve | 층간소음 이웃사이센터 |
| V3D-CMP1-11 | A만 | ADDRESS | protect | 전주시 덕진구 송천솔로 88, 101동 504호 |
| V3D-CMP1-11 | C만 | ADDRESS | protect | 송천솔로 88, 101동 504호 |
| V3D-CMP2-01 | A만 | ADDRESS | protect | 부천시 원미구 소사로 482번길 16 |
| V3D-CMP2-01 | C만 | ADDRESS | protect | 소사로 482번길 16 |
| V3D-CMP2-12 | A만 | ADDRESS | protect | 충북 충주시 연수솔길 23 |
| V3D-CMP2-12 | A만 | PB | preserve | 국민건강보험공단 |
| V3D-CMP2-12 | C만 | ADDRESS | protect | 연수솔길 23 |
| V3D-CMP2-12 | C만 | PB | preserve | 국민건강보험공단 충주지사 |
| V3D-CON-01 | A만 | ADDRESS | protect | 서울 송파구 오금로 18길 6, 1층 |
| V3D-CON-01 | C만 | ADDRESS | protect | 오금로 18길 6, 1층 |
| V3D-GOV1-07 | A만 | ADDRESS | protect | 수원시 권선구 반딧불로 88 |
| V3D-GOV1-07 | C만 | ADDRESS | protect | 반딧불로 88 |
| V3D-GOV2-12 | A만 | CODE | preserve | 공시송달 공고 제2026-112호 |
| V3D-GOV2-12 | A만 | ADDRESS | protect | 광주광역시 서구 상무솔빛로 210, 1502호 |
| V3D-GOV2-12 | A만 | ADDRESS | protect | 광주광역시 서구 화정로 77번길 4 |
| V3D-GOV2-12 | C만 | CODE | preserve | 제2026-112호 |
| V3D-GOV2-12 | C만 | ADDRESS | protect | 상무솔빛로 210, 1502호 |
| V3D-GOV2-12 | C만 | ADDRESS | protect | 화정로 77번길 4 |
| V3D-LST2-11 | A만 | ADDRESS | protect | 파주시 탄현면 헤이리솔길 59-14 |
| V3D-LST2-11 | A만 | ADDRESS | protect | 이천시 신둔면 가마터길 33 |
| V3D-LST2-11 | A만 | ADDRESS | protect | 전주시 완산구 기린솔길 48 |
| V3D-LST2-11 | C만 | ADDRESS | protect | 헤이리솔길 59-14 |
| V3D-LST2-11 | C만 | ADDRESS | protect | 가마터길 33 |
| V3D-LST2-11 | C만 | ADDRESS | protect | 기린솔길 48 |
| V3D-MIN1-10 | A만 | PB | preserve | 서울지방고용노동청 |
| V3D-MIN1-10 | C만 | PB | preserve | 서울지방고용노동청 서부지청 |
| V3D-MIN2-01 | A만 | CODE | preserve | 00482731 |
| V3D-MIN2-11 | A만 | ADDRESS | protect | 울산 북구 효자로 172 |
| V3D-MIN2-11 | C만 | ADDRESS | protect | 효자로 172 |

</details>

## 작성자 B 대 독립 라벨러 C (문서 12건)

`sample_b_by_b.txt` 대 `sample_b_by_c.txt`

| 유형 | 역할 | 작성자 | 라벨러 | exact | exact F1 | overlap | overlap F1 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| PERSON | protect | 119 | 119 | 119 | 1.000 | 119 | 1.000 |
| ORG | protect | 20 | 20 | 20 | 1.000 | 20 | 1.000 |
| ADDRESS | protect | 22 | 22 | 22 | 1.000 | 22 | 1.000 |
| PB | preserve | 18 | 18 | 18 | 1.000 | 18 | 1.000 |
| CODE | preserve | 10 | 10 | 10 | 1.000 | 10 | 1.000 |
| EXISTING_TOKEN | preserve | 4 | 4 | 4 | 1.000 | 4 | 1.000 |
| PERSON | dont_care | 4 | 4 | 4 | 1.000 | 4 | 1.000 |
| ORG_PUBLIC_CONTEXT | dont_care | 2 | 2 | 2 | 1.000 | 2 | 1.000 |
| 전체 | | 199 | 199 | 199 | 1.000 | 199 | 1.000 |

<details><summary>불일치 구간 목록</summary>

| 문서 | 쪽 | 유형 | 역할 | 구간 |
| --- | --- | --- | --- | --- |

</details>
