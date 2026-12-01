# 외부 벤치마크 데이터셋

VeilKit의 탐지·문서 처리 성능을 공개 데이터로 측정하기 위해, 승인된 오픈 데이터셋만 받는다. 데이터는 저장소에 포함하지 않는다. [`fetch.py`](fetch.py)가 고정 리비전을 받고 해시를 검증한 뒤 출처 기록을 데이터 옆에 남긴다.

## 사용

```sh
python3 benchmarks/datasets/fetch.py list
python3 benchmarks/datasets/fetch.py fetch --group text
python3 benchmarks/datasets/fetch.py fetch kdoc-ocrbench-v2
python3 benchmarks/datasets/fetch.py fetch cord-v2-test --max-mb 300
```

- 기본 저장 위치는 `$VEILKIT_BENCH_DATA`이고, 설정하지 않으면 `~/.cache/veilkit/bench`다. 저장소 안의 경로는 거부한다.
- 데이터셋 하나가 `--max-mb`(기본 100)를 넘으면 받지 않는다. KDoc은 기본적으로 라이선스가 허용된 PDF 중 이름순 앞 120개를 받는다. 개수는 `--limit`로 바꾼다. 승인된 레지스트리의 파일 범위만 받는다. 이미 받은 선택이나 리비전을 바꾸려면 새 `--dest`를 사용한다.
- 이미 받은 파일은 해시를 다시 검증한다. 일치하면 건너뛰고, 다르면 다시 받는다. 일시적인 네트워크 오류는 3회까지 재시도한다.
- 표준 라이브러리만 사용하고 인증 정보를 보내지 않는다. 테스트는 이 디렉터리에서 `python3 -m unittest -v test_fetch`로 실행한다.

## 수록 기준

- `sources.json`에 등록된 데이터셋만 받는다. 등록되지 않은 이름은 거부한다.
- 상업 사용이 허용된 라이선스만 등록할 수 있다: CC-BY-4.0, CC-BY-SA-4.0, CC0-1.0, MIT, ODC-BY-1.0, 공공누리 제1유형, 이용허락범위 제한없음. 비상업(NC)·변경금지(ND), 라이선스 없음, 신청·약정이 필요한 데이터는 등록하지 않는다. 예: ai4privacy, FUNSD, XFUND, KORIE, AIHub, 모두의 말뭉치, i2b2.
- 모든 항목에는 고정 리비전, 라이선스와 URL, 출처 표기 문구, 인용 정보가 있어야 한다. Hugging Face 항목은 40자리 커밋 SHA로 고정하고 LFS SHA-256 또는 Git blob 해시로 검증한다. 그 밖의 항목은 크기와 SHA-256을 등록한다.
- 파일마다 라이선스가 다른 데이터셋(KDoc)은 매니페스트의 해시를 검증한 뒤 허용된 파일만 받는다. 파일별 기관 출처 문구는 생성되는 `ATTRIBUTION.md`에 기록된다.

## 출처 표기 (필수)

`fetch.py`는 `<dest>/<name>/SOURCE.json`, `<dest>/<name>/ATTRIBUTION.md`, `<dest>/ATTRIBUTION.md`를 생성한다. 이 데이터로 얻은 결과를 보고서·PR·문서에 실을 때는 아래 출처를 함께 적는다. CC-BY-SA 데이터와 그 파생 데이터(가공한 정답, 발췌 문장)는 MIT 저장소에 커밋하지 않는다. 집계 수치만 기록한다.

| 이름 | 데이터셋 | 저작자 | 라이선스 | 고정 리비전 | 용도 |
| --- | --- | --- | --- | --- | --- |
| `kdpii` | [KDPII DATASET REVISED](https://doi.org/10.5281/zenodo.16759166) | Yonsei University HamSaeM Kim's Lab, TSCIENTIFIC Co.,Ltd 외 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Zenodo 16759166 | 한국어 대화 PII 33종 |
| `schift-korean-pii-v3` | [Korean PII Benchmark v3](https://huggingface.co/datasets/schift-io/korean-pii-benchmark-v3) | schift-io, 지방자치혁신연구원(창녕군 사례) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | `6dfeb33` | 판결문·행정 문체의 인명·기관·주소, 음성 사례 |
| `townboy-korean-pii` | [Korean Synthetic PII Dataset](https://huggingface.co/datasets/townboy/korean-pii-dataset) | townboy | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | `076419f` | 한국어 합성 PII 33종 (test·validation) |
| `tab` | [Text Anonymization Benchmark](https://github.com/NorskRegnesentral/text-anonymization-benchmark) | Pilán, Lison, Øvrelid, Papadopoulou, Sánchez, Batet (Norsk Regnesentral) | [MIT](https://github.com/NorskRegnesentral/text-anonymization-benchmark/blob/master/LICENSE.txt) | `1f22ce0` | 영어 판결문 비식별 (dev·test) |
| `klue-ner` | [KLUE NER](https://github.com/KLUE-benchmark/KLUE) | Park et al. | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | `349481e` | 한국어 실문장 인명·장소·기관 (validation) |
| `nsmc-negatives` | [NSMC](https://github.com/e9t/nsmc) | Lucy Park | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) | `cc0670e` | 한국어 오탐률 측정용 음성 문장 |
| `kdoc-ocrbench-v2` | [KDoc-OCRBench-V2](https://huggingface.co/datasets/ONTHEIT/KDoc-OCRBench-V2) | ONTHEIT, 원문 PDF는 각 공공기관 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) (주석). 원문은 이용허락범위 제한없음 또는 [공공누리 제1유형](https://www.kogl.or.kr/info/license.do) | `e94ba5b` | 한국어 공공 PDF 텍스트 추출·OCR |
| `cord-v2-test` | [CORD v2](https://github.com/clovaai/cord) | NAVER Clova (Park et al.) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | `7f0115a` | 영수증 사진 단어 박스 (test, 약 234 MB) |
| `olmocr-bench` | [olmOCR-Bench](https://huggingface.co/datasets/allenai/olmOCR-bench) | Allen Institute for AI | [ODC-BY 1.0](https://opendatacommons.org/licenses/by/1-0/) | `54a96a6` | 옛 스캔 PDF의 개별 권리 확인 전까지 다운로드 보류 |

인용:

- Yonsei University HamSaeM Kim's Lab, TSCIENTIFIC Co.,Ltd, et al. (2024). KDPII DATASET REVISED [Data set]. Zenodo. https://doi.org/10.5281/zenodo.16759166
- Pilán, I., Lison, P., Øvrelid, L., Papadopoulou, A., Sánchez, D., & Batet, M. (2022). The Text Anonymization Benchmark (TAB): A Dedicated Corpus and Evaluation Framework for Text Anonymization. Computational Linguistics, 48(4).
- Park, S., Moon, J., Kim, S., Cho, W. I., et al. (2021). KLUE: Korean Language Understanding Evaluation. arXiv:2105.09680.
- Park, S., Shin, S., Lee, B., Lee, J., Surh, J., Seo, M., & Lee, H. (2019). CORD: A Consolidated Receipt Dataset for Post-OCR Parsing. Document Intelligence Workshop at NeurIPS.
- Poznanski, J., et al. (2025). olmOCR: Unlocking Trillions of Tokens in PDFs with Vision Language Models. arXiv:2502.18443.

## 주의

- KDPII에는 유해 대화가 포함될 수 있다. 평가에만 쓰고 원문 문장을 검증 기록에 옮기지 않는다.
- olmOCR-Bench는 Ai2의 Responsible Use Guidelines를 따른다. ODC-BY는 데이터베이스 권리를 다룬다. 개별 PDF의 상업적 이용 조건을 확인할 때까지 내려받기를 보류한다.
- CORD는 실제 영수증 사진이며, 매장·결제 정보는 원작자가 삭제했다.
- KDoc 기본 120개는 파일 이름 정렬 순서로 정해지므로 기관과 문서 유형이 고르게 분포하지 않는다. 대표성이 필요하면 `--limit`를 늘린다.
