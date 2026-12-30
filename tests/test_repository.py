"""Publishing ideas, against a local repository that stands in for GitHub."""

import os
import subprocess
import time

import pytest

from gauntlet import repository
from gauntlet.report import health


def git(folder, *arguments):
    done = subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@localhost",
                           *arguments], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def commit(folder, name, text="x"):
    (folder / name).parent.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", f"Add {name}")


@pytest.fixture
def places(tmp_path, monkeypatch):
    """The remote, the machine's folder, and the laptop's folder."""
    remote, machine, laptop = (tmp_path / n for n in ("remote", "machine", "laptop"))
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(laptop)], check=True, capture_output=True)
    git(laptop, "checkout", "-qB", "main")
    commit(laptop, "gauntlet/a.py")
    commit(laptop, "strategies/first/RULES.md")
    git(laptop, "push", "-q", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(remote), str(machine)], check=True)
    for key, value in (("user.name", "t"), ("user.email", "t@localhost")):
        git(machine, "config", key, value)
    real = repository.git
    monkeypatch.setattr(repository, "git", lambda *a, folder=machine: real(*a, folder=folder))
    return remote, machine, laptop


def files(remote):
    return git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()


def test_new_ideas_go_on_top_of_newer_code_without_changing_the_running_code(places):
    remote, machine, laptop = places
    commit(laptop, "gauntlet/b.py")
    git(laptop, "push", "-q", "origin", "main")
    (machine / "strategies" / "idea").mkdir()
    (machine / "strategies" / "idea" / "RULES.md").write_text("rules")
    repository.publish_ideas()
    assert {"gauntlet/b.py", "strategies/idea/RULES.md"} <= set(files(remote))
    assert not (machine / "gauntlet" / "b.py").exists()
    before = git(remote, "rev-parse", "main")
    repository.publish_ideas()  # nothing new
    assert git(remote, "rev-parse", "main") == before


def test_a_conflict_or_a_code_change_is_reported_and_the_rest_is_published(places):
    remote, machine, laptop = places
    commit(laptop, "strategies/clash/RULES.md", "from the laptop")
    git(laptop, "push", "-q", "origin", "main")
    commit(machine, "strategies/clash/RULES.md", "from the machine")
    commit(machine, "gauntlet/local.py")
    commit(machine, "strategies/fine/RULES.md")
    with pytest.raises(repository.GitError, match="by hand"):
        repository.publish_ideas()
    assert "strategies/fine/RULES.md" in files(remote) and "gauntlet/local.py" not in files(remote)
    assert git(remote, "show", "main:strategies/clash/RULES.md") == "from the laptop"


def test_an_idea_that_github_already_has_is_not_a_conflict(places):
    remote, machine, laptop = places
    commit(laptop, "strategies/same/RULES.md")
    commit(laptop, "strategies/more/RULES.md")
    git(laptop, "push", "-q", "origin", "main")
    commit(machine, "strategies/same/RULES.md")
    commit(machine, "strategies/new/RULES.md")
    repository.publish_ideas()
    assert "strategies/new/RULES.md" in files(remote)


def test_an_old_lock_is_removed_and_a_half_done_rebase_is_refused(places):
    _, machine, _ = places
    lock = machine / ".git" / "index.lock"
    lock.touch()
    os.utime(lock, (time.time() - 3600,) * 2)
    repository.publish_ideas()
    assert not lock.exists()
    git(machine, "checkout", "-q", "--detach")
    with pytest.raises(repository.GitError, match="middle"):
        repository.publish_ideas()


def test_a_failed_lookup_of_the_running_code_is_tried_again(monkeypatch):
    def fail():
        raise repository.GitError("busy")

    monkeypatch.setattr(repository, "_running", None)
    monkeypatch.setattr(repository, "code_on_disk", fail)
    assert repository.running_code() == "unknown"
    monkeypatch.setattr(repository, "code_on_disk", lambda: "abc")
    assert repository.running_code() == "abc"


def test_only_newer_code_on_github_raises_the_alarm(places, monkeypatch):
    _, machine, laptop = places
    monkeypatch.setattr(health, "git", repository.git)
    monkeypatch.setattr(health, "code_on_disk", lambda: "abc")
    assert health.matches_repository().ok
    for name, ok in (("tests/test_a.py", True), ("docs/A.md", True), ("gauntlet/b.py", False)):
        commit(laptop, name)
        git(laptop, "push", "-q", "origin", "main")
        git(machine, "fetch", "-q")
        assert health.matches_repository().ok is ok, name
    git(machine, "pull", "-q")
    assert health.matches_repository().ok
    (machine / "gauntlet" / "a.py").write_text("changed by hand")
    assert not health.matches_repository().ok
