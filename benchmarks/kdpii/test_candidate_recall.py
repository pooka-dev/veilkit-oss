import unittest

from benchmarks.kdpii.candidate_recall import number_candidates, score_candidates
from benchmarks.kdpii.evaluate import dialogue_split


class NumberCandidateTests(unittest.TestCase):
    def test_group_windows_keep_exact_edges_inside_a_longer_run(self):
        core = "119-77-123456"
        text = f"32 {core}"
        result = number_candidates(text)
        self.assertEqual(result["compact"], set())
        self.assertEqual(result["whole_run"], {(0, len(text))})
        self.assertIn((3, len(text)), result["subranges"])
        self.assertLessEqual(result["whole_run"], result["subranges"])

    def test_candidates_stop_at_existing_tokens_and_line_breaks(self):
        token = "[[veilkit:01234567890123456789012345678901:1]]"
        text = f"4000 0000 {token} 0000 0000\n0000"
        self.assertTrue(all(not spans for spans in number_candidates(text).values()))

    def test_scoring_requires_both_edges_and_consumes_each_candidate_once(self):
        number = "119-77-123456"
        text = f"32 {number}"
        annotation = {
            "label": "QT_ACCOUNT_NUMBER",
            "begin": 3,
            "end": len(text),
            "form": number,
        }
        rows = [
            {
                "sentence": [
                    {
                        "id": "Synthetic.007.1",
                        "form": text,
                        "PNE": [annotation, annotation],
                    },
                    {"id": "Synthetic.007.2", "form": number, "PNE": []},
                ]
            }
        ]
        result = score_candidates(rows, dialogue_split("Synthetic.007"))
        methods = result["methods"]
        self.assertEqual(methods["whole_run"]["targets"]["ACCOUNT"]["hits"], 0)
        self.assertEqual(methods["subranges"]["targets"]["ACCOUNT"]["recall"], 0.5)
        self.assertEqual(methods["subranges"]["unannotated_candidates"], 1)
        self.assertNotIn(number, repr(result))
