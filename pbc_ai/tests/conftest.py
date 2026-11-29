"""Keep offline tests' Final writer locks independent of live runs and parallel suites."""
import pytest

from pbc_ai import final_writer


@pytest.fixture(autouse=True)
def isolated_writer_lock(tmp_path, monkeypatch):
    """Exercise the actual kernel lock in a test-private directory."""
    monkeypatch.setattr(final_writer, "_LOCK_PATH", tmp_path / "writer.lock")
