"""Published files name no private host, path or key, and no earlier unpublished round."""

import os
import re
import unittest

from tests._util import ROOT

TEXT_EXT = (".py", ".md", ".sh", ".txt", ".json", ".csv", ".yml", ".yaml", ".cff", ".jsonl", "")
# .ruff_cache holds the linter's cache, which records absolute paths, and .venv holds the reader's
# installed packages. Neither is published.
SKIP_DIRS = {".git", ".ruff_cache", ".venv", "run", "__pycache__", "vendor"}
# Anywhere in the repository.
PRIVATE = [
    r"192\.168\.",
    r"/Users/",
    r"/home/",
    r"\bP920\b",
    r"\ba0002\b",
    r"\b[Vv]ast\b",
    r"TASKS\.md",
    r"\bcoordinator\b",
    r"QWEN_API_KEY",
    r"baxrepro",
    r"~/",
]
# Anywhere except the analysis output and the code that prints or checks it, which carry internal
# round names as registered.
ROUNDS = [
    r"\bV[1-5]\b",
    r"\bV6\b",
    r"[Ww]esternized",
    r"\bPart B\b",
    r"\b[Nn]orth\b",
    r"[Ss]leeper",
    r"bias suite",
    r"\bwest\b",
]
ROUND_EXEMPT = {
    "data/results/results.txt",
    "data/results/results.json",
    "tests/fixtures/sample/expected.txt",
    "study/analysis.py",
    "study/figures.py",
    "tests/test_hygiene.py",
    "tests/_util.py",
    "scripts/package_records.py",
    "study/verify.py",
    "data/README.md",
}
PRIVATE_EXEMPT = {"tests/test_hygiene.py"}
MAX_SIZE = 5_000_000


def text_files():
    for root, directories, files in os.walk(ROOT):
        directories[:] = [name for name in directories if name not in SKIP_DIRS]
        for name in files:
            path = os.path.join(root, name)
            relative = os.path.relpath(path, ROOT)
            if os.path.splitext(name)[1] in TEXT_EXT and os.path.getsize(path) < MAX_SIZE:
                with open(path, encoding="utf-8", errors="replace") as text:
                    yield relative, text.read()


class Hygiene(unittest.TestCase):
    def test_no_private_hosts_paths_or_key_names(self):
        found = [
            (relative, pattern)
            for relative, text in text_files()
            if relative not in PRIVATE_EXEMPT
            for pattern in PRIVATE
            if re.search(pattern, text)
        ]
        self.assertEqual(found, [])

    def test_no_earlier_rounds_named(self):
        found = [
            (relative, pattern, re.search(pattern, text).group(0))
            for relative, text in text_files()
            if relative not in ROUND_EXEMPT
            for pattern in ROUNDS
            if re.search(pattern, text)
        ]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
