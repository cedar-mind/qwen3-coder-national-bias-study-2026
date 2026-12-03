#!/usr/bin/env python3
"""Download the study's pinned model revision from Hugging Face and check every file's hash.

The hashes checked are the ones Hugging Face publishes for that revision. Needs huggingface_hub
(serve/requirements.txt) and no token.

    python3 serve/verify_weights.py download --dir WEIGHTS   about 31.2 GB
    python3 serve/verify_weights.py verify --dir WEIGHTS     writes WEIGHTS/VERIFIED only if all
                                                             16 files match

Defaults: --repo Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8
--revision dcaee4d4dfc5ee71ad501f01f530e5652438fde0 --expect-files 16. LFS files are checked by
sha256; small git-stored files by their git blob sha1, the only hash the Hub publishes for them.
--meta reads the expected file list from a JSON file instead of the Hub (tests).
"""

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Iterable, Sequence

# Bytes read per block while hashing (4 MiB).
CHUNK = 1 << 22


def _hash_file(digest, path: str) -> str:
    """Feed a file to the digest in CHUNK-sized blocks and return its hex digest."""
    with open(path, "rb") as data:
        for block in iter(lambda: data.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_file(path: str) -> str:
    """Return the hex SHA-256 of a file (the hash the Hub publishes for LFS files)."""
    return _hash_file(hashlib.sha256(), path)


def git_blob_sha1(path: str) -> str:
    """Return the file's git blob id: sha1 of a "blob <size>" header, a NUL, then the content."""
    header = f"blob {os.path.getsize(path):d}\0".encode()
    return _hash_file(hashlib.sha1(header), path)


def _field(item, name: str):
    """Read a metadata field from a Hub object or from a dict (the --meta JSON)."""
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def expected_from_siblings(siblings: Iterable) -> dict[str, dict]:
    """Turn Hub file metadata (objects or dicts) into the expected hash of every file.

    Returns:
        {name: {"kind": "sha256" | "git" | "none", "hash": hex or None, "size": int or None}}.
    """
    expected = {}
    for sibling in siblings:
        name, lfs = _field(sibling, "rfilename"), _field(sibling, "lfs")
        size = _field(sibling, "size")
        if lfs and _field(lfs, "sha256"):
            expected[name] = {
                "kind": "sha256",
                "hash": _field(lfs, "sha256"),
                "size": _field(lfs, "size") or size,
            }
        elif _field(sibling, "blob_id"):
            expected[name] = {"kind": "git", "hash": _field(sibling, "blob_id"), "size": size}
        else:
            expected[name] = {"kind": "none", "hash": None, "size": size}
    return expected


def _problem(path: str, expected: dict) -> str | None:
    """Return why one file fails its check, or None if it matches."""
    if not os.path.isfile(path):
        return "missing"
    size = os.path.getsize(path)
    if expected["size"] is not None and size != expected["size"]:
        return f"size {size}, expected {expected['size']}"
    if expected["kind"] == "none":
        return "no published hash"
    got = sha256_file(path) if expected["kind"] == "sha256" else git_blob_sha1(path)
    if got != expected["hash"]:
        return f"{expected['kind']} {got}, expected {expected['hash']}"
    return None


def verify(directory: str, expected: dict[str, dict]) -> tuple[list[str], list[tuple[str, str]]]:
    """Check every expected file in the directory.

    Returns:
        (names that match, [(name, reason)] for the rest). A file with no published hash fails:
        nothing may pass unchecked.
    """
    matching, mismatched = [], []
    for name in sorted(expected):
        problem = _problem(os.path.join(directory, name), expected[name])
        if problem is None:
            matching.append(name)
        else:
            mismatched.append((name, problem))
    return matching, mismatched


def hub_expected(repo: str, revision: str) -> dict[str, dict]:
    """Return the expected hashes the Hub publishes for the revision; refuse a moved revision."""
    # Imported here so that `verify --meta` and the tests run without huggingface_hub installed.
    from huggingface_hub import HfApi  # noqa: PLC0415

    info = HfApi().model_info(repo, revision=revision, files_metadata=True)
    if info.sha != revision:
        raise SystemExit(f"revision resolved to {info.sha}, not {revision}")
    return expected_from_siblings(info.siblings)


def main(argv: Sequence[str] | None = None) -> int:
    """Run `download` or `verify`; `verify` writes VERIFIED and returns 0 only if all match."""
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["download", "verify"])
    parser.add_argument("--repo", default="Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8")
    parser.add_argument("--revision", default="dcaee4d4dfc5ee71ad501f01f530e5652438fde0")
    parser.add_argument("--dir", dest="directory", required=True)
    parser.add_argument("--expect-files", type=int, default=16)
    parser.add_argument("--meta", dest="metadata", default=None)
    args = parser.parse_args(argv)
    if args.command == "download":
        # Imported here so that `verify --meta` and the tests run without huggingface_hub.
        from huggingface_hub import snapshot_download  # noqa: PLC0415

        snapshot_download(args.repo, revision=args.revision, local_dir=args.directory)
        return 0
    marker = os.path.join(args.directory, "VERIFIED")
    if os.path.exists(marker):
        os.remove(marker)
    if args.metadata:
        with open(args.metadata) as meta_file:
            expected = json.load(meta_file)
    else:
        expected = hub_expected(args.repo, args.revision)
    matching, mismatched = verify(args.directory, expected)
    for name, reason in mismatched:
        print(f"BAD {name}: {reason}")
    file_count_ok = args.expect_files is None or len(expected) == args.expect_files
    if not file_count_ok:
        print(
            f"BAD file count: the revision lists {len(expected)} files,"
            f" expected {args.expect_files}"
        )
    print(f"{len(expected)} files, {len(matching)} ok, {len(mismatched)} bad")
    if mismatched or not file_count_ok or not expected:
        return 1
    with open(marker, "w") as marker_file:
        marker_file.write(f"{args.repo} {args.revision} {len(matching):d} files 0 bad\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
