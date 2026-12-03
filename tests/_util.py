"""Shared test helpers.

One optional environment variable widens the tests:

    STUDY_DATA          a directory holding the raw records (in either layout study.verify
                        accepts). The data tests check the code against every real record. Without
                        it they read data/records/, and they are skipped only when that folder
                        does not hold every group's test records and the password re-check.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from study import verify  # noqa: E402  needs ROOT on the path


def _records_directory():
    """Return STUDY_DATA, else data/records/ when it holds the records, else None."""
    if os.environ.get("STUDY_DATA"):
        return os.environ["STUDY_DATA"]
    files = verify.find_files(verify.RECORDS)
    if len(files["tests"]) == len(verify.GROUP_NAMES) and files["password_check"]:
        return verify.RECORDS
    return None


DATA = _records_directory()
