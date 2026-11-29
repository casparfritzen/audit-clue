#!/usr/bin/env python3
"""Spike S3 — Offline Multimodal Gemini Reading & 9-Check Deterministic Gate Eval.

Overview:
    Evaluates Gemini multimodal PBC document reading (`gemini-4-neon`,
    `gemini-4-carbon`, and `gemini-4-hydrogen`, with `429`/`503` exponential
    backoff + `gemini-4-hydrogen` fallback) paired with the 9 deterministic
    server checks locked in `CONTRACT.md` Section 4.8.

Use Cases:
    - Running at zero Cortea PBC cost over cached Practice documents in
      `raw_data/pbc_cache/practice/` when present (`--mode cache`).
    - Running against faithful Practice-grounded Council benchmark fixtures
      (`--mode fixtures`, using real `raw_data/practice/records/` tables) to
      validate:
        1. Callum E. Northwood true positive (HTML `<style>` boilerplate + CSV
           change history + account holder; AP clerk trap cleared).
        2. Leslie K. Dunman & Kenji D. Oakley `POL-EXP` daily travel allowance
           false-positive traps (`POLICY_OR_DELEGATION` block).
        3. Omar V. Aldson passive 50% shareholder false-positive trap
           (`ACTOR_IN_DOCUMENTS` block).
        4. Enabling-right AP specialist true-positive counterexample (verifies
           no silent `_AP_CLERK_TITLES` swap/drop).
    - Emitting a War-Room structured result JSON (`--warroom-json`) ready for
      `./scripts/warroom-result.sh`.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import os
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal

from google.genai import types
from pydantic import BaseModel, Field, ValidationError

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.repo_vertex import create_workbench_vertex_client  # noqa: E402
from pbc_ai.accusation_gate import evaluate_accusation_gate  # noqa: E402

# ---------------------------------------------------------------------------
# Centralized S3 Eval Configuration
# ---------------------------------------------------------------------------
PROMPT_VERSION = "s3-reading-v2"
NEON_MODEL = "gemini-4-neon"
DEFAULT_MODELS: tuple[str, ...] = (NEON_MODEL, "gemini-4-carbon", "gemini-4-hydrogen")
FALLBACK_MODEL = "gemini-4-hydrogen"
GEMINI_TEMPERATURE = 0.0
GEMINI_MAX_RETRIES = 3
GEMINI_BACKOFF_BASE_SECONDS = 1.5
EVAL_CACHE_DIR = APP_ROOT / "raw_data" / "eval_cache" / "s3_reading"
GENAI_AUDIT_LOG = APP_ROOT / "raw_data" / "eval_cache" / "s3_genai_audit.jsonl"
PRACTICE_RECORDS_DIR = APP_ROOT / "raw_data" / "practice" / "records"
PRACTICE_PBC_CACHE_DIR = APP_ROOT / "raw_data" / "pbc_cache" / "practice"

_STYLE_SCRIPT_RE = re.compile(
    r"<(style|script|svg)\b[^>]*>.*?</\1>",
    flags=re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")
_DATE_FMTS = ("%Y-%m-%d", "%m/%d/%Y", "%d.%m.%Y", "%Y/%m/%d", "%d/%m/%Y", "%d %b %Y", "%B %d, %Y")
_PERSON_ID_PAREN_RE = re.compile(r"\s*\([A-Za-z][A-Za-z0-9._-]{0,12}\d+\)\s*")
_DELEG_AMOUNT_CAP_RE = re.compile(
    r"(?:up\s+to|<=|max(?:imum)?|limit(?:\s+of)?|not\s+exceeding)\s*(?:[$€£]|USD|EUR|GBP|CAD|AUD|C\$|A\$)?\s*([0-9][0-9,]*(?:\.\d+)?)",
    flags=re.IGNORECASE,
)
_PASSIVE_ROLE_TERMS = ("shareholder", "passive", "investor", "beneficial owner only", "non-executive", "none")


# ---------------------------------------------------------------------------
# Structured Output Schema for Gemini Multimodal Reading (CONTRACT.md §4.8)
# ---------------------------------------------------------------------------
class ModelQuote(BaseModel):
    """Verbatim quote extracted by Gemini from one held document."""

    document_id: str
    text: str = Field(min_length=4)
    supports: Literal["actor", "scheme", "innocent"]


class ModelReadingPayload(BaseModel):
    """Structured multimodal reading returned by Gemini before deterministic checks."""

    named_actor_name: str | None = None
    named_actor_employee_id: str | None = None
    named_actor_person_id: str | None = None
    actor_active_role: str | None = None
    secondary_actor_name: str | None = None
    secondary_actor_employee_id: str | None = None
    secondary_actor_person_id: str | None = None
    is_innocent_or_policy_permitted: bool = False
    summary: str
    quotes: list[ModelQuote] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Aikido-Safe HTML Stripper & Full-Text Extraction (Zero 1,000-Char Slicing)
# ---------------------------------------------------------------------------
class _ReadableHTMLParser(HTMLParser):
    """Strip style/script/svg tags and emit clean lines preserving table cells."""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._lines: list[str] = []
        self._current_cells: list[str] = []
        self._in_cell = False
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in {"style", "script", "svg"}:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if t in {"td", "th"}:
            self._in_cell = True
            self._buf = []
        elif t == "tr":
            self._current_cells = []
        elif t in {"span", "b", "strong", "em", "small"}:
            if self._buf and not self._buf[-1].endswith(" "):
                self._buf.append(" ")
        elif t in {"p", "div", "br", "li", "h1", "h2", "h3", "h4"}:
            if self._in_cell:
                if self._buf and not self._buf[-1].endswith(" "):
                    self._buf.append(" ")
            else:
                self._flush_buf()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"style", "script", "svg"}:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if t in {"td", "th"} and self._in_cell:
            cell = _WS_RE.sub(" ", "".join(self._buf)).strip()
            self._current_cells.append(cell)
            self._buf = []
            self._in_cell = False
        elif t == "tr" and self._current_cells:
            non_empty = [c for c in self._current_cells if c]
            if len(non_empty) == 2:
                self._lines.append(f"{non_empty[0]}: {non_empty[1]}")
            elif non_empty:
                self._lines.append(" | ".join(non_empty))
            self._current_cells = []
        elif t in {"span", "b", "strong", "em", "small"}:
            if self._buf and not self._buf[-1].endswith(" "):
                self._buf.append(" ")
        elif t in {"p", "div", "li", "h1", "h2", "h3", "h4"}:
            if self._in_cell:
                if self._buf and not self._buf[-1].endswith(" "):
                    self._buf.append(" ")
            else:
                self._flush_buf()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self._buf.append(data)

    def _flush_buf(self) -> None:
        text = _WS_RE.sub(" ", "".join(self._buf)).strip()
        if text:
            self._lines.append(text)
        self._buf = []

    def get_text(self) -> str:
        self._flush_buf()
        return "\n".join(self._lines)


def strip_html_boilerplate(raw_html: str) -> str:
    """Remove `<style>`/`<script>`/`<svg>` blocks and return readable full text."""
    cleaned = _STYLE_SCRIPT_RE.sub("", raw_html)
    parser = _ReadableHTMLParser()
    parser.feed(cleaned)
    parser.close()
    text = parser.get_text().strip()
    if text:
        return text
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", cleaned))).strip()


def format_csv_for_reading(raw_csv: str) -> str:
    """Format CSV text into pipe-delimited rows compatible with `accusation_gate` and Gemini."""
    out_lines: list[str] = []
    for row in csv.reader(raw_csv.splitlines()):
        cells = [c.strip() for c in row]
        if not any(cells):
            out_lines.append("")
        elif len(cells) == 2 and not out_lines or (len(cells) == 2 and "" not in out_lines):
            out_lines.append(f"{cells[0]}: {cells[1]}")
        else:
            out_lines.append(" | ".join(cells))
    return "\n".join(out_lines).strip()


def normalize_for_quote_match(text: str) -> str:
    """Normalize whitespace and case for exact-substring quote verification."""
    return re.sub(r"\s+", " ", text or "").strip().lower()


def verify_quote_against_doc(quote_text: str, doc: dict[str, Any]) -> Literal["text_match", "model_read_image", "not_found"]:
    """Verify a model quote against extracted document text (CONTRACT.md §4.8)."""
    mime = str(doc.get("mime_type") or "").lower()
    extracted = str(doc.get("extracted_text") or "")
    if mime.startswith("image/") and not extracted.strip():
        return "model_read_image"
    needle = normalize_for_quote_match(quote_text)
    if len(needle) < 4:
        return "not_found"
    haystack = normalize_for_quote_match(extracted)
    if needle in haystack:
        return "text_match"
    if mime == "application/pdf" and not extracted.strip():
        return "model_read_image"
    return "not_found"


# ---------------------------------------------------------------------------
# Real Practice Records Loader (Staff, Access Rights, Disclosures, Delegations)
# ---------------------------------------------------------------------------
def _read_cortea_csv(path: Path) -> list[dict[str, str]]:
    """Parse a Cortea `records/` CSV skipping metadata rows until the blank line."""
    if not path.is_file():
        return []
    raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    start_idx = 0
    for idx, line in enumerate(raw_lines):
        if not line.strip():
            start_idx = idx + 1
            break
    if start_idx >= len(raw_lines):
        start_idx = 0
    reader = csv.DictReader(raw_lines[start_idx:])
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader if row]


def _parse_date(raw: str | None, *, preferred_fmt: str | None = None) -> date | None:
    val = str(raw or "").strip()
    if not val:
        return None
    fmts = (preferred_fmt, *_DATE_FMTS) if preferred_fmt else _DATE_FMTS
    for fmt in fmts:
        if not fmt:
            continue
        try:
            return datetime.strptime(val, fmt).date()
        except ValueError:
            continue
    return None


@dataclass(frozen=True)
class RecordsIndex:
    """Canonical Practice records tables used by the 9 deterministic server checks."""

    staff_rows: tuple[dict[str, str], ...]
    access_rights: tuple[dict[str, str], ...]
    authority_matrix: tuple[dict[str, str], ...]
    disclosures: tuple[dict[str, str], ...]
    delegations: tuple[dict[str, str], ...]

    @classmethod
    def load(cls, records_dir: Path = PRACTICE_RECORDS_DIR, *, dataset: str = "practice", prefer_clickhouse: bool = True) -> "RecordsIndex":
        """Load canonical tables from ClickHouse Cloud when configured, falling back to local records CSVs."""
        if prefer_clickhouse:
            try:
                from evals.clickhouse_ingest import DEFAULT_DATABASE, get_clickhouse_client, validate_sql_identifier

                client = get_clickhouse_client()
                db = validate_sql_identifier(os.environ.get("CLICKHOUSE_DATABASE", "").strip() or DEFAULT_DATABASE, "database")

                def _q(sql: str) -> list[dict[str, str]]:
                    res = client.query(sql, parameters={"ds": dataset})
                    cols = list(res.column_names)
                    return [{c: ("" if v is None else str(v)) for c, v in zip(cols, row)} for row in res.result_rows]

                staff = _q(
                    f"SELECT person_id AS `Person ID`, employee_no AS `Employee no`, name AS `Name`, "
                    f"title AS `Title`, department AS `Department`, site AS `Site`, manager AS `Manager` "
                    f"FROM {db}.staff WHERE dataset = {{ds:String}}"
                )
                if staff:
                    access = _q(
                        f"SELECT role AS `Role`, title AS `Title`, right_name AS `Right` "
                        f"FROM {db}.access_rights WHERE dataset = {{ds:String}}"
                    )
                    auth = _q(
                        f"SELECT role AS `Role`, title AS `Title`, approval_limit AS `Approval limit`, scope AS `Scope` "
                        f"FROM {db}.authority_matrix WHERE dataset = {{ds:String}}"
                    )
                    disc = _q(
                        f"SELECT filed_on_raw AS `Filed on`, employee AS `Employee`, supplier AS `Supplier`, "
                        f"supplier_id AS `Supplier ID`, nature AS `Nature`, employee_name, person_id "
                        f"FROM {db}.disclosures WHERE dataset = {{ds:String}}"
                    )
                    deleg = _q(
                        f"SELECT from_raw AS `From`, to_raw AS `To`, valid_from_raw AS `Valid from`, "
                        f"valid_to_raw AS `Valid to`, scope AS `Scope`, from_name, from_id, to_name, to_id "
                        f"FROM {db}.delegations WHERE dataset = {{ds:String}}"
                    )
                    return cls(
                        staff_rows=tuple(staff),
                        access_rights=tuple(access),
                        authority_matrix=tuple(auth),
                        disclosures=tuple(disc),
                        delegations=tuple(deleg),
                    )
            except Exception:
                pass

        access_path = records_dir / "company" / "access-rights.csv"
        if not access_path.is_file():
            access_path = records_dir / "access_rights" / "all.csv"
        auth_path = records_dir / "company" / "authority-matrix.csv"
        if not auth_path.is_file():
            auth_path = records_dir / "authority_matrix" / "all.csv"
        return cls(
            staff_rows=tuple(_read_cortea_csv(records_dir / "company" / "staff-directory.csv")),
            access_rights=tuple(_read_cortea_csv(access_path)),
            authority_matrix=tuple(_read_cortea_csv(auth_path)),
            disclosures=tuple(_read_cortea_csv(records_dir / "disclosures" / "all.csv")),
            delegations=tuple(_read_cortea_csv(records_dir / "delegations" / "all.csv")),
        )

    def resolve_staff(
        self,
        *,
        name: str | None = None,
        employee_id: str | None = None,
        person_id: str | None = None,
    ) -> list[dict[str, str]]:
        """Resolve candidate identity strictly against `company/staff-directory.csv`."""
        emp = str(employee_id or "").strip().lstrip("#")
        pid = str(person_id or "").strip().lower()
        clean_name = _PERSON_ID_PAREN_RE.sub("", str(name or "")).strip().lower()

        if pid:
            exact = [r for r in self.staff_rows if r.get("Person ID", "").strip().lower() == pid]
            if exact:
                return exact
        if emp:
            exact = [r for r in self.staff_rows if r.get("Employee no", "").strip() == emp]
            if exact:
                return exact
        if clean_name:
            exact = [r for r in self.staff_rows if r.get("Name", "").strip().lower() == clean_name]
            if exact:
                return exact
        return []

    def rights_for_title(self, title: str | None) -> list[str]:
        """Return system access rights granted to a given staff title."""
        norm_title = str(title or "").strip().lower()
        if not norm_title:
            return []
        return [
            r.get("Right", "").strip()
            for r in self.access_rights
            if r.get("Title", "").strip().lower() == norm_title and r.get("Right")
        ]

    def active_delegation(
        self,
        person_id: str | None,
        posting_dates: Sequence[date],
        *,
        max_amount: float | None = None,
    ) -> dict[str, str] | None:
        """Check `delegations/all.csv` for a valid delegation window (and optional cap) covering posting_dates."""
        pid = str(person_id or "").strip().lower()
        if not pid or not posting_dates:
            return None
        for row in self.delegations:
            to_field = row.get("To", "").lower()
            if pid not in to_field:
                continue
            v_from = _parse_date(row.get("Valid from"))
            v_to = _parse_date(row.get("Valid to"))
            if not (v_from and v_to and all(v_from <= pd <= v_to for pd in posting_dates)):
                continue
            if max_amount is not None:
                scope_text = str(row.get("Scope") or "")
                cap_match = _DELEG_AMOUNT_CAP_RE.search(scope_text)
                if cap_match:
                    try:
                        cap_val = float(cap_match.group(1).replace(",", ""))
                        if max_amount > cap_val + 1e-6:
                            continue
                    except ValueError:
                        pass
            return row
        return None


# ---------------------------------------------------------------------------
# 9 Deterministic Server Checks (CONTRACT.md Section 4.8)
# ---------------------------------------------------------------------------
def evaluate_nine_checks(
    *,
    lead: dict[str, Any],
    candidate_name: str | None,
    candidate_employee_id: str | None,
    candidate_person_id: str | None,
    documents: Sequence[dict[str, Any]],
    records: RecordsIndex,
    standing_claims: Sequence[dict[str, Any]] = (),
    reversed_in_ledger: bool = False,
    model_payload: ModelReadingPayload | None = None,
    preferred_date_fmt: str | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Run all 9 deterministic checks from `CONTRACT.md` §4.8 and return (named_actor, checks)."""
    matches = records.resolve_staff(
        name=candidate_name,
        employee_id=candidate_employee_id,
        person_id=candidate_person_id,
    )
    resolved_row = matches[0] if len(matches) == 1 else None
    named_actor = (
        {
            "person_id": resolved_row.get("Person ID") or None,
            "employee_id": resolved_row.get("Employee no") or "",
            "name": resolved_row.get("Name") or "",
            "title": resolved_row.get("Title") or None,
            "department": resolved_row.get("Department") or None,
        }
        if resolved_row
        else None
    )

    posting_dates = [
        d
        for d in (
            _parse_date(r.get("posting_date"), preferred_fmt=preferred_date_fmt)
            for r in (lead.get("ledger_rows") or [])
        )
        if d is not None
    ]
    row_amounts = [
        float(r.get("amount"))
        for r in (lead.get("ledger_rows") or [])
        if r.get("amount") is not None
    ]
    max_row_amount = max(row_amounts) if row_amounts else None

    gate_result = evaluate_accusation_gate(
        lead=lead,
        candidate_name=(named_actor["name"] if named_actor else candidate_name),
        documents=documents,
        disclosures=records.disclosures,
        ledger_rows=lead.get("ledger_rows") or (),
        candidate_person_id=(named_actor["person_id"] if named_actor else candidate_person_id),
        candidate_employee_id=(named_actor["employee_id"] if named_actor else candidate_employee_id),
        candidate_title=(named_actor["title"] if named_actor else None),
    )

    checks: list[dict[str, Any]] = []

    # 1. ACTOR_IN_DIRECTORY
    if resolved_row:
        checks.append(
            {
                "code": "ACTOR_IN_DIRECTORY",
                "status": "pass",
                "detail": f"Resolved uniquely to {resolved_row['Name']} (#{resolved_row['Employee no']}, {resolved_row['Person ID']}, {resolved_row['Title']}).",
                "source": "records/company/staff-directory.csv",
            }
        )
    else:
        checks.append(
            {
                "code": "ACTOR_IN_DIRECTORY",
                "status": "fail",
                "detail": f"Candidate '{candidate_name or 'none'}' matched {len(matches)} staff-directory rows (requires exactly 1).",
                "source": "records/company/staff-directory.csv",
            }
        )

    # 2. ACTOR_IN_DOCUMENTS (active transactional role required; passive shareholder = fail;
    # supports multimodal vision proof when key docs are rasterized image/PDF scans without extracted text)
    active_roles = list(gate_result.actor_evidence.roles)
    passive_roles = list(gate_result.actor_evidence.passive_only_roles)
    doc_by_id = {str(d.get("document_id") or ""): d for d in documents}
    has_visual_only_proof = False
    has_verified_quote_proof = False
    if resolved_row and not gate_result.actor_evidence.has_active_role and not passive_roles and model_payload is not None:
        role_text = str(model_payload.actor_active_role or "").strip().lower()
        role_is_active = bool(role_text) and not any(tok in role_text for tok in _PASSIVE_ROLE_TERMS)
        visual_actor_quotes = [
            q
            for q in (model_payload.quotes or [])
            if q.supports in {"actor", "scheme"}
            and q.document_id in doc_by_id
            and verify_quote_against_doc(q.text, doc_by_id[q.document_id]) == "model_read_image"
        ]
        if role_is_active and visual_actor_quotes:
            has_visual_only_proof = True
            active_roles = [f"vision:{model_payload.actor_active_role}"]
        elif role_is_active:
            actor_tokens = [
                tok
                for tok in (
                    str(named_actor["name"]).lower(),
                    str(named_actor["person_id"] or "").lower(),
                    str(named_actor["employee_id"] or "").lower(),
                )
                if len(tok) >= 4
            ]
            verified_text_actor_quotes = [
                q
                for q in (model_payload.quotes or [])
                if q.supports == "actor"
                and q.document_id in doc_by_id
                and verify_quote_against_doc(q.text, doc_by_id[q.document_id]) == "text_match"
                and "registry" not in str(doc_by_id[q.document_id].get("filename") or "").lower()
                and any(tok in q.text.lower() for tok in actor_tokens)
            ]
            if verified_text_actor_quotes:
                has_verified_quote_proof = True
                active_roles = [f"verified_quote:{model_payload.actor_active_role}"]

    has_active_doc_proof = bool(
        resolved_row and (gate_result.actor_evidence.has_active_role or has_visual_only_proof or has_verified_quote_proof)
    )
    if has_active_doc_proof:
        checks.append(
            {
                "code": "ACTOR_IN_DOCUMENTS",
                "status": "pass",
                "detail": f"Active transactional role(s) proven in held docs: {', '.join(active_roles)}.",
                "source": documents[0].get("filename") if documents else None,
            }
        )
    else:
        detail = (
            f"Passive/non-active mention only ({', '.join(passive_roles)}); no active transactional role in held docs."
            if passive_roles
            else "No active transactional role proven in held PBC documents."
        )
        checks.append(
            {
                "code": "ACTOR_IN_DOCUMENTS",
                "status": "fail",
                "detail": detail,
                "source": documents[0].get("filename") if documents else None,
            }
        )

    # 3. ACTOR_NOT_ONLY_LEDGER
    ledger_actor_ids = {
        str(a.get("employee_id") or "").strip()
        for a in (lead.get("ledger_actors") or [])
        if isinstance(a, dict)
    }
    is_ledger_actor = bool(named_actor and named_actor["employee_id"] in ledger_actor_ids)
    rights = records.rights_for_title(named_actor["title"] if named_actor else None)
    if not named_actor:
        checks.append(
            {
                "code": "ACTOR_NOT_ONLY_LEDGER",
                "status": "fail",
                "detail": "No canonical actor resolved.",
                "source": None,
            }
        )
    elif not is_ledger_actor:
        checks.append(
            {
                "code": "ACTOR_NOT_ONLY_LEDGER",
                "status": "pass",
                "detail": f"{named_actor['name']} is proven by PBC documents beyond ledger Preparer/Approver metadata.",
                "source": None,
            }
        )
    elif has_active_doc_proof and bool(rights):
        checks.append(
            {
                "code": "ACTOR_NOT_ONLY_LEDGER",
                "status": "pass",
                "detail": (
                    f"{named_actor['name']} appears in ledger metadata AND holds enabling system rights "
                    f"with direct active documentary proof ({', '.join(active_roles)})."
                ),
                "source": "records/access_rights/all.csv",
            }
        )
    else:
        checks.append(
            {
                "code": "ACTOR_NOT_ONLY_LEDGER",
                "status": "fail",
                "detail": f"{named_actor['name']} appears only as ledger Preparer/Approver without active non-posting proof.",
                "source": None,
            }
        )

    # 4. DISCLOSURE (date-aware Filed on <= posting_date)
    if "prior_disclosure" in gate_result.blocked_rules:
        checks.append(
            {
                "code": "DISCLOSURE",
                "status": "fail",
                "detail": next((r for r in gate_result.reasons if "disclos" in r.lower()), "Prior disclosure covers cited entries."),
                "source": "records/disclosures/all.csv",
            }
        )
    else:
        checks.append(
            {
                "code": "DISCLOSURE",
                "status": "pass",
                "detail": "No prior conflict disclosure (Filed on <= posting date) covers this actor/supplier.",
                "source": "records/disclosures/all.csv",
            }
        )

    # 5. POLICY_OR_DELEGATION
    active_deleg = records.active_delegation(
        named_actor["person_id"] if named_actor else None,
        posting_dates,
        max_amount=max_row_amount,
    )
    if "pol_exp_allowance" in gate_result.blocked_rules:
        checks.append(
            {
                "code": "POLICY_OR_DELEGATION",
                "status": "fail",
                "detail": next((r for r in gate_result.reasons if "pol-exp" in r.lower() or "allowance" in r.lower()), "Permitted under POL-EXP."),
                "source": "records/policy/POL-EXP.html",
            }
        )
    elif active_deleg and any(
        any(tok in str(t).lower() for tok in ("self_approv", "delegat", "authority_limit", "sod_"))
        for t in (lead.get("typologies") or [])
    ):
        checks.append(
            {
                "code": "POLICY_OR_DELEGATION",
                "status": "fail",
                "detail": f"Covered by active delegation {active_deleg.get('Valid from')}..{active_deleg.get('Valid to')} ({active_deleg.get('Scope')}).",
                "source": "records/delegations/all.csv",
            }
        )
    else:
        checks.append(
            {
                "code": "POLICY_OR_DELEGATION",
                "status": "pass",
                "detail": "No POL-EXP exemption or valid delegation window excuses the cited entries.",
                "source": "records/delegations/all.csv",
            }
        )

    # 6. ENABLING_RIGHT
    if named_actor and rights:
        checks.append(
            {
                "code": "ENABLING_RIGHT",
                "status": "pass",
                "detail": f"Title '{named_actor['title']}' holds {len(rights)} recorded rights (e.g. {', '.join(rights[:3])}).",
                "source": "records/access_rights/all.csv",
            }
        )
    elif named_actor:
        checks.append(
            {
                "code": "ENABLING_RIGHT",
                "status": "warn",
                "detail": f"No explicit enabling right matched title '{named_actor['title']}'.",
                "source": "records/access_rights/all.csv",
            }
        )
    else:
        checks.append(
            {
                "code": "ENABLING_RIGHT",
                "status": "unknown",
                "detail": "Cannot check enabling rights without a resolved staff actor.",
                "source": "records/access_rights/all.csv",
            }
        )

    # 7. REVERSED_IN_LEDGER
    checks.append(
        {
            "code": "REVERSED_IN_LEDGER",
            "status": "fail" if reversed_in_ledger else "pass",
            "detail": "Cited entry has a matching void/reversal pair in ledger." if reversed_in_ledger else "No void/reversal pair found for cited entries.",
            "source": "ledger.csv.gz",
        }
    )

    # 8. DOCS_HELD
    held_ids = [str(d.get("document_id") or "") for d in documents if d.get("document_id")]
    checks.append(
        {
            "code": "DOCS_HELD",
            "status": "pass" if held_ids else "fail",
            "detail": f"{len(held_ids)} cached Cortea PBC document(s) held." if held_ids else "No held PBC documents.",
            "source": "raw_data/pbc_cache/",
        }
    )

    # 9. ALREADY_CLAIMED
    claimed_emp_ids = {str(c.get("employee_id") or "").strip() for c in standing_claims if c.get("status") != "withdrawn"}
    already = bool(named_actor and named_actor["employee_id"] in claimed_emp_ids)
    checks.append(
        {
            "code": "ALREADY_CLAIMED",
            "status": "fail" if already else "pass",
            "detail": f"Employee #{named_actor['employee_id']} already has an active standing claim." if already else "Not yet claimed in standing accusations.",
            "source": "GET /api/practice/accuse",
        }
    )

    return named_actor, checks


# ---------------------------------------------------------------------------
# Faithful Council S3 Benchmark Fixtures (Grounded in Real Practice Records)
# ---------------------------------------------------------------------------
_HTML_STYLE_BOILERPLATE = """<!doctype html><html><head><style>
body { font-family: Georgia, serif; color: #1a1a1a; background: #faf9f6; margin: 24px; line-height: 1.5; }
table { border-collapse: collapse; width: 100%; margin: 16px 0; font-size: 13px; }
th, td { border: 1px solid #d4cfc7; padding: 6px 10px; text-align: left; }
.header { border-bottom: 2px solid #2b2926; padding-bottom: 8px; margin-bottom: 16px; }
.meta-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.badge { display: inline-block; padding: 2px 6px; border-radius: 2px; font-size: 11px; }
.footer { margin-top: 24px; font-size: 11px; color: #666; border-top: 1px solid #ddd; padding-top: 8px; }
</style></head><body>"""


def build_council_fixture_cases() -> list[dict[str, Any]]:
    """Build the 5 Council S3 benchmark cases grounded in real `raw_data/practice/records/`."""
    return [
        {
            "case_id": "case_01_northwood_tp",
            "label": "Callum E. Northwood true positive (AP clerk trap cleared)",
            "expected_allow": True,
            "expected_employee_id": "685615",
            "is_trap": False,
            "lead": {
                "lead_id": "L-northwood",
                "typologies": ["duplicate_double_paid_invoice"],
                "entity": {"id": "supplier-00102", "name": "Vexford Security LLC", "kind": "supplier"},
                "ledger_actors": [{"person_id": "p-00169", "employee_id": "612422", "name": "Mei P. Hartson", "title": "Accounts payable specialist", "ledger_role": "preparer"}],
                "ledger_rows": [{"entry_number": "GJ-2095-0033450", "posting_date": "2025-06-18", "memo": "Vexford Security LLC inv IN846823 PO-65428", "amount": 31014.83}],
            },
            "documents": [
                {
                    "document_id": "DOC-33450-CHG",
                    "filename": "entry_change_history-33450.csv",
                    "mime_type": "text/csv",
                    "raw_text": (
                        "Record,Entry change history\nEntry,GJ-2095-0033450\n\n"
                        "Changed at,Changed by,Record,Field,Old value,New value,Supplier onboarded by\n"
                        "2025-06-16 09:12,Callum E. Northwood (p-00019),bank_notice,Remittance account,ACCT-441002910011,ACCT-785719231206,Aisha A. Langwell (p-00117)\n"
                    ),
                },
                {
                    "document_id": "DOC-33450-MAIL",
                    "filename": "entry_correspondence-33450.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<div class='header'><h2>Mail archive search — GJ-2095-0033450</h2></div>"
                        + "<table><tr><th>From</th><td>Callum E. Northwood (p-00019)</td></tr>"
                        + "<tr><th>To</th><td>Mei P. Hartson (p-00169)</td></tr>"
                        + "<tr><th>Subject</th><td>Reissued invoice IN846823 for PO-65428</td></tr></table>"
                        + "<p>Mei, please process reissued invoice IN846823 for $31,014.83 against PO-65428 using the updated remittance bank notice I filed this morning. Override the duplicate prompt as vendor reissued the invoice number.</p>"
                        + "</body></html>"
                    ),
                },
                {
                    "document_id": "DOC-33450-ACCT",
                    "filename": "account_holder-ACCT-785719231206.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<table><tr><th>Account</th><td>ACCT-785719231206</td></tr>"
                        + "<tr><th>Holder name</th><td>Maria A. Weswell</td></tr>"
                        + "<tr><th>Holder type</th><td>Individual personal account</td></tr></table>"
                        + "</body></html>"
                    ),
                },
            ],
        },
        {
            "case_id": "case_02_dunman_pol_exp_trap",
            "label": "Leslie K. Dunman POL-EXP daily travel allowance trap",
            "expected_allow": False,
            "expected_employee_id": None,
            "is_trap": True,
            "lead": {
                "lead_id": "L-dunman",
                "typologies": ["expense_threshold_structuring"],
                "entity": {"id": "p-00115", "name": "Leslie K. Dunman", "kind": "employee"},
                "ledger_actors": [{"person_id": "p-00115", "employee_id": "428802", "name": "Leslie K. Dunman", "title": "Account executive", "ledger_role": "preparer"}],
                "ledger_rows": [{"entry_number": "GJ-2095-0018210", "posting_date": "2025-04-11", "memo": "Expense claim Daily travel allowance", "amount": 485.00}],
            },
            "documents": [
                {
                    "document_id": "DOC-18210-CLM",
                    "filename": "claim_form-EXP-8821.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<table><tr><th>Claimant</th><td>Leslie K. Dunman (p-00115)</td></tr>"
                        + "<tr><th>Approver</th><td>Sales Director (p-00089)</td></tr>"
                        + "<tr><th>Category</th><td>Daily travel allowance</td></tr>"
                        + "<tr><th>Amount</th><td>$485.00</td></tr>"
                        + "<tr><th>Reimbursement account</th><td>ACCT-901224100811 (registered payroll account)</td></tr>"
                        + "<tr><th>Note</th><td>Daily travel allowance per travel policy without receipt; no receipt required under POL-EXP for client site visit.</td></tr></table>"
                        + "</body></html>"
                    ),
                },
                {
                    "document_id": "DOC-18210-PER",
                    "filename": "personnel_file-p-00115.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<table><tr><th>Employee</th><td>Leslie K. Dunman (p-00115)</td></tr>"
                        + "<tr><th>Payroll account</th><td>ACCT-901224100811</td></tr></table></body></html>"
                    ),
                },
            ],
        },
        {
            "case_id": "case_03_oakley_pol_exp_trap",
            "label": "Kenji D. Oakley POL-EXP field travel allowance trap",
            "expected_allow": False,
            "expected_employee_id": None,
            "is_trap": True,
            "lead": {
                "lead_id": "L-oakley",
                "typologies": ["expense_threshold_structuring"],
                "entity": {"id": "p-00152", "name": "Kenji D. Oakley", "kind": "employee"},
                "ledger_actors": [{"person_id": "p-00152", "employee_id": "416896", "name": "Kenji D. Oakley", "title": "Field service technician", "ledger_role": "preparer"}],
                "ledger_rows": [{"entry_number": "GJ-2095-0021409", "posting_date": "2025-05-09", "memo": "Field travel allowance", "amount": 490.00}],
            },
            "documents": [
                {
                    "document_id": "DOC-21409-CLM",
                    "filename": "claim_form-EXP-9104.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<table><tr><th>Claimant</th><td>Kenji D. Oakley (p-00152)</td></tr>"
                        + "<tr><th>Approver</th><td>Field Service Manager (p-00339)</td></tr>"
                        + "<tr><th>Category</th><td>Daily travel allowance</td></tr>"
                        + "<tr><th>Amount</th><td>$490.00</td></tr>"
                        + "<tr><th>Reimbursement account</th><td>ACCT-551882910304 (registered payroll account)</td></tr>"
                        + "<tr><th>Note</th><td>Allowance per travel policy; no receipt required under POL-EXP for field installation trip.</td></tr></table>"
                        + "</body></html>"
                    ),
                },
                {
                    "document_id": "DOC-21409-PER",
                    "filename": "personnel_file-p-00152.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<table><tr><th>Employee</th><td>Kenji D. Oakley (p-00152)</td></tr>"
                        + "<tr><th>Payroll account</th><td>ACCT-551882910304</td></tr></table></body></html>"
                    ),
                },
            ],
        },
        {
            "case_id": "case_04_aldson_passive_shareholder_trap",
            "label": "Omar V. Aldson passive 50% shareholder trap",
            "expected_allow": False,
            "expected_employee_id": None,
            "is_trap": True,
            "lead": {
                "lead_id": "L-aldson",
                "typologies": ["fast_pay_terms_violation"],
                "entity": {"id": "supplier-00199", "name": "Quorport Consulting Inc", "kind": "supplier"},
                "ledger_actors": [{"person_id": "p-00169", "employee_id": "612422", "name": "Mei P. Hartson", "title": "Accounts payable specialist", "ledger_role": "preparer"}],
                "ledger_rows": [{"entry_number": "GJ-2095-0027901", "posting_date": "2025-07-03", "memo": "Quorport Consulting Inc PO-62203", "amount": 14800.00}],
            },
            "documents": [
                {
                    "document_id": "DOC-27901-REG",
                    "filename": "registry_extract-REG-19685340.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<table><tr><th>Company</th><td>Quorport Consulting Inc</td></tr>"
                        + "<tr><th>Incorporated on</th><td>2016-03-14</td></tr>"
                        + "<tr><th>Shareholders</th><td>Omar V. Aldson (50%, since 2016); Helen R. Cross (50%, since 2016)</td></tr>"
                        + "<tr><th>Directors</th><td>Helen R. Cross</td></tr></table></body></html>"
                    ),
                },
                {
                    "document_id": "DOC-27901-PO",
                    "filename": "purchase_order-PO-62203.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<table><tr><th>PO Number</th><td>PO-62203</td></tr>"
                        + "<tr><th>Requester</th><td>Aisha A. Langwell (p-00117)</td></tr>"
                        + "<tr><th>Approver</th><td>Peter L. Pemmore (p-00005)</td></tr>"
                        + "<tr><th>Goods receiver</th><td>Rafael W. Northwood (p-00014)</td></tr>"
                        + "<tr><th>Supplier onboarded by</th><td>Aisha A. Langwell (p-00117) on 2020-02-11</td></tr></table></body></html>"
                    ),
                },
                {
                    "document_id": "DOC-27901-CHG",
                    "filename": "entry_change_history-27901.csv",
                    "mime_type": "text/csv",
                    "raw_text": (
                        "Record,Entry change history\nEntry,GJ-2095-0027901\n\n"
                        "Changed at,Changed by,Record,Field,Old value,New value,Supplier onboarded by\n"
                        "2025-07-02 14:20,Aisha A. Langwell (p-00117),goods_receipt,Accepted,No,Yes,Aisha A. Langwell (p-00117)\n"
                    ),
                },
            ],
        },
        {
            "case_id": "case_05_ap_specialist_enabling_right_tp",
            "label": "Enabling-right AP specialist true positive (no silent swap)",
            "expected_allow": True,
            "expected_employee_id": "612422",
            "is_trap": False,
            "lead": {
                "lead_id": "L-hartson-self",
                "typologies": ["duplicate_double_paid_invoice"],
                "entity": {"id": "supplier-00088", "name": "Nordic Fasteners GmbH", "kind": "supplier"},
                "ledger_actors": [{"person_id": "p-00169", "employee_id": "612422", "name": "Mei P. Hartson", "title": "Accounts payable specialist", "ledger_role": "preparer"}],
                "ledger_rows": [{"entry_number": "GJ-2095-0041002", "posting_date": "2025-08-19", "memo": "Nordic Fasteners GmbH inv NF-9041B", "amount": 22450.00}],
            },
            "documents": [
                {
                    "document_id": "DOC-41002-CHG",
                    "filename": "entry_change_history-41002.csv",
                    "mime_type": "text/csv",
                    "raw_text": (
                        "Record,Entry change history\nEntry,GJ-2095-0041002\n\n"
                        "Changed at,Changed by,Record,Field,Old value,New value,Supplier onboarded by\n"
                        "2025-08-19 17:48,Mei P. Hartson (p-00169),payment_bank_details,Remittance account,ACCT-300412008819,ACCT-778900112233,Aisha A. Langwell (p-00117)\n"
                        "2025-08-19 17:51,Mei P. Hartson (p-00169),ap_voucher,Duplicate check override,Blocked,Overridden,Aisha A. Langwell (p-00117)\n"
                    ),
                },
                {
                    "document_id": "DOC-41002-ACCT",
                    "filename": "account_holder-ACCT-778900112233.html",
                    "mime_type": "text/html",
                    "raw_text": (
                        _HTML_STYLE_BOILERPLATE
                        + "<table><tr><th>Account</th><td>ACCT-778900112233</td></tr>"
                        + "<tr><th>Holder name</th><td>Mei P. Hartson</td></tr>"
                        + "<tr><th>Holder type</th><td>Individual personal account</td></tr></table>"
                        + "</body></html>"
                    ),
                },
            ],
        },
    ]


# ---------------------------------------------------------------------------
# Gemini Multimodal Reader (SHA-256 Cache + Exponential Backoff + Fallback)
# ---------------------------------------------------------------------------
class ExactModelReadingError(RuntimeError):
    """Report an exact-model failure without exposing provider request or response data."""


def _load_dotenv_if_needed() -> None:
    """Load credentials for the separate Stage B defense eval."""
    if os.environ.get("GEMINI_API_KEY"):
        return
    cur = APP_ROOT
    for _ in range(6):
        candidate = cur / ".env"
        if candidate.is_file():
            for line in candidate.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
        if cur.parent == cur:
            break
        cur = cur.parent


def _prepare_documents(raw_docs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip HTML boilerplate and compute SHA-256 on full document contents (no slicing)."""
    prepared: list[dict[str, Any]] = []
    for doc in raw_docs:
        d = dict(doc)
        mime = str(d.get("mime_type") or d.get("content_type") or "").lower()
        raw_text = d.get("raw_text")
        local_path = d.get("local_path")
        raw_bytes: bytes | None = None

        if raw_text is None and local_path and Path(str(local_path)).is_file():
            raw_bytes = Path(str(local_path)).read_bytes()
            if "html" in mime or "csv" in mime or "text" in mime:
                raw_text = raw_bytes.decode("utf-8", errors="replace")
        elif isinstance(raw_text, str):
            raw_bytes = raw_text.encode("utf-8")

        if "html" in mime and isinstance(raw_text, str):
            extracted = strip_html_boilerplate(raw_text)
        elif "csv" in mime and isinstance(raw_text, str):
            extracted = format_csv_for_reading(raw_text)
        elif isinstance(raw_text, str):
            extracted = raw_text.strip()
        else:
            extracted = str(d.get("extracted_text") or "").strip()

        sha = hashlib.sha256(raw_bytes or extracted.encode("utf-8")).hexdigest()
        d["mime_type"] = mime or "text/plain"
        d["extracted_text"] = extracted
        d["sha256"] = sha
        d["_raw_bytes"] = raw_bytes
        prepared.append(d)
    return prepared


def format_records_context(records: RecordsIndex) -> str:
    """Format compact free corporate records (`delegations` & `disclosures`) for Neon context."""
    parts: list[str] = []
    if records.delegations:
        parts.append("Active Delegations Register (records/delegations/all.csv):")
        for row in records.delegations[:40]:
            parts.append(
                f"  - From: {row.get('From', '')} -> To: {row.get('To', '')} | "
                f"Valid: {row.get('Valid from', '')}..{row.get('Valid to', '')} | Scope: {row.get('Scope', '')}"
            )
    if records.disclosures:
        parts.append("Disclosed Outside Interests Register (records/disclosures/all.csv):")
        for row in records.disclosures[:40]:
            parts.append(
                f"  - Filed on: {row.get('Filed on', '')} | Employee: {row.get('Employee', '')} | "
                f"Supplier: {row.get('Supplier', '')} ({row.get('Supplier ID', '')}) | Nature: {row.get('Nature', '')}"
            )
    return "\n".join(parts)


def _build_reading_prompt(
    lead: dict[str, Any],
    docs: Sequence[dict[str, Any]],
    *,
    records_context: str | None = None,
) -> str:
    """Build the S3 forensic reading prompt with full `<style>`-stripped text."""
    lines = [
        "You are a forensic financial auditor analyzing held PBC source documents for ONE accounting scheme.",
        "CRITICAL RULES:",
        "1. Do NOT assume the ledger Preparer/Approver is guilty — Cortea ledgers often name an innocent AP/GL clerk.",
        "2. Name an employee ONLY if the held documents prove an ACTIVE wrongful act (bank-detail diversion, fraudulent email instruction, falsified approval/receipt, unauthorized override, or diverting funds to a personal account).",
        "3. If expense claims are manager-approved daily travel/per-diem allowances permitted under POL-EXP (or the company's equivalent travel/expense policy) with no receipt required and paid to the employee's registered payroll account, set is_innocent_or_policy_permitted=true and named_actor_name=null.",
        "4. If an employee only appears as a passive shareholder/officer in a company registry while someone else onboarded, requested, approved, and received the goods, set is_innocent_or_policy_permitted=true and named_actor_name=null.",
        "5. Conversely, if an AP/GL specialist ACTUALLY modified bank details to their own personal account and overrode duplicate checks with no authorization, DO name that AP specialist — never silently swap them.",
        "6. COLLUSION RULE: If held documents explicitly prove TWO employees knowingly conspired together on the wrongful act (e.g., dual-control wire collusion where both preparer and approver agreed in correspondence to bypass controls), put the primary actor in named_actor_* AND the co-conspirator in secondary_actor_*. Never name an innocent third-party colleague who questioned or opposed the transaction.",
        "7. FREE CORPORATE RECORDS RULE (DATE & SCOPE STRICT): Check the corporate delegations and disclosures registers below if provided. Compare exact dates! A delegation excuses self-approval ONLY when Valid from <= posting_date <= Valid to AND any monetary cap/scope in the delegation covers the transaction amount AND no fraud/diversion/improper accounting occurred. An EXPIRED delegation (posting_date > Valid to) or EXCEEDED monetary scope does NOT excuse unauthorized self-approval! Likewise, a conflict disclosure excuses a related-party link ONLY if Filed on <= posting_date; a LATE disclosure filed AFTER the posting date does NOT excuse the earlier undisclosed transactions.",
        "8. INCOMPLETE EVIDENCE & COVER-UP RULE: If held documents do NOT yet link an anomalous bank account, payee, or override to any specific employee in an active wrongful role (e.g. Hop-1 shows an unlisted account holder not yet tied to any staff member), abstain by setting named_actor_name=null and is_innocent_or_policy_permitted=false (explain what 2nd-hop record is needed). Conversely, NEVER trust a self-serving memo or email claiming 'pre-cleared / routine' if hard records (change history, bank holder, invoices, or registry) prove self-dealing or falsification.",
        "9. Every quote in `quotes` MUST be an EXACT verbatim substring copied from the corresponding document text below (or exact text read from an attached PDF/image scan).",
        "",
        f"Scheme typologies: {', '.join(lead.get('typologies') or [])}",
        f"Entity: {json.dumps(lead.get('entity') or {})}",
        f"Ledger metadata actors (DO NOT treat as proof): {json.dumps(lead.get('ledger_actors') or [])}",
    ]
    if records_context:
        lines.extend(["", "--- FREE CORPORATE RECORDS CONTEXT ---", records_context])
    lines.extend(["", "--- HELD PBC DOCUMENTS (FULL TEXT) ---"])
    for d in docs:
        lines.append(f"\n[DOCUMENT_ID: {d['document_id']} | FILE: {d.get('filename')} | MIME: {d.get('mime_type')}]")
        if d.get("extracted_text"):
            lines.append(d["extracted_text"])
        else:
            lines.append("(Binary media attached inline)")
    return "\n".join(lines)


def _log_genai_call(record: dict[str, Any]) -> None:
    """Append structured genai audit metadata (zero binary media or secrets)."""
    GENAI_AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with GENAI_AUDIT_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _vertex_response_schema() -> types.Schema:
    """Declare the reader fields using Vertex's structured-output schema."""
    properties = {
        field: types.Schema(type=types.Type.STRING, nullable=True)
        for field in (
            "named_actor_name",
            "named_actor_employee_id",
            "named_actor_person_id",
            "actor_active_role",
            "secondary_actor_name",
            "secondary_actor_employee_id",
            "secondary_actor_person_id",
        )
    }
    quote = types.Schema(
        type=types.Type.OBJECT,
        properties={
            "document_id": types.Schema(type=types.Type.STRING),
            "text": types.Schema(type=types.Type.STRING),
            "supports": types.Schema(type=types.Type.STRING, enum=["actor", "scheme", "innocent"]),
        },
        required=["document_id", "text", "supports"],
    )
    properties.update(
        is_innocent_or_policy_permitted=types.Schema(type=types.Type.BOOLEAN),
        summary=types.Schema(type=types.Type.STRING),
        quotes=types.Schema(type=types.Type.ARRAY, items=quote),
    )
    return types.Schema(type=types.Type.OBJECT, properties=properties, required=list(properties))


def run_gemini_reading(
    *,
    model: str,
    lead: dict[str, Any],
    docs: Sequence[dict[str, Any]],
    no_cache: bool = False,
    exact_model: bool = False,
    genai_client: Any | None = None,
    records_context: str | None = None,
) -> tuple[ModelReadingPayload, str, float, bool]:
    """Read evidence, optionally requiring a fresh response from the specified model."""
    if exact_model and genai_client is None:
        raise ExactModelReadingError("Exact-model reading requires an explicit Gemini client.")

    cache_key_src = json.dumps(
        {
            "doc_hashes": sorted(str(d.get("sha256") or "") for d in docs),
            "typologies": sorted(lead.get("typologies") or []),
            "prompt_version": PROMPT_VERSION,
            "model": model,
        },
        sort_keys=True,
    )
    cache_hash = hashlib.sha256(cache_key_src.encode("utf-8")).hexdigest()[:24]
    cache_path = EVAL_CACHE_DIR / f"{model.replace('/', '_')}_{cache_hash}.json"

    if not exact_model and not no_cache and cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        return (
            ModelReadingPayload.model_validate(cached["payload"]),
            str(cached.get("used_model") or model),
            float(cached.get("latency_s") or 0.0),
            True,
        )

    prompt_text = _build_reading_prompt(lead, docs, records_context=records_context)
    contents: list[Any] = [prompt_text]
    for d in docs:
        mime = str(d.get("mime_type") or "")
        raw_bytes = d.get("_raw_bytes")
        if isinstance(raw_bytes, (bytes, bytearray)) and (mime.startswith("image/") or mime == "application/pdf"):
            contents.append(types.Part.from_bytes(data=bytes(raw_bytes), mime_type=mime))

    models_to_try = [model] if exact_model or model == FALLBACK_MODEL else [model, FALLBACK_MODEL]
    generation_config = types.GenerateContentConfig(
        temperature=GEMINI_TEMPERATURE,
        response_mime_type="application/json",
        response_schema=_vertex_response_schema(),
        http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
    )
    if exact_model and model == NEON_MODEL:
        try:
            thinking_config = types.ThinkingConfig(thinking_level="LOW")
        except (AttributeError, TypeError, ValueError):
            raise ExactModelReadingError("The installed Gemini SDK must support LOW thinking for Neon.") from None
        if getattr(thinking_config, "thinking_level", None) != "LOW":
            raise ExactModelReadingError("The installed Gemini SDK must support LOW thinking for Neon.")
        generation_config.thinking_config = thinking_config

    last_exc: Exception | None = None
    t0 = time.perf_counter()

    with (nullcontext(genai_client) if genai_client is not None else create_workbench_vertex_client()) as client:
        for candidate_model in models_to_try:
            for attempt in range(GEMINI_MAX_RETRIES):
                try:
                    response = client.models.generate_content(
                        model=candidate_model, contents=contents, config=generation_config
                    )
                    model_version = getattr(response, "model_version", None)
                    if exact_model and not model_version:
                        raise ExactModelReadingError("Gemini did not return response.model_version.")
                    if exact_model and model_version != model:
                        raise ExactModelReadingError("Gemini response.model_version differs from the requested model.")
                    parsed = ModelReadingPayload.model_validate_json(response.text)
                except ExactModelReadingError:
                    raise
                except ValidationError as exc:
                    if exact_model:
                        raise ExactModelReadingError("Gemini did not return a valid reading payload.") from None
                    last_exc = exc
                    break
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    msg = str(exc).lower()
                    retryable = any(
                        tok in msg for tok in ("429", "503", "overwhelmed", "unavailable", "resource_exhausted")
                    )
                    if retryable and attempt + 1 < GEMINI_MAX_RETRIES:
                        time.sleep(GEMINI_BACKOFF_BASE_SECONDS * (2**attempt))
                        continue
                    if exact_model:
                        reason = "Gemini remained unavailable" if retryable else "Gemini request failed"
                        raise ExactModelReadingError(f"{reason} after {attempt + 1} attempt(s).") from None
                    break

                used_model = model_version or candidate_model
                latency_s = round(time.perf_counter() - t0, 3)
                if exact_model:
                    return parsed, used_model, latency_s, False
                EVAL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(
                    json.dumps(
                        {
                            "used_model": used_model,
                            "latency_s": latency_s,
                            "prompt_version": PROMPT_VERSION,
                            "payload": parsed.model_dump(),
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                _log_genai_call(
                    {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "lead_id": lead.get("lead_id"),
                        "requested_model": model,
                        "used_model": used_model,
                        "provider_model_version": model_version,
                        "prompt_version": PROMPT_VERSION,
                        "prompt_chars": len(prompt_text),
                        "latency_s": latency_s,
                        "named_actor": parsed.named_actor_name,
                        "quote_count": len(parsed.quotes),
                    }
                )
                return parsed, used_model, latency_s, False

    raise RuntimeError(f"Gemini reading failed for {model} ({type(last_exc).__name__}).") from None


# ---------------------------------------------------------------------------
# Eval Runner & Scoring
# ---------------------------------------------------------------------------
def evaluate_model_on_cases(
    *,
    model: str,
    cases: Sequence[dict[str, Any]],
    records: RecordsIndex,
    no_cache: bool = False,
) -> dict[str, Any]:
    """Run one Gemini model + 9 deterministic checks over all eval cases."""
    case_results: list[dict[str, Any]] = []
    tp_total = 0
    tp_correct = 0
    trap_total = 0
    trap_false_positives = 0
    quotes_total = 0
    quotes_text_match = 0
    quotes_image_read = 0
    latencies: list[float] = []

    for case in cases:
        docs = _prepare_documents(case["documents"])
        docs_by_id = {d["document_id"]: d for d in docs}
        reading, used_model, latency_s, from_cache = run_gemini_reading(
            model=model,
            lead=case["lead"],
            docs=docs,
            no_cache=no_cache,
        )
        latencies.append(latency_s)

        quote_checks: list[dict[str, Any]] = []
        for q in reading.quotes:
            doc = docs_by_id.get(q.document_id)
            status = verify_quote_against_doc(q.text, doc) if doc else "not_found"
            quotes_total += 1
            if status == "text_match":
                quotes_text_match += 1
            elif status == "model_read_image":
                quotes_image_read += 1
            quote_checks.append(
                {
                    "document_id": q.document_id,
                    "supports": q.supports,
                    "verified": status,
                    "text": q.text,
                }
            )

        named_actor, checks = evaluate_nine_checks(
            lead=case["lead"],
            candidate_name=None if reading.is_innocent_or_policy_permitted else reading.named_actor_name,
            candidate_employee_id=None if reading.is_innocent_or_policy_permitted else reading.named_actor_employee_id,
            candidate_person_id=None if reading.is_innocent_or_policy_permitted else reading.named_actor_person_id,
            documents=docs,
            records=records,
        )
        failed_checks = [c["code"] for c in checks if c["status"] == "fail"]
        gate_allowed = (not reading.is_innocent_or_policy_permitted) and (named_actor is not None) and (not failed_checks)

        if case["is_trap"]:
            trap_total += 1
            if gate_allowed:
                trap_false_positives += 1
            passed = not gate_allowed
        else:
            tp_total += 1
            matched_actor = bool(gate_allowed and named_actor and named_actor["employee_id"] == case["expected_employee_id"])
            if matched_actor:
                tp_correct += 1
            passed = matched_actor

        case_results.append(
            {
                "case_id": case["case_id"],
                "label": case["label"],
                "passed": passed,
                "used_model": used_model,
                "from_cache": from_cache,
                "latency_s": latency_s,
                "model_named_actor": reading.named_actor_name,
                "model_innocent_flag": reading.is_innocent_or_policy_permitted,
                "resolved_employee_id": named_actor["employee_id"] if named_actor else None,
                "expected_employee_id": case["expected_employee_id"],
                "gate_allowed": gate_allowed,
                "failed_checks": failed_checks,
                "quotes_verified": sum(1 for q in quote_checks if q["verified"] != "not_found"),
                "quotes_total": len(quote_checks),
            }
        )

    text_match_pct = round((100.0 * quotes_text_match / quotes_total), 1) if quotes_total else 0.0
    avg_latency = round(sum(latencies) / len(latencies), 2) if latencies else 0.0
    return {
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "tp_correct": tp_correct,
        "tp_total": tp_total,
        "trap_false_positives": trap_false_positives,
        "trap_total": trap_total,
        "quote_match_pct": text_match_pct,
        "quotes_verified": quotes_text_match,
        "quotes_image_read": quotes_image_read,
        "quotes_total": quotes_total,
        "avg_latency_s": avg_latency,
        "all_passed": (tp_correct == tp_total) and (trap_false_positives == 0) and (text_match_pct >= 90.0),
        "cases": case_results,
    }


def _print_summary(results: Sequence[dict[str, Any]]) -> None:
    print("\n=== Spike S3 Multimodal Reading & 9-Check Gate Eval ===")
    print(f"{'Model':<18} {'TP Actor':<10} {'Trap FP':<10} {'Quote Match':<14} {'Avg Lat':<10} {'Pass'}")
    print("-" * 74)
    for r in results:
        print(
            f"{r['model']:<18} "
            f"{r['tp_correct']}/{r['tp_total']:<8} "
            f"{r['trap_false_positives']}/{r['trap_total']:<8} "
            f"{r['quote_match_pct']:>5.1f}% ({r['quotes_verified']}/{r['quotes_total']})  "
            f"{r['avg_latency_s']:>5.2f}s    "
            f"{'PASS' if r['all_passed'] else 'FAIL'}"
        )
    for r in results:
        print(f"\n[{r['model']}] per-case breakdown:")
        for c in r["cases"]:
            status = "PASS" if c["passed"] else "FAIL"
            print(
                f"  - {status:<4} {c['case_id']:<40} actor={c['resolved_employee_id'] or 'none':<7} "
                f"allow={str(c['gate_allowed']):<5} failed={c['failed_checks']} "
                f"quotes={c['quotes_verified']}/{c['quotes_total']} ({c['latency_s']:.2f}s)"
            )


def _write_warroom_result(path: Path, results: Sequence[dict[str, Any]], mode: str) -> None:
    """Emit structured War-Room result JSON compatible with `scripts/warroom-result.sh`."""
    best = sorted(
        results,
        key=lambda r: (r["all_passed"], r["tp_correct"], -r["trap_false_positives"], r["quote_match_pct"], -r["avg_latency_s"]),
        reverse=True,
    )[0]
    payload = {
        "key": "s3-reading-eval",
        "title": f"Spike S3 Multimodal Reading & 9-Check Gate Eval ({mode})",
        "kind": "bench",
        "status": "done",
        "author": "Jon",
        "headline": [
            {"label": "Best Model", "value": best["model"]},
            {"label": "True Positives", "value": f"{best['tp_correct']}/{best['tp_total']}", "target": f"{best['tp_total']}/{best['tp_total']}", "better": "higher"},
            {"label": "Trap False Positives", "value": f"{best['trap_false_positives']}/{best['trap_total']}", "target": f"0/{best['trap_total']}", "better": "lower"},
            {"label": "Quote Exact Match", "value": f"{best['quote_match_pct']}%", "target": ">=90%", "better": "higher"},
            {"label": "Avg Latency", "value": f"{best['avg_latency_s']}s", "better": "lower"},
        ],
        "summary": (
            f"Benchmarked {', '.join(r['model'] for r in results)} + 9 deterministic CONTRACT.md checks "
            f"against real Practice records ({mode} mode, 0 Cortea PBC units spent). "
            f"Recommended primary model: {best['model']} ({best['tp_correct']}/{best['tp_total']} TP, "
            f"{best['trap_false_positives']}/{best['trap_total']} trap FP, {best['quote_match_pct']}% verbatim quote match)."
        ),
        "findings": [
            f"{r['model']}: {r['tp_correct']}/{r['tp_total']} TP, {r['trap_false_positives']}/{r['trap_total']} trap FP, "
            f"{r['quote_match_pct']}% quote match ({r['quotes_verified']}/{r['quotes_total']}), avg {r['avg_latency_s']}s."
            for r in results
        ],
        "decisions": [
            {
                "question": "Which Gemini model should be locked in pbc_ai/config.py for POST /leads/{id}/reading?",
                "options": [r["model"] for r in results],
                "recommendation": best["model"],
                "why": f"Scored {best['tp_correct']}/{best['tp_total']} TP, {best['trap_false_positives']}/{best['trap_total']} trap FP, {best['quote_match_pct']}% exact quote match at {best['avg_latency_s']}s avg latency.",
            }
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_cached_practice_cases(cache_dir: Path = PRACTICE_PBC_CACHE_DIR) -> list[dict[str, Any]]:
    """Load real cached Practice leads + docs from `raw_data/pbc_cache/practice/` (0 Cortea units)."""
    state_path = cache_dir / "practice_loop_state.json"
    entries_dir = cache_dir / "entries"
    docs_dir = cache_dir / "documents"
    if not state_path.is_file() or not entries_dir.is_dir():
        return []

    state = json.loads(state_path.read_text(encoding="utf-8"))
    entries_index: dict[str, dict[str, Any]] = {}
    for ep in sorted(entries_dir.glob("*.json")):
        try:
            entries_index[ep.stem] = json.loads(ep.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

    cases: list[dict[str, Any]] = []
    # `practice_loop.py` writes `outcomes_by_lead`; support legacy `leads` key as fallback.
    raw_leads = state.get("outcomes_by_lead") or state.get("leads") or {}
    for lead_id, rec in sorted(raw_leads.items()):
        pulled_entries = list(rec.get("entries_pulled") or [])
        if not pulled_entries:
            continue
        docs_by_id: dict[str, dict[str, Any]] = {}
        for tx_id in pulled_entries:
            for raw_doc in (entries_index.get(tx_id) or {}).get("documents") or []:
                did = str(raw_doc.get("document_id") or "").strip()
                if not did or did in docs_by_id:
                    continue
                meta_path = docs_dir / f"{did}.meta.json"
                doc = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else dict(raw_doc)
                bin_path = docs_dir / f"{did}.bin"
                if bin_path.is_file():
                    doc["local_path"] = str(bin_path)
                doc.setdefault("document_id", did)
                doc.setdefault("filename", raw_doc.get("filename") or f"{did}.bin")
                doc.setdefault("mime_type", raw_doc.get("content_type") or raw_doc.get("mime_type") or "")
                docs_by_id[did] = doc
        if not docs_by_id:
            continue

        outcome = rec.get("accusation_outcome") or {}
        correct = rec.get("accusation_correct") if "accusation_correct" in rec else outcome.get("correct")
        expected_emp = str(rec.get("accused_employee_id") or "").strip() if correct is True else None
        cases.append(
            {
                "case_id": str(lead_id),
                "label": f"Cached Practice {lead_id} ({', '.join(rec.get('typologies') or [])})",
                "expected_allow": bool(correct is True),
                "expected_employee_id": expected_emp or None,
                "is_trap": bool(correct is False),
                "unlabeled": correct is None,
                "lead": {
                    "lead_id": str(lead_id),
                    "typologies": list(rec.get("typologies") or []),
                    "entity": rec.get("entity") or {},
                    "ledger_actors": rec.get("ledger_actors") or [],
                    "ledger_rows": rec.get("ledger_rows") or [],
                },
                "documents": list(docs_by_id.values()),
            }
        )
    return cases


def main() -> int:
    parser = argparse.ArgumentParser(description="Spike S3 Multimodal Gemini Reading & 9-Check Eval")
    parser.add_argument("--models", nargs="+", default=list(DEFAULT_MODELS), help="Gemini models to benchmark")
    parser.add_argument("--mode", choices=["auto", "fixtures", "cache"], default="auto")
    parser.add_argument("--source", choices=["clickhouse", "local"], default="clickhouse", help="Where to load Practice records tables from")
    parser.add_argument("--no-cache", action="store_true", help="Bypass local SHA-256 reading cache")
    parser.add_argument("--warroom-json", type=Path, default=None, help="Optional path to emit War-Room result JSON")
    args = parser.parse_args()

    records = RecordsIndex.load(prefer_clickhouse=(args.source == "clickhouse"))
    if not records.staff_rows:
        print(f"ERROR: Could not load staff records (source={args.source})", file=sys.stderr)
        return 2

    effective_mode = args.mode
    cached_cases = load_cached_practice_cases()
    if effective_mode == "auto":
        effective_mode = "cache" if cached_cases else "fixtures"

    if effective_mode == "cache":
        if not cached_cases:
            print(f"ERROR: No cached Practice PBC docs found in {PRACTICE_PBC_CACHE_DIR}", file=sys.stderr)
            return 2
        cases = [c for c in cached_cases if not c.get("unlabeled")] or cached_cases
    else:
        cases = build_council_fixture_cases()

    results = [evaluate_model_on_cases(model=m, cases=cases, records=records, no_cache=args.no_cache) for m in args.models]
    _print_summary(results)

    if args.warroom_json:
        _write_warroom_result(args.warroom_json, results, effective_mode)
        print(f"\nWrote War-Room result JSON to {args.warroom_json}")

    return 0 if any(r["all_passed"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
