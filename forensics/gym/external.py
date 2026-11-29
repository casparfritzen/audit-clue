"""Bridge the blind case's metered CLI to Practice and retain only its grader's bands."""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import subprocess
import sys
from pathlib import Path

from forensics.gym.config import LOCAL_API_BASE_URL
from forensics.gym.local_api import LocalCorteaAPI

GRADER = """
import runpy, sys
main = runpy.run_path(sys.argv[1])["main"]
main.__globals__["USAGE"] = sys.argv[2]
raise SystemExit(main([sys.argv[3], "--json"]))
"""


class ExternalCaseAPI(LocalCorteaAPI):
    """Serve external documents exclusively through pbc.py and grade after all submissions."""

    def __init__(self, root: Path, state: Path):
        """Resolve the documented entry points without inspecting case internals."""
        self.root = root
        self.state = state
        self.state.mkdir(parents=True, exist_ok=True)
        self.dataset = "practice"
        self.base_url = LOCAL_API_BASE_URL
        self.pbc_cli = runpy.run_path(str(root / "pbc.py"))["main"]
        self.usage_path = state / "usage.json"
        self.pbc_cli.__globals__["USAGE"] = str(self.usage_path)
        self._accusations = []
        self._replays = {}
        self._documents = {}

    def _pbc(self, *args):
        """Invoke the official mock command with a run-local metering path."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = self.pbc_cli(list(args))
        return status, output.getvalue()

    def get_usage(self):
        """Return usage directly from the mock."""
        return json.loads(self._pbc("--usage")[1])

    def post_pbc(self, body, *, idempotency_key=None):
        """Adapt the documented mock's document metadata to the Practice client schema."""
        entries = body["transaction_ids"]
        if idempotency_key and idempotency_key in self._replays:
            previous, result = self._replays[idempotency_key]
            if sorted(set(entries)) != previous:
                return 409, {"code": "IDEMPOTENCY_CONFLICT", "message": "Idempotency key reused."}
            return result
        status, output = self._pbc(*entries)
        payload = json.loads(output)
        for document in payload.get("documents", []):
            document.pop("local_path", None)
            doc_id = document["document_id"]
            document["download_path"] = f"/api/{self.dataset}/documents/{doc_id}"
            self._documents[doc_id] = document
        if status == 0:
            payload["dataset"] = self.dataset
            for item in payload["unavailable"]:
                item["source"] = item["reference"]
        result = (200 if status == 0 else 422, payload)
        if idempotency_key:
            self._replays[idempotency_key] = (sorted(set(entries)), result)
        return result

    def get_document(self, document_id):
        """Retrieve a granted document through the metered mock."""
        document = self._documents.get(document_id)
        if document is None:
            return 404, {"code": "NOT_FOUND", "message": "Document not held."}, {}
        status, output = self._pbc("--get", document_id)
        if status:
            return 404, json.loads(output), {}
        return 200, output.encode(), {"Content-Type": document["content_type"]}

    def list_accusations(self):
        """Return delayed-feedback submissions."""
        return {"limit": 200, "accusations": self._accusations}

    def post_accuse(self, body):
        """Collect submissions for the strict grader without giving per-accusation feedback."""
        self._accusations.append({**body, "correct": None})
        return 200, {"recorded": True, "correct": None, "message": "Submitted for blind grading."}

    def build_case_score(self, runtime_seconds=0):
        """Invoke the external grader and expose only its quantized result."""
        accusations = self.state / "accusations.json"
        accusations.write_text(json.dumps(self._accusations), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-c", GRADER, str(self.root / "grade.py"), str(self.usage_path),
             str(accusations)], capture_output=True, text=True, check=True,
        )
        score = json.loads(result.stdout)
        score.pop("dataset", None)
        score["runtime_seconds"] = round(runtime_seconds, 2)
        return score

    def score_gate_blocks(self, attempts, loop_state):
        """Withhold per-lead results because the grader emits quantized totals only."""
        return []
