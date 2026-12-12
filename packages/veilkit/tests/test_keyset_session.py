import pickle
import unittest
from asyncio import CancelledError
from copy import copy
from importlib.util import find_spec
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from veilkit import (
    KeysetAuthenticationError,
    KeysetClosedError,
    KeysetNotFoundError,
    LocalKeysetSession,
    unveil,
    veil,
)

_EMAIL = "task-only@example.invalid"


class _ManualTimer:
    def __init__(self, interval, callback):
        self.interval = interval
        self.callback = callback
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True


@unittest.skipUnless(find_spec("cryptography"), "Install the encryption extra")
class LocalKeysetSessionTests(unittest.TestCase):
    def test_task_handles_are_scoped_and_released_after_success(self):
        source = f"공개 문구: {_EMAIL}"
        with LocalKeysetSession() as room, room.task() as other_task:
            with room.task() as task:
                writer, reader = task.writer, task.reader
                self.assertFalse(hasattr(writer, "_load"))
                self.assertFalse(hasattr(reader, "_save"))
                with patch(
                    "sqlite3.connect",
                    side_effect=AssertionError("unexpected disk store"),
                ):
                    masked = veil(source, writer)
                    self.assertEqual(
                        unveil(masked.text, masked.keyset_id, reader), source
                    )
                self.assertEqual(reader._load(masked.keyset_id), {"1": _EMAIL})
                with self.assertRaises(KeysetNotFoundError):
                    unveil(masked.text, masked.keyset_id, other_task.reader)
            for action in (
                lambda: unveil(masked.text, masked.keyset_id, reader),
                lambda: veil(source, writer),
            ):
                with self.assertRaises(KeysetClosedError):
                    action()

    def test_room_retention_revokes_writes_on_finish_and_reads_on_close(self):
        with LocalKeysetSession() as room:
            with room.task(retention="room") as task:
                masked = veil(_EMAIL, task.writer, token_mode="length")
            restored = unveil(
                masked.text, masked.keyset_id, task.reader, token_mode="length"
            )
            self.assertEqual(restored, _EMAIL)
            with self.assertRaises(PermissionError):
                veil(_EMAIL, task.writer)
        room.close()
        with self.assertRaises(KeysetClosedError):
            unveil(masked.text, masked.keyset_id, task.reader, token_mode="length")
        with self.assertRaises(KeysetClosedError):
            room.task()

    def test_cancelled_room_task_is_destroyed_and_other_work_survives(self):
        with LocalKeysetSession() as room, room.task() as active:
            active_result = veil(_EMAIL, active.writer)
            with (
                self.assertRaises(CancelledError),
                room.task(retention="room") as cancelled,
            ):
                cancelled_result = veil(_EMAIL, cancelled.writer)
                raise CancelledError
            cancelled.destroy()
            self.assertEqual(
                unveil(active_result.text, active_result.keyset_id, active.reader),
                _EMAIL,
            )
            with self.assertRaises(KeysetClosedError):
                unveil(
                    cancelled_result.text, cancelled_result.keyset_id, cancelled.reader
                )

    def test_idle_timer_drops_key_and_ciphertext(self):
        with (
            patch("veilkit.keyset_session.Timer", _ManualTimer),
            LocalKeysetSession() as room,
        ):
            task = room.task(retention="room", ttl_seconds=8)
            masked = veil(_EMAIL, task.writer)
            vault = task._keysets
            task.finish()
            self.assertEqual(task._timer.interval, 8)
            task._timer.callback()
            self.assertFalse(room._tasks)
            self.assertTrue(task._timer.cancelled)
            self.assertIsNone(vault._cipher)
            self.assertFalse(vault._records)
            with self.assertRaises(KeysetClosedError):
                unveil(masked.text, masked.keyset_id, task.reader)

    def test_elapsed_deadline_blocks_access_before_idle_timer_runs(self):
        with (
            patch("veilkit.keyset_session.Timer", _ManualTimer),
            patch("veilkit.keyset_session.monotonic", return_value=50) as clock,
            patch("veilkit.keyset_session.time", return_value=100) as wall,
            LocalKeysetSession() as room,
        ):
            for next_clock, next_wall in ((54, 95), (50, 104)):
                with self.subTest(monotonic=next_clock, wall=next_wall):
                    clock.return_value, wall.return_value = 50, 100
                    task = room.task(ttl_seconds=4)
                    masked = veil(_EMAIL, task.writer)
                    clock.return_value, wall.return_value = next_clock, next_wall
                    with self.assertRaises(KeysetClosedError):
                        unveil(masked.text, masked.keyset_id, task.reader)
                    self.assertFalse(room._tasks)

    def test_resuming_can_purge_expired_tasks_before_new_work(self):
        with (
            patch("veilkit.keyset_session.Timer", _ManualTimer),
            patch("veilkit.keyset_session.time", return_value=100) as wall,
            LocalKeysetSession() as room,
        ):
            expired = room.task(ttl_seconds=5)
            active = room.task(ttl_seconds=100)
            stale = veil(_EMAIL, expired.writer)
            live = veil(_EMAIL, active.writer)
            wall.return_value = 107
            self.assertEqual(room.purge_expired(), 1)
            self.assertEqual(room.purge_expired(), 0)
            with self.assertRaises(KeysetClosedError):
                unveil(stale.text, stale.keyset_id, expired.reader)
            self.assertEqual(unveil(live.text, live.keyset_id, active.reader), _EMAIL)

    def test_ciphertext_is_authenticated_per_task_and_keyset_id(self):
        with LocalKeysetSession() as room, room.task() as first, room.task() as second:
            identifier, alias = "a" * 32, "b" * 32
            first.writer._save(identifier, (_EMAIL,))
            with self.assertRaises(FileExistsError):
                first.writer._save(identifier, ("other@example.invalid",))
            ciphertext = first._keysets._records[identifier]
            self.assertNotIn(_EMAIL.encode(), ciphertext)
            second._keysets._records[identifier] = ciphertext
            first._keysets._records[alias] = ciphertext
            with self.assertRaises(KeysetAuthenticationError):
                second.reader._load(identifier)
            with self.assertRaises(KeysetAuthenticationError):
                first.reader._load(alias)

    def test_destroy_releases_the_key_even_if_the_cipher_wrapper_is_retained(self):
        with LocalKeysetSession() as room, room.task() as task:
            cipher = task._keysets._cipher
            with self.assertRaises(KeysetAuthenticationError):
                veil("\ud800", task.writer, mode="all")
            task.destroy()
            self.assertIsNone(cipher._cipher)

    def test_handles_cannot_be_exported_or_used_in_another_process(self):
        with LocalKeysetSession() as room, room.task() as task:
            masked = veil(_EMAIL, task.writer)
            for obj in (room, task):
                with self.assertRaises(TypeError):
                    copy(obj)
            for obj in (room, task.reader, task.writer):
                with self.assertRaises(TypeError):
                    pickle.dumps(obj)
            with (
                patch("veilkit.keyset_session.getpid", return_value=-1),
                self.assertRaisesRegex(RuntimeError, "creating process"),
            ):
                unveil(masked.text, masked.keyset_id, task.reader)

    def test_retention_options_are_validated(self):
        with LocalKeysetSession() as session:
            for ttl in (0, -1, True, float("nan"), float("inf"), "30"):
                with (
                    self.subTest(ttl=ttl),
                    self.assertRaisesRegex(ValueError, "ttl_seconds"),
                ):
                    session.task(ttl_seconds=ttl)
            with self.assertRaisesRegex(ValueError, "retention"):
                session.task(retention="unknown")
            with self.assertRaises(TypeError):
                session.task(allow_file_snapshots=1)
            self.assertFalse(session._tasks)

    @unittest.skipUnless(find_spec("docx"), "Install the DOCX extra")
    def test_masked_link_targets_need_no_file_snapshots(self):
        from docx import Document
        from docx.opc.constants import RELATIONSHIP_TYPE
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from veilkit.documents import docx

        document = Document()
        paragraph = document.add_paragraph("Write to ")
        relation = paragraph.part.relate_to(
            f"mailto:{_EMAIL}", RELATIONSHIP_TYPE.HYPERLINK, is_external=True
        )
        link = OxmlElement("w:hyperlink")
        link.set(qn("r:id"), relation)
        run = OxmlElement("w:r")
        label = OxmlElement("w:t")
        label.text = _EMAIL
        run.append(label)
        link.append(run)
        paragraph._p.append(link)
        buffer = BytesIO()
        document.save(buffer)
        source = buffer.getvalue()

        with LocalKeysetSession() as room, room.task() as task:
            masked = docx.veil(source, task.writer, token_mode="key")
            masked_link = Document(BytesIO(masked.data)).paragraphs[0].hyperlinks[0]
            self.assertNotIn(_EMAIL, masked_link.url)
            self.assertEqual(len(task.reader._load(masked.keyset_id)), 2)
            restored = docx.unveil(masked.data, masked.keyset_id, task.reader)
            self.assertEqual(restored, source)

    @unittest.skipUnless(find_spec("docx"), "Install the DOCX extra")
    def test_document_originals_are_opt_in_and_key_mode_still_works(self):
        from docx import Document
        from veilkit.documents import docx

        document = Document()
        document.add_paragraph(f"일반 문서 내용 {_EMAIL}")
        buffer = BytesIO()
        document.save(buffer)
        source = buffer.getvalue()
        with LocalKeysetSession() as room, room.task() as task:
            forwarded = SimpleNamespace(_save=task.writer._save)
            for writer in (task.writer, forwarded):
                with self.assertRaisesRegex(PermissionError, "whole-file snapshots"):
                    docx.veil(source, writer, token_mode="length")
            self.assertFalse(task._keysets._records)
            masked = docx.veil(source, task.writer, token_mode="key")
            self.assertEqual(task.reader._load(masked.keyset_id), {"1": _EMAIL})
            masked_text = veil(_EMAIL, forwarded, token_mode="length")
            self.assertEqual(
                unveil(
                    masked_text.text,
                    masked_text.keyset_id,
                    task.reader,
                    token_mode="length",
                ),
                _EMAIL,
            )
        with LocalKeysetSession() as room, room.task(allow_file_snapshots=True) as task:
            masked = docx.veil(source, task.writer, token_mode="length")
            restored = docx.unveil(
                masked.data, masked.keyset_id, task.reader, token_mode="length"
            )
            self.assertEqual(restored, source)
