"""Fail if a tracked file looks like it holds a secret or a personal detail.

Runs before every push (see deploy/install_hooks.sh) and in the automatic checks on GitHub.
"""

import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY",
    "Anthropic key": r"sk-ant-[A-Za-z0-9_-]{10,}",
    "GitHub token": r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}",
    "AWS key": r"AKIA[0-9A-Z]{16}",
    "64-digit hex key": r"\b0x[0-9a-fA-F]{64}\b",
    "wallet address": r"\b0x[0-9a-fA-F]{40}\b",
    "assigned secret": r"(?i)(api_?key|secret|password|token)\s*[=:]\s*['\"][A-Za-z0-9_\-/+]{16,}['\"]",
    "private network address": r"\b(100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])|192\.168|10\.\d+)\.\d+\.\d+\b",
    "home folder": r"/(Users|home)/[a-z]\w+",
    "email address": r"[\w.%+-]+@(?!users\.noreply\.github\.com)[A-Za-z0-9-]+\.(com|net|org|edu|es)\b",
}
HERE = "deploy/scan_secrets.py"


def main() -> int:
    files = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout.split("\n")
    found = 0
    for name in filter(None, files):
        path = Path(name)
        if name == HERE or not path.is_file():
            continue
        text = path.read_text(errors="ignore")
        for label, pattern in PATTERNS.items():
            for match in re.finditer(pattern, text):
                line = text.count("\n", 0, match.start()) + 1
                print(f"{name}:{line}: looks like a {label}")
                found += 1
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
