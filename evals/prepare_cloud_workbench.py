"""Stage the Cloud Workbench build inputs in a fresh temporary directory and print its path.

Overview:
    Copies allowlisted source, the committed Practice ledger and records, and the local held
    Practice PBC cache (`raw_data/pbc_cache/practice/`) into a throwaway Docker build context.

Use cases:
    - The hosted backend serves held Practice documents, entry manifests and saved readings
      from the image, so the Workbench shows checks and exhibits with zero Cortea pulls.
    - Only the Practice cache is staged. Final caches, model verdicts, Gemini counters,
      dotfiles and symlinks never enter the image.
    - `--final-release` stages the released Final files (the War-Room release layout:
      `manifest.json` plus `<id>/original`, from a local folder or a `gs://` prefix) as
      `raw_data/final/`, so Evidence re-extract works on released Final records. Every file is
      checked against the manifest sha256 and its `sha256(path)[:24]` ID before it is staged.
    - `--final-pbc-cache` stages a held Final cache (built offline by
      `evals/final_review_cache.py`) as `raw_data/pbc_cache/final/`. Only `entries/`,
      `documents/`, `readings/` and `rendered/` files are copied; verdicts, counters, state,
      dotfiles and symlinks are skipped, exactly like the Practice cache.
"""

import argparse
import hashlib
import json
import io
import os
import shutil
import subprocess
import sys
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
_PRACTICE_CACHE = Path("raw_data/pbc_cache/practice")
# Cache subdirectory -> allowed file suffixes. Anything else (verdicts/, counters, state files) is skipped.
_HELD_CACHE_FILES = {
    "entries": (".json",),
    "documents": (".meta.json", ".bin"),
    "readings": (".json",),
    "rendered": (".png",),
}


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


def _copy_practice_cache(context: Path, source: Path, required: bool) -> int:
    """Copy held Practice entries, documents, readings and rendered pages; return the entry count.

    The target directory is always created so the Dockerfile `COPY` succeeds on an empty cache.
    """
    return _copy_held_cache(context, source, "practice", required)


def _copy_held_cache(context: Path, source: Path, dataset: str, required: bool) -> int:
    """Copy one dataset's held cache (allowlisted subdirs and suffixes only); return the entry count."""
    target_root = context / "raw_data/pbc_cache" / dataset
    target_root.mkdir(parents=True, exist_ok=True)
    if source.name != dataset:
        raise RuntimeError(f"The {dataset} PBC cache folder must be named '{dataset}': {source}")
    if source.is_symlink() or (source.exists() and not source.is_dir()):
        raise RuntimeError(f"{dataset.title()} PBC cache must be a real directory: {source}")
    entries = 0
    for subdir, suffixes in _HELD_CACHE_FILES.items():
        folder = source / subdir
        if folder.is_symlink() or not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            if not path.name.endswith(suffixes):
                continue
            destination = target_root / subdir / path.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
            entries += subdir == "entries"
    if required and entries == 0:
        raise RuntimeError(f"No held {dataset.title()} PBC entries found under {source / 'entries'}.")
    print(f"Staged {entries} held {dataset.title()} PBC entries from {source}.", file=sys.stderr)
    return entries


_FINAL_RELEASE = Path("raw_data/final")
_FINAL_RELEASE_SUFFIXES = (".csv", ".csv.gz", ".html", ".htm", ".pdf", ".png", ".jpg", ".jpeg", ".json", ".eml", ".txt")
_MAX_FINAL_RELEASE_FILES = 2000


def _download_release(uri: str, into: Path) -> Path:
    """Copy a `gs://` release prefix into a local folder with the repo's gcloud and return it."""
    if not uri.startswith("gs://") or any(char in uri for char in "*?[]\r\n"):
        raise RuntimeError("The Final release URI must be a plain gs:// prefix.")
    into.mkdir(parents=True, exist_ok=True)
    subprocess.run(["gcloud", "storage", "cp", "-r", uri.rstrip("/") + "/*", str(into)], check=True)
    return into


def _copy_final_release(context: Path, source: Path) -> int:
    """Stage released Final files from a release folder as `raw_data/final/`; return the file count.

    The ledger lands at `raw_data/final/ledger.csv.gz` and every other file under
    `raw_data/final/records/<path>`, the layout the backend's release index expects.
    """
    target_root = context / _FINAL_RELEASE
    target_root.mkdir(parents=True, exist_ok=True)
    manifest_path = source / "manifest.json"
    if source.is_symlink() or not manifest_path.is_file() or manifest_path.is_symlink():
        raise RuntimeError(f"Final release folder has no manifest.json: {source}")
    files = json.loads(manifest_path.read_text(encoding="utf-8")).get("files")
    if not isinstance(files, list) or not files or len(files) > _MAX_FINAL_RELEASE_FILES:
        raise RuntimeError("Final release manifest must list between 1 and 2000 files.")
    for item in files:
        release_path = str(item.get("path", ""))
        parts = Path(release_path).parts
        if (
            not release_path
            or release_path.startswith("/")
            or "\\" in release_path
            or any(part in {"", ".", ".."} or part.startswith(".") for part in parts)
            or not release_path.endswith(_FINAL_RELEASE_SUFFIXES)
        ):
            raise RuntimeError(f"Unsafe Final release path: {release_path!r}")
        record_id = str(item.get("id", ""))
        if hashlib.sha256(release_path.encode("utf-8")).hexdigest()[:24] != record_id:
            raise RuntimeError(f"Final release ID does not match its path: {release_path}")
        original = source / record_id / "original"
        if original.is_symlink() or not original.is_file():
            raise RuntimeError(f"Final release original is missing: {release_path}")
        data = original.read_bytes()
        if hashlib.sha256(data).hexdigest() != item.get("sha256"):
            raise RuntimeError(f"Final release sha256 mismatch: {release_path}")
        relative = Path("ledger.csv.gz") if release_path == "ledger.csv.gz" else Path("records", *parts)
        destination = target_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    print(f"Staged {len(files)} released Final files from {source}.", file=sys.stderr)
    return len(files)


_SCAN_STAGE = Path("raw_data/scan")
_SCAN_FILES = ("final_leads.json", "final_data_profile.json")


def _copy_final_scan(context: Path, leads_file: Path | None) -> int:
    """Stage the precomputed Final scanner output so the hosted backend never rescans Final.

    The runtime user cannot create ClickHouse databases, so a live Final scan fails. The
    Dockerfile copies `raw_data/scan/` into `raw_data/` and touches the leads file so it is newer
    than the staged ledger. The folder is always created so builds without the flag still work.
    """
    target = context / _SCAN_STAGE
    target.mkdir(parents=True, exist_ok=True)
    if leads_file is None:
        return 0
    if leads_file.name != "final_leads.json" or leads_file.is_symlink() or not leads_file.is_file():
        raise RuntimeError(f"--final-leads must be a real final_leads.json file: {leads_file}")
    payload = json.loads(leads_file.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("leads"), list):
        raise RuntimeError("final_leads.json has no leads list.")
    staged = 0
    for name in _SCAN_FILES:
        source = leads_file.parent / name
        if source.is_file() and not source.is_symlink():
            shutil.copyfile(source, target / name)
            staged += 1
    print(f"Staged {len(payload['leads'])} precomputed Final leads from {leads_file}.", file=sys.stderr)
    return staged


def main() -> None:
    """Print the temporary build context path after all inputs have been copied."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--practice-cache",
        type=Path,
        default=_ROOT / _PRACTICE_CACHE,
        help="Held Practice PBC cache to stage (default: raw_data/pbc_cache/practice).",
    )
    parser.add_argument(
        "--allow-empty-practice-cache",
        action="store_true",
        help="Stage the image even when no held Practice entries are cached.",
    )
    parser.add_argument(
        "--final-release",
        default="",
        help="Released Final files to stage as raw_data/final/: a local release folder or a gs:// prefix "
        "(for example gs://bbh26-warroom-state-4182/workbench-release/final). Omit to stage none.",
    )
    parser.add_argument(
        "--final-pbc-cache",
        type=Path,
        default=None,
        help="Held Final PBC cache folder named 'final' (from evals/final_review_cache.py) to stage as "
        "raw_data/pbc_cache/final/. Omit to stage an empty Final cache.",
    )
    parser.add_argument(
        "--final-leads",
        type=Path,
        default=None,
        help="Precomputed raw_data/final_leads.json (with final_data_profile.json beside it) to stage.",
    )
    args = parser.parse_args()
    context = Path(tempfile.mkdtemp(prefix="audit-clue-cloud-"))
    try:
        _copy_source(context)
        _copy_practice(context)
        _copy_practice_cache(context, args.practice_cache, required=not args.allow_empty_practice_cache)
        if args.final_pbc_cache is None:
            (context / "raw_data/pbc_cache/final").mkdir(parents=True, exist_ok=True)
            print("Staged no held Final PBC cache (no --final-pbc-cache).", file=sys.stderr)
        else:
            _copy_held_cache(context, args.final_pbc_cache, "final", required=True)
        _copy_final_scan(context, args.final_leads)
        if not args.final_release:
            (context / _FINAL_RELEASE).mkdir(parents=True, exist_ok=True)
            print("Staged no released Final files (no --final-release).", file=sys.stderr)
        elif args.final_release.startswith("gs://"):
            with tempfile.TemporaryDirectory(prefix="audit-clue-final-release-") as download:
                _copy_final_release(context, _download_release(args.final_release, Path(download)))
        else:
            _copy_final_release(context, Path(args.final_release))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, tarfile.TarError):
        shutil.rmtree(context)
        raise
    print(context)


if __name__ == "__main__":
    main()
