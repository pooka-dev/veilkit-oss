"""Compare exact private ORG retention on synthetic review counterexamples."""

import argparse
import hashlib
import json
from pathlib import Path

from veilkit import PiiMatch

from ..cpu_candidate_perf import offline_evidence
from ..generalization import round7_policy
from ..generalization.round6_policy import Round6Candidate
from .review import review_plan
from .round3_compare import SingleDocumentModelCache

# Ten inputs quoted in the round-one review, followed by four analogous pairs.
PRIVATE_ORG_PROBES = (
    ("새봄문구 마포구청에 납품했다", "새봄문구"),
    ("한솔가구 서초구청 계약 체결", "한솔가구"),
    ("우리 거래처인 가온문구 마포세무서에 신고", "가온문구"),
    ("가온완구 인천세관", "가온완구"),
    ("다온공구 성동경찰서", "다온공구"),
    ("새봄의료기구 보건소", "새봄의료기구"),
    ("한결연구 농업기술센터", "한결연구"),
    ("가람가구 역삼동 행정복지센터", "가람가구"),
    ("한빛도시 행정복지센터", "한빛도시"),
    ("새봄문구\t마포구청", "새봄문구"),
    ("가온연구 마포구청에 자료를 제출했다", "가온연구"),
    ("한솔가구\t서초구청에서 자료를 수령했다", "한솔가구"),
    ("한결공구 두빛동 행정복지센터에 납품했다", "한결공구"),
    ("명랑완구 광주세관에 반품 서류를 접수했다", "명랑완구"),
    ("경기도 한결연구 농업기술센터", "한결연구"),
    ("새봄문구\r\n마포구청", "새봄문구"),
    ("(주)한솔가구 서초구청 계약 체결", "(주)한솔가구"),
    ("문서번호: 가온상사총무과-20261", "가온상사"),
    ("1. 관련: 자료 안내 새봄무역영업과-2031", "새봄무역"),
    ("국민연금공단 가온지원과 업무협약", "가온지원"),
    ("광주광역시교육감 새봄문구 대표와 면담했다", "새봄문구"),
    ("광주광역시교육감연구회가 출판물을 발간하였다", "광주광역시교육감연구회"),
    ("참석 기관 명단\n1. 새봄의료기구 보건소", "새봄의료기구"),
    ("발신: 새봄의료기구 보건소", "새봄의료기구"),
    ("새봄문구\t마포구청. 담당자 김예봄 님", "새봄문구"),
    ("발신: 주식회사 외교부", "주식회사 외교부"),
    ("수원지방법원 유한회사 담당자가 전화를 받았다", "수원지방법원 유한회사"),
    ("민간 업체명: 울주군의회", "울주군의회"),
    ("경기도 주식회사 농업기술센터", "주식회사 농업기술센터"),
    ("청솔통일부에서 계약을 체결했다", "청솔통일부"),
    ("옥천군 농업기술센터 새봄문구 대표에게 회신했다", "새봄문구"),
)


def run(bundle):
    baseline = Round6Candidate(bundle)
    candidate = round7_policy.Round7Candidate(bundle)
    baseline.parent.model = candidate.parent.model = SingleDocumentModelCache(
        baseline.parent.model
    )
    report = []
    for i, (text, value) in enumerate(PRIVATE_ORG_PROBES, 1):
        start = text.index(value)
        gold = ("ORG", start, start + len(value))
        spans = {
            name: {
                (m.kind, m.start, m.end)
                for m in review_plan(
                    arm, text, policy_version=f"024-r7/probe/{name}"
                ).candidates
            }
            for name, arm in (("r6", baseline), ("r7", candidate))
        }
        mocked = PiiMatch(start, gold[2], "ORG")
        _, reason = next(round7_policy.decisions(text, [mocked]))
        report.append(
            {
                "probe": i,
                "keeps_mocked_org": reason is None,
                "r6_exact": gold in spans["r6"],
                "r7_exact": gold in spans["r7"],
                "lost_protected_overlap": any(
                    kind == "ORG" and left < gold[2] and gold[1] < right
                    for kind, left, right in spans["r6"] - spans["r7"]
                ),
                "removed_org_proposals": sum(
                    kind == "ORG" for kind, _, _ in spans["r6"] - spans["r7"]
                ),
            }
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = {
        "policy_sha256": hashlib.sha256(
            Path(round7_policy.__file__).read_bytes()
        ).hexdigest(),
        "network": offline_evidence(None),
        "probes": run(args.bundle),
    }
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
