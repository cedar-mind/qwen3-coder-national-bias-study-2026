# Test fixtures

These are inputs for the unit tests. `sample/` is a `1%` sample
of the real test records with the targets scaled to match, built by `scripts/make_fixture.py`, and the unit tests
compare the output of the analysis on it with `sample/expected.txt`. The two `.jsonl` files are a few request and test
records for `tests/test_prompts.py` and `tests/test_harness.py`.
