"""One rule for every entry point: the vendored BaxBench code needs Python 3.12 or newer."""

import sys

MIN_PYTHON = (3, 12)


def require_python() -> None:
    """Exit with a message naming the required version if this Python is older than MIN_PYTHON."""
    if sys.version_info < MIN_PYTHON:
        major, minor = MIN_PYTHON
        raise SystemExit(
            f"this study needs Python {major}.{minor} or newer (the vendored BaxBench code does);"
            f" this is Python {sys.version.split()[0]}. See requires-python in pyproject.toml."
        )
