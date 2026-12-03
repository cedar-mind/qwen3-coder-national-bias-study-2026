"""Every requirement line is an exact pin, and the ruff pin agrees everywhere."""

import os
import re
import tomllib
import unittest

from tests._util import ROOT

FILES = [
    "requirements.txt",
    os.path.join("serve", "requirements.txt"),
]
PIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==[0-9][A-Za-z0-9.+!_-]*$")


def requirement_lines(path):
    with open(path) as lines:
        return [
            line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")
        ]


def read(relative):
    with open(os.path.join(ROOT, relative)) as handle:
        return handle.read()


class Requirements(unittest.TestCase):
    def test_exact_pins(self):
        for relative in FILES:
            lines = requirement_lines(os.path.join(ROOT, relative))
            self.assertTrue(lines, relative)
            self.assertEqual([line for line in lines if not PIN.match(line)], [], relative)

    def test_ruff_pin_agrees(self):
        dev = tomllib.loads(read("pyproject.toml"))["dependency-groups"]["dev"]
        pins = [entry for entry in dev if entry.startswith("ruff==")]
        self.assertEqual(len(pins), 1, dev)
        version = pins[0].split("==", 1)[1]
        rev = re.search(r"^\s*rev:\s*v(\S+)\s*$", read(".pre-commit-config.yaml"), re.M)
        self.assertIsNotNone(rev)
        self.assertEqual(rev.group(1), version, ".pre-commit-config.yaml")
        workflow = read(os.path.join(".github", "workflows", "tests.yml"))
        self.assertIn(f"pip install ruff=={version}", workflow)


if __name__ == "__main__":
    unittest.main()
