"""Share the optional local Korean analyzer across text operations."""

from functools import lru_cache
from os import getpid
from threading import Lock

_LOCK = Lock()
_PID: int | None = None


class _ForkedAnalyzerError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _kiwi():
    try:
        from kiwipiepy import Kiwi
    except ImportError:
        raise ImportError(
            "Install veilkit[ko] for Korean noun detection or grammar repair"
        ) from None
    return Kiwi(num_workers=1, integrate_allomorph=False, model_type="cong")


def tokenize(text: str):
    global _PID
    pid = getpid()
    if _PID is not None and _PID != pid:
        raise _ForkedAnalyzerError("Start a fresh process for Korean text analysis")
    _PID = pid
    with _LOCK:
        return _kiwi().tokenize(text)
