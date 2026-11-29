"""Verify recovery of a complete private packet from non-default paths."""
from pbc_ai.final_recovery import mirror, restore


def test_custom_paths_restore_exact_packet(tmp_path):
    """Restore state, pending receipts, evidence bytes and the export verbatim."""
    sources = {}
    for source, names in {"run": ["scan_leads.json", "plan.json", "investigation_state.json", "submissions.json"],
                          "cache": ["documents/proof.bin"], "packet": ["export.zip"]}.items():
        sources[source] = tmp_path / source
        for name in names:
            path = sources[source] / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
    (sources["run"] / "verdicts").mkdir()
    target = tmp_path / "backup"
    mirror(*sources.values(), target)
    restored = tmp_path / "restored"
    restore(target, restored)
    assert restored.stat().st_mode & 0o777 == 0o700
    assert (restored / "final_runs" / "final" / "verdicts").is_dir()
    for source, prefix in zip(sources.values(), ["final_runs/final", "pbc_cache/final", "demo-export"]):
        for file in source.rglob("*"):
            if file.is_file():
                assert (restored / prefix / file.relative_to(source)).read_bytes() == file.read_bytes()
