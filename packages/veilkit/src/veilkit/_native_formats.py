"""Load the optional native-format wheel only when an adapter uses it."""

from importlib.metadata import PackageNotFoundError, version


_RELEASES_URL = "https://github.com/pooka-dev/veilkit-oss/releases"


def install_hint(project: str) -> str:
    """Return a GitHub Release download hint for the matching native wheel.

    A source checkout reports its manifest version, which may not be published yet.
    """
    try:
        release = f"v{version('veilkit')}"
    except PackageNotFoundError:
        return f"download the matching {project} wheel from {_RELEASES_URL}"
    return (
        f"download the {project} wheel for {release} from "
        f"{_RELEASES_URL}/tag/{release}"
    )


def load():
    try:
        import veilkit_native_formats
    except ImportError:
        raise ImportError(
            "Install the optional veilkit-native-formats wheel: "
            + install_hint("veilkit-native-formats")
        ) from None
    return veilkit_native_formats
