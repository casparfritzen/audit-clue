"""Exercise blind runner bookkeeping without opening a case or calling Gemini."""

import pytest

from forensics.gym import run_blind

def test_blind_guard_preserves_only_totals(tmp_path):
    """Persist one-shot labels and discard all extra grader fields."""
    attempt, count = run_blind.reserve(tmp_path, tmp_path / "case", "First run")
    assert count == 1 and attempt.is_file()
    with pytest.raises(ValueError, match="already been used"):
        run_blind.reserve(tmp_path, tmp_path / "case", " first RUN ")
    assert run_blind.reserve(tmp_path, tmp_path / "case", "second")[1] == 2
    assert run_blind.grader_totals(
        '{"totals":{"found":2,"wrong":1,"units":9,"private":"names"}}', 9,
    ) == {"found": 2, "wrong": 1, "units": 9}
    assert run_blind.grader_totals("Culprits found: 2 / 20\nWrong accusations: 1\nUnits: 9", 9)["found"] == 2
    with pytest.raises(RuntimeError, match="metering"):
        run_blind.grader_totals('{"found":2,"wrong":1,"units":8}', 9)


def test_blind_cli_uses_temporary_state_and_totals_receipt(tmp_path, monkeypatch, capsys):
    """Exercise CLI orchestration, label rejection and cleanup without a real blind case."""
    import json
    from contextlib import contextmanager
    from types import SimpleNamespace

    case = tmp_path / "hackathon_blind_case_2"
    case.mkdir()
    for name in ("serve.py", "grade.py"):
        (case / name).touch()
    common = tmp_path / "common"
    working = []

    @contextmanager
    def fake_server(path, journal):
        """Provide an isolated staged server without binding a port."""
        assert path == case
        journal.write_text("internal detail", encoding="utf-8")
        yield

    def fake_driver(work, cap):
        """Record the private temporary directory for cleanup inspection."""
        assert cap == 45
        working.append(work)

    monkeypatch.setattr(run_blind, "serve", fake_server)
    monkeypatch.setattr(run_blind, "run_driver", fake_driver)
    monkeypatch.setattr(run_blind, "usage", lambda: 7)
    monkeypatch.setattr(run_blind, "grade", lambda *args: {"found": 2, "wrong": 1, "units": 7})
    monkeypatch.setattr(run_blind, "git", lambda *args: SimpleNamespace(stdout=str(common)))
    monkeypatch.setattr(run_blind.sys, "argv", [
        "run_blind", "--case", str(case), "--label", "Promotion", "--no-publish",
    ])
    assert run_blind.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {"label": "Promotion", "case_number": 2, "run_count": 1, "cap": 45,
                      "found": 2, "wrong": 1, "units": 7, "status": "graded"}
    assert not working[0].exists()
    saved = next(common.rglob("*.json"))
    assert json.loads(saved.read_text()) == report
    with pytest.raises(SystemExit) as exc:
        run_blind.main()
    assert exc.value.code == 2


def test_blind_driver_provides_required_investigation_arguments(tmp_path, monkeypatch):
    """Use the runbook's lead limit without changing the requested document cap."""
    from types import SimpleNamespace

    commands = []

    def record(command, **kwargs):
        """Capture the command without calling the rehearsal API."""
        commands.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(run_blind.subprocess, "run", record)
    monkeypatch.setattr(run_blind, "approve_safe", lambda _: 0)

    run_blind.run_driver(tmp_path, 45)

    investigation = next(command for command in commands if "investigate" in command)
    assert investigation[investigation.index("investigate") + 1:] == [
        "--budget", "45", "--top", "55",
    ]


def test_blind_runner_supports_inline_totals_custom_port_and_private_diagnostics(tmp_path, monkeypatch, capsys):
    """Parse single-line totals, keep loopback port overrides strict, and suppress raw stage diagnostics."""
    from types import SimpleNamespace
    from pbc_ai import rehearsal_adapter

    assert run_blind.grader_totals("found=3 wrong=0 units=41", 41) == {"found": 3, "wrong": 0, "units": 41}
    assert run_blind.grader_totals("Found: 4 / 20 | Wrong: 1 | Units: 45", 45) == {
        "found": 4, "wrong": 1, "units": 45,
    }
    assert run_blind.grader_totals("team-2bcd3e14dc: found 0/20  wrong 0  units 45", 45) == {
        "found": 0, "wrong": 0, "units": 45,
    }

    monkeypatch.setenv("AUDIT_CLUE_REHEARSAL_PORT", "8744")
    monkeypatch.setenv("AUDIT_CLUE_REHEARSAL_TOKEN", "team-tok")
    assert rehearsal_adapter.rehearsal_origin() == "http://127.0.0.1:8744"
    assert rehearsal_adapter.rehearsal_token() == "team-tok"
    client = rehearsal_adapter.RehearsalClient(base_url="http://127.0.0.1:8744")
    assert client._build_url("/api/final/usage") == "http://127.0.0.1:8744/api/final/usage"
    with pytest.raises(ValueError, match="loopback rehearsal API"):
        client._build_url("https://audit-clue.exe.xyz/api/final/usage")

    seen_env = []

    def fail_scan(command, **kwargs):
        seen_env.append(kwargs["env"])
        if "scan" in command:
            return SimpleNamespace(returncode=1, stderr="Traceback...\nValueError: bad date\n")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(run_blind.subprocess, "run", fail_scan)
    monkeypatch.setenv("AUDIT_CLUE_ENV_PATH", str(tmp_path / "custom.env"))
    with pytest.raises(RuntimeError, match="failed during scan"):
        run_blind.run_driver(tmp_path, 45, port=8742, token="tok-2")

    err = capsys.readouterr().err
    assert "ValueError: bad date" not in err
    assert seen_env[0]["ALLOW_SUBMIT_ACCUSATION"] == "true"
    assert seen_env[0]["AUDIT_CLUE_ENV_PATH"] == str(tmp_path / "custom.env")
    assert seen_env[0]["AUDIT_CLUE_REHEARSAL_PORT"] == "8742"
    assert seen_env[0]["AUDIT_CLUE_REHEARSAL_TOKEN"] == "tok-2"
