#!/usr/bin/env python3
"""Rerun the whole study against an OpenAI-compatible server that serves the model.

    python3 scripts/reproduce.py --server http://HOST:8000/v1 [--out run] [--model coder-stock]
        [--concurrency 48] [--workers 8] [--password-check-workers 6] [--key-env OPENAI_API_KEY]
        [--skip-selfcheck] [--quick]

It takes the same flags as `python3 -m study.pipeline`, which it runs, from any directory. See
serve/README.md for serving the model. Resumable: run the same command again after any stop.
--quick is a smoke test with tiny targets. Needs Python 3.12 or newer and Docker. Matplotlib
(requirements.txt) for the figures, which are skipped without it.
"""

import os
import sys
from collections.abc import Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Run as a script from scripts/, so the repository root must be importable before `study` is.
sys.path.insert(0, ROOT)
from study import pipeline  # noqa: E402


def main(argv: Sequence[str] | None = None) -> int:
    """Run study.pipeline with the given arguments; return its exit code."""
    return pipeline.main(argv)


if __name__ == "__main__":
    sys.exit(main())
