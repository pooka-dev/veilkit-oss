# 024 r7 동결 기록 양식

상태 **실험 종료, 동결 없음**. 024 실행 경로는 [r6 LOCK](ROUND6-LOCK.ko.md)을 따른다. [공식 명칭 목록 실험](ROUND7-OFFICIAL-NAMES.ko.md)의 개선은 tune 81문서 중 세 건의 FP 감소다. 독립 리뷰와 저부하 성능 판정이 남아 있다. 기존 공개 check는 회귀 자료다.

| 동결 기록 | 값 |
| --- | --- |
| 동결 당시 깨끗한 HEAD의 전체 커밋 SHA | 대기 |
| Git 버전 | 대기 |
| 그 HEAD에서 생성한 `candidate-r7.tar` SHA-256 | 대기 |
| `generalization/round7_policy.py` · `generalization/round7_public_names.py` · `person_fp/review.py` SHA-256 | 대기 |
| 하니스 파일별 SHA-256 | 대기 |
| 동결 외부 기록 UTC 및 관제 메시지 식별자 | 대기 |
| 2차 독립 리뷰 판정 및 앵커 | 대기 |
| 018 측정 판정 및 증거 | 대기 |
| 신규 독립 check 공개 기록과 실제 시작 UTC | 대기 |

동결 기록은 아래 명령을 실행한 깨끗한 HEAD를 기준으로 작성한다. 입력이나 하니스 수정 후에는 같은 HEAD의 기록을 사용할 수 없다. tar에는 Git 커밋의 pax 헤더가 포함되므로 같은 정책 바이트의 후속 커밋도 tar 해시가 달라진다.

```sh
set -eu
test -z "$(git status --porcelain)"
source_sha=$(git rev-parse HEAD)
git --version
git rev-parse HEAD
p=benchmarks/ko_prose
sh "$p/person_fp/round7_archive.sh" "$source_sha" > "$RUN_DIR/candidate-r7.tar"
shasum -a 256 "$RUN_DIR/candidate-r7.tar"
hash_file() {
  printf '%s ' "$1"
  git show "$source_sha:$1" | shasum -a 256
}
hash_file "$p/generalization/round7_policy.py"
hash_file "$p/generalization/round7_public_names.py"
for name in review round7_compare compare round6_compare round5_compare calibration round3_fixtures round7_probes round7_performance performance
do
  hash_file "$p/person_fp/$name.py"
done
hash_file "$p/cpu_candidate_perf.py"
```

외부 UTC와 식별자는 관제가 해시 묶음을 받은 뒤 기록하고 신규 독립 check를 공개하기 전에 확정한다. 기록은 후보 SHA와 함께 외부 영수증 또는 후속 증거 커밋에 남긴다. 하니스의 `--source`는 동결 HEAD에서 검증한다. 점검 시작 UTC는 동결 기록 이후여야 하며, 점검 JSON에도 같은 SHA를 써야 한다. check를 본 뒤 정책이 바뀌면 해당 세트는 회귀로 이동하고 다음 독립 check에는 새 동결 기록을 쓴다.

018은 관제가 지정한 저부하 단독 창에서 한국어 혼합부터 시작한다. 예열 2쌍, 순서 교대 30쌍 및 독립 역순 반복을 사용한다. 1분 부하 4.0 초과 쌍은 재시도하고 시간창 내에 30쌍을 완성하지 못하면 해당 실행을 보류한다. r6→r7 10,000자 실제 추론과 1 MiB 표준 재생의 추론 준비 시간을 구분한다. 규칙이 발동하는 합성 혼합 입력은 표준 입력과 별도로 결과를 기록한다. 1 MiB 무매칭·밀집 이메일과 기존 A·B 비교도 별도 실행으로 기록한다. wall·CPU P95, 초기화·첫 요청, RSS, 입출력 해시를 함께 남긴다.
