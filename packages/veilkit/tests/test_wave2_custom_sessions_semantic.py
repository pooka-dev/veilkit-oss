"""Tests for Wave 2: custom rules, clean 0.4 keyset schema, VeilSession, and semantic tokens."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import unittest
from contextlib import closing
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

import veilkit
from veilkit import (
    Allowlist,
    GlossaryMatcher,
    KeysetEntry,
    KeysetNotFoundError,
    Match,
    Policy,
    RegexMatcher,
    RegexRule,
    RocksDBKeysetStore,
    SQLiteKeysetStore,
    TokenProfile,
    VeilSession,
    analyze_text,
    apply_text_review,
    approve_text_review,
    detect,
    unveil,
    unveil_with_spans,
    veil,
)
from veilkit._keyset_store import KeysetRecord
from veilkit.llm import ConversationVeil, StreamUnveiler


class CustomRulesTests(unittest.TestCase):
    def test_glossary_matcher_mapping_korean_particles_and_boundaries(self):
        glossary = GlossaryMatcher(
            {
                "PROJECT": ["Project-Orion", "오리온"],
                "CLIENT": ["Acme Corp", "Acme"],
            },
            priority=("CLIENT", "PROJECT"),
        )
        text = "Project-Orion은 Acme Corp와 계약했고, 오리온에서 Acmex나 오리온자리는 제외다."
        found = glossary(text)
        self.assertEqual(
            [(m.kind, text[m.start : m.end]) for m in found],
            [
                ("PROJECT", "Project-Orion"),
                ("CLIENT", "Acme Corp"),
                ("PROJECT", "오리온"),
            ],
        )
        self.assertNotIn("Orion", repr(glossary))
        self.assertNotIn("Acme", repr(glossary))

    def test_glossary_case_sensitivity_and_unicode_expansion(self):
        insensitive = GlossaryMatcher(["Straße", "Alpha"], kind="CODE")
        text = "STRASSE and alpha"
        self.assertEqual(
            [(m.kind, text[m.start : m.end]) for m in insensitive(text)],
            [("CODE", "STRASSE"), ("CODE", "alpha")],
        )
        sensitive = GlossaryMatcher([("Alpha", "CODE")], case_sensitive=True)
        self.assertEqual(sensitive("alpha"), [])
        self.assertEqual(len(sensitive("Alpha")), 1)

    def test_regex_rule_capture_groups_and_redos_defense(self):
        rules = RegexMatcher(
            [
                RegexRule("TICKET", r"\bENG-\d{4}-\d{4}\b"),
                RegexRule("API_SECRET", r"secret=([A-Za-z0-9_-]{8,})", group=1),
                RegexRule("TOKEN", r"key:(?P<val>(?:[A-Z]{2,4}-)?\d{4})", group="val"),
                RegexRule("CARD_FMT", r"(?:[0-9]{4}-){3}[0-9]{4}"),
            ]
        )
        text = "Issue ENG-2026-0042 secret=AbCd1234_x key:AB-9999"
        found = rules(text)
        self.assertEqual(
            [(m.kind, text[m.start : m.end]) for m in found],
            [
                ("TICKET", "ENG-2026-0042"),
                ("API_SECRET", "AbCd1234_x"),
                ("TOKEN", "AB-9999"),
            ],
        )
        self.assertNotIn("secret=", repr(rules))

        for unsafe in (
            r"(a+)+",
            r"(a*)*",
            r"(a?)+",
            r"(a|aa)+",
            r"([a-z]+){2,}",
            r"(\w+)\1+",
            "a" * 2049,
        ):
            with self.subTest(pattern=unsafe[:30]):
                with self.assertRaisesRegex(ValueError, "limit|quantifiers"):
                    RegexRule("BAD", unsafe)

    def test_allowlist_and_policy_builtins_off(self):
        glossary = GlossaryMatcher({"PROJECT": ["Orion", "PublicDemo"]})
        regex = RegexMatcher([RegexRule("TICKET", r"ENG-\d{4}")])
        allow = Allowlist(
            terms=("PublicDemo", "example.com"),
            patterns=(r"ENG-0000",),
            kinds=("PROJECT", "TICKET", "EMAIL"),
        )
        policy = Policy(
            builtins=False,
            detectors=(glossary, regex),
            allowlist=allow,
        )
        text = "Orion PublicDemo ENG-0000 ENG-1234 alice@example.com"
        found = detect(text, policy=policy)
        self.assertEqual(
            [(m.kind, text[m.start : m.end]) for m in found],
            [("PROJECT", "Orion"), ("TICKET", "ENG-1234")],
        )
        # Exact match semantics: "example.com" in allowlist must NOT suppress "alice@example.com"
        found_email = detect(
            "alice@example.com", policy=Policy(allowlist=allow)
        )
        self.assertEqual(len(found_email), 1)
        self.assertEqual(found_email[0].kind, "EMAIL")
        self.assertNotIn("PublicDemo", repr(allow))

    def test_review_distinguishes_policy_detectors_and_preserves_kind(self):
        glossary = GlossaryMatcher({"PROJECT": ["Orion"]})
        policy = Policy(detectors=(glossary,), allowlist=Allowlist(["ignore@example.com"]))
        text = "Orion contact alice@example.com and ignore@example.com"
        plan = analyze_text(text, policy_version="v1", policy=policy, token_mode="semantic")
        self.assertEqual(
            [(c.kind, c.sources, text[c.start : c.end]) for c in plan.candidates],
            [
                ("PROJECT", ("custom",), "Orion"),
                ("EMAIL", ("builtin",), "alice@example.com"),
            ],
        )
        approval = approve_text_review(text, plan, policy_version="v1")
        with TemporaryDirectory() as tmp:
            store = SQLiteKeysetStore(Path(tmp) / "plain.db", plaintext=True)
            result = apply_text_review(text, approval, store, policy_version="v1")
            self.assertIn("_PROJECT_1", result.text)
            self.assertIn("_EMAIL_2", result.text)
            self.assertEqual(
                unveil(result.text, result.keyset_id, store, token_mode="semantic"), text
            )


class CleanSchemaAndLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.key = secrets.token_bytes(32)

    def _check_store_lifecycle(self, store):
        now = time()
        active_id = "1" * 32
        expired_id = "2" * 32
        active_rec = KeysetRecord(
            keyset_id=active_id,
            entries=(
                KeysetEntry(
                    ordinal=1,
                    original="Orion",
                    kind="PROJECT",
                    data_type="text",
                    token=f"VK_{active_id[:8]}_PROJECT_1",
                    transform={"note": "custom"},
                ),
            ),
            token_mode="semantic",
            expires_at=now + 3600,
            shared=False,
        )
        expired_rec = KeysetRecord(
            keyset_id=expired_id,
            entries=(KeysetEntry(ordinal=1, original="stale@example.com", kind="EMAIL"),),
            expires_at=now - 10,
            shared=False,
        )
        store._save_record(active_rec)
        store._save_record(expired_rec)

        self.assertTrue(store.exists(active_id))
        self.assertFalse(store.exists(expired_id))
        loaded = store._load_record(active_id)
        self.assertEqual(loaded.entries[0].kind, "PROJECT")
        self.assertEqual(loaded.entries[0].token, f"VK_{active_id[:8]}_PROJECT_1")
        self.assertEqual(loaded.entries[0].transform, {"note": "custom"})
        with self.assertRaises(KeysetNotFoundError):
            store._load_record(expired_id)

        self.assertEqual(store.purge_expired(now=now), 1)
        self.assertEqual(store.purge_expired(now=now), 0)
        self.assertTrue(store.delete(active_id))
        self.assertFalse(store.delete(active_id))
        self.assertFalse(store.exists(active_id))

    def test_plaintext_sqlite_metadata_ttl_and_delete(self):
        store = SQLiteKeysetStore(self.tmp / "plain.sqlite3", plaintext=True)
        self._check_store_lifecycle(store)

    @unittest.skipUnless(find_spec("cryptography"), "Install encryption extra")
    def test_encrypted_sqlite_metadata_ttl_and_tamper_resistance(self):
        db_path = self.tmp / "enc.sqlite3"
        store = SQLiteKeysetStore(db_path, key=self.key)
        self._check_store_lifecycle(store)

        # Altering SQL expires_at column cannot extend authenticated TTL inside payload.
        expired_id = "3" * 32
        store._save_record(
            KeysetRecord(
                keyset_id=expired_id,
                entries=(KeysetEntry(ordinal=1, original="secret@example.com"),),
                expires_at=time() - 5,
            )
        )
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute(
                "UPDATE keysets SET expires_at = ? WHERE id = ?",
                (time() + 99999, expired_id),
            )
        self.assertFalse(store.exists(expired_id))
        with self.assertRaises(KeysetNotFoundError):
            store._load_record(expired_id)
        self.assertEqual(store.purge_expired(), 1)

    @unittest.skipUnless(
        all(find_spec(x) for x in ("cryptography", "rocksdict")),
        "Install rocksdb extra",
    )
    def test_rocksdb_metadata_ttl_and_delete(self):
        with RocksDBKeysetStore(self.tmp / "rocks", key=self.key) as store:
            self._check_store_lifecycle(store)


class SemanticTokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.store = SQLiteKeysetStore(self.tmp / "sem.sqlite3", plaintext=True)

    def test_semantic_tokens_syntax_safety_redetection_and_unveil_report(self):
        glossary = GlossaryMatcher({"PROJECT_CODE": ["Project-Orion"]})
        policy = Policy(detectors=(glossary,))
        source = "owner: alice@example.com\nproject: Project-Orion\nagain: alice@example.com"
        masked = veil(source, self.store, policy=policy, token_mode="semantic")

        scope = masked.keyset_id[:8]
        tok_email = f"VK_{scope}_EMAIL_1"
        tok_proj = f"VK_{scope}_PROJECT_CODE_2"
        self.assertIn(tok_email, masked.text)
        self.assertIn(tok_proj, masked.text)
        # Valid identifier / YAML / JSON / URL safe characters only
        self.assertTrue(tok_email.isidentifier())
        self.assertTrue(tok_proj.isidentifier())
        # Running detect() again does not re-detect semantic tokens (even all-digit scope)
        self.assertEqual(detect(masked.text, policy=policy), [])
        self.assertEqual(detect("id VK_12345678_EMAIL_1 end", policy=Policy.kr()), [])

        # Both explicit semantic mode and auto-detected keyset mode restore cleanly
        self.assertEqual(
            unveil(masked.text, masked.keyset_id, self.store, token_mode="semantic"),
            source,
        )
        self.assertEqual(unveil(masked.text, masked.keyset_id, self.store), source)

        # UnveilReport distinguishes missing, other_keyset, malformed, and wrong kind
        other_scope = "00000000" if scope != "00000000" else "ffffffff"
        mixed = (
            f"{tok_email} "
            f"VK_{scope}_EMAIL_99 "
            f"VK_{scope}_PHONE_1 "  # wrong kind for ordinal 1 -> must NOT restore
            f"VK_{other_scope}_EMAIL_1 "
            f"VK_{scope}_EMAIL_"  # truncated
        )
        restored = unveil_with_spans(
            mixed, masked.keyset_id, self.store, token_mode="semantic"
        )
        self.assertTrue(restored.text.startswith("alice@example.com "))
        self.assertFalse(restored.report.complete)
        reasons = [item.reason for item in restored.report.unrestored]
        self.assertEqual(reasons, ["missing", "missing", "other_keyset", "malformed"])
        for item in restored.report.unrestored:
            self.assertNotIn("alice@example.com", restored.text[item.start : item.end])

    def test_custom_semantic_prefix_profile(self):
        profile = TokenProfile.semantic("MASK")
        masked = veil("alice@example.com", self.store, token_profile=profile)
        self.assertTrue(masked.text.startswith(f"MASK_{masked.keyset_id[:8]}_EMAIL_1"))
        self.assertEqual(
            unveil(masked.text, masked.keyset_id, self.store, token_profile=profile),
            "alice@example.com",
        )

    def test_conversation_veil_and_stream_unveiler_semantic(self):
        glossary = GlossaryMatcher({"PROJECT": ["Orion"]})
        room = ConversationVeil(
            policy=Policy(detectors=(glossary,)), token_mode="semantic"
        )
        masked = room.veil("Contact alice@example.com on Orion")
        self.assertIn("_EMAIL_1", masked)
        self.assertIn("_PROJECT_2", masked)
        for chunk_size in (1, 2, 3, 5, 11):
            with self.subTest(chunk_size=chunk_size):
                stream = StreamUnveiler(room)
                pieces = [
                    stream.feed(masked[i : i + chunk_size])
                    for i in range(0, len(masked), chunk_size)
                ]
                pieces.append(stream.feed("", final=True))
                self.assertEqual("".join(pieces), "Contact alice@example.com on Orion")

    @unittest.skipUnless(find_spec("veilkit_native_formats"), "Install native formats wheel")
    def test_markdown_semantic_tokens_preserve_commonmark_structure(self):
        from veilkit import markdown

        md = b"Contact _alice@example.com_ and **bob@example.com**.\n"
        masked = markdown.veil(md, self.store, token_mode="semantic")
        text = masked.data.decode("utf-8")
        self.assertIn(f"_VK_{masked.keyset_id[:8]}_EMAIL_1_", text)
        self.assertIn(f"**VK_{masked.keyset_id[:8]}_EMAIL_2**", text)
        restored = markdown.unveil(
            masked.data, masked.keyset_id, self.store, token_mode="semantic"
        )
        self.assertEqual(restored, md)


class VeilSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.key = secrets.token_bytes(32)

    @unittest.skipUnless(find_spec("cryptography"), "Install encryption extra")
    def test_persistent_shared_session_across_turns_and_files(self):
        store = SQLiteKeysetStore(self.tmp / "shared.sqlite3", key=self.key)
        glossary = GlossaryMatcher({"PROJECT": ["Orion"]})
        policy = Policy(detectors=(glossary,))

        session = VeilSession(store, policy=policy, token_mode="semantic")
        t1 = session.veil("alice@example.com leads Orion")
        t2 = veil("Orion emailed alice@example.com", session, policy=policy)
        self.assertEqual(t1.keyset_id, session.session_id)
        self.assertEqual(t2.keyset_id, session.session_id)
        scope = session.session_id[:8]
        # Same original receives the exact same token across calls
        self.assertIn(f"VK_{scope}_EMAIL_1", t1.text)
        self.assertIn(f"VK_{scope}_EMAIL_1", t2.text)
        self.assertIn(f"VK_{scope}_PROJECT_2", t1.text)
        self.assertIn(f"VK_{scope}_PROJECT_2", t2.text)

        # Reopen in a fresh store & session handle
        reopened_store = SQLiteKeysetStore(self.tmp / "shared.sqlite3", key=self.key)
        reopened = VeilSession.open(reopened_store, session.session_id, policy=policy)
        self.assertEqual(reopened.unveil(t1.text), "alice@example.com leads Orion")
        self.assertEqual(reopened.unveil(t2.text), "Orion emailed alice@example.com")
        self.assertEqual(reopened.entry_count, 2)

        # Batch API reuses existing tokens and adds new ones
        batch = reopened.veil_values(
            ["Orion", "Vega", "Lyra"], kind="PROJECT", shuffle=True
        )
        self.assertEqual(batch["Orion"], f"VK_{scope}_PROJECT_2")
        self.assertIn(f"VK_{scope}_PROJECT_", batch["Vega"])
        self.assertEqual(reopened.unveil(batch["Vega"]), "Vega")
        self.assertNotIn("Orion", repr(reopened))

        # Immutable keyset cannot be opened as VeilSession
        single = veil("solo@example.com", reopened_store)
        with self.assertRaisesRegex(ValueError, "immutable"):
            VeilSession.open(reopened_store, single.keyset_id)

        # Deleting session removes it from store
        self.assertTrue(reopened.delete())
        self.assertFalse(reopened_store.exists(session.session_id))

    @unittest.skipUnless(
        find_spec("cryptography") and find_spec("docx") and find_spec("openpyxl"),
        "Install encryption, docx, and xlsx extras",
    )
    def test_shared_session_across_docx_and_xlsx_files(self):
        from docx import Document
        from openpyxl import Workbook, load_workbook
        from veilkit import docx, xlsx

        store = SQLiteKeysetStore(self.tmp / "files.sqlite3", key=self.key)
        session = VeilSession(store, token_mode="semantic")

        doc = Document()
        doc.add_paragraph("Primary contact: alice@example.com")
        doc_buf = BytesIO()
        doc.save(doc_buf)

        wb = Workbook()
        wb.active.append(["Email", "Note"])
        wb.active.append(["alice@example.com", "bob@example.com"])
        wb_buf = BytesIO()
        wb.save(wb_buf)
        wb.close()

        veiled_doc = docx.veil(doc_buf.getvalue(), session)
        veiled_wb = xlsx.veil(wb_buf.getvalue(), session)
        self.assertEqual(veiled_doc.keyset_id, session.session_id)
        self.assertEqual(veiled_wb.keyset_id, session.session_id)

        scope = session.session_id[:8]
        alice_tok = f"VK_{scope}_EMAIL_1"
        self.assertIn(
            alice_tok, Document(BytesIO(veiled_doc.data)).paragraphs[0].text
        )
        masked_wb = load_workbook(BytesIO(veiled_wb.data))
        self.assertEqual(masked_wb.active["A2"].value, alice_tok)
        self.assertEqual(masked_wb.active["B2"].value, f"VK_{scope}_EMAIL_2")
        masked_wb.close()

        # Restore both files from the backing store directly
        restored_doc = docx.unveil(veiled_doc.data, session.session_id, store)
        restored_wb = xlsx.unveil(veiled_wb.data, session.session_id, store)
        self.assertEqual(
            Document(BytesIO(restored_doc)).paragraphs[0].text,
            "Primary contact: alice@example.com",
        )
        check_wb = load_workbook(BytesIO(restored_wb))
        self.assertEqual(check_wb.active["A2"].value, "alice@example.com")
        self.assertEqual(check_wb.active["B2"].value, "bob@example.com")
        check_wb.close()

    @unittest.skipUnless(find_spec("cryptography"), "Install encryption extra")
    def test_session_ttl_expiry(self):
        store = SQLiteKeysetStore(self.tmp / "ttl.sqlite3", key=self.key)
        session = VeilSession(store, ttl_seconds=0.05)
        session.veil("alice@example.com")
        self.assertIsNotNone(session.expires_at)
        # Simulate expiry via explicit purge_expired cutoff in the future
        removed = store.purge_expired(now=session.expires_at + 1.0)
        self.assertEqual(removed, 1)
        with self.assertRaises(KeysetNotFoundError):
            VeilSession.open(store, session.session_id)

    def test_round1_regressions_boundaries_redos_cas_markdown_and_sessions(self):
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        from veilkit import LocalKeysetSession
        from veilkit.llm import veil_request
        from veilkit.llm._responses import ResponseStream, restore_response

        # 1. Hangul immediately before semantic token in StreamUnveiler and UnveilReport
        room = ConversationVeil(token_mode="semantic")
        src = "문의alice@example.com"
        masked_ko = room.veil(src)
        self.assertTrue(masked_ko.startswith("문의VK_"))
        for cut in range(1, len(masked_ko)):
            stream = StreamUnveiler(room)
            out = stream.feed(masked_ko[:cut]) + stream.feed(masked_ko[cut:], final=True)
            self.assertEqual(out, src)
        store = SQLiteKeysetStore(self.tmp / "r1.sqlite3", plaintext=True)
        veiled_ko = veil(src, store, token_mode="semantic")
        scope = veiled_ko.keyset_id[:8]
        rep = unveil_with_spans(
            f"담당자VK_{scope}_EMAIL_99", veiled_ko.keyset_id, store, token_mode="semantic"
        )
        self.assertEqual(len(rep.report.unrestored), 1)
        self.assertEqual(rep.report.unrestored[0].reason, "missing")

        # 2. Additional ReDoS patterns & bytes pattern rejection
        for pat, fl in (
            (r"((a|aa))+b", 0),
            (r"((?:a|a))+b", 0),
            (r"(?#[)(a+)+", 0),
            (r"(?x)(a+) +", 0),
            (r"(a+) +", re.VERBOSE),
            ("(?x)#[\n(a+)+", 0),
            (r"()()()()()()()()()(\w+)\10+", 0),
            (r"a+a+a+a+a+a+b", 0),
        ):
            with self.subTest(redos=pat, flags=fl):
                with self.assertRaises(ValueError):
                    RegexRule("BAD", pat, flags=fl)
                with self.assertRaises(ValueError):
                    Allowlist(patterns=(re.compile(pat, fl),))
        with self.assertRaises(TypeError):
            RegexRule("BAD", re.compile(b"abc"))  # type: ignore[arg-type]

        # 3. Clean code identifiers do NOT false-positive in UnveilReport, corrupted non-hex DOES
        clean_code = "VK_a = VK_1 + VK_add_user(VK_feed_url, VK_bad, VK_dead_code)"
        clean_rep = unveil_with_spans(
            clean_code, veiled_ko.keyset_id, store, token_mode="semantic"
        )
        self.assertTrue(clean_rep.report.complete)
        bad_scope = unveil_with_spans(
            "token VK_g1b2c3d4_EMAIL_1 end",
            veiled_ko.keyset_id,
            store,
            token_mode="semantic",
        )
        self.assertEqual([u.reason for u in bad_scope.report.unrestored], ["malformed"])
        # Non-overlapping UnrestoredToken when damaged key prefix abuts semantic token
        abut = f"[[veilkit:bad:VK_{scope}_EMAIL_99"
        abut_rep = unveil_with_spans(
            abut, veiled_ko.keyset_id, store, token_mode="semantic"
        )
        spans = [(u.start, u.end, u.reason) for u in abut_rep.report.unrestored]
        self.assertEqual(len(spans), 2)
        self.assertLessEqual(spans[0][1], spans[1][0])

        # 4. Concurrent multi-handle VeilSession CAS prevents silent ordinal overwrite
        s1 = VeilSession(store, token_mode="semantic")
        s2 = VeilSession.open(store, s1.session_id)
        # Bind both handles before either commits by racing veil_values / manual commit
        from veilkit.masking import _Pseudonymizer

        v1 = _Pseudonymizer("a@example.com", session=s1)
        v2 = _Pseudonymizer("b@example.com", session=s2)
        v1.edits("a@example.com", False)
        v2.edits("b@example.com", False)
        v1.save(s1)
        with self.assertRaisesRegex(RuntimeError, "Concurrent modification"):
            v2.save(s2)
        self.assertEqual(s1.entry_count, 1)

        # Multi-threaded racing handles against SQLite and RocksDB never silently lose an entry
        def _run_threaded_cas(target_store):
            base = VeilSession(target_store, token_mode="semantic")
            handles = [VeilSession.open(target_store, base.session_id) for _ in range(4)]

            def _worker(idx_handle):
                idx, handle = idx_handle
                try:
                    handle.veil(f"user{idx}@example.com")
                    return ("ok", idx)
                except RuntimeError as exc:
                    return ("conflict", str(exc))

            with ThreadPoolExecutor(max_workers=4) as pool:
                outcomes = list(pool.map(_worker, enumerate(handles)))
            ok_count = sum(1 for tag, _ in outcomes if tag == "ok")
            reloaded = VeilSession.open(target_store, base.session_id)
            self.assertEqual(reloaded.entry_count, ok_count)
            self.assertGreaterEqual(ok_count, 1)

        _run_threaded_cas(SQLiteKeysetStore(self.tmp / "cas_mt.sqlite3", plaintext=True))
        if find_spec("rocksdict") and find_spec("cryptography"):
            from veilkit import RocksDBKeysetStore

            with RocksDBKeysetStore(self.tmp / "cas_mt.rocksdb", key=self.key) as rstore:
                _run_threaded_cas(rstore)

        # 5. Session policy/allowlist inheritance, empty custom-prefix reopen, expired ID, review
        glossary = GlossaryMatcher({"PROJECT": ["Orion"]})
        allow = Allowlist(["skip@example.com"])
        pol = Policy.kr(detectors=(glossary,), allowlist=allow)
        pref_session = VeilSession(
            store,
            policy=pol,
            token_profile=TokenProfile.semantic("CUSTOM"),
        )
        # Empty session preserves custom prefix on reopen
        reopened_empty = VeilSession.open(store, pref_session.session_id)
        self.assertEqual(reopened_empty.token_profile, TokenProfile.semantic("CUSTOM"))
        with self.assertRaisesRegex(ValueError, "different semantic prefix"):
            VeilSession(
                store,
                session_id=pref_session.session_id,
                token_profile=TokenProfile.semantic("OTHER"),
            )
        # Passing store=session inherits session policy & allowlist and rejects conflicts
        inherited = veil("010-1234-5678 Orion skip@example.com", pref_session)
        self.assertIn("CUSTOM_", inherited.text)
        self.assertNotIn("010-1234-5678", inherited.text)
        self.assertNotIn("Orion", inherited.text)
        self.assertIn("skip@example.com", inherited.text)
        with self.assertRaisesRegex(ValueError, "conflicts with VeilSession"):
            veil("a@example.com", pref_session, token_mode="key")
        # apply_text_review works with VeilSession
        plan = analyze_text(
            "Contact bob@example.com",
            policy_version="v1",
            token_mode="semantic",
        )
        approval = approve_text_review("Contact bob@example.com", plan, policy_version="v1")
        rev_res = apply_text_review(
            "Contact bob@example.com", approval, pref_session, policy_version="v1"
        )
        self.assertEqual(rev_res.keyset_id, pref_session.session_id)
        self.assertIn("CUSTOM_", rev_res.text)
        self.assertEqual(pref_session.unveil(rev_res.text), "Contact bob@example.com")

        # Expired shared session ID cannot be silently resurrected
        exp_id = "e" * 32
        store._save_record(
            KeysetRecord(
                keyset_id=exp_id,
                entries=(KeysetEntry(1, "old@example.com", kind="EMAIL"),),
                shared=True,
                expires_at=time() - 10,
            )
        )
        with self.assertRaises(KeysetNotFoundError):
            VeilSession(store, session_id=exp_id)
        # Invalid purge_expired(now) values rejected
        for bad_now in (float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                store.purge_expired(now=bad_now)

        # 6. JSON-escaped semantic tokens in tool arguments & custom prefix in veil_request & detector+allowlist
        sem_room = ConversationVeil(token_mode="semantic")
        req = {
            "model": "claude-sonnet-4-5",
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "Line1\nalice@example.com"}],
                }
            ],
        }
        veiled_req = veil_request(req, "anthropic", sem_room)
        tok = veiled_req["messages"][0]["content"][0]["text"].split("\n", 1)[1]
        resp = {
            "type": "message",
            "content": [
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": "send",
                    "input": {"body": f"Line1\n{tok}"},
                }
            ],
        }
        restored_resp = restore_response(resp, sem_room, "full")
        self.assertEqual(
            restored_resp["content"][0]["input"]["body"], "Line1\nalice@example.com"
        )
        # Streamed escaped partial_json with \n before VK_
        rstream = ResponseStream(sem_room, "full")
        ev1 = {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": '{"body":"Line1\\n' + tok[:6]},
        }
        ev2 = {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": tok[6:] + '"}'},
        }
        out1 = rstream.transform("content_block_delta", ev1)["delta"]["partial_json"]
        out2 = rstream.transform("content_block_delta", ev2)["delta"]["partial_json"]
        flushed = "".join(
            ev["delta"]["partial_json"] for _, ev in rstream.flush({"type": "content_block_stop", "index": 0})
        )
        self.assertEqual(json.loads(out1 + out2 + flushed), {"body": "Line1\nalice@example.com"})

        # Custom semantic prefix does not get re-veiled in pass 2 of veil_request
        custom_room = ConversationVeil(
            policy=Policy(builtins=False, detectors=(RegexMatcher([RegexRule("ID", r"\b\d+\b")]),)),
            token_profile=TokenProfile.semantic("MASK"),
        )
        req_num = {
            "model": "claude-sonnet",
            "messages": [{"role": "user", "content": [{"type": "text", "text": "count 1 and 1"}]}],
        }
        veiled_num = veil_request(req_num, "anthropic", custom_room)
        self.assertIn("MASK_", veiled_num["messages"][0]["content"][0]["text"])
        self.assertEqual(
            custom_room.restore(veiled_num["messages"][0]["content"][0]["text"]),
            "count 1 and 1",
        )
        # ConversationVeil detector= obeys policy.allowlist
        allow_room = ConversationVeil(
            policy=Policy(allowlist=Allowlist(["Orion"])),
            detector=GlossaryMatcher({"PROJECT": ["Orion", "Vega"]}),
        )
        masked_av = allow_room.veil("Orion and Vega")
        self.assertIn("Orion", masked_av)
        self.assertNotIn("Vega", masked_av)

        # 7. _save-only wrapper preserves semantic metadata & rejects wrong kind
        if find_spec("cryptography"):
            with LocalKeysetSession() as lroom, lroom.task() as task:
                forwarded = SimpleNamespace(_save=task.writer._save)
                m = veil("alice@example.com", forwarded, token_mode="semantic")
                sc = m.keyset_id[:8]
                self.assertEqual(
                    unveil(m.text, m.keyset_id, task.reader), "alice@example.com"
                )
                self.assertEqual(
                    unveil(f"VK_{sc}_PHONE_1", m.keyset_id, task.reader, token_mode="semantic"),
                    f"VK_{sc}_PHONE_1",
                )

    @unittest.skipUnless(find_spec("veilkit_native_formats"), "Install native formats wheel")
    def test_markdown_mode_all_with_semantic_session(self):
        from veilkit import markdown

        store = SQLiteKeysetStore(self.tmp / "md_sess.sqlite3", plaintext=True)
        session = VeilSession(store, token_mode="semantic")
        md = b"hello world\n"
        masked = markdown.veil(md, session, mode="all")
        self.assertNotIn(b"-token", masked.data)
        self.assertIn(f"VK_{session.session_id[:8]}_ALL_1".encode(), masked.data)
        self.assertEqual(
            markdown.unveil(masked.data, session.session_id, store, token_mode="semantic"),
            md,
        )

    @unittest.skipUnless(find_spec("openpyxl"), "Install xlsx extra")
    def test_xlsx_bulk_rejects_semantic_and_office_replay_keeps_semantic_kind(self):
        from docx import Document
        from openpyxl import Workbook, load_workbook
        from veilkit import docx, xlsx, xlsx_bulk

        store = SQLiteKeysetStore(self.tmp / "office_r1.sqlite3", plaintext=True)
        wb = Workbook()
        wb.active.append(["ID"])
        wb.active.append(["1"])
        buf = BytesIO()
        wb.save(buf)
        wb.close()
        raw_wb = buf.getvalue()

        # xlsx_bulk explicitly rejects semantic mode
        with self.assertRaisesRegex(ValueError, "semantic"):
            xlsx_bulk.veil(raw_wb, store, mode="all", token_mode="semantic")
        with self.assertRaisesRegex(ValueError, "semantic"):
            xlsx_bulk.unveil(raw_wb, "a" * 32, store, token_mode="semantic")

        # Custom semantic prefix "MASK" with numeric custom match "1" does NOT self-collide
        num_rule = RegexMatcher([RegexRule("ID", r"\b\d+\b")])
        veiled_wb = xlsx.veil(
            raw_wb,
            store,
            policy=Policy(builtins=False, detectors=(num_rule,)),
            token_profile=TokenProfile.semantic("MASK"),
        )
        self.assertEqual(
            load_workbook(BytesIO(xlsx.unveil(veiled_wb.data, veiled_wb.keyset_id, store)))
            .active["A2"]
            .value,
            "1",
        )

        # Office replay preserves semantic kind instead of degrading to VALUE
        doc = Document()
        doc.add_paragraph("alpha beta")
        doc.add_paragraph("alpha beta")
        doc_buf = BytesIO()
        doc.save(doc_buf)
        calls = [0]

        def stateful_detector(text: str):
            calls[0] += 1
            if calls[0] == 1:
                return [Match(0, 5, "PROJECT")]
            return [Match(0, 10, "PROJECT")]

        veiled_doc = docx.veil(
            doc_buf.getvalue(),
            store,
            policy=Policy(builtins=False),
            detector=stateful_detector,
            token_mode="semantic",
        )
        paras = [p.text for p in Document(BytesIO(veiled_doc.data)).paragraphs]
        self.assertTrue(all("_PROJECT_" in p for p in paras), paras)
        self.assertTrue(all("_VALUE_" not in p for p in paras), paras)
        restored_doc = docx.unveil(veiled_doc.data, veiled_doc.keyset_id, store)
        self.assertEqual(
            [p.text for p in Document(BytesIO(restored_doc)).paragraphs],
            ["alpha beta", "alpha beta"],
        )

    def test_round2_regressions_redos_stream_boundaries_wrappers_and_markdown(self):
        from types import SimpleNamespace
        from veilkit.llm._responses import ResponseStream

        # 1. (?#...) comments before quantifiers, unquantified var groups, and ? chains
        for unsafe, flags in (
            (r"(a+)(?#)+", 0),
            (r"(a|aa)(?#)+", 0),
            (r"(\w+)\1(?#)+", 0),
            (r"(?P<g>\w+)(?P=g)(?#)+", 0),
            (r"(a(?#)+)(?#)+", 0),
            (r"(?:a+)(?:a+)(?:a+)(?:a+)(?:a+)(?:a+)b", 0),
            (r"(.*)(.*)(.*)(.*)b", 0),
            (r"(a+){1}(a+){1}(a+){1}(a+){1}b", 0),
            ("a?" * 30 + "a" * 30, 0),
            (r"[a-z]+[a-z]+", 0),
            (r"[a-z]+[a-f]+", 0),
            (r"[a-z]+[A-Z]+", re.IGNORECASE),
        ):
            with self.subTest(unsafe=unsafe, flags=flags):
                with self.assertRaises(ValueError):
                    RegexRule("BAD", unsafe, flags=flags)
                with self.assertRaises(ValueError):
                    Allowlist(patterns=(re.compile(unsafe, flags),))

        # 2. Disjoint adjacent character classes are accepted
        for safe, sample in (
            (r"[A-Z]{2,4}[0-9]{4,8}", "ENG202604"),
            (r"[A-Z]+[0-9]+", "ABC123"),
            (r"[가-힣]+[0-9]+", "과제2026"),
            (r"([A-Z]+)([0-9]+)", "SKU99"),
            (r"[A-Z]+-?[0-9]+", "ID-42"),
        ):
            with self.subTest(safe=safe):
                matcher = RegexMatcher([RegexRule("CODE", safe)])
                hits = matcher(sample)
                self.assertEqual(len(hits), 1)
                self.assertEqual(sample[hits[0].start : hits[0].end], sample)

        # 3. StreamUnveiler / ResponseStream across JSON escapes, backslashes, and identifiers
        room = ConversationVeil(token_mode="semantic")
        tok = room.veil("alice@example.com")
        cases = [
            (True, ('{"body":"Line1\\', f'n{tok}"}}'), '{"body":"Line1\\nalice@example.com"}'),
            (True, ('{"body":"\\u000', f'a{tok}"}}'), '{"body":"\\u000aalice@example.com"}'),
            (True, ('{"body":"\\u004', f'1{tok}"}}'), f'{{"body":"\\u0041{tok}"}}'),
            (True, ('{"body":"Line1\\', f'\\n{tok}"}}'), f'{{"body":"Line1\\\\n{tok}"}}'),
            (True, ("a" + "\\" * 101, f"n{tok}"), "a" + "\\" * 101 + "nalice@example.com"),
            (True, ("a" + "\\" * 100, f"n{tok}"), "a" + "\\" * 100 + f"n{tok}"),
            (False, ("foo", tok), f"foo{tok}"),
            (False, (tok, "bar"), f"{tok}bar"),
        ]
        for escaped, chunks, expected in cases:
            with self.subTest(escaped=escaped, chunks=chunks):
                full = "".join(chunks)
                self.assertEqual(room._restore(full, escaped=escaped), expected)
                stream = StreamUnveiler(room, _escaped=escaped)
                out = ""
                for part in chunks[:-1]:
                    out += stream.feed(part)
                out += stream.feed(chunks[-1], final=True)
                self.assertEqual(out, expected)
                # Also verify every single character cut point matches non-streaming restore
                if len(full) <= 64:
                    for cut in range(1, len(full)):
                        st = StreamUnveiler(room, _escaped=escaped)
                        self.assertEqual(
                            st.feed(full[:cut]) + st.feed(full[cut:], final=True),
                            expected,
                        )

        # ResponseStream with split \n before semantic token in partial_json
        rstream = ResponseStream(room, "full")
        ev1 = {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": '{"body":"Line1\\'},
        }
        ev2 = {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": f'n{tok}"}}'},
        }
        out1 = rstream.transform("content_block_delta", ev1)["delta"]["partial_json"]
        out2 = rstream.transform("content_block_delta", ev2)["delta"]["partial_json"]
        flushed = "".join(
            ev["delta"]["partial_json"]
            for _, ev in rstream.flush({"type": "content_block_stop", "index": 0})
        )
        self.assertEqual(json.loads(out1 + out2 + flushed), {"body": "Line1\nalice@example.com"})

        # 4. ConversationVeil with custom semantic prefix clips around custom tokens
        custom_room = ConversationVeil(token_profile=TokenProfile.semantic("MASK"))
        bob_tok = custom_room.veil("bob@example.com")
        mixed = custom_room.veil(f"Name: Alice {bob_tok} Bob")
        self.assertNotIn("Alice", mixed)
        self.assertNotIn("Bob", mixed)
        self.assertIn(bob_tok, mixed)
        self.assertEqual(custom_room.restore(mixed), f"Name: Alice bob@example.com Bob")

        # 5. UnveilReport catches uppercase hex and 7-/9-char mutated scopes as malformed
        store = SQLiteKeysetStore(self.tmp / "r2.sqlite3", plaintext=True)
        veiled = veil("alice@example.com", store, token_mode="semantic")
        scope = veiled.keyset_id[:8]
        for mutated in (
            f"VK_{scope.upper()}_EMAIL_1",
            f"VK_{scope[:7]}_EMAIL_1",
            f"VK_{scope}0_EMAIL_1",
        ):
            with self.subTest(mutated=mutated):
                rep = unveil_with_spans(
                    f"prefix {mutated} suffix",
                    veiled.keyset_id,
                    store,
                    token_mode="semantic",
                )
                self.assertFalse(rep.report.complete)
                self.assertEqual([u.reason for u in rep.report.unrestored], ["malformed"])

        # 6. _save-only capability wrappers preserve semantic mode & custom prefix
        def _check_save_wrapper(target_store):
            wrapper = SimpleNamespace(_save=target_store._save)
            m_default = veil("alice@example.com", wrapper, token_mode="semantic")
            self.assertEqual(
                unveil(m_default.text, m_default.keyset_id, target_store),
                "alice@example.com",
            )
            m_custom = veil(
                "bob@example.com", wrapper, token_profile=TokenProfile.semantic("CUSTOM")
            )
            self.assertEqual(
                unveil(m_custom.text, m_custom.keyset_id, target_store),
                "bob@example.com",
            )

        _check_save_wrapper(SQLiteKeysetStore(self.tmp / "wrap_plain.sqlite3", plaintext=True))
        if find_spec("cryptography"):
            _check_save_wrapper(SQLiteKeysetStore(self.tmp / "wrap_enc.sqlite3", key=self.key))
        if find_spec("rocksdict") and find_spec("cryptography"):
            from veilkit import RocksDBKeysetStore

            with RocksDBKeysetStore(self.tmp / "wrap_rocks", key=self.key) as rstore:
                _check_save_wrapper(rstore)

        # 7. xlsx_bulk rejects numbers=True inherited from VeilSession policy
        if find_spec("openpyxl"):
            from openpyxl import Workbook
            from veilkit import xlsx_bulk

            wb = Workbook()
            wb.active.append(["Amount"])
            wb.active.append([12345])
            buf = BytesIO()
            wb.save(buf)
            wb.close()
            num_session = VeilSession(store, policy=Policy(numbers=True))
            with self.assertRaisesRegex(ValueError, "numeric"):
                xlsx_bulk.veil(buf.getvalue(), num_session)

        # 8. markdown.unveil restores both [[veilkit:...]] and veilkit-...-token on same line
        if find_spec("veilkit_native_formats"):
            from veilkit import markdown

            ks = VeilSession(store, token_mode="key")
            t1 = ks.veil("alice@example.com").text
            t2 = ks.veil("bob@example.com").text
            md_t2 = t2.removeprefix("[[").removesuffix("]]").replace(":", "-") + "-token"
            line = f"Pair {t1} and {md_t2}\n".encode("utf-8")
            self.assertEqual(
                markdown.unveil(line, ks.session_id, store),
                b"Pair alice@example.com and bob@example.com\n",
            )

    def test_round3_regressions_ast_redos_semantic_prefix_allowlist_and_kwonly(self):
        # 1. Multi-atom safe variable groups are accepted
        for safe, sample in (
            (r"(?:[A-Z]{2,4}-)[0-9]{4,8}", "ENG-202604"),
            (r"(?:[A-Z]{2,4}-)?\d{4,8}", "ENG-202604"),
            (r"([a-z]+@)([a-z]+\.[a-z]+)", "alice@example.org"),
            (r"(key=[A-Z0-9]+)\s+(val=[A-Z0-9]+)", "key=AB12 val=CD34"),
            (r"(secret=[A-Za-z0-9_-]{8,})\s+", "secret=AbCd1234_x "),
            (r"key:(?P<val>(?:[A-Z]{2,4}-)?\d{4,8})", "key:AB-123456"),
        ):
            with self.subTest(safe=safe):
                matcher = RegexMatcher([RegexRule("CODE", safe)])
                hits = matcher(sample)
                self.assertEqual(len(hits), 1)
                self.assertEqual(sample[hits[0].start : hits[0].end], sample)

        # 2. Zero-width, nullable branch, hex/unicode/octal escapes, Unicode digits, interleaved ?
        for unsafe in (
            r"a+\Ba+\Ba+c",
            r"a+(?=a)a+(?=a)a+c",
            "a?\\B" * 30 + "a" * 30 + "c",
            r"a+(?:|x)a+(?:|x)a+c",
            "(?:a|)" * 25 + "a" * 25,
            r"\x61+a+b",
            r"\x61+" * 10 + "b",
            r"\u0061+" * 10 + "b",
            r"[\101-\132]+[A-Z]+b",
            r"[\0-\177]+[a-z]+b",
            r"\d+[０-９]+b",
            "a?b?" * 25 + "a" * 25 + "c",
            r"(?i)[a-z]+[A-Z]+b",
            r"(?i:[a-z]+[A-Z]+)b",
        ):
            with self.subTest(unsafe=unsafe[:40]):
                with self.assertRaises(ValueError):
                    RegexRule("BAD", unsafe)
                with self.assertRaises(ValueError):
                    Allowlist(patterns=(unsafe,))

        # 3. RegexRule optional parameters are keyword-only matching spec
        with self.assertRaises(TypeError):
            RegexRule("K", r"(x)", 1)  # type: ignore[misc]

        # 4. Explicit token_mode="semantic" without token_profile keeps stored custom prefix
        store = SQLiteKeysetStore(self.tmp / "r3.sqlite3", plaintext=True)
        veiled = veil(
            "alice@example.com", store, token_profile=TokenProfile.semantic("MASK")
        )
        self.assertEqual(
            unveil(veiled.text, veiled.keyset_id, store, token_mode="semantic"),
            "alice@example.com",
        )
        rep = unveil_with_spans(
            veiled.text, veiled.keyset_id, store, token_mode="semantic"
        )
        self.assertEqual(rep.text, "alice@example.com")
        self.assertTrue(rep.report.complete)

        # 5. ConversationVeil custom semantic prefix applies policy.allowlist AFTER clipping
        room = ConversationVeil(
            policy=Policy(allowlist=Allowlist(["Alice"])),
            token_profile=TokenProfile.semantic("MASK"),
        )
        tok = room.veil("bob@example.com")
        mixed = room.veil(f"Name: Alice {tok} Bob")
        self.assertIn("Alice", mixed)
        self.assertNotIn("Bob", mixed)
        self.assertIn(tok, mixed)
        self.assertEqual(room.restore(mixed), "Name: Alice bob@example.com Bob")

    def test_round4_regressions_korean_space_ignorecase_and_redos_chains(self):
        # 1. Korean/CJK ranges with \s+ and re.IGNORECASE (including default Allowlist)
        for pat, fl, sample in (
            (r"성명:\s+([가-힣]+)", 0, "성명: 홍길동"),
            (r"[가-힣]+\s+[가-힣]+", 0, "홍길동 대리"),
            (r"[가-힣]+\s+\d+", 0, "과제 2026"),
            (r"\w+\s+\w+", 0, "alpha beta"),
            (r"[가-힣]+[0-9]+", re.IGNORECASE, "과제2026"),
        ):
            with self.subTest(safe=pat, flags=fl):
                rule = RegexRule("KO", pat, flags=fl)
                self.assertEqual(len(RegexMatcher([rule])(sample)), 1)
        allow = Allowlist(patterns=(r"[가-힣]+[0-9]+",))
        self.assertTrue(allow.allows("과제2026", "CODE"))
        self.assertFalse(allow.allows("과제", "CODE"))
        # Single benign overlapping-lead alternation stays allowed
        benign_alt = RegexMatcher([RegexRule("PROTO", r"(?:http|https)://[a-z]+\.[a-z]+")])
        self.assertEqual(len(benign_alt("https://example.org")), 1)

        # 2. Overlapping fixed separators, nested ?, chained overlapping BRANCH, phase-shift, Unicode casefold
        inner = "(?:a?a?a?a?a?)?"
        mid = "(?:" + inner * 5 + ")?"
        for unsafe in (
            "a+a" * 10 + "b",
            ".*a" * 10 + "b",
            "a?a?a?a?a?a" * 6 + "b",
            inner * 5 + "b",
            mid * 5 + "b",
            "(?:a|a)" * 30 + "b",
            "(?:a|aa)" * 30 + "b",
            "(?:ab|[a-z]b)" * 30 + "c",
            "(?:a|a)(?:b|b)" * 15 + "c",
            "(ab)+a?(ba)+b?" * 5 + "z",
            r"(?i:k)+(?-i:\u212a)+b",
        ):
            with self.subTest(unsafe=unsafe[:40]):
                with self.assertRaises(ValueError):
                    RegexRule("BAD", unsafe)
                with self.assertRaises(ValueError):
                    Allowlist(patterns=(unsafe,))

    def test_round5_regressions_topdown_redos_fanout_and_grouped_separators(self):
        # 1. Grouped safe separators starting with an overlapping character stay allowed
        for safe, sample in (
            (r"[가-힣]+(?:님 )([가-힣]+)", "홍길동님 반갑습니다"),
            (r"\w+(?:_id=)\w+", "user_id=abc123"),
            (r"\d+(?:00-)\d+", "1200-3456"),
        ):
            with self.subTest(safe=safe):
                self.assertEqual(len(RegexMatcher([RegexRule("OK", safe)])(sample)), 1)

        # 2. Grouped overlapping prefixes, disjoint-separated ambiguous runs, high-fanout
        # overlapping BRANCH chains, and Unicode IGNORECASE i/I <-> U+0130/U+0131
        a100 = "(?:" + "|".join(["a"] * 100) + ")"
        b100 = "(?:" + "|".join(["b"] * 100) + ")"
        a19 = "(?:" + "|".join("a" * k for k in range(1, 20)) + ")"
        b19 = "(?:" + "|".join("b" * k for k in range(1, 20)) + ")"
        a190 = "(?:" + "|".join(["a"] * 190) + ")"
        for unsafe in (
            "(?:aa+)" * 20 + "b",
            "(?:aa*)" * 20 + "b",
            "(?:a.*)" * 20 + "b",
            "a+(?:aa+)b",
            "a?a?b" * 30 + "c",
            "a?a?a?a?a?b" * 10 + "c",
            "a+a?b" * 30 + "c",
            "a?a+b" * 30 + "c",
            a100 * 5 + b100 * 3 + "z",
            a19 * 5 + b19 * 3 + "z",
            a190 * 5 + "z",
            r"(?i:[a-z])+(?-i:\u0131)+" * 15 + "b",
            r"(?i:[a-z])+(?-i:\u0130)+" * 15 + "b",
        ):
            with self.subTest(unsafe=unsafe[:40]):
                with self.assertRaises(ValueError):
                    RegexRule("BAD", unsafe)
                with self.assertRaises(ValueError):
                    Allowlist(patterns=(unsafe,))

    def test_round6_regressions_lookahead_branch_shift_merge_opts_and_long_literals(self):
        # 1. Single optional prefix followed by long overlapping fixed literals stays allowed
        for safe, sample in (
            (r"[a-z]?internationalization", "internationalization"),
            (r"\w?customer_account_number", "xcustomer_account_number"),
            (r"[가-힣]?개인정보처리방침안내문서제목표기", "개인정보처리방침안내문서제목표기"),
            (r"(?=.*[A-Z])(?=.*\d)[A-Za-z0-9]{8,}", "Abcd1234"),
        ):
            with self.subTest(safe=safe):
                self.assertEqual(len(RegexMatcher([RegexRule("OK", safe)])(sample)), 1)
                self.assertTrue(Allowlist(patterns=(safe,)).allows(sample, "OK"))

        # 2. Lookahead propagation, active_var/opts branch boundary shift, _merge_opts union,
        # and GROUPREF_EXISTS conditional boundary shift
        cond_chain = "".join(
            f"(a)?(?({i})b|ab)" for i in range(1, 25)
        ) + "z"
        for unsafe in (
            "a?(?=" * 40 + "b" + ")" * 40,
            "a+(?=" * 25 + "a+b" + ")" * 25,
            r"a+(?=a+b)",
            "a+(?:b|ab)" * 40 + "z",
            "a*(?:b|ab)" * 40 + "z",
            r"\w+(?:-|a-)" * 40 + "z",
            "(?:cb?|da?)a?e" * 40 + "z",
            "(?:cb?x?|da?)a+e" * 40 + "z",
            cond_chain,
        ):
            with self.subTest(unsafe=unsafe[:40]):
                with self.assertRaises(ValueError):
                    RegexRule("BAD", unsafe)
                with self.assertRaises(ValueError):
                    Allowlist(patterns=(unsafe,))

    def test_round7_regressions_composite_atom_unions_and_wide_alternations(self):
        # 1. Wide flat alternations and single optional alternations stay allowed
        for safe, sample in (
            (r"\b(?:USD|EUR|GBP|JPY|KRW|CNY|CHF|CAD|AUD|HKD|SGD|INR|BRL|MXN)\b", "KRW"),
            (r"\b(?:APAC|AMER|EMEA|LATAM|BR|CA|DE|FR|GB|IN|JP|KR|MX|NL|SG|US)\b", "APAC"),
            (r"(?:admin|guest|owner|staff|audit|ops|[a-z]0)", "admin"),
            (r"(?:EUR|USD|GBP|JPY|KRW|CHF|AUD|HKD|SGD|INR|BRL|MXN)?\s*\d+", "KRW 500"),
        ):
            with self.subTest(safe=safe):
                self.assertEqual(len(RegexMatcher([RegexRule("OK", safe)])(sample)), 1)
                self.assertTrue(Allowlist(patterns=(safe,)).allows(sample, "OK"))

        # 2. Multi-atom quantifiers/optionals followed by body literals or phase shifts
        for unsafe in (
            "(?:ab)+ab" * 20 + "z",
            "(?:ab)*ab" * 20 + "z",
            "(?:ab){1,2}ab" * 40 + "z",
            "(?:ab)+ab(?:c|abc)" * 30 + "z",
            "(?:ab)?ab" * 40 + "z",
            "(?:a+b)?ab" * 40 + "z",
            "(?:ab)?a(?:ba)?b" * 30 + "z",
        ):
            with self.subTest(unsafe=unsafe[:40]):
                with self.assertRaises(ValueError):
                    RegexRule("BAD", unsafe)
                with self.assertRaises(ValueError):
                    Allowlist(patterns=(unsafe,))

    def test_round8_regressions_delimited_repeats_and_deep_nesting(self):
        # 1. Delimiter-separated repeating and optional patterns stay allowed
        for safe, sample in (
            (r"\d{1,3}(?:,\d{3})+", "1,234,567"),
            (r"\d{1,3}(?:,\d{3})*", "123,456"),
            (r"\d+(?:-\d{4})+", "123-4567-8901"),
            (r"[A-Z]{2,4}(?:-[A-Z]{3})+", "ENG-ABC-DEF"),
            (r"[0-9a-f]{1,4}(?::[0-9a-f]{4})+", "dead:beef:cafe"),
            (";".join([r"\d+(?:\.\d{2})?"] * 17), ";".join(["12.34"] * 17)),
        ):
            with self.subTest(safe=safe[:40]):
                self.assertEqual(len(RegexMatcher([RegexRule("OK", safe)])(sample)), 1)
                self.assertTrue(Allowlist(patterns=(safe,)).allows(sample, "OK"))

        # 2. Phase-shifted repeating variants and deep nesting raise ValueError (not RecursionError)
        for unsafe in (
            r"a+(?:ba)*a+z",
            r"a+(?:ba)+a+z",
            "(?:a+b)?(?:b?a)?" * 10 + "z",
            "(?:" * 300 + "a" + ")+" * 300,
            "(?:" * 300 + "a" + ")?" * 300,
            "(" * 300 + "a" + ")+" * 300,
        ):
            with self.subTest(unsafe=unsafe[:40]):
                with self.assertRaises(ValueError):
                    RegexRule("BAD", unsafe)
                with self.assertRaises(ValueError):
                    Allowlist(patterns=(unsafe,))


if __name__ == "__main__":
    unittest.main()
