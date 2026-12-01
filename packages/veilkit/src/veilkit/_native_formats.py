"""Load the optional native-format wheel only when an adapter uses it."""

from importlib.metadata import PackageNotFoundError, version


def install_hint(project: str) -> str:
    """Return a pip command for the native wheel released with this Veilkit version.

    A source checkout reports its manifest version, which may not be on an index.
    """
    try:
        return f'pip install "{project}=={version("veilkit")}"'
    except PackageNotFoundError:
        return f"pip install {project}"


def load():
    try:
        import veilkit_native_formats
    except ImportError:
        raise ImportError(
            "Install the optional veilkit-native-formats wheel: "
            + install_hint("veilkit-native-formats")
        ) from None
    return veilkit_native_formats
