"""Run a Final rehearsal against one authorized loopback case and retain totals only."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from forensics.gym.config import (
    BLIND_INVESTIGATION_LEADS, BLIND_SERVER_PORT, BLIND_SERVER_START_SECONDS, BLIND_STAGE_TIMEOUT_SECONDS,
    DEFAULT_DOCUMENT_CAP, PROJECT_ROOT,
)
from forensics.gym.git_worktree import git
from forensics.gym.publish import HOMEBASE, record_cases
from forensics.gym.run_suite import git_commit
from forensics.gym.suite import file_lock, label_key

TOTAL_FIELDS = {
    "found": ("found", "found_with_proof", "culprits_found", "found_culprits", "correct_culprits", "correct", "culprits"),
    "wrong": ("wrong", "wrong_accusations", "wrong_accusation", "wrong_claims", "false_positives"),
    "units": ("units", "units_spent", "document_units", "pbc_metered_units", "metered_units",
              "document_units_spent", "total_units"),
}


def case_number(case):
    """Resolve the public numbered rehearsal key from known case names."""
    match = re.fullmatch(r"hackathon_blind_case_(\d+)", case.name)
    if match:
        return int(match[1])
    if case.name == "hackathon_rehearsal_final":
        return 1
    raise ValueError("Use --case-number for a case with a custom directory name.")


def reserve(root, case, label):
    """Atomically consume a label for this canonical case under the caller's lock."""
    namespace = root / label_key(str(case.resolve()))
    namespace.mkdir(parents=True, exist_ok=True)
    attempt = namespace / f"{label_key(label)}.json"
    try:
        with attempt.open("x", encoding="utf-8") as stream:
            json.dump({"label": label, "status": "started"}, stream)
    except FileExistsError:
        raise ValueError("This label has already been used for the blind case.") from None
    return attempt, sum(1 for _ in namespace.glob("*.json"))


def _probe_usage(port=BLIND_SERVER_PORT, token="rehearsal"):
    """Fetch HTTP status and parsed body from the loopback usage endpoint."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/api/final/usage", headers={"Authorization": f"Bearer {token}"})
        response = conn.getresponse()
        raw = response.read(65_536)
        return response.status, raw
    finally:
        conn.close()


def _register_team(port=BLIND_SERVER_PORT):
    """Register a placeholder team when a loopback blind server requires bearer registration."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.request(
            "POST",
            "/api/teams/register",
            body=json.dumps({"team_name": "blind-runner"}),
            headers={"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        body = json.loads(response.read(65_536))
    finally:
        conn.close()
    token = next(
        (
            body[key]
            for key in ("token", "bearer_token", "api_token", "access_token")
            if isinstance(body.get(key), str) and body[key]
        ),
        None,
    )
    if response.status not in {200, 201} or token is None:
        raise RuntimeError("The blind server team registration failed.")
    return token


def usage(port=BLIND_SERVER_PORT, token="rehearsal"):
    """Read metered units from the loopback origin without following redirects."""
    status, raw = _probe_usage(port=port, token=token)
    if status != 200:
        raise RuntimeError("The rehearsal usage endpoint is unavailable.")
    body = json.loads(raw)
    value = next((body[key] for key in ("metered_units", "units", "total_units") if key in body), None)
    if value is None:
        raise KeyError("metered_units")
    return int(value)


@contextmanager
def serve(case, journal, *, port=BLIND_SERVER_PORT, log_flag="--log", serve_args=()):
    """Start and clean up the case's dedicated loopback server process."""
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError("The rehearsal port is already occupied.")
    command = [sys.executable, str(case / "serve.py"), "--port", str(port), log_flag, str(journal), *serve_args]
    process = subprocess.Popen(command, cwd=case, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    token = "rehearsal"
    try:
        deadline = time.monotonic() + BLIND_SERVER_START_SECONDS
        while True:
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("The blind case server failed to start.")
            try:
                status, raw = _probe_usage(port=port, token=token)
            except OSError:
                time.sleep(0.25)
                continue
            if status in {401, 403, 404} and token == "rehearsal":
                token = _register_team(port=port)
                continue
            if status != 200:
                time.sleep(0.25)
                continue
            try:
                body = json.loads(raw)
                initial_units = int(
                    next(body[key] for key in ("metered_units", "units", "total_units") if key in body)
                )
            except (ValueError, KeyError, StopIteration):
                raise RuntimeError("The blind server returned an invalid usage payload.") from None
            if initial_units != 0:
                raise RuntimeError("The blind server did not start with a fresh metering session.")
            break
        yield token
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def approve_safe(path):
    """Approve only gate-allowed candidates with no recorded bystander or competing block."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    approved = 0
    for row in payload["candidates"]:
        row["approved"] = (
            row.get("gate_allowed") is True
            and not row.get("gate_rules")
            and not row.get("also_gate_blocked_elsewhere")
            and not row.get("approval_only_warning")
            and not row.get("bystander_warning")
        )
        approved += row["approved"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    return approved


def run_driver(work, cap, *, port=BLIND_SERVER_PORT, token="rehearsal"):
    """Run the merged Final driver through its loopback adapter."""
    state = work / "state"
    base = [sys.executable, "-m", "pbc_ai.rehearsal_adapter", "--dataset", "final",
            "--raw-data-dir", str(work / "data"), "--state-dir", str(state),
            "--unit-ceiling", str(cap), "--i-am-sure-final"]
    env_path = os.environ.get("AUDIT_CLUE_ENV_PATH", "").strip() or str(PROJECT_ROOT / ".env")
    child_env = {
        **os.environ,
        "AUDIT_CLUE_ENV_PATH": env_path,
        "AUDIT_CLUE_REHEARSAL_PORT": str(port),
        "AUDIT_CLUE_REHEARSAL_TOKEN": token,
        "ALLOW_SUBMIT_ACCUSATION": "true",  # Only the loopback adapter receives this environment.
    }

    def stage(name, *options):
        """Suppress intermediate Final driver output and fail with stage diagnostics."""
        result = subprocess.run(
            [*base, name, *options], cwd=PROJECT_ROOT,
            env=child_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=BLIND_STAGE_TIMEOUT_SECONDS,
        )
        if result.returncode:
            raise RuntimeError(f"The blind Final driver failed during {name}.")

    for name in ("download", "scan", "plan"):
        stage(name)
    stage("investigate", "--budget", str(cap), "--top", str(BLIND_INVESTIGATION_LEADS))
    stage("shortlist")
    approvals = state / "approvals.json"
    if approve_safe(approvals):
        stage("submit", "--approve", str(approvals))


def grader_totals(output, units):
    """Whitelist numeric totals from JSON or documented totals-only text formats."""
    try:
        body = json.loads(output)
    except ValueError:
        body = {}
        for line in output.splitlines():
            inline = list(re.finditer(r"([A-Za-z][A-Za-z0-9_ ]*?)\s*[:=]\s*(\d+)(?:\s*/\s*\d+)?(?=\s|,|;|\||$)", line))
            if len(inline) > 1:
                for match in inline:
                    body[match[1].strip().lower().replace(" ", "_")] = int(match[2])
            else:
                match = re.match(r"^\s*([\w ]+?)\s*[:=]\s*(\d+)(?:\s*/\s*\d+)?(?:\s|$)", line)
                if match:
                    body[match[1].strip().lower().replace(" ", "_")] = int(match[2])
            for match in re.finditer(
                r"\b(found(?:_with_proof|_culprits)?|culprits(?:_found)?|wrong(?:_accusations?)?|units(?:_spent)?|metered_units)\s+(\d+)(?:\s*/\s*\d+)?(?=\s|,|;|\||$)",
                line,
                re.I,
            ):
                body.setdefault(match[1].strip().lower(), int(match[2]))
            for match in re.finditer(
                r"\b(\d+)(?:\s*/\s*\d+)?\s+(found|wrong|units)\b",
                line,
                re.I,
            ):
                body.setdefault(match[2].strip().lower(), int(match[1]))
    if not isinstance(body, dict):
        raise RuntimeError("The blind grader did not return a totals object.")
    body = body.get("totals", body)
    if not isinstance(body, dict):
        raise RuntimeError("The blind grader did not return a totals object.")
    totals = {}
    for key, aliases in TOTAL_FIELDS.items():
        default = units if key == "units" else None
        value = next((body[name] for name in aliases if name in body), default)
        if type(value) is not int or value < 0:
            raise RuntimeError("The blind grader did not return valid numeric totals.")
        totals[key] = value
    if totals["units"] != units:
        raise RuntimeError("Blind grader units disagree with server metering.")
    return totals


def grade(case, journal, units, *extra_args):
    """Run the opaque grader and discard all output outside the approved totals."""
    options = ["--totals-only"] if case.name != "hackathon_rehearsal_final" else []
    result = subprocess.run(
        [sys.executable, str(case / "grade.py"), "--log", str(journal), *options, *extra_args],
        cwd=case, capture_output=True, text=True, timeout=BLIND_STAGE_TIMEOUT_SECONDS,
    )
    if result.returncode:
        raise RuntimeError("The blind grader failed.")
    return grader_totals(result.stdout, units)


def publish(report, work):
    """Send only approved totals to ClickHouse and the War-Room."""
    number = report["case_number"]
    card = {"commit": git_commit(PROJECT_ROOT), "label": report["label"], "mode": "blind", "set": "holdout"}
    score = {
        "generator": f"rehearsal-{number}", "seed": 0, "found_culprits": report["found"],
        "planted_culprits": 20, "wrong_accusations": report["wrong"], "units_spent": report["units"],
    }
    stored = record_cases(card, [{"score": score, "decisions": {}}], "baseline")
    body = {
        "key": f"rehearsal-{number}", "kind": "bench", "title": f"Blind rehearsal {number}",
        "status": "done", "summary": report["label"],
        "headline": [
            {"label": "Culprits found", "value": report["found"], "unit": "/ 20"},
            {"label": "Wrong accusations", "value": report["wrong"]},
            {"label": "Document units spent", "value": report["units"]},
        ],
        "findings": [f"Runner attempts: {report['run_count']}"], "author": "Caspar / Gym judge",
        "commit": card["commit"],
    }
    path = work / "totals.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    result = subprocess.run(
        [str(HOMEBASE / "scripts/warroom-result.sh"), str(path)], cwd=HOMEBASE,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return {"clickhouse": stored, "warroom": "published" if result.returncode == 0 else "failed"}


def main():
    """Spend a one-shot blind label, run Final, and persist aggregate outcome only."""
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--cap", type=int, default=DEFAULT_DOCUMENT_CAP)
    parser.add_argument("--case-number", type=int, help="Hub rehearsal number for a custom case directory")
    parser.add_argument("--port", type=int, default=BLIND_SERVER_PORT, help="Loopback server port (1024-65535)")
    parser.add_argument("--log-flag", default="--log", help="CLI flag name for the server journal path")
    parser.add_argument("--serve-arg", action="append", default=[], help="Extra argument forwarded to serve.py")
    parser.add_argument("--grade-arg", action="append", default=[], help="Extra argument forwarded to grade.py")
    parser.add_argument("--no-publish", action="store_true")
    args = parser.parse_args()
    case = args.case.resolve()
    if args.cap < 1 or not args.label.strip():
        parser.error("--cap must be positive and --label must be nonempty")
    if not (1024 <= args.port <= 65535):
        parser.error("--port must be between 1024 and 65535")
    if "sealed" in case.parts or not all(
        path.is_file() and path.resolve().parent == case
        for path in (case / "serve.py", case / "grade.py")
    ):
        parser.error("--case must point to the rehearsal service directory")
    try:
        number = case_number(case) if args.case_number is None else args.case_number
    except ValueError as exc:
        parser.error(str(exc))
    if number < 1:
        parser.error("--case-number must be positive")
    env_path = os.environ.get("AUDIT_CLUE_ENV_PATH", "").strip() or str(PROJECT_ROOT / ".env")
    load_dotenv(env_path, override=False)
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    root = Path(common) / "audit-clue-gym" / "blind-attempts"
    label = args.label.strip()
    try:
        with file_lock(root / "loopback.lock", blocking=False):
            attempt, count = reserve(root, case, label)
            report = {"label": label, "case_number": number, "run_count": count, "cap": args.cap}
            try:
                with TemporaryDirectory(prefix="gym-blind-") as temp:
                    work = Path(temp)
                    journal = work / "session.jsonl"
                    server_ctx = (
                        serve(case, journal)
                        if (args.port == BLIND_SERVER_PORT and args.log_flag == "--log" and not args.serve_arg)
                        else serve(
                            case,
                            journal,
                            port=args.port,
                            log_flag=args.log_flag,
                            serve_args=tuple(args.serve_arg),
                        )
                    )
                    with server_ctx as yielded_token:
                        token = yielded_token or "rehearsal"
                        if args.port == BLIND_SERVER_PORT and token == "rehearsal":
                            run_driver(work, args.cap)
                        else:
                            run_driver(
                                work,
                                args.cap,
                                port=args.port,
                                token=token,
                            )
                        units = (
                            usage()
                            if (args.port == BLIND_SERVER_PORT and token == "rehearsal")
                            else usage(port=args.port, token=token)
                        )
                        if units > args.cap:
                            raise RuntimeError("The blind run exceeded its unit cap.")
                    totals = grade(case, journal, units, *args.grade_arg)
                    report.update(totals, status="graded")
                    attempt.write_text(json.dumps(report), encoding="utf-8")
                    if not args.no_publish:
                        report["publication"] = publish(report, work)
                        if "failed" in report["publication"].values():
                            report["status"] = "publication_failed"
            except (OSError, ValueError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
                report["status"] = "failed" if "found" not in report else "publication_failed"
            temporary = attempt.with_suffix(".tmp")
            temporary.write_text(json.dumps(report), encoding="utf-8")
            temporary.replace(attempt)
    except (BlockingIOError, ValueError) as exc:
        parser.error("Another blind run is active." if isinstance(exc, BlockingIOError) else str(exc))
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "graded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
