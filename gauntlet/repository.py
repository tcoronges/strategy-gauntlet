"""Git: which code is running, and publishing new idea folders to GitHub."""

import subprocess
import tempfile
from functools import cache
from pathlib import Path

from gauntlet.config import REPO, scrub


class GitError(RuntimeError):
    pass


def git(*arguments: str, folder: Path = REPO) -> str:
    done = subprocess.run(["git", *arguments], cwd=folder, capture_output=True, text=True, timeout=300)
    if done.returncode:
        raise GitError(scrub(f"git {arguments[0]}: {done.stderr.strip()[:300]}"))
    return done.stdout.strip()


def code_on_disk() -> str:
    return git("rev-parse", "HEAD:gauntlet", "HEAD:config").replace("\n", " ")


@cache
def running_code() -> str:
    """The version of the code this process loaded, looked up once when it starts."""
    try:
        return code_on_disk()
    except (OSError, GitError, subprocess.TimeoutExpired):
        return "unknown"


def publish_ideas() -> None:
    """Commit new idea folders and push them, including any that an earlier push left behind.

    If GitHub has newer code, the commits are placed on top of it in a separate copy. The folder the
    machine runs from never changes its own code; that is what deploy/install.sh is for.
    """
    if git("status", "--porcelain", "strategies"):
        git("add", "strategies")
        git("commit", "-q", "-m", "Add this week's tested ideas", "--", "strategies")
    git("fetch", "-q", "origin")
    new = [line[2:] for line in git("cherry", "origin/main", "HEAD").splitlines() if line.startswith("+")]
    if not new:
        return
    with tempfile.TemporaryDirectory() as parent:
        copy = Path(parent) / "copy"
        git("worktree", "add", "-q", "--detach", str(copy), "origin/main")
        try:
            git("cherry-pick", "--ff", *new, folder=copy)
            git("push", "-q", "origin", "HEAD:main", folder=copy)
        finally:
            git("worktree", "remove", "--force", str(copy))
    git("fetch", "-q", "origin")
