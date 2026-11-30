import asyncio
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import Mock, patch

from veilkit.acceleration import (
    Activation,
    GPUProfile,
    GPUUnavailable,
    Host,
    ProbeResult,
    ProbeStatus,
    Support,
)

LINUX = Host("linux", "x86_64", (3, 12))
CUDA = GPUProfile(
    "ner",
    "CUDA",
    "linux",
    "x86_64",
    ((3, 12),),
    lambda: ProbeResult(ProbeStatus.READY, "gpu"),
    "https://example.org/verified-cuda-profile",
)


class SupportTests(unittest.TestCase):
    def test_cpu_defaults_do_not_discover_hardware(self):
        with patch.object(Host, "current", side_effect=AssertionError) as host:
            self.assertEqual(Support((CUDA,)).select("ner").device, "cpu")
            self.assertFalse(Support().check(("ner", "ocr")).can_enable)
            self.assertFalse(Support((CUDA,)).check(()).can_enable)
        host.assert_not_called()

    def test_unsupported_host_does_not_probe_and_explicit_gpu_errors(self):
        probe = Mock(side_effect=AssertionError)
        support = Support((replace(CUDA, probe=probe),))
        for host in (
            Host("darwin", "aarch64", (3, 12)),
            Host("linux", "aarch64", (3, 12)),
            Host("linux", "x86_64", (3, 14)),
            Host("linux", "x86_64", (3, 12), "pypy"),
        ):
            with (
                self.subTest(host=host),
                patch.object(Host, "current", return_value=host),
            ):
                with self.assertRaises(GPUUnavailable) as raised:
                    support.select("ner", device="gpu")
                self.assertEqual(raised.exception.check.status, ProbeStatus.CPU_ONLY)
        probe.assert_not_called()

    def test_cpu_only_stage_does_not_block_ner_gpu(self):
        ocr = replace(
            CUDA, stage="ocr", probe=lambda: ProbeResult(ProbeStatus.CPU_ONLY, "cpu")
        )
        with patch.object(Host, "current", return_value=LINUX):
            result = Support((CUDA, ocr)).check(("ner", "ocr"))
        self.assertTrue(result.can_enable)
        self.assertEqual(result.stages[0].device, "gpu")
        self.assertEqual(result.stages[1].device, "cpu")

    def test_reports_missing_component_for_declared_stage(self):
        for status in (
            ProbeStatus.DRIVER_MISSING,
            ProbeStatus.RUNTIME_MISSING,
            ProbeStatus.MODEL_MISSING,
            ProbeStatus.INCOMPATIBLE,
        ):
            probe = Mock(return_value=ProbeResult(status))
            ocr = replace(CUDA, stage="ocr", probe=probe)
            support = Support((CUDA, ocr))
            with (
                self.subTest(status=status),
                patch.object(Host, "current", return_value=LINUX),
            ):
                result = support.check(("ner", "ocr"))
                self.assertFalse(result.can_enable)
                self.assertEqual(result.stages[1].status, status)
                self.assertEqual(result.stages[1].install_help, ocr.install_help)
                with self.assertRaises(GPUUnavailable) as raised:
                    support.select("ocr", device="gpu")
                self.assertEqual(raised.exception.check, result.stages[1])

    def test_requires_gpu_work_and_redacts_dynamic_exception(self):
        for probe in (
            Mock(return_value=ProbeResult(ProbeStatus.READY, "cpu")),
            Mock(return_value=ProbeResult(ProbeStatus.READY)),
            Mock(return_value=ProbeResult(ProbeStatus.MODEL_MISSING, "gpu")),
            Mock(side_effect=OSError("private path and data")),
        ):
            with (
                self.subTest(probe=probe),
                patch.object(Host, "current", return_value=LINUX),
            ):
                support = Support((replace(CUDA, probe=probe),))
                with self.assertRaises(GPUUnavailable) as raised:
                    support.select("ner", device="gpu")
                self.assertEqual(raised.exception.check.status, ProbeStatus.FAILED)
                self.assertNotIn("private", str(raised.exception))
                self.assertIsNone(raised.exception.check.install_help)

    def test_selects_first_working_profile_for_the_stage(self):
        unavailable = replace(
            CUDA, probe=lambda: ProbeResult(ProbeStatus.RUNTIME_MISSING)
        )
        ready = replace(
            CUDA, name="second", probe=lambda: ProbeResult(ProbeStatus.READY, "mixed")
        )
        with patch.object(Host, "current", return_value=LINUX):
            result = Support((unavailable, ready)).select("ner", device="gpu")
        self.assertEqual((result.backend, result.device), ("second", "mixed"))

    def test_reports_actionable_failure_and_hides_discovery_errors(self):
        setup = replace(
            CUDA, name="setup", probe=lambda: ProbeResult(ProbeStatus.RUNTIME_MISSING)
        )
        support = Support((replace(CUDA, probe=Mock(side_effect=OSError)), setup))
        with patch.object(Host, "current", return_value=LINUX):
            result = support.check(("ner",))
        self.assertEqual(result.stages[0].backend, "setup")
        self.assertEqual(result.stages[0].install_help, setup.install_help)
        with (
            patch.object(Host, "current", side_effect=OSError("private system path")),
            self.assertRaises(GPUUnavailable) as raised,
        ):
            support.select("ner", device="gpu")
        self.assertEqual(raised.exception.check.status, ProbeStatus.FAILED)
        self.assertNotIn("private", str(raised.exception))


class ActivationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = self.enterContext(patch.object(Host, "current", return_value=LINUX))

    async def test_restore_off_and_recheck_saved_on(self):
        probe = Mock(return_value=ProbeResult(ProbeStatus.READY, "gpu"))
        support = Support((replace(CUDA, probe=probe),))
        first = Activation(support)
        self.assertFalse(first.state.enabled)
        self.assertFalse((await first.restore(False, ("ner",))).enabled)
        self.host.assert_not_called()
        pending = first.enable(("ner",))
        self.assertEqual(first.state.status, "checking")
        self.assertTrue((await pending).enabled)
        restarted = Activation(support)
        self.assertFalse(restarted.state.enabled)
        probe.return_value = ProbeResult(ProbeStatus.RUNTIME_MISSING)
        result = await restarted.restore(True, ("ner",))
        self.assertFalse(result.enabled)
        self.assertEqual(result.check.stages[0].status, ProbeStatus.RUNTIME_MISSING)
        probe.return_value = ProbeResult(ProbeStatus.READY, "gpu")
        self.assertTrue((await restarted.enable(("ner",))).enabled)

    async def test_all_gpu_stages_must_pass_before_on(self):
        probe = Mock(return_value=ProbeResult(ProbeStatus.MODEL_MISSING))
        activation = Activation(
            Support((CUDA, replace(CUDA, stage="ocr", probe=probe)))
        )
        self.assertFalse((await activation.enable(("ner", "ocr"))).enabled)
        probe.return_value = ProbeResult(ProbeStatus.READY, "gpu")
        self.assertTrue((await activation.enable(("ner", "ocr"))).enabled)

    async def test_invalid_persisted_value_does_not_probe(self):
        activation = Activation(Support((CUDA,)))
        with self.assertRaises(TypeError):
            await activation.restore("false", ("ner",))
        self.host.assert_not_called()

    async def test_disable_or_cancel_before_probe_starts(self):
        activation = Activation(Support((CUDA,)))
        pending = activation.enable(("ner",))
        activation.disable()
        self.assertIsNone(await pending)
        cancelled = activation.enable(("ner",))
        cancelled.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await cancelled
        self.assertEqual(activation.state.status, "off")
        self.host.assert_not_called()

    async def test_cancelled_probe_cannot_apply_a_late_success(self):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def check():
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
            return ProbeResult(ProbeStatus.READY, "gpu")

        activation = Activation(Support((replace(CUDA, probe=check),)))
        pending = activation.enable(("ner",))
        try:
            await asyncio.wait_for(started.wait(), 3)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            self.assertEqual(activation.state.status, "off")
        finally:
            release.set()

    async def test_late_success_cannot_override_a_newer_off_result(self):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def check():
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
            return ProbeResult(ProbeStatus.READY, "gpu")

        support = Support(
            (
                replace(CUDA, probe=check),
                replace(
                    CUDA,
                    stage="ocr",
                    probe=lambda: ProbeResult(ProbeStatus.DRIVER_MISSING),
                ),
            )
        )
        activation = Activation(support)
        pending = activation.enable(("ner",))
        try:
            await asyncio.wait_for(started.wait(), 3)
            newer = activation.enable(("ocr",))
            release.set()
            latest = await newer
            self.assertEqual(latest.status, "off")
        finally:
            release.set()
        self.assertIsNone(await pending)
        self.assertIs(activation.state, latest)

    async def test_duplicate_probe_waits_and_old_request_skips_remaining_stage(self):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        lease = threading.Lock()
        ocr = Mock(return_value=ProbeResult(ProbeStatus.READY, "gpu"))

        def check():
            if not lease.acquire(blocking=False):
                return ProbeResult(ProbeStatus.FAILED)
            try:
                loop.call_soon_threadsafe(started.set)
                release.wait(3)
                return ProbeResult(ProbeStatus.READY, "gpu")
            finally:
                lease.release()

        support = Support(
            (replace(CUDA, probe=check), replace(CUDA, stage="ocr", probe=ocr))
        )
        activation = Activation(support)
        old = activation.enable(("ner", "ocr"))
        try:
            await asyncio.wait_for(started.wait(), 3)
            new = activation.enable(("ner",))
            await asyncio.sleep(0)
            release.set()
            self.assertTrue((await new).enabled)
            self.assertIsNone(await old)
        finally:
            release.set()
        ocr.assert_not_called()

    async def test_cancelled_duplicate_leaves_executor_room_for_cpu_work(self):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
        started = asyncio.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def check():
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return ProbeResult(ProbeStatus.READY, "gpu")

        activation = Activation(Support((replace(CUDA, probe=check),)))
        first = activation.enable(("ner",))
        try:
            await asyncio.wait_for(started.wait(), 3)
            second = activation.enable(("ner",))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            activation.disable()
            second.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await second
            self.assertEqual(
                await asyncio.wait_for(asyncio.to_thread(lambda: "cpu"), 2), "cpu"
            )
        finally:
            release.set()
        self.assertIsNone(await first)
