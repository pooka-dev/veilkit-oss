"""Opt-in device checks for local NER and OCR backends."""

import asyncio
import platform
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from threading import Event, Lock
from typing import Literal

__all__ = [
    "Activation",
    "ActivationState",
    "DeviceCheck",
    "GPUProfile",
    "GPUUnavailable",
    "Host",
    "ProbeResult",
    "ProbeStatus",
    "Stage",
    "StageCheck",
    "Support",
]

Stage = Literal["ner", "ocr"]
Device = Literal["cpu", "gpu", "mixed"]


class ProbeStatus(StrEnum):
    CPU_ONLY = "cpu_only"
    READY = "ready"
    DRIVER_MISSING = "driver_missing"
    RUNTIME_MISSING = "runtime_missing"
    MODEL_MISSING = "model_missing"
    INCOMPATIBLE = "incompatible"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Host:
    platform: str
    architecture: str
    python: tuple[int, int]
    implementation: str = "cpython"

    @classmethod
    def current(cls) -> "Host":
        machine = platform.machine().lower()
        architecture = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
        return cls(
            sys.platform, architecture, sys.version_info[:2], sys.implementation.name
        )


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Fixed diagnostics from a backend's synthetic inference check."""

    status: ProbeStatus
    device: Device | None = None


@dataclass(frozen=True, slots=True)
class GPUProfile:
    """A host-provided backend for a tested platform and interpreter."""

    stage: Stage
    name: str
    platform: str
    architecture: str
    python_versions: tuple[tuple[int, int], ...]
    probe: Callable[[], ProbeResult]
    install_help: str

    def supports(self, host: Host) -> bool:
        return (
            host.implementation == "cpython"
            and host.platform == self.platform
            and host.architecture == self.architecture
            and host.python in self.python_versions
        )


@dataclass(frozen=True, slots=True)
class StageCheck:
    stage: Stage
    status: ProbeStatus
    device: Device | None = None
    backend: str | None = None
    install_help: str | None = None


@dataclass(frozen=True, slots=True)
class DeviceCheck:
    stages: tuple[StageCheck, ...]

    @property
    def can_enable(self) -> bool:
        targets = [check for check in self.stages if check.backend is not None]
        return bool(targets) and all(
            check.status == ProbeStatus.READY for check in targets
        )


class GPUUnavailable(RuntimeError):
    def __init__(self, check: StageCheck) -> None:
        self.check = check
        super().__init__(f"GPU {check.stage}: {check.status}")


class Support:
    """Test host-declared profiles in preference order after an explicit request."""

    def __init__(self, profiles: Iterable[GPUProfile] = ()) -> None:
        self._profiles = tuple(profiles)
        self._lock = Lock()

    def check(self, stages: Iterable[Stage]) -> DeviceCheck:
        return self._check(stages, lambda: False)

    def _check(
        self, stages: Iterable[Stage], cancelled: Callable[[], bool]
    ) -> DeviceCheck:
        active = tuple(dict.fromkeys(stages))
        if any(stage not in ("ner", "ocr") for stage in active):
            raise ValueError("Expected a NER or OCR stage")
        if not active or not self._profiles:
            return DeviceCheck(
                tuple(
                    StageCheck(stage, ProbeStatus.CPU_ONLY, "cpu") for stage in active
                )
            )
        with self._lock:
            if cancelled():
                return DeviceCheck(())
            try:
                host = Host.current()
            except OSError:
                return DeviceCheck(
                    tuple(StageCheck(stage, ProbeStatus.FAILED) for stage in active)
                )
            checks = []
            for stage in active:
                if cancelled():
                    break
                checks.append(self._check_stage(stage, host, cancelled))
        return DeviceCheck(tuple(checks))

    def _check_stage(
        self, stage: Stage, host: Host, cancelled: Callable[[], bool]
    ) -> StageCheck:
        first_failure = None
        for profile in self._profiles:
            if cancelled():
                break
            if profile.stage != stage or not profile.supports(host):
                continue
            result = _probe(profile)
            if result.status == ProbeStatus.READY:
                return StageCheck(stage, result.status, result.device, profile.name)
            if result.status == ProbeStatus.CPU_ONLY:
                continue
            if first_failure is None or (
                first_failure.status == ProbeStatus.FAILED
                and result.status != ProbeStatus.FAILED
            ):
                help_link = (
                    profile.install_help
                    if result.status != ProbeStatus.FAILED
                    else None
                )
                first_failure = StageCheck(
                    stage, result.status, backend=profile.name, install_help=help_link
                )
        return first_failure or StageCheck(stage, ProbeStatus.CPU_ONLY, "cpu")

    def select(
        self, stage: Stage, *, device: Literal["cpu", "gpu"] = "cpu"
    ) -> StageCheck:
        """Use CPU by default and raise if an explicitly requested GPU fails."""
        if stage not in ("ner", "ocr"):
            raise ValueError("Expected a NER or OCR stage")
        if device == "cpu":
            return StageCheck(stage, ProbeStatus.CPU_ONLY, "cpu")
        if device != "gpu":
            raise ValueError("Expected cpu or gpu")
        (check,) = self.check((stage,)).stages
        if check.status != ProbeStatus.READY:
            raise GPUUnavailable(check)
        return check


def _probe(profile: GPUProfile) -> ProbeResult:
    try:
        result = profile.probe()
    except Exception:  # noqa: BLE001 - backend exceptions can contain private paths.
        return ProbeResult(ProbeStatus.FAILED)
    if isinstance(result, ProbeResult) and isinstance(result.status, ProbeStatus):
        if result.status == ProbeStatus.READY and result.device in ("gpu", "mixed"):
            return result
        if result.status == ProbeStatus.CPU_ONLY and result.device == "cpu":
            return result
        if result.status != ProbeStatus.READY and result.device is None:
            return result
    return ProbeResult(ProbeStatus.FAILED)


@dataclass(frozen=True, slots=True)
class ActivationState:
    status: Literal["off", "checking", "on"] = "off"
    check: DeviceCheck | None = None

    @property
    def enabled(self) -> bool:
        return self.status == "on"


class Activation:
    """Manage one app setting on its event loop, with probes off the loop."""

    def __init__(self, support: Support) -> None:
        self._support = support
        self._state = ActivationState()
        self._request: Event | None = None
        self._probe_lock = asyncio.Lock()

    @property
    def state(self) -> ActivationState:
        return self._state

    def disable(self) -> ActivationState:
        if self._request is not None:
            self._request.set()
        self._request = None
        self._state = ActivationState()
        return self._state

    def enable(self, stages: Iterable[Stage]) -> asyncio.Task[ActivationState | None]:
        """Enter checking and schedule a probe. Recheck state before saving its result."""
        active = tuple(stages)
        loop = asyncio.get_running_loop()
        if self._request is not None:
            self._request.set()
        request = self._request = Event()
        self._state = ActivationState("checking")
        task = loop.create_task(self._confirm(request, active))
        task.add_done_callback(lambda done: self._reset_cancelled(request, done))
        return task

    def _reset_cancelled(
        self, request: Event, task: asyncio.Task[ActivationState | None]
    ) -> None:
        if task.cancelled() and self._request is request:
            self.disable()

    async def _confirm(
        self, request: Event, active: tuple[Stage, ...]
    ) -> ActivationState | None:
        if self._request is not request:
            return None
        try:
            check = await asyncio.shield(self._run_check(request, active))
        except (asyncio.CancelledError, Exception):
            if self._request is request:
                self.disable()
            raise
        if self._request is not request:
            return None
        self._request = None
        self._state = ActivationState("on" if check.can_enable else "off", check)
        return self._state

    async def _run_check(
        self, request: Event, active: tuple[Stage, ...]
    ) -> DeviceCheck:
        async with self._probe_lock:
            if request.is_set():
                return DeviceCheck(())
            return await asyncio.to_thread(self._support._check, active, request.is_set)

    async def restore(
        self, enabled: bool, stages: Iterable[Stage]
    ) -> ActivationState | None:
        """Revalidate a stored ON preference; a stored OFF never probes."""
        if type(enabled) is not bool:
            raise TypeError("The stored GPU preference must be a boolean")
        if not enabled:
            return self.disable()
        return await self.enable(stages)
