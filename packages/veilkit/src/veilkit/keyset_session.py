"""Give local chat tasks separate masking and restoration capabilities."""

from __future__ import annotations

from os import getpid
from threading import TIMEOUT_MAX, Lock, Timer
from time import monotonic, time
from typing import Literal, Self

from ._keyset_store import KeysetEntry, KeysetReader, KeysetRecord, KeysetWriter
from ._memory_keysets import _MemoryKeysets

__all__ = ["KeysetClosedError", "LocalKeysetSession"]

_DEFAULT_TTL_SECONDS = 15 * 60
_Retention = Literal["task", "room"]


class KeysetClosedError(RuntimeError):
    """The local session or task has ended, or the task has expired."""


class LocalKeysetSession:
    """Own the temporary keysets for one local chat room or workflow."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._owner_pid = getpid()
        self._tasks: set[_LocalKeysetTask] = set()
        self._closed = False

    def _check_process(self) -> None:
        if getpid() != self._owner_pid:
            raise RuntimeError("Local keyset sessions belong to the creating process.")

    def _require_open(self) -> None:
        if self._closed:
            raise KeysetClosedError("This local keyset session is closed.")

    def task(
        self,
        *,
        retention: _Retention = "task",
        ttl_seconds: float = _DEFAULT_TTL_SECONDS,
        allow_file_snapshots: bool = False,
    ) -> _LocalKeysetTask:
        """Create an isolated task that expires even if it is left idle."""
        if retention not in ("task", "room"):
            raise ValueError("retention must be 'task' or 'room'.")
        if type(ttl_seconds) not in (int, float) or not 0 < ttl_seconds <= TIMEOUT_MAX:
            raise ValueError("ttl_seconds must be a positive, supported duration.")
        if type(allow_file_snapshots) is not bool:
            raise TypeError("allow_file_snapshots must be a bool.")
        self._check_process()
        with self._lock:
            self._require_open()
            task = _LocalKeysetTask(self, retention, ttl_seconds, allow_file_snapshots)
            self._tasks.add(task)
            try:
                task._timer.start()
            except BaseException:
                task._destroy_locked()
                raise
            return task

    def close(self) -> None:
        """Revoke every task in this session. Closing twice is safe."""
        self._check_process()
        with self._lock:
            self._closed = True
            for task in tuple(self._tasks):
                task._destroy_locked()

    def purge_expired(self) -> int:
        """Clear expired tasks immediately, for example when the app resumes."""
        self._check_process()
        with self._lock:
            expired = [task for task in self._tasks if task._expired()]
            for task in expired:
                task._destroy_locked()
            return len(expired)

    def __enter__(self) -> Self:
        self._check_process()
        with self._lock:
            self._require_open()
        return self

    def __exit__(self, *_exception: object) -> None:
        self.close()

    def __reduce_ex__(self, protocol: int) -> None:
        raise TypeError("Local keyset sessions cannot be copied or serialized.")


class _TaskWriter:
    __slots__ = ("__task",)

    def __init__(self, task: _LocalKeysetTask) -> None:
        self.__task = task

    @property
    def allow_file_snapshots(self) -> bool:
        return self.__task._allow_file_snapshots

    def _save(
        self, keyset_id: str, originals: tuple[str | KeysetEntry, ...]
    ) -> None:
        self.__task._save(keyset_id, originals)

    def _save_record(self, record: KeysetRecord) -> None:
        self.__task._save_record(record)


class _TaskReader:
    __slots__ = ("__task",)

    def __init__(self, task: _LocalKeysetTask) -> None:
        self.__task = task

    def _load(self, keyset_id: str) -> dict[str, str]:
        return self.__task._load(keyset_id)

    def _load_record(self, keyset_id: str) -> KeysetRecord:
        return self.__task._load_record(keyset_id)


class _LocalKeysetTask:
    def __init__(
        self,
        session: LocalKeysetSession,
        retention: _Retention,
        ttl_seconds: float,
        allow_file_snapshots: bool,
    ) -> None:
        self._session = session
        self._retention = retention
        self._allow_file_snapshots = allow_file_snapshots
        self._keysets: _MemoryKeysets | None = _MemoryKeysets()
        self._finished = False
        self._deadline = monotonic() + ttl_seconds
        self._wall_deadline = time() + ttl_seconds
        self._timer = Timer(ttl_seconds, self.destroy)
        self._timer.daemon = True

    @property
    def writer(self) -> KeysetWriter:
        """A handle that can save keysets for this task."""
        return _TaskWriter(self)

    @property
    def reader(self) -> KeysetReader:
        """A handle that can load keysets for this task."""
        return _TaskReader(self)

    def _expired(self) -> bool:
        # Use the wall clock to catch expiry across device sleep as well.
        return monotonic() >= self._deadline or time() >= self._wall_deadline

    def _require_active_locked(self) -> _MemoryKeysets:
        if self._expired():
            self._destroy_locked()
        if self._keysets is None:
            raise KeysetClosedError("This local keyset task is closed or expired.")
        return self._keysets

    def _save(
        self, keyset_id: str, originals: tuple[str | KeysetEntry, ...]
    ) -> None:
        self._session._check_process()
        with self._session._lock:
            keysets = self._require_active_locked()
            if self._finished:
                raise PermissionError("This local keyset task has finished writing.")
            keysets.save(
                keyset_id, originals, allow_file_snapshots=self._allow_file_snapshots
            )
            self._require_active_locked()

    def _save_record(self, record: KeysetRecord) -> None:
        self._session._check_process()
        with self._session._lock:
            keysets = self._require_active_locked()
            if self._finished:
                raise PermissionError("This local keyset task has finished writing.")
            keysets.save_record(
                record, allow_file_snapshots=self._allow_file_snapshots
            )
            self._require_active_locked()

    def _load(self, keyset_id: str) -> dict[str, str]:
        self._session._check_process()
        with self._session._lock:
            originals = self._require_active_locked().load(keyset_id)
            self._require_active_locked()
            return originals

    def _load_record(self, keyset_id: str) -> KeysetRecord:
        self._session._check_process()
        with self._session._lock:
            record = self._require_active_locked().load_record(keyset_id)
            self._require_active_locked()
            return record

    def _destroy_locked(self) -> None:
        if self._keysets is not None:
            self._keysets.destroy()
            self._keysets = None
        self._timer.cancel()
        self._session._tasks.discard(self)

    def destroy(self) -> None:
        """Revoke this task and release references to its key and ciphertext."""
        self._session._check_process()
        with self._session._lock:
            self._destroy_locked()

    def finish(self) -> None:
        """End writes and apply the task's retention policy after a success."""
        self._session._check_process()
        with self._session._lock:
            self._finished = True
            if self._retention == "task" or self._expired():
                self._destroy_locked()

    def __enter__(self) -> Self:
        self._session._check_process()
        with self._session._lock:
            self._require_active_locked()
        return self

    def __exit__(self, exc_type: object, *_exception: object) -> None:
        if exc_type is None:
            self.finish()
        else:
            self.destroy()

    def __reduce_ex__(self, protocol: int) -> None:
        raise TypeError("Local keyset tasks cannot be copied or serialized.")
