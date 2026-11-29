# 261130_013 CPU 후보 로컬 검증

`a96cf108b06dab45e0419ab0d2abb6546e3fec8d`에 011, 010, 017 순으로 적용한 소스는 `769ef1d2b91ca94c353fe76b1e11cc04be59c60b`다. 버전 `0.1.1rc1`의 제안 태그명은 `v0.1.1rc1`이며 소스 SHA는 이 문서 커밋의 부모를 가리킨다. 로컬 배포물은 POOKA 008 검토를 위한 CPU 후보이며 `DetectionPolicy.korean_prose`의 기본값은 `False`다. `True`는 KR·ko 조건의 별도 승인 검토에만 사용한다. 015의 A′·C′는 통합 범위에서 제외했다.

| 대상 | 원본 순서 | 통합 커밋 순서 |
| --- | --- | --- |
| 011 텍스트 검토 | `f735f8f`, `8f2c1e9` | `f92e745`, `617d773` |
| 010 한국어 자유문 | `235ec75`, `a35c30a`, `0314ddf`, `ddea9ac`, `26f49b4`, `2494053` | `b23b068`, `fdea649`, `46af2d8`, `3b0eefe`, `898dd0a`, `ab1259b` |
| 017 정책 pickle | `cc6715b`, `0bdf805`, `19242cd`, `855b43f`, `2a35316` | `6314a9d`, `acc8d0b`, `fb11e95`, `81b13a1`, `769ef1d` |

`235ec75`는 010의 `ddea9ac`가 수정하는 평가 스크립트의 선행 커밋이다. `git cherry-pick -x`로 충돌 없이 적용했다. 릴리스 스크립트와 버전 매니페스트는 통합 기준의 것을 사용했다. [텍스트 검토 사용법](../../README.md#review-text-before-veiling) · [한국어 평가 계약](README.ko.md) · [017 호환 계약](cp04/README.ko.md#017-detectionpolicy-pickle-호환)

## 배포물

macOS 26.5.2 arm64(25F84), uv 0.9.26, setuptools 84.2.1. 위 소스의 `git archive`를 푼 디렉터리에서 `uv build --offline --package veilkit --out-dir ../dist`로 빌드했다. `SOURCE_DATE_EPOCH`은 지정하지 않았다. 아래 SHA-256은 이 빌드의 바이트를 식별하며 다시 빌드한 배포물은 별도로 확인한다. 버전 검증기 `python .github/scripts/release_version.py --tag v0.1.1rc1`, `uv lock --offline --check`, `twine check --strict`, `SHA256SUMS` 대조가 통과했다.

| 파일 | SHA-256 |
| --- | --- |
| `veilkit-0.1.1rc1-py3-none-any.whl` | `84338069495e9df8dceae1d220e4357d703755a5dd2eb8448861a99beed60f65` |
| `veilkit-0.1.1rc1.tar.gz` | `2ba9c8fc1f072f5bdfb1f75ba36e15644ac092484fa6073e772a056c4ff66364` |
| `veilkit-core.cdx.json` | `a76c71849e5455424d44f07604748b32768c5d7de918d6af42f40dba6c77ed9e` |
| `veilkit-all-lock.cdx.json` | `0808dfcc2c3069da606955b89d82daff4cd63a18bd4096a734e4993645620afe` |

기본 wheel은 `Requires-Python >=3.11`, 일반 설치 의존성 0개, MIT다. `[all]` 및 Office wheel 해석 감사에서 검사 대상 GPU 런타임과 모델 가중치는 발견되지 않았다. 암호화 검사에서 `cryptography 50.0.2`, `cffi 2.1.1`, `pycparser 3.12`를 설치했다. CycloneDX 1.5 SBOM 두 개는 `uv export --locked --offline --package veilkit --no-dev --format cyclonedx1.5`와 같은 명령에 `--extra all`을 추가해 로컬 lock에서 내보냈다. 배포 wheel과 함께 후보 워크트리의 `experiments/261130_013_cpu_candidate/dist/`에 있다. 번들의 OS별 SBOM과 고지는 008에서 확인한다. [코어 라이선스](../../LICENSE) · [제3자 고지](../../THIRD_PARTY_NOTICES.md)

## macOS arm64 설치와 테스트

| CPython | 체크아웃·코어 wheel 각 실행 | 코어 + 네이티브 wheel 전체 | 무의존 wheel / sdist | CPU 배포 확인 | 구형 정책 pickle |
| --- | --- | --- | --- | --- | --- |
| 3.11.14 | 10,181 통과, 32 스킵 | 10,223 통과, 0 스킵 | 통과 / 통과 | 통과 | 12/12 통과 |
| 3.12.12 | 10,181 통과, 32 스킵 | 10,223 통과, 0 스킵 | 통과 / 통과 | 통과 | 12/12 통과 |
| 3.14.7 | 10,181 통과, 32 스킵 | 10,223 통과, 0 스킵 | 통과 / 통과 | 통과 | 12/12 통과 |

- 체크아웃 테스트는 버전별 격리 환경에서 `uv run --locked --python <버전> --package veilkit --all-extras python scripts/test_python.py -v`로 실행했다. 잠금된 패키지와 고정 SHA-256의 영어 POS 모델을 준비했다. 설치본 테스트는 같은 테스트 의존성을 두고 VeilKit만 위 wheel로 교체한 뒤 `python -I scripts/test_python.py -v`로 실행했다. 각각 10,213건을 발견했고 초기 코어 매트릭스에서 선택형 Rust XLSX/포맷 설치 항목 32건을 건너뛰었다.
- 선택형 네이티브 XLSX·포맷 wheel 두 개를 별도로 Rust 1.97.1과 maturin 1.13.3으로 빌드했다. 같은 venv 세 개에 설치하고 `python -I scripts/test_python.py -v`를 재실행해 스킵 없이 10,223건씩 통과했다. 네이티브 검사용 wheel과 로그는 로컬 `native-dist/`와 `logs/`에 보관했다.
- 무의존 매트릭스 6건은 새 venv마다 `uv pip install --offline --no-deps`로 설치하고 `uv pip check`와 패키지 목록으로 VeilKit 단독 설치를 확인했다. 각 설치본에서 코어 테스트 25건과 네트워크 차단 상태에서 `review_smoke.py`의 `key`·`length`를 실행했다. 두 방식 모두 기존 토큰을 보존하고, 후보 4개에서 유지·수동 추가를 포함한 실제 범위 5개를 반환했으며 원문을 정확히 복원했다.
- `python scripts/check_core_distribution.py <dist> 0.1.1rc1`은 세 버전에서 산출물 해시, 클린 wheel import, Office 의존성 감사, wheel·sdist 암호화 SQLite 재개방과 왕복, 잘못된 키 거부, README 예제를 검증했다. 배포 확인 스크립트의 설치 준비 단계는 패키지 인덱스를 사용했다. 실행 중 소켓과 외부 프로세스 호출은 차단했다. [릴리스 검증 명령](../../RELEASING.md#build-and-release-on-github)

## 기본 동작과 검토용 A/B

E0 시드 `261130`의 기존 합성 홀드아웃 2,160건과 CP-04 120건을 사용했다. E0 코퍼스 SHA-256은 `3ea9e25312593d10af2c4aa08ef9e1ed550fb5e6af2a9ad6ca42af632116476f`, 평가기 SHA-256은 `8b731c889770aa355bbb9734f41a56744734c85b5a581dcfab8c9685bfa6c098`, CP-04 코퍼스 SHA-256은 `cb96a5fcc2628739b8c901c0e6b21a3187c6a03e556c6c89837cdd2333234de8`다. 읽기 전용 E0 복사본과 Git에 추적된 CP-04 코퍼스를 사용했다.

- 네트워크 차단 CPython 3.12.12에서 `a96cf10`의 `git archive` 소스와 설치 wheel을 별도 프로세스로 실행했다. 기본 호출, 옵션을 생략한 기본 정책, 단일 지역 정책, `KR/US/UK` 정책 각각에서 케이스별 탐지 종류·시작·끝의 차이는 0건이었다. `detect_pii(text)`와 `detect(text)`는 일치했다. 후보의 정책 호출 세 종류는 각각 `korean_prose=False`를 명시했을 때도 같은 결과를 냈다. `analyze_text`의 미적용 후보 위치·종류도 같은 호출의 탐지 결과와 일치했다.
- 고정 E0 평가기의 기본·단일 지역 예측 JSONL은 보관 기준과 바이트 단위로 같았다. `ko-prose-region`을 켠 한국어 자유문 exact TP/FP는 PERSON 160/0, ORG 192/0, ADDRESS 192/0이었다. KR 전화·이메일·계좌·주민번호는 각각 320/320이었다. 단일 지역 끔에서 켬으로 바꿔 480케이스가 달라졌고 새 FP, 기존 TP 손실, 새 혼동 구간 적중, 실행 오류는 각각 0이었다. 평가기의 기존 CARD·POSTCODE 미매핑 집계는 단일 지역 끔과 켬이 동일했다.
- CP-04 기본·다중 지역 끔에서 세 자유문 유형 exact TP/FP 및 공개 구간 적중은 0이었다. 켬의 exact TP/FP는 PERSON 4/1, ORG 7/2, ADDRESS 8/5였고 공개 구간 3/56 및 주소 부분 일치 5건이 검출됐다. 이 결과는 검토용 격리 실행에만 사용한다. [E0 재현](README.ko.md) · [CP-04 채점기](cp04/evaluate.py)

## 017 및 POOKA 008 인계

- 017은 `2c1c5c5`에서 합성 기본·비기본 여섯 필드 정책을 별도 프로세스로 protocol 0–5에 직렬화했다. 세 wheel 설치본마다 12개를 열어 여섯 필드와 정책 해시, 기본 `False`, 구형 `detect` 위치를 대조했다. `key`·`length`의 `analyze_text` 계획 24개는 새 끔 정책의 계획과 일치했다. [고정 구형 fixture](../../packages/veilkit/tests/test_detection_policy_pickle.py)
- 011 인계의 `text-review-pin-check.py`를 사용했다. 기존 macOS POOKA 번들 Python이 합성 토큰 3개를 만들었고, 후보 `[encryption]` wheel 설치본이 네트워크 차단 상태에서 기존 암호화 SQLite 키셋 1개와 토큰 3/3을 복원했다. 잘못된 키, 손상 암호문, 깨진 토큰 및 미등록 순번에서 원값을 반환하지 않았다.
- 비교·복구 기준은 기존 pin `0.1.0` / `7b319f1c8e42866a6da25e860f037b8df1818f21`이다. 이번에 사용한 기존 macOS 번들의 `veilkit-bundle.json`에 기록된 wheel SHA-256은 `aae658a09bb020ed43ced5fd308c27470de5b912dbc18a2f55ed5068c4d60544`다. 008은 기존 pin을 기록해 두고 동일 005 입력·CPU NER·정책에서 기존 pin → 후보 pin off → 011 승인 적용 순으로 비교한다. 010 켬은 격리된 한 쌍의 비교로 기록한다. `stage-veilkit.cjs`가 다시 빌드한 OS별 wheel과 설치 번들은 위 로컬 wheel 해시와 별도로 식별하고 각 OS에서 `verify_bundle.py`로 확인한다.
- Desktop의 실제 UTF-16 유틸리티와 005의 합성 `mixed-minutes`를 이용한 011 예제는 같은 설치 wheel에서 통과했다. 가림 범위 4/4가 부분에서 전체로 바뀌었고 공개 코드·기존 토큰을 보존했다. 원문과 출력의 UTF-16 강조 위치가 일치했고 탐지 콜백은 처음 한 번만 호출됐다. 이는 소비자 API 스모크 결과다.

## 남은 확인

- GitHub Actions 6개 CPU 조합과 네이티브 배포 매트릭스, 독립 통합 리뷰, 서명·발행, 실제 POOKA macOS·Windows 후보 설치본 검증을 남겨 둔다. 태그 생성·push·PR·릴리스 워크플로 실행은 사용자 승인 대상이다.
- 018 성능 재측정을 위 wheel SHA-256에 묶는다. 008은 같은 005 입력과 별도 독립 평가로 실제 발신 누락 감소, 새 미탐·새 과탐·미승인 수신 0건, 이전 문서 사본·금고 복원, CPU 시간·메모리 및 롤백을 확인한다. 010은 기본 끔을 유지한다. strict HWPX는 012·014·016에서 인수한다.

검증 로그, 기준 비교와 로컬 재실행 스크립트는 후보 워크트리의 `experiments/261130_013_cpu_candidate/`에 보관했다.
