import unittest

from veilkit import DetectionPolicy, detect


class EnglishFinancialContextTests(unittest.TestCase):
    def test_opted_in_regions_recognize_names_and_local_hints(self):
        for region, text, expected in (
            ("US", "Bank of America 123-45-678901", "Bank of America 123-45-678901"),
            (
                "US",
                "Navy Federal Credit Union 123-45-678901",
                "Navy Federal Credit Union 123-45-678901",
            ),
            ("CA", "Transit number: 123 45 678901", "123 45 678901"),
            ("AU", "BSB 123-45-678901", "123-45-678901"),
            ("UK", "Sort code: 123 45 678901", "123 45 678901"),
            ("EU", "Transit number: 123-45-678901", "123-45-678901"),
            (
                "US",
                "Farmers & Merchants Bank 123-45-678901",
                "Farmers & Merchants Bank 123-45-678901",
            ),
        ):
            with self.subTest(region=region):
                self.assertEqual(detect(text), [])
                self.assertEqual(detect(text, policy=DetectionPolicy()), [])
                hits = detect(text, policy=DetectionPolicy(regions=(region,)))
                self.assertEqual(
                    [(hit.kind, text[hit.start : hit.end]) for hit in hits],
                    [("ACCOUNT", expected)],
                )
                policy = DetectionPolicy(regions=(region,), kinds=("EMAIL",))
                self.assertEqual(detect(text, policy=policy), [])

    def test_number_boundaries_and_existing_phone(self):
        us = DetectionPolicy(regions=("US",))
        phone = "Bank of America 987-654-3210"
        self.assertEqual(
            [(m.kind, phone[m.start : m.end]) for m in detect(phone, policy=us)],
            [("PHONE", "987-654-3210")],
        )
        text = "123456789012 Bank of America"
        self.assertEqual(
            [(m.kind, text[m.start : m.end]) for m in detect(text, policy=us)],
            [("ACCOUNT", text)],
        )
        self.assertEqual(detect("Bank of America\nAmount: 123456789012", policy=us), [])
        self.assertEqual(detect("Bank of America 123-45-678901-1234567", policy=us), [])

    def test_alphanumeric_and_decimal_boundaries(self):
        us = DetectionPolicy(regions=("US",))
        for text in (
            "Bank of America; amount: 123456789012",
            "Bank of America 123456789012.34",
            "Bank of America JAN202612345678",
            "Bank of America 2026-12-01 10:30",
            "Bank of America 12-01-2026 10:30",
        ):
            self.assertEqual(detect(text, policy=us), [])
        for text in ("Bank of America-123456789012", "123456789012-Bank of America"):
            self.assertEqual(
                [text[m.start : m.end] for m in detect(text, policy=us)], [text]
            )
        text = "Bank of America 123 4567890"
        hits = detect(text, policy=us)
        self.assertEqual(
            [(hit.kind, text[hit.start : hit.end]) for hit in hits], [("ACCOUNT", text)]
        )

    def test_region_isolation_and_negative_labels(self):
        for region, text in (
            ("AU", "Navy Federal Credit Union 123-45-678901"),
            ("UK", "Bank of America 123-45-678901"),
            ("EU", "Navy Federal Credit Union 123-45-678901"),
            ("CA", "Bank of America 123-45-678901"),
            ("US", "Citizens 123-45-678901 dates"),
            ("US", "Bank of America order 123-45-678901"),
            ("US", "Bank of America invoice 123-45-678901"),
            ("UK", "sort code: 12-34-56"),
            ("US", "Bank of America"),
            # The lexicon has no Australian or Canadian names (attribution-licensed sources).
            ("CA", "Royal Bank of Canada 123 45 678901"),
            ("AU", "Commonwealth Bank of Australia 123-45-678901"),
            ("AU", "Police & Nurses 123-45-678901"),
        ):
            with self.subTest(region=region):
                matches = detect(text, policy=DetectionPolicy(regions=(region,)))
                self.assertFalse(any(hit.kind == "ACCOUNT" for hit in matches))
