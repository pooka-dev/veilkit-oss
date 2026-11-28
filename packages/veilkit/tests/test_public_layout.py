"""Verify the public entry points after separating the implementation modules."""

import unittest
from importlib import import_module
from importlib.util import find_spec

import veilkit
from veilkit import masking, restoration
from veilkit._files import PseudonymizedFile
from veilkit._text import PseudonymizedText, RestoredSpan, RestoredText


class PublicLayoutTests(unittest.TestCase):
    def test_text_names_and_serialized_result_paths_remain_compatible(self):
        self.assertIs(veilkit.veil, masking.veil)
        self.assertIs(veilkit.pseudonymize, masking.veil)
        self.assertIs(veilkit.unveil, restoration.unveil)
        self.assertIs(veilkit.restore, restoration.unveil)
        self.assertIs(veilkit.restore_with_spans, restoration.unveil_with_spans)
        self.assertIs(veilkit.PseudonymizedFile, PseudonymizedFile)
        self.assertIs(veilkit.PseudonymizedText, PseudonymizedText)
        self.assertIs(veilkit.RestoredSpan, RestoredSpan)
        self.assertIs(veilkit.RestoredText, RestoredText)

    def test_document_modules_keep_both_import_paths(self):
        dependencies = {
            "csv": (),
            "docx": ("docx", "lxml"),
            "hwpx": ("lxml",),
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
                self.assertIs(previous.pseudonymize, adapter.veil)
                self.assertIs(previous.unveil, adapter.unveil)
                self.assertIs(previous.restore, adapter.unveil)
