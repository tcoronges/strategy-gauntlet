"""The operating-system walls, tested with plain Python that tries to get out."""

import subprocess
import sys

import pytest

from gauntlet.config import REPO
from gauntlet.engine import confine
from gauntlet.engine.sandbox import UnsafeCode, check_code

LOCK = "from gauntlet.engine import confine; from pathlib import Path; confine.lock_linux(Path({!r}))\n"


def attempt(folder, code):
    """Run `code` behind the walls; return its exit code."""
    if sys.platform == "darwin":
        command = [*confine.macos_prefix(folder), sys.executable, "-I", "-c", code]
    else:
        command = [sys.executable, "-I", "-c", LOCK.format(str(folder)) + code]
    return subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=30)


def test_the_strategy_folder_is_usable(tmp_path):
    done = attempt(tmp_path, "open('x', 'w').write('1'); print(open('x').read())")
    assert done.stdout.strip() == "1", done.stderr


@pytest.mark.parametrize("escape", [
    "open({outside!r}, 'w')",
    "open({repo!r} + '/gauntlet/x.py', 'w')",
    "import os; os.listdir({repo!r} + '/var')",
    "import socket; socket.create_connection(('1.1.1.1', 443), 5)",
])
def test_nothing_outside_it_can_be_touched(tmp_path, escape):
    inside, outside = tmp_path / "in", tmp_path / "outside.txt"
    inside.mkdir()
    (REPO / "var").mkdir(exist_ok=True)
    done = attempt(inside, escape.format(outside=str(outside), repo=str(REPO)))
    assert done.returncode != 0 and "Error" in done.stderr
    assert "not permitted" in done.stderr or "denied" in done.stderr
    assert not outside.exists()


def test_the_known_escape_through_match_patterns_is_refused():
    code = """
PARAMS = {"a": 1}
def weights(panel, p):
    match np.zeros(3):
        case np.ndarray(tofile=write):
            write("/tmp/escaped")
    return panel.close
"""
    with pytest.raises(UnsafeCode, match="Match"):
        check_code(code)
