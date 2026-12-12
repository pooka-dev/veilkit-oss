"""Verify the public entry points after separating the implementation modules."""

import unittest
from importlib import import_module
from importlib.util import find_spec

import veilkit
from veilkit import masking, restoration
from veilkit.masking import VeiledFile, VeiledText
from veilkit.restoration import RestoredSpan, RestoredText


class PublicLayoutTests(unittest.TestCase):
    def test_text_names_point_at_the_implementation_modules(self):
        self.assertIs(veilkit.veil, masking.veil)
        self.assertIs(veilkit.unveil, restoration.unveil)
        self.assertIs(veilkit.unveil_with_spans, restoration.unveil_with_spans)
        self.assertIs(veilkit.VeiledFile, VeiledFile)
        self.assertIs(veilkit.VeiledText, VeiledText)
        self.assertIs(veilkit.RestoredSpan, RestoredSpan)
        self.assertIs(veilkit.RestoredText, RestoredText)

    def test_removed_compatibility_names_are_gone(self):
        removed = (
            "DetectionPolicy",
            "PII_KINDS",
            "PiiMatch",
            "PseudonymizedFile",
            "PseudonymizedText",
            "detect_pii",
            "migrate_keyset_store",
            "pseudonymize",
            "restore",
            "restore_with_spans",
        )
        for name in removed:
            with self.subTest(name=name):
                self.assertNotIn(name, veilkit.__all__)
                self.assertFalse(hasattr(veilkit, name))
        self.assertIsNone(find_spec("veilkit._text"))
        self.assertIsNone(find_spec("veilkit._keyset_migration"))

    def test_all_lists_only_defined_names(self):
        self.assertEqual(len(veilkit.__all__), len(set(veilkit.__all__)))
        for name in veilkit.__all__:
            with self.subTest(name=name):
                self.assertTrue(hasattr(veilkit, name))

    def test_document_modules_keep_both_import_paths_without_aliases(self):
        dependencies = {
            "csv": (),
            "docx": ("docx", "lxml"),
            "env": (),
            "hwpx": ("lxml",),
            "json": (),
            "markdown": (),
            "pptx": ("lxml",),
            "xlsx": ("openpyxl", "defusedxml", "lxml"),
            "xlsx_bulk": ("openpyxl", "defusedxml", "lxml"),
        }
        for name, extras in dependencies.items():
            with self.subTest(adapter=name):
                if any(find_spec(extra) is None for extra in extras):
                    self.skipTest(f"Install the {name} adapter dependencies")
                adapter = import_module(f"veilkit.documents.{name}")
                previous = import_module(f"veilkit.{name}")
                self.assertIs(previous.veil, adapter.veil)
                self.assertIs(previous.unveil, adapter.unveil)
                self.assertFalse(hasattr(adapter, "pseudonymize"))
                self.assertFalse(hasattr(adapter, "restore"))
                self.assertFalse(hasattr(previous, "pseudonymize"))
                self.assertFalse(hasattr(previous, "restore"))
