"""Assemble a private Practice replay from the ledger, cached PBC and reviewed truth."""

from __future__ import annotations

import argparse
import csv
import errno
import gzip
import json
import os
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from forensics.gym.case_loader import read_json
from forensics.gym.config import PRACTICE_PORTABILITY_FIXTURE, RAW_DATA_DIR

ENTRY = re.compile(r"GJ-\d{4}-\d{7}")
DOCUMENT_ID = re.compile(r"doc-[a-zA-Z0-9_-]+")
REMOTE_REPO = re.compile(r"[a-zA-Z0-9_][\w@.-]*:(?:~/|/)[\w./-]+")


def build_truth(reviewed, accusations, ledger_entries, *, counts=(6, 8)):
    """Validate source-backed classifications against organizer names and IDs only."""
    standing = {
        (row["name"].strip().casefold(), str(row["employee_id"]), row["correct"])
        for row in accusations
    }
    truth = {"generator": "practice", "seed": 0, "culprits": [], "lookalikes": []}
    identities = set()
    for row in reviewed:
        kind = row["kind"]
        if kind not in {"culprit", "lookalike"}:
            raise ValueError("Invalid reviewed Practice classification")
        identity = (row["person"].strip().casefold(), str(row["employee_id"]), kind == "culprit")
        if identity in identities:
            raise ValueError("Duplicate reviewed Practice identity")
        identities.add(identity)
        entries = sorted(set(row["entry_numbers"]))
        if not entries or not set(entries) <= ledger_entries:
            raise ValueError("Reviewed Practice evidence references unknown or empty entries")
        if not row["family"] or not row["document_types"] or not row["summary"]:
            raise ValueError("Reviewed Practice evidence is incomplete")
        family, types, group = (
            ("scheme_family", "proving_document_types", "culprits") if kind == "culprit"
            else ("lookalike_family", "clearing_document_types", "lookalikes")
        )
        truth[group].append({
            "person": row["person"], "employee_id": identity[1], family: row["family"],
            "entry_numbers": entries, types: list(dict.fromkeys(row["document_types"])),
            "summary": row["summary"],
        })
    if (identities != standing or len(standing) != len(accusations)
            or (len(truth["culprits"]), len(truth["lookalikes"])) != counts):
        raise ValueError("Reviewed Practice classifications differ from organizer standings")
    return truth


def document_entry(meta, entries):
    """Resolve explicit scope or a filename ending in the entry's full or short ID."""
    primary = meta.get("transaction_id")
    if primary in entries:
        return primary
    scope = set(meta["transaction_ids"]) & entries
    if len(scope) == 1:
        return next(iter(scope))
    stem = Path(meta["filename"]).stem
    full = [entry for entry in scope if stem.endswith(entry)]
    suffix = re.search(r"(?:-|_entry_)(\d+)$", stem)
    short = [entry for entry in scope if suffix and int(suffix[1]) == int(entry.rsplit("-", 1)[1])]
    matches = full or short
    return matches[0] if len(matches) == 1 else None


def cached_documents(cache, ledger_entries):
    """Recover bundles from document scope, splitting combined responses at entry histories."""
    records = sorted((cache / "entries").glob("*.json"))
    entries = {path.stem for path in records}
    if not entries or not all(ENTRY.fullmatch(entry) for entry in entries) or not entries <= ledger_entries:
        raise ValueError("Cache entries must be Practice ledger entry IDs")
    bundles = {entry: {} for entry in sorted(entries)}
    metadata = {}
    missing = set()
    for record in records:
        group = []
        for descriptor in read_json(record)["documents"]:
            doc_id = descriptor["document_id"]
            if not DOCUMENT_ID.fullmatch(doc_id):
                raise ValueError("Invalid cached document ID")
            if doc_id not in metadata:
                path = cache / "documents" / f"{doc_id}.meta.json"
                metadata[doc_id] = read_json(path)
            stored = metadata[doc_id]
            scope = descriptor.get("transaction_ids") or stored["transaction_ids"]
            primary = descriptor.get("transaction_id") or stored.get("transaction_id")
            meta = {**stored, "transaction_ids": scope,
                    "transaction_id": primary if primary in scope else None}
            filename = meta["filename"]
            if Path(filename).name != filename or filename in {"", ".", ".."}:
                raise ValueError("Invalid cached document filename")
            group.append((doc_id, meta, document_entry(meta, entries)))
            if filename.startswith("entry_change_history-"):
                assign_documents(cache, group, bundles, missing)
                group = []
        assign_documents(cache, group, bundles, missing)
    if any(not docs for docs in bundles.values()):
        raise ValueError("At least one cached Practice entry has no document payloads")
    return bundles, len(missing)


def assign_documents(cache, group, bundles, missing):
    """Use an entry history anchor for otherwise jointly scoped documents in its bundle."""
    owners = {entry for _, _, entry in group if entry}
    for doc_id, meta, entry in group:
        if entry is None and len(owners) == 1:
            entry = next(iter(owners))
        if entry is None or entry not in meta["transaction_ids"]:
            raise ValueError("Cached Practice document has ambiguous entry scope")
        path = cache / "documents" / f"{doc_id}.bin"
        if not path.is_file():
            missing.add(doc_id)
            continue
        name = meta["filename"]
        spec = {
            "filename": name, "mime_type": meta.get("mime_type") or meta["content_type"],
            "document_type": name.partition("-")[0],
        }
        prior = bundles[entry].get(name)
        if prior and prior[1] != path and prior[1].read_bytes() != path.read_bytes():
            raise ValueError("Conflicting original filenames within a Practice entry")
        bundles[entry].setdefault(name, (spec, path))


def install_file(source, destination):
    """Hard-link read-only inputs when possible and atomically copy across filesystems."""
    if destination.exists() and os.path.samefile(source, destination):
        return
    with TemporaryDirectory(dir=destination.parent) as stage:
        temporary = Path(stage) / destination.name
        try:
            os.link(source, temporary)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            if destination.is_file() and source.read_bytes() == destination.read_bytes():
                return
            shutil.copy2(source, temporary)
        temporary.replace(destination)


def write_json(path, value):
    """Atomically update deterministic JSON only if its contents changed."""
    data = json.dumps(value, indent=2) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == data:
        return
    with TemporaryDirectory(dir=path.parent) as stage:
        temporary = Path(stage) / path.name
        temporary.write_text(data, encoding="utf-8")
        temporary.replace(path)


def build_fixture(practice, cache, reviewed, accusations, output, *, counts=(6, 8)):
    """Validate all private inputs, then build the loader's ledger and evidence layout."""
    if any(output.resolve().is_relative_to(path.resolve()) for path in (practice, cache)):
        raise ValueError("Practice fixture output must be outside the raw inputs")
    ledger = practice / "ledger.csv.gz"
    records = practice / "records"
    if not (records / "index.csv").is_file():
        raise ValueError("Practice records index is missing")
    with gzip.open(ledger, "rt", encoding="utf-8", newline="") as stream:
        rows = csv.DictReader(stream)
        years = Counter()
        entries = set()
        companies = set()
        for row in rows:
            entries.add(row["Entry number"])
            companies.add(row["Company"])
            years[row["Posting date"][-4:]] += 1
    if len(companies) != 1:
        raise ValueError("Practice ledger must have one company")
    truth = build_truth(reviewed, accusations, entries, counts=counts)
    bundles, missing = cached_documents(cache, entries)
    output.mkdir(parents=True, mode=0o700, exist_ok=True)
    install_file(ledger, output / ledger.name)
    for source in sorted(records.rglob("*")):
        if source.is_file():
            destination = output / "records" / source.relative_to(records)
            destination.parent.mkdir(parents=True, exist_ok=True)
            install_file(source, destination)
    manifest = {}
    for entry, docs in bundles.items():
        directory = output / "documents" / entry
        directory.mkdir(parents=True, exist_ok=True)
        manifest[entry] = []
        for filename, (spec, source) in docs.items():
            install_file(source, directory / filename)
            manifest[entry].append(spec)
    write_json(output / "truth.json", truth)
    write_json(output / "case.json", {
        "generator": "practice", "seed": 0, "company": next(iter(companies)),
        "fiscal_year": int(years.most_common(1)[0][0]), "ledger_lines": sum(years.values()),
        "planted_culprits": counts[0], "planted_lookalikes": counts[1],
    })
    write_json(output / "documents" / "manifest.json", manifest)
    return len(entries), len(manifest), sum(map(len, manifest.values())), missing


def sync_fixture(output, cache, destination):
    """Sync the original PBC cache and a self-contained fixture into the remote checkout."""
    if not REMOTE_REPO.fullmatch(destination) or ".." in destination.split("/"):
        raise ValueError("Expected a destination such as mini-remote:~/_mycode/hackathon")
    host, remote = destination.rstrip("/").split(":", 1)
    raw = remote + "/app/audit-clue/raw_data"
    cache_dir = raw + "/pbc_cache/practice"
    fixture_dir = raw + "/gym/judge-v1/practice-portability"
    subprocess.run(["ssh", host, f"umask 077; mkdir -p {cache_dir} {fixture_dir}"], check=True)
    subprocess.run([
        "rsync", "-a", "--ignore-existing", str(cache / "entries"), str(cache / "documents"),
        f"{host}:{cache_dir}/",
    ], check=True)
    subprocess.run(["rsync", "-a", "--delay-updates", str(output) + "/", f"{host}:{fixture_dir}/"], check=True)


def main():
    """Build from private snapshots of reviewed evidence and organizer standings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--practice-dir", type=Path, default=RAW_DATA_DIR / "practice")
    parser.add_argument("--cache-dir", type=Path, default=RAW_DATA_DIR / "pbc_cache" / "practice")
    parser.add_argument("--reviewed", required=True, type=Path)
    parser.add_argument("--accusations", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=PRACTICE_PORTABILITY_FIXTURE)
    parser.add_argument("--sync-to")
    args = parser.parse_args()
    entries, cached, docs, missing = build_fixture(
        args.practice_dir, args.cache_dir, read_json(args.reviewed), read_json(args.accusations), args.out,
    )
    print(f"{args.out.resolve()} ({entries} ledger entries, {cached} cached bundles, {docs} documents, "
          f"{missing} missing payloads, 6 culprits, 8 look-alikes)", flush=True)
    if args.sync_to:
        sync_fixture(args.out, args.cache_dir, args.sync_to)


if __name__ == "__main__":
    main()
