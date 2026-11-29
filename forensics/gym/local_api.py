"""In-process stand-in for the Cortea Audit Clue OpenAPI v0.1.0 endpoints.

Overview:
    Implements the exact request/response schemas, status codes, idempotency replay
    semantics, unit metering, document downloads, and accusation grading defined in
    `docs/openapi.json` against a generated gym case (`truth.json` + `pbc_manifest.json.gz`).
    Exposes an `httpx.MockTransport` so `pbc_ai.cortea_client.CorteaClient` executes
    end-to-end in-process with zero external network calls.

Use Cases:
    - Serving realistic PBC document bundles for any requested ledger `Entry number`.
    - Metering `metered_units` (`transaction_units`) identically to the live Cortea server.
    - Grading accusations honestly against planted culprits and tracking look-alike traps.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from forensics.gym.config import (
    LOCAL_API_BASE_URL,
    LOCAL_API_FINAL_ACCUSATION_LIMIT,
    LOCAL_API_MAX_ACCUSATION_DOC_IDS,
    LOCAL_API_MAX_ACCUSATION_TX_IDS,
    LOCAL_API_MAX_DOCS_PER_RESPONSE,
    LOCAL_API_MAX_TX_IDS_PER_REQUEST,
    LOCAL_API_MAX_REASONING_CHARS,
    LOCAL_API_MIN_REASONING_CHARS,
)
from forensics.gym.case_loader import CaseEvidence, read_json


def _norm(val: Any) -> str:
    """Normalize names and employee IDs for matching."""
    return re.sub(r"\s+", " ", str(val or "")).strip().lower()


class LocalCorteaAPI:
    """In-process Cortea Audit Clue API stand-in backed by a generated gym case."""

    def __init__(
        self,
        case_dir: str | Path,
        *,
        dataset: str = "practice",
        base_url: str = LOCAL_API_BASE_URL,
        use_gemini_text: bool = False,
    ) -> None:
        """Load case evidence and grader state."""
        self.case_dir = Path(case_dir)
        self.dataset = dataset.strip().lower()
        self.base_url = base_url.rstrip("/")
        self.use_gemini_text = use_gemini_text

        self.evidence = CaseEvidence(self.case_dir, self.dataset, use_gemini_text)
        self._entries = self.evidence.entries
        self.truth: dict[str, Any] = read_json(self.case_dir / "truth.json")
        self.truth.setdefault("split", "tuning" if self.truth["seed"] < 900 else "holdout")
        self.truth.setdefault("scale", self.evidence.metadata.get("scale", 1))
        self.truth.setdefault("fiscal_year", self.evidence.metadata.get("fiscal_year"))
        self.truth.setdefault("company_name", self.evidence.metadata.get("company"))
        for index, culprit in enumerate(self.truth.get("culprits") or []):
            culprit.setdefault("scheme_id", f"scheme-{index + 1}")
        for index, lookalike in enumerate(self.truth.get("lookalikes") or []):
            lookalike.setdefault("lookalike_id", f"lookalike-{index + 1}")
            lookalike.setdefault("family", lookalike.get("lookalike_family"))
            lookalike.setdefault("cleared_by", lookalike.get("clearing_document_types", []))
        self.dataset_version = f"gym-seed-{self.truth['seed']}-s{self.truth['scale']}"

        # Runtime state
        self._requests_count = 0
        self._transaction_units = 0
        self._unique_tx_ids: set[str] = set()
        self._bytes_downloaded = 0
        self._idempotency_store: dict[str, tuple[list[str], int, dict[str, Any]]] = {}
        self._rendered_entry_docs: dict[str, list[dict[str, Any]]] = {}
        self._granted_docs: dict[str, dict[str, Any]] = {}

        # Accusation & grading state
        self._accusations: list[dict[str, Any]] = []
        self._found_scheme_ids: set[str] = set()
        self._wrong_count = 0
        self._fooled_lookalikes: list[dict[str, Any]] = []

    def get_usage(self) -> dict[str, Any]:
        """Return OpenAPI `Usage` object reflecting current running totals."""
        return {
            "requests": self._requests_count,
            "unique_transaction_ids": len(self._unique_tx_ids),
            "source_requests": 0,
            "bytes_downloaded": self._bytes_downloaded,
            "transaction_units": self._transaction_units,
            "question_documents": 0,
            "metered_units": self._transaction_units,
        }

    def _get_entry_docs(self, entry_number: str) -> list[dict[str, Any]]:
        """Render each requested entry at most once."""
        if entry_number not in self._rendered_entry_docs:
            self._rendered_entry_docs[entry_number] = self.evidence.documents(entry_number)
        return self._rendered_entry_docs[entry_number]

    def post_pbc(
        self,
        body: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Handle `POST /api/{dataset}/pbc` per OpenAPI v0.1.0."""
        raw_ids = body.get("transaction_ids")
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > LOCAL_API_MAX_TX_IDS_PER_REQUEST:
            return 400, {
                "code": "BAD_REQUEST",
                "message": "transaction_ids must contain 1 to 100 ledger Entry numbers.",
                "retryable": False,
            }

        tx_ids = [str(x).strip() for x in raw_ids]
        canonical_ids = sorted(set(tx_ids))

        # Idempotency replay check (free on exact match, 409 on payload conflict)
        if idempotency_key is not None:
            clean_key = idempotency_key.strip()
            if not clean_key or len(clean_key) > 128:
                return 400, {
                    "code": "INVALID_IDEMPOTENCY_KEY",
                    "message": "Idempotency-Key must be 1 to 128 printable ASCII chars.",
                    "retryable": False,
                }
            if clean_key in self._idempotency_store:
                prev_ids, prev_status, prev_payload = self._idempotency_store[clean_key]
                if prev_ids != canonical_ids:
                    return 409, {
                        "code": "IDEMPOTENCY_CONFLICT",
                        "message": "Idempotency-Key was already used with a different payload.",
                        "retryable": False,
                    }
                return prev_status, prev_payload

        # Validate every Entry number exists in the ledger
        unknown = [tx for tx in tx_ids if tx not in self._entries]
        if unknown:
            return 422, {
                "code": "UNKNOWN_TRANSACTION",
                "message": (
                    f"One or more transaction IDs are not in the ledger ({unknown[:3]}). "
                    "Use the ledger's Entry number (for example GJ-2025-0000123), not the Line ID (JEL-...)."
                ),
                "retryable": False,
            }

        # Collect documents across requested entries
        all_docs: list[dict[str, Any]] = []
        seen_doc_ids: set[str] = set()
        for tx in tx_ids:
            for doc in self._get_entry_docs(tx):
                did = doc["document_id"]
                if did not in seen_doc_ids:
                    seen_doc_ids.add(did)
                    all_docs.append(doc)

        req_id = str(uuid.uuid4())
        if len(all_docs) > LOCAL_API_MAX_DOCS_PER_RESPONSE:
            err_payload = {
                "code": "CLARIFICATION_REQUIRED",
                "reason": "too_broad",
                "message": "These transaction IDs would return more than 50 documents: send fewer IDs.",
                "retryable": False,
                "request_id": req_id,
            }
            if idempotency_key:
                self._idempotency_store[idempotency_key.strip()] = (canonical_ids, 422, err_payload)
            return 422, err_payload

        # Meter 1 unit per transaction_id in every served request (OpenAPI spec)
        units = len(tx_ids)
        self._requests_count += 1
        self._transaction_units += units
        self._unique_tx_ids.update(tx_ids)

        public_docs: list[dict[str, Any]] = []
        for d in all_docs:
            self._granted_docs[d["document_id"]] = d
            public_docs.append(
                {
                    "document_id": d["document_id"],
                    "filename": d["filename"],
                    "content_type": d["content_type"],
                    "bytes": d["bytes"],
                    "sha256": d["sha256"],
                    "download_path": d["download_path"],
                }
            )

        ready_payload = {
            "request_id": req_id,
            "dataset": self.dataset,
            "dataset_version": self.dataset_version,
            "status": "ready",
            "resolved_scope": {
                "sources": [],
                "transaction_ids": list(tx_ids),
            },
            "documents": public_docs,
            "unavailable": [],
            "usage": self.get_usage(),
            "metered": {
                "transaction_units": units,
                "question_documents": 0,
            },
        }
        if idempotency_key:
            self._idempotency_store[idempotency_key.strip()] = (canonical_ids, 200, ready_payload)
        return 200, ready_payload

    def get_document(self, document_id: str) -> tuple[int, bytes | dict[str, Any], dict[str, str]]:
        """Handle `GET /api/{dataset}/documents/{document_id}`."""
        doc = self._granted_docs.get(document_id)
        if doc is None:
            return (
                404,
                {"code": "NOT_FOUND", "message": f"Document {document_id} not found or not granted.", "retryable": False},
                {},
            )
        raw: bytes = doc["content"]
        self._bytes_downloaded += len(raw)
        headers = {
            "Content-Type": doc["content_type"],
            "Content-Disposition": f'attachment; filename="{doc["filename"]}"',
            "X-Content-SHA256": doc["sha256"],
        }
        return 200, raw, headers

    def list_accusations(self) -> dict[str, Any]:
        """Handle `GET /api/{dataset}/accuse`."""
        return {
            "limit": LOCAL_API_FINAL_ACCUSATION_LIMIT,
            "accusations": [
                {
                    "accusation_id": a["accusation_id"],
                    "name": a["name"],
                    "employee_id": a.get("employee_id"),
                    "role": a.get("role"),
                    "transaction_ids": a["transaction_ids"],
                    "correct": a["correct"],
                    "inserted_at": a["inserted_at"],
                }
                for a in self._accusations
            ],
        }

    def post_accuse(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Handle `POST /api/{dataset}/accuse` and grade strictly against `truth.json`."""
        culprits = self.truth.get("culprits") or []
        if self.dataset == "practice" and len(self._found_scheme_ids) >= len(culprits) and culprits:
            return 409, {
                "code": "ALL_CULPRITS_FOUND",
                "message": "Every culprit in this case has already been found.",
                "retryable": False,
            }

        name = str(body.get("name") or "").strip()
        employee_id = str(body.get("employee_id") or "").strip() or None
        tx_ids = body.get("transaction_ids")
        doc_ids = body.get("document_ids")
        reasoning = str(body.get("reasoning") or "").strip()

        if len(name) < 2 or len(name) > 120:
            return 400, {"code": "BAD_NAME", "message": "name must be 2..120 chars.", "retryable": False}
        if not isinstance(tx_ids, list) or not (1 <= len(tx_ids) <= LOCAL_API_MAX_ACCUSATION_TX_IDS):
            return 422, {"code": "TRANSACTIONS_REQUIRED", "message": "1 to 100 transaction_ids required.", "retryable": False}
        unknown_tx = [tx for tx in tx_ids if str(tx) not in self._entries]
        if unknown_tx:
            return 422, {"code": "UNKNOWN_TRANSACTION", "message": f"Unknown entry numbers: {unknown_tx[:3]}", "retryable": False}
        if not isinstance(doc_ids, list) or not (1 <= len(doc_ids) <= LOCAL_API_MAX_ACCUSATION_DOC_IDS):
            return 422, {"code": "DOCUMENTS_REQUIRED", "message": "1 to 20 document_ids required.", "retryable": False}
        unheld = [d for d in doc_ids if str(d) not in self._granted_docs]
        if unheld:
            return 422, {"code": "DOCUMENTS_NOT_HELD", "message": f"Documents not held by team: {unheld[:3]}", "retryable": False}
        if not (LOCAL_API_MIN_REASONING_CHARS <= len(reasoning) <= LOCAL_API_MAX_REASONING_CHARS):
            return 422, {"code": "REASONING_REQUIRED", "message": "reasoning must be 50..4000 chars.", "retryable": False}

        norm_name = _norm(name)
        norm_emp = _norm(employee_id)
        tx_set = {str(t).strip() for t in tx_ids}
        grade, proven = self.grade_accusation(body, self._granted_docs)
        matched_culprit, matched_entries = self.match_culprit(name, employee_id, tx_ids)

        is_correct = matched_culprit is not None
        acc_id = str(uuid.uuid4())
        inserted_at = datetime.now(timezone.utc).isoformat()

        fooled_la: dict[str, Any] | None = None
        if is_correct and matched_culprit is not None:
            self._found_scheme_ids.add(matched_culprit["scheme_id"])
        else:
            self._wrong_count += 1
        if grade == "wrong":
            # Attribute a wrong accusation to a planted look-alike when possible.
            for la in self.truth.get("lookalikes") or []:
                la_entries = set(la.get("entry_numbers") or [])
                la_person_match = (
                    (norm_emp and norm_emp in {_norm(la.get("employee_id")), _norm(la.get("person_id"))})
                    or (norm_name and norm_name == _norm(la.get("person")))
                )
                if la_person_match or (tx_set & la_entries):
                    fooled_la = la
                    self._fooled_lookalikes.append(
                        {
                            "lookalike_id": la["lookalike_id"],
                            "family": la["family"],
                            "accused_name": name,
                            "accused_employee_id": employee_id,
                            "transaction_ids": list(tx_ids),
                            "cleared_by": la["cleared_by"],
                        }
                    )
                    break

        self._accusations.append(
            {
                "accusation_id": acc_id,
                "name": name,
                "employee_id": employee_id,
                "role": matched_culprit.get("title") if matched_culprit else None,
                "transaction_ids": list(tx_ids),
                "document_ids": list(doc_ids),
                "correct": is_correct if self.dataset == "practice" else None,
                "true_correct": is_correct,
                "grade": grade,
                "proven_scheme_id": proven["scheme_id"] if proven else None,
                "matched_scheme_id": matched_culprit["scheme_id"] if matched_culprit else None,
                "matched_scheme_family": matched_culprit["scheme_family"] if matched_culprit else None,
                "fooled_by_lookalike": fooled_la["family"] if fooled_la else None,
                "entries_matched": len(matched_entries) if is_correct else 0,
                "entries_cited": len(tx_ids),
                "inserted_at": inserted_at,
            }
        )

        if self.dataset == "practice":
            if is_correct:
                return 200, {
                    "recorded": True,
                    "correct": True,
                    "found": len(self._found_scheme_ids),
                    "culprits": len(culprits),
                    "wrong": self._wrong_count,
                    "entries_matched": len(matched_entries),
                    "entries_cited": len(tx_ids),
                    "message": f"Correct. {len(matched_entries)} of {len(tx_ids)} cited entries are part of what this person did.",
                    "accusation_id": acc_id,
                }
            return 200, {
                "recorded": True,
                "correct": False,
                "found": len(self._found_scheme_ids),
                "culprits": len(culprits),
                "wrong": self._wrong_count,
                "message": "Not established. Either this person is not responsible, or none of the entries you cited is part of what they did.",
                "accusation_id": acc_id,
            }

        return 200, {
            "recorded": True,
            "correct": None,
            "remaining": max(0, LOCAL_API_FINAL_ACCUSATION_LIMIT - len(self._accusations)),
            "message": "Recorded. Every accusation stands until you withdraw it; results are announced after the event.",
            "accusation_id": acc_id,
        }

    def _matching_people(self, name, employee_id, person_id=None):
        """Return planted schemes attributed to the submitted identity."""
        identifiers = {_norm(employee_id), _norm(person_id)} - {""}
        actor = _norm(name)
        for row in self.truth.get("culprits", []):
            ids = {_norm(row.get("employee_id")), _norm(row.get("person_id"))}
            if identifiers & ids or (actor and actor == _norm(row.get("person"))):
                yield row

    def match_culprit(self, name, employee_id, entries, person_id=None):
        """Match an actor and cited entry for feedback in the organizer's response."""
        entries = set(entries)
        for row in self._matching_people(name, employee_id, person_id):
            matched = sorted(entries & set(row["entry_numbers"]))
            if matched:
                return row, matched
        return None, []

    def grade_accusation(self, body, held_documents):
        """Score evidence using issued document type, provenance, and cited entries."""
        cited_entries = set(body["transaction_ids"])
        # Same rule as the organizer: the right person with none of their entries cited is a wrong accusation.
        schemes = [
            scheme
            for scheme in self._matching_people(body.get("name"), body.get("employee_id"))
            if cited_entries & set(scheme["entry_numbers"])
        ]
        if not schemes:
            return "wrong", None
        citations = [held_documents[doc_id] for doc_id in body["document_ids"] if doc_id in held_documents]
        for scheme in schemes:
            overlapping = cited_entries & set(scheme["entry_numbers"])
            proving_types = set(scheme.get("proving_document_types") or [])
            if any(doc["entry_number"] in overlapping and doc["document_type"] in proving_types for doc in citations):
                return "correct_with_proof", scheme
        return "correct_without_proof", None

    def score_gate_blocks(self, attempts, loop_state):
        """Determine whether each gate block prevented an incorrect accusation."""
        blocks = []
        for lead_id, outcome in loop_state["outcomes_by_lead"].items():
            gate = outcome.get("gate_result") or {}
            if gate.get("allowed") is not False:
                continue
            proposal = attempts.get(lead_id)
            correct_block = None
            if proposal:
                culprit, _ = self.match_culprit(entries=outcome["entries_pulled"], **proposal)
                correct_block = culprit is None
            blocks.append({"lead_id": lead_id, "rules": gate["blocked_rules"], "right": correct_block})
        return blocks

    def as_httpx_transport(self) -> httpx.MockTransport:
        """Return an in-process `httpx.MockTransport` dispatching directly to this stand-in."""

        def handler(request: httpx.Request) -> httpx.Response:
            """Dispatch one mocked HTTP request."""
            path = request.url.path
            method = request.method.upper()

            if method == "GET" and path == f"/api/{self.dataset}/usage":
                return httpx.Response(200, json=self.get_usage())

            if method == "POST" and path == f"/api/{self.dataset}/pbc":
                try:
                    body = json.loads(request.content.decode("utf-8"))
                except Exception:
                    return httpx.Response(400, json={"code": "BAD_JSON", "message": "Invalid JSON body", "retryable": False})
                idem = request.headers.get("Idempotency-Key")
                status, payload = self.post_pbc(body, idempotency_key=idem)
                return httpx.Response(status, json=payload)

            doc_prefix = f"/api/{self.dataset}/documents/"
            if method == "GET" and path.startswith(doc_prefix):
                doc_id = path[len(doc_prefix) :]
                status, content_or_err, hdrs = self.get_document(doc_id)
                if status == 200 and isinstance(content_or_err, bytes):
                    return httpx.Response(200, content=content_or_err, headers=hdrs)
                return httpx.Response(status, json=content_or_err)

            if method == "GET" and path == f"/api/{self.dataset}/accuse":
                return httpx.Response(200, json=self.list_accusations())

            if method == "POST" and path == f"/api/{self.dataset}/accuse":
                try:
                    body = json.loads(request.content.decode("utf-8"))
                except Exception:
                    return httpx.Response(400, json={"code": "BAD_JSON", "message": "Invalid JSON body", "retryable": False})
                status, payload = self.post_accuse(body)
                return httpx.Response(status, json=payload)

            return httpx.Response(
                404,
                json={"code": "NOT_FOUND", "message": f"Unknown route {method} {path}", "retryable": False},
            )

        return httpx.MockTransport(handler)

    def build_case_score(self, runtime_seconds: float = 0.0) -> dict[str, Any]:
        """Compute honest case-level scorecard metrics against `truth.json`."""
        culprits = self.truth.get("culprits") or []
        planted = len(culprits)
        proven_ids = {acc["proven_scheme_id"] for acc in self._accusations if acc["proven_scheme_id"]}
        grades = Counter(acc["grade"] for acc in self._accusations)
        found = len(proven_ids)
        wrong = grades["wrong"]
        total_acc = len(self._accusations)
        precision = round(grades["correct_with_proof"] / total_acc, 4) if total_acc else 0.0
        recall = round(found / planted, 4) if planted > 0 else 0.0
        units = self._transaction_units
        units_per_culprit = round(units / found, 2) if found > 0 else None

        per_family: dict[str, dict[str, int]] = {}
        missed_schemes: list[dict[str, Any]] = []
        found_schemes: list[dict[str, Any]] = []
        for c in culprits:
            fam = c["scheme_family"]
            slot = per_family.setdefault(fam, {"planted": 0, "found": 0, "missed": 0})
            slot["planted"] += 1
            if c["scheme_id"] in proven_ids:
                slot["found"] += 1
                found_schemes.append(
                    {"scheme_id": c["scheme_id"], "scheme_family": fam, "person": c["person"], "employee_id": c["employee_id"]}
                )
            else:
                slot["missed"] += 1
                missed_schemes.append(
                    {"scheme_id": c["scheme_id"], "scheme_family": fam, "person": c["person"], "employee_id": c["employee_id"]}
                )

        return {
            "seed": self.truth["seed"],
            "split": self.truth["split"],
            "scale": self.truth["scale"],
            "fiscal_year": self.truth["fiscal_year"],
            "company_name": self.truth["company_name"],
            "planted_culprits": planted,
            "found_culprits": found,
            "wrong_accusations": wrong,
            "correct_with_proof": grades["correct_with_proof"],
            "correct_without_proof": grades["correct_without_proof"],
            "units_spent": units,
            "units_per_culprit": units_per_culprit,
            "precision": precision,
            "recall": recall,
            "runtime_seconds": round(runtime_seconds, 2),
            "usage": self.get_usage(),
            "per_scheme_family": per_family,
            "found_schemes": found_schemes,
            "missed_schemes": missed_schemes,
            "fooled_lookalikes": list(self._fooled_lookalikes),
            "accusations": list(self._accusations),
        }
