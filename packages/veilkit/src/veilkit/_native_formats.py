"""Load the optional native-format wheel only when an adapter uses it."""


def load():
    try:
        import veilkit_native_formats
    except ImportError:
        raise ImportError("Install the optional veilkit-native-formats wheel") from None
    return veilkit_native_formats
