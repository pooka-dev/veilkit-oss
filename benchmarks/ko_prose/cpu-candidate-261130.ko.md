# 261130_013 CPU 후보 로컬 검증

> 0.4부터 이 기록이 실행한 작업 트리 벤치마크 스크립트는 새 공개 이름(`Policy`, `Match` 등)을 쓴다. 기록 당시의 커밋·wheel로 재현할 때는 절의 안내와 기록에 적힌 고정 커밋·tar 절차를 먼저 따르고, 그런 안내나 절차가 없으면 `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트를 쓰고, 기록의 wheel이나 venv가 없으면 그 체크아웃의 `packages/veilkit/src`를 `PYTHONPATH`에 둔다.

`a96cf108b06dab45e0419ab0d2abb6546e3fec8d`에 011, 010, 017을 순서대로 통합한 커밋은 `769ef1d2b91ca94c353fe76b1e11cc04be59c60b`다. 버전 `0.1.1rc2`를 적용한 후보 소스는 `da40500172f5410915a5a7b45bdba6ced5aedd55`이고 제안 태그명은 `v0.1.1rc2`다. 로컬 배포물은 POOKA 008 검토를 위한 CPU 후보이며 `DetectionPolicy.korean_prose`의 기본값은 `False`다. `True`는 KR·ko 조건의 별도 승인 검토에만 사용한다. 015의 A′·C′는 통합 범위에서 제외했다.

| 대상 | 원본 순서 | 통합 커밋 순서 |
| --- | --- | --- |
| 011 텍스트 검토 | `f735f8f`, `8f2c1e9` | `f92e745`, `617d773` |
| 010 한국어 자유문 | `235ec75`, `a35c30a`, `0314ddf`, `ddea9ac`, `26f49b4`, `2494053` | `b23b068`, `fdea649`, `46af2d8`, `3b0eefe`, `898dd0a`, `ab1259b` |
| 017 정책 pickle | `cc6715b`, `0bdf805`, `19242cd`, `855b43f`, `2a35316` | `6314a9d`, `acc8d0b`, `fb11e95`, `81b13a1`, `769ef1d` |

`235ec75`는 010의 `ddea9ac`가 수정하는 평가 스크립트의 선행 커밋이다. `git cherry-pick -x`로 충돌 없이 적용했다. 독립 리뷰에서 patch-id 13/13 일치와 015 제외를 확인했다. `da40500`은 코어와 두 네이티브 패키지의 버전 매니페스트 및 lockfile을 갱신한다. 라이브러리 코드는 독립 리뷰가 확인한 통합본과 같다. [텍스트 검토 사용법](../../GUIDE.md#review-text-before-veiling) · [한국어 평가 계약](README.ko.md) · [017 호환 계약](cp04/README.ko.md#017-detectionpolicy-pickle-호환)

## 배포물

`0.1.1rc1`은 `a96cf10` 릴리스 리허설 전용이며 013 인계 후보에서 제외한다. Hosted 리허설 wheel SHA-256은 `29519edcfa144119307021e13089ab76bee81bea310d99dce332a56809062c85`, sdist는 `53ad9ebdf90a93a18bb836d122d8a5ea7c9c0cf1ff4685dad3b2714e0e85e3c2`다. 로컬 리허설의 wheel은 `33ec8abe5f40c412c8d00e85669bdce061ba079d2bd654a34ecfaba049a75779`, sdist는 `295df5a222ca3ff5c4470bab48f00e42e94723e4ff6d2fb667d6e31ed8f9a304`다. 동일 파일명으로 만든 통합본의 최초 검증물 `84338069…`·`2ba9c8fc…`는 `0.1.1rc2`로 교체했다. [리허설 core·native 해시 8개](cpu-candidate-261130/a96cf10-hosted-SHA256SUMS)

macOS 26.5.2 arm64(25F84), CPython 3.12.12, uv 0.9.26, setuptools 84.2.1로 두 번 빌드했다. `da40500`의 `git archive`를 각각 빈 디렉터리에 풀고 `SOURCE_DATE_EPOCH=1795983719`(커밋 시각)로 고정해 `uv build --offline --python 3.12.12 --package veilkit --out-dir ../dist`를 실행했다. 두 wheel의 바이트는 일치했다. 두 sdist는 경로와 내용이 69/69 일치했고 tar 항목 13개의 PAX `mtime`만 달라 해시가 달랐다. 두 번째 sdist의 해시는 `edc8943f86ec39e56b698a7d0ef82a4cf5c92ac4a043d12bddf2813c77ae59c9`다. 버전 검사 `python .github/scripts/release_version.py --tag v0.1.1rc2`, `uv lock --offline --check`, `twine check --strict`를 통과했다. [요약 로그](cpu-candidate-261130/verification.txt)

아래 해시는 첫 번째 로컬 빌드와 SBOM을 식별한다. **발행 정본은 승인된 CI가 생성한 바이트와 SHA-256이다.** 로컬 해시는 이번 검증과 018 재측정의 참조용이다. [로컬 SHA256SUMS](cpu-candidate-261130/SHA256SUMS)

| 파일 | SHA-256 |
| --- | --- |
| `veilkit-0.1.1rc2-py3-none-any.whl` | `2173fa05150d4e6ae26194c38965ccab8f889c3908e868d0e364b8a114983a95` |
| `veilkit-0.1.1rc2.tar.gz` | `8f03246850341a5a133d9689b0d3b2a1f4ceafe1c1ef1379f2c6aad5dc7771df` |
| `veilkit-core.cdx.json` | `84eb7cb19b762e8ed44731434ebcfd13bbcc088e78c54ee271c772eeb7b4d25f` |
| `veilkit-all-lock.cdx.json` | `0958fb5282649fda6e99b21a76cda6dea1fc64d22025517b35a7dbe9538d100c` |

기본 wheel은 `Requires-Python >=3.11`, 일반 설치 의존성 0개, MIT다. `[all]` 및 Office wheel 감사에서 검사 대상 GPU 런타임과 모델 가중치는 발견되지 않았다. `veilkit.acceleration` SDK도 이 후보에 포함되지 않는다. 암호화 검사에서 `cryptography 50.0.2`, `cffi 2.1.1`, `pycparser 3.12`를 설치했다. CycloneDX 1.5 SBOM은 `uv export --locked --offline --package veilkit --no-dev --format cyclonedx1.5`와 같은 명령에 `--extra all`을 추가해 lock에서 각각 내보냈다. POOKA 008에서 OS별 번들 SBOM과 고지를 확인한다. [코어 SBOM](cpu-candidate-261130/veilkit-core.cdx.json) · [all extra SBOM](cpu-candidate-261130/veilkit-all-lock.cdx.json) · [코어 라이선스](../../LICENSE) · [제3자 고지](../../THIRD_PARTY_NOTICES.md)

## macOS arm64 설치와 테스트

| CPython | rc2 코어 + 네이티브 wheel 전체 | 무의존 wheel / sdist | CPU 배포 확인 | 구형 정책 pickle |
| --- | --- | --- | --- | --- |
| 3.11.14 | 10,223 통과, 0 스킵 | 통과 / 통과 | 통과 | 12/12 통과 |
| 3.12.12 | 10,223 통과, 0 스킵 | 통과 / 통과 | 통과 | 12/12 통과 |
| 3.14.7 | 10,223 통과, 0 스킵 | 통과 / 통과 | 통과 | 12/12 통과 |

- 각 버전의 격리 환경에 `uv sync --offline --locked --python <버전> --package veilkit --all-extras`로 테스트 의존성을 준비했다. VeilKit을 위 코어 wheel로 교체하고 Rust 1.97.1과 maturin 1.13.3으로 별도 빌드한 `rc2` 네이티브 XLSX·포맷 wheel 두 개를 함께 설치했다. `python -I scripts/test_python.py -v`는 고정 SHA-256의 영어 POS 모델을 확인하고 세 버전에서 10,223건씩 실행했다. 네이티브 검사용 wheel 해시와 실행 결과도 요약 로그에 있다.
- 무의존 매트릭스 6건은 새 venv마다 `uv pip install --offline --no-deps`로 설치하고 `uv pip check`와 패키지 목록으로 VeilKit 단독 설치를 확인했다. 각 설치본에서 코어 테스트 25건과 네트워크 차단 상태에서 `review_smoke.py`의 `key`·`length`를 실행했다. 두 방식 모두 기존 토큰을 보존하고, 후보 4개에서 유지·수동 추가를 포함한 실제 범위 5개를 반환했으며 원문을 정확히 복원했다.
- `python scripts/check_core_distribution.py <dist> 0.1.1rc2`는 세 버전에서 산출물 해시, 클린 wheel import, Office 의존성 감사, wheel·sdist 암호화 SQLite 재개방과 왕복, 잘못된 키 거부, README 예제를 검증했다. 배포 확인 스크립트의 설치 준비 단계는 패키지 인덱스를 사용했다. 실행 중 소켓과 외부 프로세스 호출은 차단했다. [릴리스 검증 명령](../../RELEASING.md#build-and-release-on-github)

## 기본 동작과 검토용 A/B

E0 시드 `261130`의 기존 합성 홀드아웃 2,160건과 CP-04 120건을 사용했다. E0 코퍼스 SHA-256은 `3ea9e25312593d10af2c4aa08ef9e1ed550fb5e6af2a9ad6ca42af632116476f`, 평가기 SHA-256은 `8b731c889770aa355bbb9734f41a56744734c85b5a581dcfab8c9685bfa6c098`, CP-04 코퍼스 SHA-256은 `cb96a5fcc2628739b8c901c0e6b21a3187c6a03e556c6c89837cdd2333234de8`다. 읽기 전용 E0 복사본과 Git에 추적된 CP-04 코퍼스를 사용했다.

- 네트워크 차단 CPython 3.12.12에서 `a96cf10`의 `git archive` 소스와 설치 wheel을 별도 프로세스로 실행했다. 기본 호출, 옵션을 생략한 기본 정책, 단일 지역 정책, `KR/US/UK` 정책 각각에서 케이스별 탐지 종류·시작·끝의 차이는 0건이었다. `detect_pii(text)`와 `detect(text)`는 일치했다. 후보의 정책 호출 세 종류는 각각 `korean_prose=False`를 명시했을 때도 같은 결과를 냈다. `analyze_text`의 미적용 후보 위치·종류도 같은 호출의 탐지 결과와 일치했다.
- 공개 종류와 정책 입력의 호환성에는 `ORG` 추가가 있다. `a96cf10`에서 `ValueError`였던 `DetectionPolicy(kinds={"ORG"})`는 옵션이 꺼져 있어도 유효하다. 내장 기관 후보는 옵션을 켜고 KR·ko를 선택해야 나온다. 옵션이 꺼져 있어도 호출자 탐지기가 반환한 `ORG`는 정책 필터를 통과할 수 있다. 008에서 `PII_KINDS`를 열거한다면 이 차이를 반영한다. [검증 스크립트](cpu-candidate-261130/compare.py)
- 고정 E0 평가기의 기본·단일 지역 예측 JSONL은 보관 기준과 바이트 단위로 같았다. `ko-prose-region`을 켠 한국어 자유문 exact TP/FP는 PERSON 160/0, ORG 192/0, ADDRESS 192/0이었다. KR 전화·이메일·계좌·주민번호는 각각 320/320이었다. 단일 지역 끔에서 켬으로 바꿔 480케이스가 달라졌고 새 FP, 기존 TP 손실, 새 혼동 구간 적중, 실행 오류는 각각 0이었다. 평가기의 기존 CARD·POSTCODE 미매핑 집계는 단일 지역 끔과 켬이 동일했다.
- CP-04 기본·다중 지역 끔에서 세 자유문 유형 exact TP/FP 및 공개 구간 적중은 0이었다. 켬의 exact TP/FP는 PERSON 4/1, ORG 7/2, ADDRESS 8/5였고 공개 구간 3/56 및 주소 부분 일치 5건이 검출됐다. 이 결과는 검토용 격리 실행에만 사용한다. [E0 재현](README.ko.md) · [CP-04 채점기](cp04/evaluate.py)

## 017 및 POOKA 008 인계

- 017은 `2c1c5c5`에서 합성 기본·비기본 여섯 필드 정책을 별도 프로세스로 protocol 0–5에 직렬화했다. 세 wheel 설치본마다 12개를 열어 여섯 필드와 정책 해시, 기본 `False`, 구형 `detect` 위치를 대조했다. `key`·`length`의 `analyze_text` 계획 24개는 새 끔 정책의 계획과 일치했다. 검증 스크립트(`dc0ee24:benchmarks/ko_prose/cpu-candidate-261130/check_pickle.py`, 0.4에서 삭제) · 고정 구형 fixture(`dc0ee24:packages/veilkit/tests/test_detection_policy_pickle.py`, 0.4에서 삭제)
- 011 인계의 `text-review-pin-check.py`를 사용했다. 기존 macOS POOKA 번들 Python이 합성 토큰 3개를 만들었고, 후보 `[encryption]` wheel 설치본이 네트워크 차단 상태에서 기존 암호화 SQLite 키셋 1개와 토큰 3/3을 복원했다. 잘못된 키, 손상 암호문, 깨진 토큰 및 미등록 순번에서 원값을 반환하지 않았다.
- 비교·복구 기준은 기존 pin `0.1.0` / `7b319f1c8e42866a6da25e860f037b8df1818f21`이다. 이번에 사용한 기존 macOS 번들의 `veilkit-bundle.json`에 기록된 wheel SHA-256은 `aae658a09bb020ed43ced5fd308c27470de5b912dbc18a2f55ed5068c4d60544`다. 008은 기존 pin을 기록해 두고 동일 005 입력·CPU NER·정책에서 기존 pin → 후보 pin off → 011 승인 적용 순으로 비교한다. 010 켬은 격리된 한 쌍의 비교로 기록한다. `stage-veilkit.cjs`가 다시 빌드한 OS별 wheel과 설치 번들은 위 로컬 wheel 해시와 별도로 식별하고 각 OS에서 `verify_bundle.py`로 확인한다.
- Desktop의 실제 UTF-16 유틸리티와 005의 합성 `mixed-minutes`를 이용한 011 예제는 같은 설치 wheel에서 통과했다. 가림 범위 4/4가 부분에서 전체로 바뀌었고 공개 코드·기존 토큰을 보존했다. 원문과 출력의 UTF-16 강조 위치가 일치했고 탐지 콜백은 처음 한 번만 호출됐다. 이는 소비자 API 스모크 결과다.

## 남은 확인

- 독립 통합 리뷰의 주요 1건과 경미 5건을 기록하고 반영했다. 유지관리자는 버전·문서·증거 변경에 대해 추가 리뷰 회차 없이 인계를 승인했다.
- GitHub Actions의 CPU 6개 조합 및 네이티브 배포 매트릭스, 서명 대상과 절차의 정의, 실제 POOKA macOS·Windows 후보 설치본 검증이 남았다. 불변 태그 생성·push·PR·릴리스 워크플로 실행과 발행은 사용자 승인 대상이다.
- 018 성능 재측정을 위 wheel SHA-256에 묶는다. 008은 같은 005 입력과 별도 독립 평가로 실제 발신 누락 감소, 새 미탐·새 과탐·미승인 수신 0건, 이전 문서 사본·금고 복원, CPU 시간·메모리 및 롤백을 확인한다. 010은 기본 끔을 유지한다. strict HWPX는 012·014·016에서 인수한다.

스모크 요약, 체크섬, SBOM과 재실행 스크립트를 Git에 보관했다. 배포물 바이트와 전체 로그는 저장소 밖의 로컬 보관본에 있다. [검증 요약 로그](cpu-candidate-261130/verification.txt)

## 기본 경로·pickle 검증 재실행

> 0.4에서 정책 pickle 복원과 `cpu-candidate-261130/check_pickle.py`를 제거했고, `compare.py` 등 남은 스크립트는 새 공개 이름을 쓴다. 아래 명령은 `0.1.1rc2` 후보를 재현할 때만 쓰며, `git worktree add <경로> dc0ee24`로 만든 체크아웃의 스크립트로 실행한다.

저장소 루트에서 `e0_corpus`를 고정 E0 `corpus.jsonl`, `candidate_python`을 `0.1.1rc2` wheel이 설치된 새 venv의 Python 절대경로로 설정한다. 이 명령은 macOS에서 검증 프로세스의 네트워크를 차단하고, 별도 프로세스에서 만든 합성 정책 pickle만 사용한다.

```sh
checks=$(mktemp -d)
scripts=benchmarks/ko_prose/cpu-candidate-261130
mkdir -p "$checks/e0" "$checks/a96cf10-packages" "$checks/2c1c5c5-packages"
cp "$e0_corpus" "$checks/e0/corpus.jsonl"
chmod a-w "$checks/e0/corpus.jsonl"
git archive a96cf10 packages/veilkit/src | tar -x --strip-components 1 -C "$checks/a96cf10-packages"
git archive 2c1c5c5 packages/veilkit/src | tar -x --strip-components 1 -C "$checks/2c1c5c5-packages"
profile='(version 1) (allow default) (deny network*)'
PYTHONPATH="$checks/a96cf10-packages/veilkit/src" /usr/bin/sandbox-exec -p "$profile" \
  "$candidate_python" -B "$scripts/compare.py" baseline "$checks"
/usr/bin/sandbox-exec -p "$profile" "$candidate_python" -I -B "$scripts/compare.py" candidate "$checks"
PYTHONPATH="$checks/2c1c5c5-packages/veilkit/src" /usr/bin/sandbox-exec -p "$profile" \
  "$candidate_python" -B "$scripts/check_pickle.py" baseline "$checks"
/usr/bin/sandbox-exec -p "$profile" "$candidate_python" -I -B "$scripts/check_pickle.py" candidate "$checks"
```
