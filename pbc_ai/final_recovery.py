"""Mirror the Final runner's private recovery materials and restore them offline."""
import argparse
import os
from pathlib import Path
import tempfile
import time
from zipfile import ZipFile


def inventory(roots):
    """Capture files, empty directories and their versions for snapshot verification."""
    items = {}
    for prefix, root in roots.items():
        if not root.is_dir():
            raise ValueError(f"Missing source directory: {root}")
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Symlink in recovery source: {path}")
            if path.is_dir() or (path.is_file() and not path.name.endswith(".tmp")):
                if path.name.startswith(".env") or ".git" in path.parts:
                    raise ValueError("Recovery sources must contain only run materials")
                stat = path.stat()
                items[prefix / path.relative_to(root)] = (path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    return items


def mirror(state, cache, packet, destination):
    """Publish a verified snapshot atomically and retain the last good copy on failure."""
    roots = {Path("final_runs/final"): state, Path("pbc_cache/final"): cache, Path("demo-export"): packet}
    if any(destination.resolve().is_relative_to(root.resolve()) for root in roots.values()):
        raise ValueError("Mirror must be outside the source trees")
    for name in ("scan_leads.json", "plan.json"):
        if not (state / name).is_file():
            raise ValueError(f"Missing {name}")
    destination.mkdir(parents=True, exist_ok=True)
    items = inventory(roots)
    with tempfile.TemporaryDirectory(dir=destination) as temporary:
        staged = Path(temporary) / "final.zip"
        staged.touch(mode=0o600)
        with ZipFile(staged, "w") as archive:
            for prefix in roots:
                archive.mkdir(str(prefix))
            for name, (path, *_) in items.items():
                archive.write(path, name)
        with staged.open("rb") as handle:
            os.fsync(handle.fileno())
        with ZipFile(staged) as archive:
            if archive.testzip() or inventory(roots) != items:
                raise RuntimeError("Snapshot changed or failed verification; retry mirror")
        os.replace(staged, destination / "final.zip")
    return len(items)


def restore(source, destination):
    """Verify and extract to a fresh raw-data root before exposing it to the runner."""
    if destination.exists():
        raise ValueError("Restore requires a new destination")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        root = Path(staging) / "raw_data"
        root.mkdir(mode=0o700)
        with ZipFile(source / "final.zip") as archive:
            for name in archive.namelist():
                if Path(name).is_absolute() or ".." in Path(name).parts:
                    raise ValueError("Unsafe archive member")
            for required in ("final_runs/final/scan_leads.json", "final_runs/final/plan.json",
                             "pbc_cache/final/", "demo-export/"):
                archive.getinfo(required)
            archive.extractall(root)  # ZipFile checks each member's CRC while extracting.
        root.rename(destination)
    return len(archive.namelist())


def main():
    """Run a one-shot mirror, continuous mirror or offline restore."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["mirror", "restore"])
    parser.add_argument("--state", type=Path, default=Path("raw_data/final_runs/final"))
    parser.add_argument("--cache", type=Path, default=Path("raw_data/pbc_cache/final"))
    parser.add_argument("--packet", type=Path, default=Path("raw_data/demo-export"))
    parser.add_argument("--mirror-dir", type=Path, default=Path("../final-recovery"))
    parser.add_argument("--restore-to", type=Path)
    parser.add_argument("--watch", type=int, metavar="SECONDS")
    args = parser.parse_args()
    if args.action == "restore" and (not args.restore_to or args.watch):
        parser.error("restore requires --restore-to and cannot watch")
    if args.watch is not None and args.watch < 1:
        parser.error("watch interval must be positive")
    while True:
        start = time.monotonic()
        try:
            if args.action == "mirror":
                count = mirror(args.state, args.cache, args.packet, args.mirror_dir)
            else:
                count = restore(args.mirror_dir, args.restore_to)
            print(f"{args.action}: {count} items in {time.monotonic()-start:.3f}s", flush=True)
        except (FileNotFoundError, RuntimeError) as exc:
            if not args.watch:
                raise
            print(f"Mirror incomplete: {exc}", flush=True)
        if not args.watch:
            break
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
