"""Ensure Office adapters reject unsafe ZIP containers before rewriting."""

import struct
import unittest
import zlib
from importlib import import_module
from importlib.util import find_spec
from io import BytesIO
from stat import S_IFLNK
from unittest.mock import Mock, patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def _package_with_raw_name(name):
    # Assigning after construction stores the name without OS normalization.
    member = ZipInfo("placeholder")
    member.filename = name
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as package:
        package.writestr(member, b"")
    return buffer.getvalue()


def invalid_packages(test):
    yield "invalid archive", b"invalid zip", "Invalid Office ZIP package"
    for name in ("/part", "../part", r"nested\part", "part\0.xml"):
        yield name, _package_with_raw_name(name), "Unsupported Office ZIP member"

    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as package:
        package.writestr("part", b"")
        with test.assertWarnsRegex(UserWarning, "Duplicate name"):
            package.writestr("part", b"")
    yield "duplicate", buffer.getvalue(), "Duplicate ZIP member"

    buffer = BytesIO()
    link = ZipInfo("link")
    link.create_system = 3
    link.external_attr = (S_IFLNK | 0o777) << 16
    with ZipFile(buffer, "w", ZIP_DEFLATED) as package:
        package.writestr(link, b"part")
    yield "symlink", buffer.getvalue(), "Unsupported Office ZIP member"

    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as package:
        package.writestr("part", b"")
    unsigned = buffer.getvalue()
    with ZipFile(buffer) as package:
        flags_offset = package.start_dir + 8
    encrypted = bytearray(unsigned)
    encrypted[flags_offset] |= 1
    yield "encrypted flag", bytes(encrypted), "Unsupported Office ZIP member"
    yield "oversized input", bytes(16 * 1024 * 1024) + unsigned, "16 MiB input limit"

    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as package:
        for i in range(2049):
            package.writestr(f"p{i}", b"")
    yield "too many entries", buffer.getvalue(), "exceeds expansion limits"

    buffer = BytesIO()
    chunk = bytes(1024 * 1024)
    with ZipFile(buffer, "w", ZIP_DEFLATED) as package, package.open("part", "w") as member:
        for _ in range(65):
            member.write(chunk)
    yield "oversized expansion", buffer.getvalue(), "exceeds expansion limits"


class OfficeZipRejectionTests(unittest.TestCase):
    def test_invalid_packages_fail_before_keyset_save(self):
        packages = list(invalid_packages(self))
        for name, dependencies, options in (
            ("docx", ("docx", "lxml"), {}),
            ("hwpx", ("lxml",), {}),
            ("pptx", ("lxml",), {}),
            ("xlsx", ("openpyxl", "defusedxml", "lxml"), {}),
            ("xlsx", ("openpyxl", "defusedxml", "lxml", "veilkit_native_xlsx"), {"engine": "umya"}),
        ):
            with self.subTest(adapter=name, options=options):
                if any(find_spec(dependency) is None for dependency in dependencies):
                    self.skipTest("Install the adapter's optional dependencies")
                adapter = import_module(f"veilkit.documents.{name}")
                for case, data, reason in packages:
                    with self.subTest(case=case):
                        store = Mock()
                        with self.assertRaisesRegex(ValueError, reason):
                            adapter.veil(data, store, **options)
                        store._save.assert_not_called()

    def test_unicode_path_names_are_checked(self):
        from veilkit.documents._shared import check_zip

        def package(unicode_name):
            member = ZipInfo("BinData/a.png")
            payload = b"\x01" + struct.pack("<L", zlib.crc32(b"BinData/a.png"))
            payload += unicode_name.encode()
            member.extra = struct.pack("<HH", 0x7075, len(payload)) + payload
            buffer = BytesIO()
            with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
                archive.writestr(member, b"")
            return buffer.getvalue()

        for separator in ("/", "\\"):
            with self.subTest(os_sep=separator), patch("os.sep", separator):
                self.assertEqual(check_zip(package("BinData/한글.png")), (1, 0))
                for name in (r"BinData\a.png", "BinData/a\0.png"):
                    with self.assertRaisesRegex(ValueError, "Unsupported Office ZIP member"):
                        check_zip(package(name))

    def test_names_normalized_by_windows_zipfile_are_rejected(self):
        from veilkit.documents._shared import check_zip

        data = _package_with_raw_name(r"word\document.xml")
        with patch("os.sep", "\\"):
            with ZipFile(BytesIO(data)) as package:
                self.assertEqual(package.namelist(), ["word/document.xml"])
            with self.assertRaisesRegex(ValueError, "Unsupported Office ZIP member"):
                check_zip(data)
