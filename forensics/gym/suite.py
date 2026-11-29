"""Pin the judge's case matrix and atomically share generated fixtures between runs."""

from __future__ import annotations

import fcntl
import hashlib
import os
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from forensics.gym.config import PROJECT_ROOT, SUITE_CACHE, SUITE_GENERATORS


@contextmanager
def file_lock(path: Path, *, blocking=True):
    """Hold an OS-managed lock that is released on process exit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def case_matrix(set_name: str):
    """Return the ordered fixed generator/seed pairs."""
    return [(generator, seed) for generator, seeds in SUITE_GENERATORS[set_name].items()
            for seed in seeds]


def _fixture_version(generator: str) -> str:
    """Cache fixtures by generator code so newly shipped rendering gets fresh cases."""
    gym = PROJECT_ROOT / "forensics/gym"
    if generator == "core":
        files = [gym / name for name in ("generate_case.py", "company_synth.py", "schemes.py", "config.py")]
    else:
        files = sorted((gym / "generators" / generator).glob("*.py"))
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def case_path(generator: str, seed: int, cache: Path = SUITE_CACHE) -> Path:
    """Generate an offline case once per fixture version and reuse the complete result."""
    key = f"{generator}-{seed}-{_fixture_version(generator)}"
    destination = cache / "cases" / key
    with file_lock(cache / "locks" / f"{key}.lock"):
        if destination.is_dir():
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent, prefix=f".{key}-") as temporary:
            stage = Path(temporary) / "case"
            if generator == "core":
                from forensics.gym.generate_case import generate_case
                generate_case(seed=seed, out_dir=stage)
            else:
                module = import_module(f"forensics.gym.generators.{generator}.generate")
                if generator == "adversary":
                    module.generate(seed, stage)
                else:
                    kwargs = {"practice_dir": PROJECT_ROOT / "raw_data/practice"} if generator == "inject" else {}
                    module.generate_case(seed=seed, out_dir=stage, **kwargs)
            stage.rename(destination)
    return destination


def label_key(label: str) -> str:
    """Represent an arbitrary label without using it as a path."""
    return hashlib.sha256(label.strip().casefold().encode()).hexdigest()


def reserve_holdout(label: str, cache: Path | None = None):
    """Burn a label before evaluation, including if a process crashes mid-run."""
    if cache is None:
        from forensics.gym.git_worktree import git
        common = git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
        cache = Path(common) / "audit-clue-gym"
    directory = cache / "holdout-labels"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(directory / label_key(label), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError("Hold-out has already been attempted for this label.") from None
    os.close(fd)
