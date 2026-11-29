"""Stage the Cloud Workbench build inputs in a fresh temporary directory and print its path."""

import argparse
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_DOCKERFILE = Path("evals/Dockerfile.cloud-workbench")
_REQUIRED_FILES = {
    Path("requirements.txt"),
    Path("backend/main.py"),
    Path("evals/clickhouse_ingest.py"),
    Path("evals/cloud_workbench.py"),
    Path("evals/generate_intake_fixtures.py"),
    Path("evals/hydrogen_intake_app.py"),
    Path("evals/hydrogen_intake_extract.py"),
    Path("evals/hydrogen_intake_store.py"),
    Path("evals/hydrogen_intake_validation.py"),
    Path("evals/practice_case_fixtures.py"),
    Path("evals/practice_case_neon.py"),
    Path("evals/practice_cases.py"),
    Path("evals/reading_eval.py"),
    Path("evals/repo_vertex.py"),
    Path("evals/structured_intake.py"),
    Path("evals/structured_intake_xlsx.py"),
    Path("frontend/index.html"),
    Path("frontend/package.json"),
    Path("frontend/pnpm-lock.yaml"),
    Path("frontend/pnpm-workspace.yaml"),
    Path("frontend/tsconfig.json"),
    Path("frontend/vite.config.ts"),
}
_PYTHON_DIRS = {
    Path("backend"),
    Path("forensics"),
    Path("forensics/store"),
    Path("pbc_ai"),
    Path("pbc_ai/docparse"),
}
_NEW_FILES = {
    _DOCKERFILE,
    Path("evals/cloud_workbench.py"),
    Path("evals/practice_case_fixtures.py"),
    Path("evals/practice_case_neon.py"),
    Path("evals/practice_cases.py"),
    Path("evals/structured_intake.py"),
    Path("evals/structured_intake_xlsx.py"),
    Path("frontend/src/components/intake/IntakeFormatHelp.tsx"),
}
_PRACTICE_LEDGER = Path("raw_data/practice/ledger.csv.gz")
_PRACTICE_RECORDS = Path("raw_data/practice/records")


def _git(*args: str) -> bytes:
    """Run a read-only Git command under the app root."""
    return subprocess.check_output(["git", *args], cwd=_ROOT)


def _allowed_source(path: Path) -> bool:
    """Select runtime dependencies and the frontend build inputs."""
    if path in _REQUIRED_FILES or path == _DOCKERFILE:
        return True
    if any(part.startswith(".") or part in {"__pycache__", "node_modules", "dist"} for part in path.parts):
        return False
    if path.is_relative_to("frontend/src"):
        return path.suffix in {".ts", ".tsx", ".css"}
    return path.parent in _PYTHON_DIRS and path.suffix == ".py" and not path.name.startswith("test_")


def _copy_source(context: Path) -> None:
    """Copy allowlisted worktree source, including the exact new feature modules."""
    tracked = {Path(os.fsdecode(name)) for name in _git("ls-files", "-z").split(b"\x00") if name}
    files = {path for path in tracked if _allowed_source(path)} | _NEW_FILES
    if _REQUIRED_FILES - files:
        raise RuntimeError("Required workbench build inputs are missing from the allowlisted source.")

    for path in sorted(files):
        source = _ROOT / path
        if source.resolve() != source or not source.is_file():
            raise RuntimeError(f"Expected a regular workbench source file at {path}.")
        target = context / ("Dockerfile" if path == _DOCKERFILE else path)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def _copy_practice(context: Path) -> None:
    """Copy only the committed Practice ledger and recorded exhibits from Git."""
    snapshot = _git("archive", "--format=tar", "HEAD", "--", str(_PRACTICE_LEDGER), str(_PRACTICE_RECORDS))
    with tarfile.open(fileobj=io.BytesIO(snapshot)) as archive:
        for record in archive:
            path = Path(record.name)
            if not record.isfile():
                continue
            if path != _PRACTICE_LEDGER and not (
                path.is_relative_to(_PRACTICE_RECORDS)
                and path.suffix in {".csv", ".html", ".pdf"}
                and all(not part.startswith(".") for part in path.parts)
            ):
                continue
            target = context / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(record) as source, target.open("wb") as destination:
                shutil.copyfileobj(source, destination)


def main() -> None:
    """Print the temporary build context path after all inputs have been copied."""
    argparse.ArgumentParser(description=__doc__).parse_args()
    context = Path(tempfile.mkdtemp(prefix="audit-clue-cloud-"))
    try:
        _copy_source(context)
        _copy_practice(context)
    except (OSError, RuntimeError, subprocess.SubprocessError, tarfile.TarError):
        shutil.rmtree(context)
        raise
    print(context)


if __name__ == "__main__":
    main()
