"""Resolve revisions to commits and mount detached Git worktrees for the judge."""

from __future__ import annotations

import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from forensics.gym.config import PROJECT_ROOT


def git(*args, cwd=PROJECT_ROOT, check=True):
    """Run Git without shell expansion and capture its output."""
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True, text=True)


def resolve(ref):
    """Resolve one supplied reference without treating it as a Git option."""
    return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").stdout.strip()


@contextmanager
def checkout(commit):
    """Make a detached worktree and release Git metadata on exit."""
    with TemporaryDirectory(prefix="gym-worktree-") as directory:
        root = Path(directory) / "checkout"
        git("worktree", "add", "--detach", str(root), commit)
        try:
            yield root
        finally:
            git("worktree", "remove", "--force", str(root))
