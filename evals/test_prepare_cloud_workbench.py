"""Tests for staging released Final files into the Cloud Workbench build context.

Overview:
    `_copy_final_release` must reproduce the backend's `raw_data/final/` layout and refuse any
    release entry whose ID, sha256 or path does not check out.
"""

import hashlib
import json
from pathlib import Path

import pytest

from evals.prepare_cloud_workbench import _copy_final_release, _copy_final_scan, _copy_held_cache


def _release(tmp_path: Path, files: dict[str, bytes], tamper: dict | None = None) -> Path:
    """Write a release folder (manifest + `<id>/original`) and return its path."""
    root = tmp_path / "release"
    entries = []
    for path, data in files.items():
        record_id = hashlib.sha256(path.encode()).hexdigest()[:24]
        (root / record_id).mkdir(parents=True)
        (root / record_id / "original").write_bytes(data)
        entries.append({"id": record_id, "path": path, "sha256": hashlib.sha256(data).hexdigest()})
    if tamper:
        entries[0].update(tamper)
    (root / "manifest.json").write_text(json.dumps({"files": entries}))
    return root


def test_stages_ledger_and_records_in_backend_layout(tmp_path: Path) -> None:
    """The ledger goes to raw_data/final/ and records under raw_data/final/records/."""
    source = _release(tmp_path, {"ledger.csv.gz": b"gz", "access_rights/all.csv": b"Role\n"})
    context = tmp_path / "ctx"
    assert _copy_final_release(context, source) == 2
    assert (context / "raw_data/final/ledger.csv.gz").read_bytes() == b"gz"
    assert (context / "raw_data/final/records/access_rights/all.csv").read_bytes() == b"Role\n"


@pytest.mark.parametrize(
    "tamper",
    [
        {"sha256": "0" * 64},
        {"id": "0" * 24},
        {"path": "../escape.csv"},
        {"path": ".hidden/x.csv"},
        {"path": "records/run.sh"},
    ],
)
def test_refuses_tampered_entries(tmp_path: Path, tamper: dict) -> None:
    """A wrong hash, ID, traversal, dotfile or disallowed suffix stops staging."""
    source = _release(tmp_path, {"access_rights/all.csv": b"Role\n"}, tamper)
    with pytest.raises(RuntimeError):
        _copy_final_release(tmp_path / "ctx", source)


def test_final_pbc_cache_stages_only_allowlisted_files(tmp_path: Path) -> None:
    """Only entries/documents/readings/rendered files reach raw_data/pbc_cache/final/."""
    source = tmp_path / "final"
    for rel, data in {
        "entries/GJ-2095-0000001.json": b"{}",
        "documents/doc-1.meta.json": b"{}",
        "documents/doc-1.bin": b"x",
        "readings/abc.json": b"{}",
        "rendered/doc-1.p1.png": b"p",
        "verdicts/v.json": b"{}",
        "gemini_counter.json": b"{}",
        "entries/.hidden.json": b"{}",
    }.items():
        (source / rel).parent.mkdir(parents=True, exist_ok=True)
        (source / rel).write_bytes(data)
    (source / "readings/link.json").symlink_to(source / "readings/abc.json")
    context = tmp_path / "ctx"
    assert _copy_held_cache(context, source, "final", required=True) == 1
    staged = sorted(p.relative_to(context).as_posix() for p in context.rglob("*") if p.is_file())
    assert staged == [
        "raw_data/pbc_cache/final/documents/doc-1.bin",
        "raw_data/pbc_cache/final/documents/doc-1.meta.json",
        "raw_data/pbc_cache/final/entries/GJ-2095-0000001.json",
        "raw_data/pbc_cache/final/readings/abc.json",
        "raw_data/pbc_cache/final/rendered/doc-1.p1.png",
    ]
    with pytest.raises(RuntimeError):
        _copy_held_cache(tmp_path / "ctx2", tmp_path / "ctx", "final", required=True)


def test_stages_precomputed_final_leads(tmp_path: Path) -> None:
    """The leads file and its profile land in raw_data/scan/; a wrong name is refused."""
    leads = tmp_path / "final_leads.json"
    leads.write_text(json.dumps({"leads": [{"id": 1}]}))
    (tmp_path / "final_data_profile.json").write_text("{}")
    assert _copy_final_scan(tmp_path / "ctx", leads) == 2
    assert (tmp_path / "ctx/raw_data/scan/final_leads.json").is_file()
    wrong = tmp_path / "other.json"
    wrong.write_text("{}")
    with pytest.raises(RuntimeError):
        _copy_final_scan(tmp_path / "ctx2", wrong)
