"""Git: which code is running, and publishing new idea folders to GitHub."""

import subprocess
import tempfile
import time
from pathlib import Path

from gauntlet.config import REPO, scrub

STALE_LOCK_SECONDS = 600
_running: str | None = None


class GitError(RuntimeError):
    pass


def git(*arguments: str, folder: Path = REPO) -> str:
    done = subprocess.run(["git", *arguments], cwd=folder, capture_output=True, text=True, timeout=300)
    if done.returncode:
        raise GitError(scrub(f"git {arguments[0]}: {done.stderr.strip()[:300]}"))
    return done.stdout.strip()


def code_on_disk() -> str:
    return git("rev-parse", "HEAD:gauntlet", "HEAD:config").replace("\n", " ")


def running_code() -> str:
    """The version of the code this process loaded, looked up when it starts."""
    global _running
    if _running is None:
        try:
            _running = code_on_disk()
        except (OSError, GitError, subprocess.TimeoutExpired):
            return "unknown"
    return _running


def publish_ideas() -> None:
    """Commit new idea folders and push them, including any that an earlier push left behind.

    If GitHub has newer code, the commits are placed on top of it in a separate copy. The folder the
    machine runs from never changes its own code; that is what deploy/install.sh is for.
    """
    if git("rev-parse", "--abbrev-ref", "HEAD") != "main" or git("diff", "--name-only", "--diff-filter=U"):
        raise GitError("this folder is in the middle of a merge or rebase; finish or abort it by hand")
    lock = Path(git("rev-parse", "--absolute-git-dir")) / "index.lock"
    if lock.exists() and time.time() - lock.stat().st_mtime > STALE_LOCK_SECONDS:
        lock.unlink()  # left behind by a crash
    if git("status", "--porcelain", "strategies"):
        git("add", "strategies")
        git("commit", "-q", "-m", "Add this week's tested ideas", "--", "strategies")
    git("fetch", "-q", "origin")
    new = [line[2:] for line in git("cherry", "origin/main", "HEAD").splitlines() if line.startswith("+")]
    skipped = [c[:7] for c in new if not only_ideas(c)]
    new = [c for c in new if only_ideas(c)]
    if new:
        skipped += push_on_top(new)
    if skipped:
        raise GitError(f"not published, look at them by hand: {', '.join(skipped)}")


def only_ideas(commit: str) -> bool:
    files = git("show", "--name-only", "--format=", commit).splitlines()
    return all(f.startswith("strategies/") for f in files)


def push_on_top(commits: list[str]) -> list[str]:
    """Put commits on top of GitHub's version. Returns those that conflict with it."""
    conflicts = []
    with tempfile.TemporaryDirectory() as parent:
        copy = Path(parent) / "copy"
        git("worktree", "add", "-q", "--detach", str(copy), "origin/main")
        try:
            for commit in commits:
                try:
                    git("cherry-pick", "--ff", commit, folder=copy)
                except GitError:
                    if git("status", "--porcelain", folder=copy):  # otherwise GitHub already has all of it
                        conflicts.append(commit[:7])
                    git("cherry-pick", "--skip", folder=copy)
            git("push", "-q", "origin", "HEAD:main", folder=copy)
        finally:
            git("worktree", "remove", "--force", str(copy))
    git("fetch", "-q", "origin")
    return conflicts
