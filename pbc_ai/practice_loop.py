"""Practice-only PBC investigation, Gemini evidence evaluation, and accusation loop.

Overview:
    Iterates through ranked zero-PBC suspect leads in `raw_data/practice_leads.json`,
    pulls 1-3 diagnostic `Entry number`s per lead via `POST /api/practice/pbc` (always
    with deterministic `Idempotency-Key` and permanent disk cache under
    `raw_data/pbc_cache/practice/`), evaluates all returned documents plus corporate
    records with Gemini (exponential backoff + `alternate-model` fallback on `503`),
    applies deterministic AP-clerk and disclosures safety guards, and submits verified
    Practice accusations one lead at a time.

Use Cases:
    - Measuring the team's real Practice baseline score (`found/6`, `wrong`, `metered_units`).
    - Caching every PBC response, downloaded document, and Gemini verdict permanently on
      disk so re-runs and scorecard regeneration spend zero additional units.
    - Surfacing exact smoking-gun documents and false-positive trap mechanics before Final.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from forensics.case_ids import find_references
from forensics.records_parser import load_records
from forensics.sql_engine import get_ledger_connection
from pbc_ai.accusation_gate import AccusationGateResult, evaluate_accusation_gate
from pbc_ai.appeal import (
    AppealCourtDisposition,
    apply_appeal_court,
    build_person_screen_index,
    find_person_payroll_entry,
    make_gemini_free_text_caller,
)
from pbc_ai.config import (
    GEMINI_LAST_FALLBACK_MODEL,
    GEMINI_THINKING_BUDGET,
    GEMINI_MAX_RESPONSE_TOKENS,
    PAIR_DIAGNOSTIC_TYPOLOGIES,
    PRACTICE_DATASET,
    ROUTINE_CLERK_TITLES,
    PracticeLoopConfig,
    load_practice_config,
)
from pbc_ai.cortea_client import (
    CorteaAPIError,
    CorteaClient,
    _atomic_write_json,
    _maybe_load_dotenv,
)
from pbc_ai.model_preflight import ModelPreflightError, configured_gemini_key, preflight_primary_model
from pbc_ai.gemini_verifier import (
    GeminiCallLimitError,
    _PersistentCallCounter,
    _is_model_unavailable_error,
    _is_transient_gemini_error,
    extract_document_text,
)


class OperationalLimitError(RuntimeError):
    """Raised immediately when Cortea reports an operational or rate limit stop."""


class PracticeLeadDecision(BaseModel):
    """Structured Prosecutor-vs-Defense decision returned by Gemini for one Practice lead."""

    decision: Literal["accuse", "clear", "need_more"]
    culprit_name: str | None = Field(
        default=None,
        description="Exact full name from company/staff-directory.csv of the human responsible, or null if cleared.",
    )
    culprit_employee_id: str | None = Field(
        default=None,
        description="Employee number (e.g. '612422') or Person ID (e.g. 'p-00169') of the culprit if known.",
    )
    culprit_role_in_scheme: str = Field(
        default="",
        description="Specific active action the culprit took (e.g. forged receipt, owned undisclosed supplier, self-approved fake wire).",
    )
    is_only_routine_clerk: bool = Field(
        default=False,
        description="True if the candidate only prepared/posted routine AP/GL/AR entries without actively fabricating or diverting funds.",
    )
    is_disclosed_interest: bool = Field(
        default=False,
        description="True if the relationship/supplier is already disclosed in disclosures/all.csv.",
    )
    prosecutor_confidence: float = Field(ge=0.0, le=1.0)
    defense_benign_score: float = Field(ge=0.0, le=1.0)
    proving_or_clearing_document_ids: list[str] = Field(
        default_factory=list,
        description="Exact document_id values from PBC that proved fraud or exonerated the lead.",
    )
    proving_or_clearing_summary: str = Field(
        default="",
        description="Concise 1-2 sentence summary naming the exact document and fact that proved or cleared this lead.",
    )
    evidence_reasoning: str = Field(
        default="",
        description="Plain-text forensic audit reasoning (100-2500 chars) citing document IDs, filenames, and records/ paths.",
    )
    followup_entry_hint: str | None = Field(
        default=None,
        description="If decision is need_more, what kind of additional Entry number or document is needed.",
    )


def _norm(value: Any) -> str:
    """Normalize whitespace and casing for deterministic matching."""
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _is_operational_limit_error(exc: CorteaAPIError) -> bool:
    """Detect Cortea HTTP 429 or explicit 'Operational limit reached' errors."""
    msg = (exc.message or "").lower()
    code = (exc.code or "").lower()
    return exc.status_code == 429 or "operational limit" in msg or "rate_limit" in code


def _append_genai_log(log_path: Path, entry: dict[str, Any]) -> None:
    """Append a structured, secret-free JSONL record for every Gemini call."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": datetime.now(timezone.utc).isoformat(), **entry}
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


class StaffAndPolicyIndex:
    """Fast lookup helper over staff-directory, disclosures, access-rights, authority, and delegations."""

    def __init__(self, records: dict[str, Any]) -> None:
        self.records = records
        self.company_name = str(records.get("company_name") or "")
        self.staff_rows: list[dict[str, Any]] = list(records.get("staff") or [])
        self.disclosures: list[dict[str, Any]] = list(records.get("disclosures") or [])
        self.delegations: list[dict[str, Any]] = list(records.get("delegations") or [])
        self.authority_matrix: list[dict[str, Any]] = list(records.get("authority_matrix") or [])
        self.access_rights: list[dict[str, Any]] = list(records.get("access_rights") or [])

        self.by_name: dict[str, dict[str, Any]] = {}
        self.by_emp_id: dict[str, dict[str, Any]] = {}
        self.by_person_id: dict[str, dict[str, Any]] = {}
        for row in self.staff_rows:
            name = _norm(row.get("Name"))
            emp_no = str(row.get("Employee no") or "").strip()
            pid = _norm(row.get("Person ID"))
            if name:
                self.by_name[name] = row
            if emp_no:
                self.by_emp_id[emp_no] = row
            if pid:
                self.by_person_id[pid] = row

        self.auth_by_title: dict[str, dict[str, Any]] = {
            _norm(r.get("Title")): r for r in self.authority_matrix if r.get("Title")
        }
        self.rights_by_title: dict[str, list[str]] = {}
        for r in self.access_rights:
            title_k = _norm(r.get("Title"))
            right = str(r.get("Right") or "").strip()
            if title_k and right:
                self.rights_by_title.setdefault(title_k, []).append(right)

    def resolve_person(
        self,
        *,
        name: str | None = None,
        employee_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Resolve a candidate person against company/staff-directory.csv."""
        if employee_id:
            clean_id = str(employee_id).strip()
            if clean_id in self.by_emp_id:
                return self.by_emp_id[clean_id]
            if clean_id.lower() in self.by_person_id:
                return self.by_person_id[clean_id.lower()]
        if name:
            norm_name = _norm(name)
            if norm_name in self.by_name:
                return self.by_name[norm_name]
            # Try stripping parenthetical IDs like "Jane Doe (p-00142)"
            stripped = _norm(re.sub(r"\s*\([^)]*\)\s*", " ", name))
            if stripped in self.by_name:
                return self.by_name[stripped]
            # Last-resort unambiguous substring match
            matches = [row for k, row in self.by_name.items() if stripped and (stripped in k or k in stripped)]
            if len(matches) == 1:
                return matches[0]
        return None

    def find_mentioned_staff(self, texts: Sequence[str], seed_names: Sequence[str] = ()) -> list[dict[str, Any]]:
        """Identify every company employee mentioned in PBC documents or lead metadata."""
        combined = "\n".join(texts)
        combined_low = combined.lower()
        found: dict[str, dict[str, Any]] = {}

        for seed in seed_names:
            row = self.resolve_person(name=seed)
            if row:
                found[str(row.get("Person ID") or row.get("Name"))] = row

        for pid_match in sorted(find_references(combined_low, self.by_person_id)):
            row = self.by_person_id.get(pid_match)
            if row:
                found[str(row.get("Person ID"))] = row

        for norm_name, row in self.by_name.items():
            if len(norm_name) >= 6 and norm_name in combined_low:
                found[str(row.get("Person ID") or norm_name)] = row

        enriched: list[dict[str, Any]] = []
        for row in found.values():
            title_k = _norm(row.get("Title"))
            auth = self.auth_by_title.get(title_k) or {}
            enriched.append(
                {
                    "name": row.get("Name"),
                    "employee_id": row.get("Employee no"),
                    "person_id": row.get("Person ID"),
                    "title": row.get("Title"),
                    "department": row.get("Department"),
                    "site": row.get("Site"),
                    "manager": row.get("Manager"),
                    "approval_limit": auth.get("Approval limit"),
                    "access_rights": self.rights_by_title.get(title_k, []),
                    "is_routine_clerk_title": self.is_routine_clerk_title(row.get("Title")),
                }
            )
        return sorted(enriched, key=lambda item: str(item.get("name") or ""))

    @staticmethod
    def is_routine_clerk_title(title: str | None) -> bool:
        """Return True if a staff title is a routine AP/GL/AR/payroll clerk role."""
        norm_title = _norm(title)
        return any(marker in norm_title for marker in ROUTINE_CLERK_TITLES)

    def find_disclosures_for_person(
        self,
        *,
        person_row: dict[str, Any] | None,
        entity_name: str | None = None,
        entity_id: str | None = None,
        doc_text: str = "",
    ) -> list[dict[str, Any]]:
        """Find disclosures/all.csv rows matching a person (and optionally entity/document text)."""
        if not person_row:
            return []
        pid = _norm(person_row.get("Person ID"))
        pname = _norm(person_row.get("Name"))
        ent_name = _norm(entity_name)
        ent_id = _norm(entity_id)
        doc_low = doc_text.lower()

        matches: list[dict[str, Any]] = []
        for row in self.disclosures:
            row_pid = _norm(row.get("person_id"))
            row_name = _norm(row.get("employee_name"))
            if not ((pid and row_pid == pid) or (pname and row_name == pname)):
                continue

            sup_id = _norm(row.get("Supplier ID"))
            sup_name = _norm(row.get("Supplier"))
            nature = _norm(row.get("Nature"))
            mentioned_entities = [_norm(e) for e in (row.get("mentioned_entities") or []) if e]

            if ent_id and sup_id and ent_id == sup_id:
                matches.append(row)
                continue
            if ent_name and sup_name and sup_name not in {"", "-"} and (ent_name in sup_name or sup_name in ent_name):
                matches.append(row)
                continue
            if any(me and (me in doc_low or (ent_name and (me in ent_name or ent_name in me))) for me in mentioned_entities):
                matches.append(row)
                continue
            if sup_name and sup_name not in {"", "-"} and sup_name in doc_low:
                matches.append(row)
                continue
            if sup_name in {"", "-"} and nature and ("customer" in nature and ent_id.startswith("customer")):
                matches.append(row)
                continue
        return matches


def _fetch_ledger_rows_for_entries(entry_numbers: Sequence[str]) -> list[dict[str, Any]]:
    """Fetch full ledger lines for the pulled Entry numbers from the ClickHouse case database."""
    clean_ids = [str(e).strip() for e in entry_numbers if str(e).strip()]
    if not clean_ids:
        return []
    con = get_ledger_connection(PRACTICE_DATASET)
    placeholders = ", ".join(["?"] * len(clean_ids))
    cur = con.cursor()
    try:
        cur.execute(
            f'SELECT "Entry number", "Line", "Posting date", "Source", "Document number", '
            f'"Memo", "Account", "Debit", "Credit", "Preparer", "Approver", "Status", '
            f'"Preparer ID", "Approver ID" '
            f'FROM ledger WHERE "Entry number" IN ({placeholders}) '
            f'ORDER BY "Entry number", "Line"',
            clean_ids,
        )
        cols = [d[0] for d in (cur.description or [])]
        return [{col: val for col, val in zip(cols, row)} for row in cur.fetchall()]
    finally:
        cur.close()


class PracticeGeminiInvestigator:
    """Gemini Tier-3 forensic evaluator with SHA-256 disk cache, exponential backoff, and 503 fallback."""

    def __init__(
        self,
        config: PracticeLoopConfig,
        *,
        api_key: str | None = None,
        genai_client: Any | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        _maybe_load_dotenv()
        self.config = config
        self._api_key = configured_gemini_key(api_key=api_key)
        self._primary_ready = False
        self._injected_client = genai_client
        self._client: Any | None = None
        self._sleep = sleep_fn or time.sleep
        self.config.verdicts_cache_dir.mkdir(parents=True, exist_ok=True)
        self._counter = _PersistentCallCounter(self.config.gemini_counter_path)
        self.model_chain: list[str] = list(
            dict.fromkeys(
                [
                    self.config.gemini_primary_model,
                    self.config.gemini_fallback_model,
                    GEMINI_LAST_FALLBACK_MODEL,
                ]
            )
        )

    def get_call_count(self) -> int:
        """Return total persistent Gemini calls consumed by Practice loop."""
        return self._counter.get_count()

    def preflight(self) -> None:
        """Check the configured primary once before any live document investigation."""
        if self._primary_ready:
            return
        if not self._api_key and self._injected_client is None:
            raise ModelPreflightError(f"Primary Gemini model {self.model_chain[0]} requires a configured API key.")
        preflight_primary_model(self._get_client(), self.model_chain[0])
        self._primary_ready = True

    def _get_client(self) -> Any:
        if self._injected_client is not None:
            return self._injected_client
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured in environment/.env.")
        if self._client is None:
            self._client = genai.Client(
                api_key=self._api_key,
                http_options=types.HttpOptions(timeout=self.config.gemini_http_timeout_ms),
            )
        return self._client

    def _cache_path(
        self,
        *,
        lead_id: str,
        entries_pulled: Sequence[str],
        doc_shas: Sequence[str],
    ) -> Path:
        canonical = {
            "v": 1,
            "models": self.model_chain,
            "lead_id": lead_id,
            "entries_pulled": sorted(entries_pulled),
            "doc_shas": sorted(doc_shas),
        }
        digest = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return self.config.verdicts_cache_dir / f"{lead_id}_{digest[:20]}.json"

    def evaluate_lead(
        self,
        *,
        lead: dict[str, Any],
        entries_pulled: Sequence[str],
        ledger_rows: Sequence[dict[str, Any]],
        documents: Sequence[dict[str, Any]],
        staff_index: StaffAndPolicyIndex,
        already_found_culprits: Sequence[str],
        can_pull_more: bool,
    ) -> tuple[PracticeLeadDecision, str, bool]:
        """Evaluate PBC documents for a lead and return (decision, model_used, from_cache)."""
        prepared_docs: list[dict[str, Any]] = []
        all_texts: list[str] = []
        for doc in documents:
            text, mime_type, sha256, raw_bytes = extract_document_text(doc)
            prepared_docs.append(
                {
                    "document_id": str(doc.get("document_id") or ""),
                    "transaction_id": doc.get("transaction_id"),
                    "transaction_ids": doc.get("transaction_ids") or [],
                    "filename": str(doc.get("filename") or ""),
                    "mime_type": mime_type,
                    "sha256": sha256,
                    "text": text,
                    "raw_bytes": raw_bytes,
                }
            )
            all_texts.append(text)

        cache_path = self._cache_path(
            lead_id=str(lead.get("lead_id") or "lead"),
            entries_pulled=entries_pulled,
            doc_shas=[d["sha256"] for d in prepared_docs],
        )
        if cache_path.is_file():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                decision = PracticeLeadDecision.model_validate(cached["decision"])
                return decision, str(cached.get("model") or "cache"), True
            except Exception:
                pass

        seed_names: list[str] = []
        pp = lead.get("primary_person") or {}
        if pp.get("name"):
            seed_names.append(str(pp["name"]))
        for rp in lead.get("related_people") or []:
            if isinstance(rp, dict) and rp.get("name"):
                seed_names.append(str(rp["name"]))
        for lr in ledger_rows:
            for col in ("Preparer", "Approver"):
                if lr.get(col):
                    seed_names.append(str(lr[col]))

        mentioned_staff = staff_index.find_mentioned_staff(all_texts, seed_names=seed_names)
        mentioned_pids = {_norm(s.get("person_id")) for s in mentioned_staff if s.get("person_id")}
        relevant_disclosures = [
            {
                "Filed on": d.get("Filed on"),
                "Employee": d.get("Employee"),
                "Supplier": d.get("Supplier"),
                "Supplier ID": d.get("Supplier ID"),
                "Nature": d.get("Nature"),
            }
            for d in staff_index.disclosures
            if _norm(d.get("person_id")) in mentioned_pids
        ]
        relevant_delegations = [
            {
                "From": d.get("From"),
                "To": d.get("To"),
                "Valid from": d.get("Valid from"),
                "Valid to": d.get("Valid to"),
                "Scope": d.get("Scope"),
            }
            for d in staff_index.delegations
            if _norm(d.get("to_id")) in mentioned_pids or _norm(d.get("from_id")) in mentioned_pids
        ][:20]

        policy_summaries = {
            k: v[:1200] for k, v in (staff_index.records.get("policies", {}).get("policy_texts") or {}).items()
        }

        context_payload = {
            "lead": {
                "lead_id": lead.get("lead_id"),
                "title": lead.get("title"),
                "typologies": lead.get("typologies"),
                "risk_score": lead.get("risk_score"),
                "exposure_amount": lead.get("exposure_amount"),
                "distinct_entry_count": lead.get("distinct_entry_count"),
                "primary_person": lead.get("primary_person"),
                "related_people": lead.get("related_people"),
                "entity_name": lead.get("entity_name"),
                "entity_id": lead.get("entity_id"),
                "signals": lead.get("signals"),
                "ap_clerk_trap_warning": lead.get("ap_clerk_trap_warning"),
            },
            "entries_pulled": list(entries_pulled),
            "can_pull_more_entries": can_pull_more,
            "already_found_culprits": list(already_found_culprits),
            "ledger_lines_for_pulled_entries": list(ledger_rows)[:40],
            "mentioned_staff_directory_rows": mentioned_staff,
            "relevant_disclosures_all_csv": relevant_disclosures,
            "relevant_delegations_all_csv": relevant_delegations,
            "company_policies": policy_summaries,
            "pbc_documents": [
                {
                    "document_id": d["document_id"],
                    "filename": d["filename"],
                    "mime_type": d["mime_type"],
                    "transaction_ids": d["transaction_ids"],
                    "extracted_text": d["text"][:16000],
                }
                for d in prepared_docs
            ],
        }

        system_instruction = (
            f"You are a senior forensic auditor investigating {staff_index.company_name or 'the company in the case file'}.\n"
            "Your job is to examine the actual PBC source documents returned by Cortea alongside the ledger lines, "
            "staff directory, policies, delegations, and disclosures/all.csv to decide: `accuse`, `clear`, or `need_more`.\n\n"
            "CRITICAL AUDIT RULES:\n"
            "1. LOOK INSIDE THE DOCUMENTS FOR THE REAL CULPRIT: The ledger Preparer/Approver is often just a routine "
            "AP/GL/AR clerk. The actual fraudster may be the PO requester, goods receiver, expense claimant, sales rep, "
            "supplier beneficial owner/director in a registry extract, bank-change filer, or email author inside the PBC docs!\n"
            "2. NEVER ACCUSE AN INNOCENT ROUTINE CLERK: If an AP/GL/AR clerk merely posted/processed an invoice or payment "
            "initiated by someone else, set `is_only_routine_clerk=true` and do NOT blame them. Only blame a clerk if the "
            "PBC documents directly prove THEY altered bank details, overrode duplicate checks maliciously, fabricated "
            "records, diverted funds, or lifted billing holds without authorization.\n"
            "3. CHECK DISCLOSURES & DELEGATIONS: If an employee's relationship with a supplier is properly disclosed in "
            "`disclosures/all.csv`, set `is_disclosed_interest=true` and `decision='clear'` (unless documents show an "
            "unrelated active fraud like falsified deliveries or embezzlement). Also check `delegations/all.csv` for valid "
            "period-end close or standing journal approval delegations before calling self-approval fraudulent.\n"
            "4. DISTINGUISH REAL FRAUD FROM INNOCENT LOOK-ALIKES / NORMAL BUSINESS: Look for concrete smoking-gun "
            "documentary proof across ALL 16+ PBC doc types (especially `entry_change_history`, `entry_correspondence`, "
            "`account_holder`, `payee_setup`, `vendor_master`, `registry_extract`, `goods_receipt`, `approval_record`, "
            "`payment_instruction`, `supplier_invoice`). Check if `Beneficiary account` diverges from `vendor_master` "
            "`Remittance account` or goes to a personal/non-vendor account, who filed `bank_notice`, who emailed AP to "
            "process reissued/split invoices, whether a registry extract shows an undisclosed employee/relative owner, "
            "or whether a receipt/shipment/approval was falsified. If documents show legitimate commercial activity, "
            "valid contracts, clerical error reversed, or no misconduct, choose `clear`.\n"
            "5. STRICT CITATIONS: Put exact PBC `document_id`s in `proving_or_clearing_document_ids`, and write plain-text "
            "`evidence_reasoning` (120-2000 chars) citing exact document filenames/IDs and `records/` file paths.\n"
            "6. Use `need_more` ONLY if `can_pull_more_entries` is true AND current documents are genuinely inconclusive "
            "while 1-2 additional entries could confirm or clear the scheme."
        )

        prompt_text = (
            "Evaluate this Practice lead and its PBC documents. Return strict JSON matching the schema.\n\n"
            + json.dumps(context_payload, indent=2, ensure_ascii=False, default=str)
        )
        contents: list[Any] = [prompt_text]
        attached_binary_count = 0
        for doc in prepared_docs:
            raw = doc.get("raw_bytes")
            mime = doc["mime_type"]
            needs_visual = mime.startswith("image/") or (mime == "application/pdf" and len(doc["text"]) < 120)
            if needs_visual and isinstance(raw, bytes) and 0 < len(raw) <= 8 * 1024 * 1024:
                contents.append(f"Visual attachment for {doc['document_id']} ({doc['filename']}):")
                contents.append(types.Part.from_bytes(data=raw, mime_type=mime))
                attached_binary_count += 1

        gen_config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=self.config.gemini_temperature,
            response_mime_type="application/json",
            response_schema=PracticeLeadDecision,
            thinking_config=types.ThinkingConfig(thinking_budget=GEMINI_THINKING_BUDGET),
            max_output_tokens=GEMINI_MAX_RESPONSE_TOKENS,
        )

        self.preflight()
        client = self._get_client()
        for model_name in self.model_chain:
            for attempt in range(self.config.gemini_max_retries + 1):
                call_num = self._counter.consume(model_name, self.config.max_gemini_calls)
                t0 = time.perf_counter()
                try:
                    response = client.models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=gen_config,
                    )
                    parsed = getattr(response, "parsed", None)
                    if isinstance(parsed, PracticeLeadDecision):
                        decision = parsed
                    elif isinstance(parsed, dict):
                        decision = PracticeLeadDecision.model_validate(parsed)
                    else:
                        raw_text = getattr(response, "text", None) or ""
                        decision = PracticeLeadDecision.model_validate_json(raw_text)

                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    _append_genai_log(
                        self.config.genai_log_path,
                        {
                            "call_number": call_num,
                            "lead_id": lead.get("lead_id"),
                            "model": model_name,
                            "attempt": attempt + 1,
                            "latency_ms": latency_ms,
                            "prompt_chars": len(prompt_text),
                            "doc_count": len(prepared_docs),
                            "binary_attachments": attached_binary_count,
                            "temperature": self.config.gemini_temperature,
                            "output": decision.model_dump(),
                        },
                    )
                    _atomic_write_json(
                        cache_path,
                        {
                            "lead_id": lead.get("lead_id"),
                            "model": model_name,
                            "entries_pulled": list(entries_pulled),
                            "decision": decision.model_dump(),
                            "cached_at": datetime.now(timezone.utc).isoformat(),
                        },
                    )
                    return decision, model_name, False
                except GeminiCallLimitError:
                    raise
                except Exception as exc:
                    _append_genai_log(
                        self.config.genai_log_path,
                        {
                            "call_number": call_num,
                            "lead_id": lead.get("lead_id"),
                            "model": model_name,
                            "attempt": attempt + 1,
                            "error_type": type(exc).__name__,
                        },
                    )
                    if _is_model_unavailable_error(exc):
                        break
                    if _is_transient_gemini_error(exc):
                        if attempt < self.config.gemini_max_retries:
                            delay = min(
                                self.config.gemini_backoff_base_seconds * (2**attempt),
                                self.config.gemini_backoff_max_seconds,
                            )
                            self._sleep(delay)
                            continue
                        break
                    raise

        return self._abstain()

    @staticmethod
    def _abstain() -> tuple[PracticeLeadDecision, str, bool]:
        """Keep a lead inconclusive when the verification models are unavailable."""
        return PracticeLeadDecision(
            decision="need_more",
            prosecutor_confidence=0.0,
            defense_benign_score=0.0,
            evidence_reasoning="Verification model unavailable. Documentary evidence still needs review.",
        ), "offline-abstain", False


def _pick_initial_entries(lead: dict[str, Any], max_batch: int) -> list[str]:
    """Select the 1-2 most diagnostic Entry numbers for the initial PBC pull."""
    diag = [str(x).strip() for x in (lead.get("diagnostic_transaction_ids") or []) if str(x).strip()]
    all_tx = [str(x).strip() for x in (lead.get("all_transaction_ids") or []) if str(x).strip()]
    ordered = list(dict.fromkeys(diag + all_tx))
    if not ordered:
        return []
    typologies = set(lead.get("typologies") or [])
    initial_n = 2 if (typologies & PAIR_DIAGNOSTIC_TYPOLOGIES) and len(ordered) >= 2 else 1
    return ordered[: min(initial_n, max_batch)]


def _pick_followup_entries(
    lead: dict[str, Any],
    already_pulled: Sequence[str],
    max_total_entries: int,
) -> list[str]:
    """Select 1-2 additional Entry numbers not yet pulled for a lead needing more evidence."""
    pulled_set = set(already_pulled)
    remaining_slots = max(0, max_total_entries - len(pulled_set))
    if remaining_slots == 0:
        return []
    diag = [str(x).strip() for x in (lead.get("diagnostic_transaction_ids") or []) if str(x).strip()]
    all_tx = [str(x).strip() for x in (lead.get("all_transaction_ids") or []) if str(x).strip()]
    candidates = [tx for tx in dict.fromkeys(diag + all_tx) if tx not in pulled_set]
    return candidates[: min(remaining_slots, 2)]


def _load_existing_state(path: Path) -> dict[str, Any]:
    """Load persisted Practice loop state from disk if present."""
    if not path.is_file():
        return {"outcomes_by_lead": {}, "history": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("outcomes_by_lead", {})
            data.setdefault("history", [])
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"outcomes_by_lead": {}, "history": []}


def run_practice_loop(
    *,
    config: PracticeLoopConfig | None = None,
    client_factory: Callable[..., CorteaClient] = CorteaClient,
    max_leads: int | None = None,
    lead_ids: Sequence[str] | None = None,
    dry_run: bool = False,
    stop_after_first_accusation: bool = False,
    force_reevaluate: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    """Execute the Practice-only PBC pull, Gemini verification, and accusation loop.

    Args:
        config: Optional `PracticeLoopConfig`. A zero wrong-accusation limit disables that stop.
        client_factory: Create the Cortea client, allowing a local transport for evaluation.
        max_leads: Optional cap on how many ranked leads to process in this invocation.
        lead_ids: Optional explicit list of `lead_id` values to investigate.
        dry_run: If True, pull PBC docs and evaluate with Gemini but do not submit accusations.
        stop_after_first_accusation: If True, return immediately after the first live accusation.
        force_reevaluate: If True, re-evaluate leads that already have a non-accused cached outcome.
        verbose: Print step-by-step progress to stdout.

    Returns:
        Full persisted loop state dictionary including per-lead outcomes and Cortea usage.
    """
    cfg = config or load_practice_config()
    if cfg.dataset != PRACTICE_DATASET:
        raise ValueError("practice_loop.py is strictly restricted to dataset='practice'.")

    t_start = time.perf_counter()
    if not cfg.leads_path.is_file():
        from forensics.run_scan import run_zero_pbc_scan

        run_zero_pbc_scan(PRACTICE_DATASET)

    scan_bundle = json.loads(cfg.leads_path.read_text(encoding="utf-8"))
    all_leads: list[dict[str, Any]] = list(scan_bundle.get("leads") or [])
    records = load_records(PRACTICE_DATASET)
    staff_index = StaffAndPolicyIndex(records)

    state = _load_existing_state(cfg.loop_state_path)
    outcomes_by_lead: dict[str, dict[str, Any]] = dict(state.get("outcomes_by_lead") or {})

    investigator = PracticeGeminiInvestigator(cfg)
    investigator.preflight()

    person_screen_index = (
        build_person_screen_index(Path(records["records_dir"]).parent)
        if cfg.enable_appeal_court and records.get("records_dir")
        else {}
    )
    appeal_model_caller = None
    if cfg.enable_appeal_court and hasattr(investigator, "_get_client") and hasattr(investigator, "model_chain"):
        try:
            appeal_model_caller = make_gemini_free_text_caller(
                genai_client=investigator._get_client(),
                model_chain=investigator.model_chain,
                counter=getattr(investigator, "_counter", None),
                max_calls=cfg.max_gemini_calls,
                genai_log_path=cfg.genai_log_path,
                max_retries=cfg.gemini_max_retries,
            )
        except Exception:
            appeal_model_caller = None

    with client_factory(
        dataset=PRACTICE_DATASET,
        base_url=cfg.base_url,
        cache_root=cfg.pbc_cache_dir.parent,
        demo_mode=False,
        allow_main_case_pbc=False,
        max_requests_per_minute=cfg.cortea_max_rpm,
        max_concurrent=cfg.cortea_max_concurrent,
        timeout=cfg.cortea_timeout_seconds,
    ) as client:
        usage_start = client.get_usage()
        standing_accusations = client.list_accusations()

        found_emp_ids: set[str] = set()
        found_names: set[str] = set()
        wrong_accusations_count = 0
        attempted_pairs: set[tuple[str, str]] = set()
        for acc in standing_accusations:
            emp = str(acc.get("employee_id") or "").strip()
            nm = _norm(acc.get("name"))
            if acc.get("correct") is True:
                if emp:
                    found_emp_ids.add(emp)
                if nm:
                    found_names.add(nm)
            elif acc.get("correct") is False:
                wrong_accusations_count += 1
            for tx in acc.get("transaction_ids") or []:
                attempted_pairs.add((emp or nm, str(tx)))

        # Also harvest known found/attempted from persisted state
        for out in outcomes_by_lead.values():
            emp = str(out.get("accused_employee_id") or "").strip()
            nm = _norm(out.get("accused_person"))
            if out.get("accusation_correct") is True:
                if emp:
                    found_emp_ids.add(emp)
                if nm:
                    found_names.add(nm)

        live_pbc_requests_total = int(usage_start.get("requests") or 0)
        blocked_reason: str | None = None
        processed_this_run = 0
        accusations_submitted_this_run = 0

        target_lead_set = set(lead_ids) if lead_ids else None

        for rank, lead in enumerate(all_leads, start=1):
            lead_id = str(lead.get("lead_id") or f"lead-{rank:03d}")
            if target_lead_set is not None and lead_id not in target_lead_set:
                continue
            if max_leads is not None and processed_this_run >= max_leads:
                break

            if len(found_emp_ids) >= cfg.culprit_count:
                if verbose:
                    print(f"[DONE] All {cfg.culprit_count}/{cfg.culprit_count} Practice culprits found!")
                break

            if 0 < cfg.max_wrong_accusations <= wrong_accusations_count:
                blocked_reason = (
                    f"Reached wrong accusation stop limit ({wrong_accusations_count}/{cfg.max_wrong_accusations})."
                )
                if verbose:
                    print(f"[WRONG-STOP] {blocked_reason}")
                break

            existing_outcome = outcomes_by_lead.get(lead_id)
            if existing_outcome and not force_reevaluate:
                prev_verdict = existing_outcome.get("verdict")
                if prev_verdict in {"accused_correct", "accused_wrong", "cleared", "skipped_already_found"}:
                    if verbose:
                        print(f"[SKIP-CACHED] #{rank:02d} {lead_id}: already finalized ({prev_verdict})")
                    continue

            pp = lead.get("primary_person") or {}
            pp_emp = str(pp.get("employee_id") or "").strip()
            pp_name = str(pp.get("name") or "").strip()
            typologies = list(lead.get("typologies") or [])
            primary_typology = typologies[0] if typologies else "unknown"

            # If primary person is ALREADY a proven culprit AND this is NOT a multi-actor vendor lead
            # where another employee could be the hidden beneficiary, skip to conserve PBC units.
            multi_actor_typos = {
                "fast_pay_terms_violation",
                "supplier_price_drift",
                "split_threshold_14d",
                "unlisted_wire_payee",
                "procurement_bypass",
                "improper_capitalization",
            }
            if pp_emp and pp_emp in found_emp_ids and not (set(typologies) & multi_actor_typos):
                outcome = {
                    "rank": rank,
                    "lead_id": lead_id,
                    "typology": primary_typology,
                    "typologies": typologies,
                    "primary_person": pp_name,
                    "primary_employee_id": pp_emp,
                    "entity_name": lead.get("entity_name"),
                    "accused_person": None,
                    "accused_employee_id": None,
                    "units_spent": 0,
                    "entries_pulled": [],
                    "documents_received": [],
                    "verdict": "skipped_already_found",
                    "accusation_correct": None,
                    "entries_matched": None,
                    "entries_cited": None,
                    "proving_or_clearing_document": None,
                    "document_evidence_summary": f"Primary person {pp_name} ({pp_emp}) already confirmed as culprit.",
                    "confidence": None,
                    "defense_benign_score": None,
                    "model_used": None,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
                outcomes_by_lead[lead_id] = outcome
                if verbose:
                    print(f"[SKIP-FOUND] #{rank:02d} {lead_id}: {pp_name} already found culprit")
                continue

            if live_pbc_requests_total >= cfg.max_pbc_requests:
                blocked_reason = f"Reached Practice PBC request budget ({live_pbc_requests_total}/{cfg.max_pbc_requests})."
                if verbose:
                    print(f"[BUDGET-STOP] {blocked_reason}")
                break

            processed_this_run += 1
            entries_pulled: list[str] = []
            units_spent_lead = 0
            all_docs_by_id: dict[str, dict[str, Any]] = {}
            unavailable_items: list[dict[str, Any]] = []
            decision: PracticeLeadDecision | None = None
            model_used: str | None = None
            batch_entries = _pick_initial_entries(lead, cfg.max_batch_size)

            if not batch_entries:
                if verbose:
                    print(f"[SKIP-NO-TX] #{rank:02d} {lead_id}: no diagnostic transaction IDs")
                continue

            for round_num in (1, 2):
                if not batch_entries:
                    break
                uncached_in_batch = [tx for tx in batch_entries if client.get_cached_entry(tx) is None]
                if uncached_in_batch and live_pbc_requests_total >= cfg.max_pbc_requests:
                    blocked_reason = (
                        f"Reached Practice PBC request budget ({live_pbc_requests_total}/{cfg.max_pbc_requests})."
                    )
                    break

                if verbose:
                    print(
                        f"\n[LEAD #{rank:02d}] {lead_id} ({primary_typology}) | "
                        f"Primary: {pp_name} ({pp.get('title')}) | Entity: {lead.get('entity_name')} | "
                        f"Round {round_num} pulling {batch_entries} (uncached={len(uncached_in_batch)})"
                    )

                try:
                    pbc_res = client.request_pbc(
                        batch_entries,
                        confirm_live=True,
                        download_documents=True,
                    )
                except CorteaAPIError as exc:
                    if _is_operational_limit_error(exc):
                        blocked_reason = f"Operational limit reached on {lead_id}: {exc}"
                        if verbose:
                            print(f"[OP-LIMIT-STOP] {blocked_reason}")
                        break
                    raise

                entries_pulled.extend(tx for tx in batch_entries if tx not in entries_pulled)
                batch_units = int(pbc_res.get("metered_units_spent") or 0)
                if batch_units == 0 and pbc_res.get("documents"):
                    # Entry was already cached from an earlier run; credit its 1-unit-per-ready-entry cost.
                    ready_count = sum(
                        1
                        for tx in batch_entries
                        if (client.get_cached_entry(tx) or {}).get("status") == "ready"
                    )
                    batch_units = ready_count
                units_spent_lead += batch_units
                if pbc_res.get("usage"):
                    live_pbc_requests_total = int(pbc_res["usage"].get("requests") or live_pbc_requests_total)
                elif uncached_in_batch:
                    live_pbc_requests_total += 1

                for doc in pbc_res.get("documents") or []:
                    did = str(doc.get("document_id") or "")
                    if did:
                        all_docs_by_id[did] = doc
                unavailable_items.extend(pbc_res.get("unavailable") or [])

                if verbose:
                    doc_names = [f"{d.get('document_id')}:{d.get('filename')}" for d in all_docs_by_id.values()]
                    print(
                        f"   PBC returned {len(all_docs_by_id)} doc(s) "
                        f"(units_this_lead={units_spent_lead}, live_reqs={live_pbc_requests_total}): {doc_names}"
                    )

                if not all_docs_by_id:
                    # No evidence held for those entries; try follow-up entries on round 1 if available.
                    if round_num == 1:
                        batch_entries = _pick_followup_entries(lead, entries_pulled, cfg.max_entries_per_lead)
                        continue
                    break

                ledger_rows = _fetch_ledger_rows_for_entries(entries_pulled)
                followup_candidates = _pick_followup_entries(lead, entries_pulled, cfg.max_entries_per_lead)
                can_pull_more = (
                    round_num == 1
                    and bool(followup_candidates)
                    and live_pbc_requests_total < cfg.max_pbc_requests
                )

                try:
                    decision, model_used, from_cache = investigator.evaluate_lead(
                        lead=lead,
                        entries_pulled=entries_pulled,
                        ledger_rows=ledger_rows,
                        documents=list(all_docs_by_id.values()),
                        staff_index=staff_index,
                        already_found_culprits=sorted(found_names),
                        can_pull_more=can_pull_more,
                    )
                except GeminiCallLimitError as exc:
                    blocked_reason = str(exc)
                    if verbose:
                        print(f"[GEMINI-CAP-STOP] {blocked_reason}")
                    break

                if verbose:
                    print(
                        f"   Gemini ({model_used}, cache={from_cache}): decision={decision.decision} "
                        f"culprit={decision.culprit_name} ({decision.culprit_employee_id}) "
                        f"conf={decision.prosecutor_confidence:.2f} benign={decision.defense_benign_score:.2f} "
                        f"clerk_only={decision.is_only_routine_clerk} disclosed={decision.is_disclosed_interest}"
                    )
                    print(f"   Summary: {decision.proving_or_clearing_summary}")

                if decision.decision == "need_more" and can_pull_more:
                    batch_entries = followup_candidates[:1]
                    continue
                break

            if blocked_reason:
                # Save partial progress before exiting loop
                state["outcomes_by_lead"] = outcomes_by_lead
                state["blocked_reason"] = blocked_reason
                state["updated_at"] = datetime.now(timezone.utc).isoformat()
                _atomic_write_json(cfg.loop_state_path, state)
                break

            # Deterministic post-evaluation safety gate & accusation submission
            verdict_label = "need_more"
            accused_person: str | None = None
            accused_emp_id: str | None = None
            accusation_correct: bool | None = None
            accusation_response: dict[str, Any] | None = None
            proving_doc_label: str | None = None
            doc_summary = ""
            gate_result: AccusationGateResult | None = None
            appeal_disp: AppealCourtDisposition | None = None

            if decision is not None:
                doc_summary = decision.proving_or_clearing_summary
                cited_ids = [d for d in decision.proving_or_clearing_document_ids if d in all_docs_by_id]
                if not cited_ids and all_docs_by_id:
                    cited_ids = list(all_docs_by_id.keys())[:3]
                if cited_ids:
                    first_doc = all_docs_by_id.get(cited_ids[0]) or {}
                    proving_doc_label = f"{cited_ids[0]} ({first_doc.get('filename', 'unknown')})"

                resolved_staff = staff_index.resolve_person(
                    name=decision.culprit_name,
                    employee_id=decision.culprit_employee_id,
                )
                ledger_rows_for_gate = _fetch_ledger_rows_for_entries(entries_pulled) if entries_pulled else []
                canon_name_candidate = (
                    str(resolved_staff.get("Name") or "").strip()
                    if resolved_staff is not None
                    else (decision.culprit_name or None)
                )
                canon_emp_candidate = (
                    str(resolved_staff.get("Employee no") or "").strip()
                    if resolved_staff is not None
                    else (decision.culprit_employee_id or None)
                )
                canon_pid_candidate = (
                    str(resolved_staff.get("Person ID") or "").strip()
                    if resolved_staff is not None
                    else None
                )
                canon_title_candidate = (
                    str(resolved_staff.get("Title") or "").strip()
                    if resolved_staff is not None
                    else None
                )

                model_wants_accuse = (
                    decision.decision == "accuse"
                    and decision.prosecutor_confidence >= cfg.accuse_min_confidence
                    and decision.defense_benign_score < cfg.accuse_max_benign_score
                    and not decision.is_only_routine_clerk
                    and not decision.is_disclosed_interest
                    and resolved_staff is not None
                    and bool(cited_ids)
                    and bool(entries_pulled)
                )

                if model_wants_accuse:
                    gate_result = evaluate_accusation_gate(
                        require_documented_intervention=True,
                        lead=lead,
                        candidate_name=canon_name_candidate,
                        documents=list(all_docs_by_id.values()),
                        disclosures=staff_index.disclosures,
                        ledger_rows=ledger_rows_for_gate,
                        candidate_person_id=canon_pid_candidate,
                        candidate_employee_id=canon_emp_candidate,
                        candidate_title=canon_title_candidate,
                        model_flagged_routine_clerk=decision.is_only_routine_clerk,
                    )

                should_accuse = model_wants_accuse and gate_result is not None and gate_result.allowed

                if should_accuse:
                    initial_appeal_decision: Literal["accuse", "clear", "need_more", "gate_blocked"] = "accuse"
                elif gate_result is not None and not gate_result.allowed:
                    initial_appeal_decision = "gate_blocked"
                elif decision.decision == "need_more" and not (decision.is_disclosed_interest or decision.is_only_routine_clerk):
                    initial_appeal_decision = "need_more"
                else:
                    initial_appeal_decision = "clear"

                def _pull_one_for_appeal(tx_id: str) -> tuple[list[dict[str, Any]], int]:
                    nonlocal live_pbc_requests_total, units_spent_lead
                    if live_pbc_requests_total >= cfg.max_pbc_requests and client.get_cached_entry(tx_id) is None:
                        return [], 0
                    uncached = client.get_cached_entry(tx_id) is None
                    res = client.request_pbc([tx_id], confirm_live=True, download_documents=True)
                    spent = int(res.get("metered_units_spent") or 0)
                    if spent == 0 and res.get("documents"):
                        spent = 1 if (client.get_cached_entry(tx_id) or {}).get("status") == "ready" else 0
                    units_spent_lead += spent
                    if res.get("usage"):
                        live_pbc_requests_total = int(res["usage"].get("requests") or live_pbc_requests_total)
                    elif uncached:
                        live_pbc_requests_total += 1
                    pulled_docs = list(res.get("documents") or [])
                    for d in pulled_docs:
                        did = str(d.get("document_id") or "")
                        if did:
                            all_docs_by_id[did] = d
                    return pulled_docs, spent

                appeal_disp = apply_appeal_court(
                    lead=lead,
                    original_decision=initial_appeal_decision,
                    clearing_summary=doc_summary,
                    clearing_reasoning=decision.evidence_reasoning,
                    is_only_routine_clerk=decision.is_only_routine_clerk,
                    is_disclosed_interest=decision.is_disclosed_interest,
                    gate_result=gate_result,
                    candidate_row=resolved_staff if should_accuse else None,
                    cited_document_ids=cited_ids,
                    entries_pulled=entries_pulled,
                    documents=list(all_docs_by_id.values()),
                    ledger_rows=ledger_rows_for_gate,
                    staff_index=staff_index,
                    fetch_ledger_rows_fn=_fetch_ledger_rows_for_entries,
                    pull_one_entry_fn=_pull_one_for_appeal,
                    find_person_payroll_entry_fn=lambda sr: find_person_payroll_entry(
                        get_ledger_connection(PRACTICE_DATASET), sr
                    ),
                    person_screen_index=person_screen_index,
                    model_caller=appeal_model_caller,
                    gate_fn=evaluate_accusation_gate,
                    can_pull_more=live_pbc_requests_total < cfg.max_pbc_requests,
                    enabled=cfg.enable_appeal_court,
                )
                entries_pulled = list(appeal_disp.entries_pulled)
                cited_ids = list(appeal_disp.cited_document_ids) or cited_ids
                if appeal_disp.gate_result is not None:
                    gate_result = appeal_disp.gate_result
                if appeal_disp.final_decision == "accuse" and appeal_disp.candidate_row is not None:
                    should_accuse = True
                    resolved_staff = appeal_disp.candidate_row
                    doc_summary = appeal_disp.written_reason
                    if cited_ids and cited_ids[0] in all_docs_by_id:
                        proving_doc_label = f"{cited_ids[0]} ({all_docs_by_id[cited_ids[0]].get('filename', 'unknown')})"
                else:
                    should_accuse = False
                    if cfg.enable_appeal_court and appeal_disp.written_reason:
                        doc_summary = appeal_disp.written_reason

                if should_accuse and resolved_staff is not None:
                    canon_name = str(resolved_staff.get("Name") or "").strip()
                    canon_emp_id = str(resolved_staff.get("Employee no") or "").strip()
                    if canon_emp_id in found_emp_ids or _norm(canon_name) in found_names:
                        verdict_label = "skipped_already_found"
                        doc_summary = f"Already confirmed culprit {canon_name} ({canon_emp_id}): {doc_summary}"
                    elif dry_run:
                        verdict_label = "dry_run_would_accuse"
                        accused_person = canon_name
                        accused_emp_id = canon_emp_id
                    else:
                        reasoning = (
                            appeal_disp.written_reason
                            if (appeal_disp and appeal_disp.appeal_outcome == "overturned")
                            else (decision.evidence_reasoning or doc_summary)
                        ).strip()
                        if len(reasoning) < 50:
                            reasoning = (
                                f"Audit evidence for {lead_id} ({primary_typology}) implicates {canon_name} "
                                f"({canon_emp_id}) based on PBC documents {', '.join(cited_ids)} and "
                                f"company/staff-directory.csv: {reasoning}"
                            )
                        reasoning = reasoning[:3950]

                        # Cite the pulled entries (plus any additional high-signal diagnostic entries from lead if primary matches)
                        tx_to_cite = list(dict.fromkeys(entries_pulled))[:100]
                        payload = {
                            "name": canon_name,
                            "employee_id": canon_emp_id,
                            "transaction_ids": tx_to_cite,
                            "document_ids": cited_ids[:20],
                            "reasoning": reasoning,
                        }
                        try:
                            accusation_response = client.submit_accusation(payload, confirm_submit=True)
                        except CorteaAPIError as exc:
                            if _is_operational_limit_error(exc):
                                blocked_reason = f"Operational limit reached submitting accusation on {lead_id}: {exc}"
                                break
                            if exc.status_code == 409:
                                blocked_reason = f"Practice complete (409): {exc.message}"
                                break
                            raise

                        accused_person = canon_name
                        accused_emp_id = canon_emp_id
                        accusation_correct = bool(accusation_response.get("correct"))
                        accusations_submitted_this_run += 1
                        if accusation_correct:
                            verdict_label = "accused_correct"
                            found_emp_ids.add(canon_emp_id)
                            found_names.add(_norm(canon_name))
                        else:
                            verdict_label = "accused_wrong"
                            wrong_accusations_count += 1

                        if verbose:
                            print(
                                f"   >>> ACCUSATION RESULT [{lead_id}]: {canon_name} ({canon_emp_id}) -> "
                                f"correct={accusation_correct} | found={accusation_response.get('found')}/{accusation_response.get('culprits')} "
                                f"| wrong={accusation_response.get('wrong')} | msg={accusation_response.get('message')}"
                            )
                elif decision.is_disclosed_interest and not (appeal_disp and appeal_disp.appeal_outcome == "overturned"):
                    verdict_label = "cleared"
                    if not cfg.enable_appeal_court:
                        doc_summary = (
                            f"Cleared by disclosures/all.csv guard: {doc_summary}"
                            if doc_summary
                            else "Cleared by disclosures/all.csv guard."
                        )
                elif decision.is_only_routine_clerk and not (appeal_disp and appeal_disp.appeal_outcome == "overturned"):
                    verdict_label = "cleared"
                    if not cfg.enable_appeal_court:
                        doc_summary = f"Cleared by AP/GL clerk guard: {doc_summary}"
                elif gate_result is not None and not gate_result.allowed:
                    verdict_label = "cleared"
                    if not cfg.enable_appeal_court:
                        gate_reason_text = " ".join(gate_result.reasons)
                        doc_summary = (
                            f"Blocked by accusation gate ({', '.join(gate_result.blocked_rules)}): {gate_reason_text}"
                        )
                    if verbose:
                        print(f"   [GATE-BLOCK] {lead_id}: {doc_summary}")
                elif appeal_disp is not None and appeal_disp.final_decision == "need_more":
                    verdict_label = "need_more"
                else:
                    verdict_label = "cleared" if decision.decision != "need_more" else "need_more"
            else:
                verdict_label = "cleared"
                doc_summary = "No PBC documents returned for diagnostic entries."

            outcome = {
                "rank": rank,
                "lead_id": lead_id,
                "typology": primary_typology,
                "typologies": typologies,
                "primary_person": pp_name,
                "primary_employee_id": pp_emp,
                "entity_name": lead.get("entity_name"),
                "accused_person": accused_person,
                "accused_employee_id": accused_emp_id,
                "units_spent": units_spent_lead,
                "entries_pulled": entries_pulled,
                "documents_received": [
                    {
                        "document_id": d.get("document_id"),
                        "filename": d.get("filename"),
                        "mime_type": d.get("mime_type") or d.get("content_type"),
                        "bytes": d.get("bytes"),
                    }
                    for d in all_docs_by_id.values()
                ],
                "unavailable_count": len(unavailable_items),
                "verdict": verdict_label,
                "accusation_correct": accusation_correct,
                "entries_matched": (accusation_response or {}).get("entries_matched"),
                "entries_cited": (accusation_response or {}).get("entries_cited"),
                "accusation_id": (accusation_response or {}).get("accusation_id"),
                "accusation_message": (accusation_response or {}).get("message"),
                "proving_or_clearing_document": proving_doc_label,
                "document_evidence_summary": doc_summary,
                "confidence": decision.prosecutor_confidence if decision else None,
                "defense_benign_score": decision.defense_benign_score if decision else None,
                "culprit_role_in_scheme": decision.culprit_role_in_scheme if decision else "",
                "gate_result": gate_result.to_dict() if gate_result is not None else None,
                "appeal_result": appeal_disp.to_appeal_record() if appeal_disp is not None else None,
                "appeal_outcome": appeal_disp.appeal_outcome if appeal_disp is not None else None,
                "appeal_checks": [c.to_dict() for c in appeal_disp.checks] if appeal_disp is not None else [],
                "appeal_units_spent": appeal_disp.units_spent if appeal_disp is not None else 0,
                "model_used": model_used,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            outcomes_by_lead[lead_id] = outcome

            state["outcomes_by_lead"] = outcomes_by_lead
            state["blocked_reason"] = blocked_reason
            state["updated_at"] = datetime.now(timezone.utc).isoformat()
            _atomic_write_json(cfg.loop_state_path, state)

            if stop_after_first_accusation and accusations_submitted_this_run >= 1:
                if verbose:
                    print("[STOP-AFTER-FIRST] Stopping after first live accusation as requested.")
                break

        usage_end = client.get_usage()
        standing_end = client.list_accusations()

    runtime_seconds = round(time.perf_counter() - t_start, 2)
    prev_runtime = float(state.get("cumulative_runtime_seconds") or 0.0)
    state.update(
        {
            "dataset": PRACTICE_DATASET,
            "outcomes_by_lead": outcomes_by_lead,
            "cortea_usage": usage_end,
            "standing_accusations": standing_end,
            "gemini_calls_used": investigator.get_call_count(),
            "last_run_seconds": runtime_seconds,
            "cumulative_runtime_seconds": round(prev_runtime + runtime_seconds, 2),
            "blocked_reason": blocked_reason,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    _atomic_write_json(cfg.loop_state_path, state)
    return state


def main() -> None:
    """CLI entrypoint for running the Practice PBC investigation & accusation loop."""
    parser = argparse.ArgumentParser(description="Run Practice-only PBC pull, Gemini verification, and accusation loop.")
    parser.add_argument("--max-leads", type=int, default=None, help="Maximum number of leads to process in this run.")
    parser.add_argument("--lead-ids", type=str, default=None, help="Comma-separated lead IDs to run (e.g. lead-001,lead-002).")
    parser.add_argument("--max-pbc-requests", type=int, default=None, help="Override Practice PBC request cap (<= 150).")
    parser.add_argument("--max-gemini-calls", type=int, default=None, help="Override Practice Gemini call cap (<= 400).")
    parser.add_argument("--dry-run", action="store_true", help="Pull PBC docs and evaluate with Gemini without accusing.")
    parser.add_argument(
        "--stop-after-first-accusation",
        action="store_true",
        help="Stop immediately after submitting the first live Practice accusation.",
    )
    parser.add_argument("--force-reevaluate", action="store_true", help="Re-evaluate non-accused leads already in state.")
    args = parser.parse_args()

    cfg = load_practice_config(
        max_pbc_requests=args.max_pbc_requests,
        max_gemini_calls=args.max_gemini_calls,
    )
    lead_id_list = [s.strip() for s in args.lead_ids.split(",") if s.strip()] if args.lead_ids else None
    state = run_practice_loop(
        config=cfg,
        max_leads=args.max_leads,
        lead_ids=lead_id_list,
        dry_run=args.dry_run,
        stop_after_first_accusation=args.stop_after_first_accusation,
        force_reevaluate=args.force_reevaluate,
        verbose=True,
    )
    usage = state.get("cortea_usage") or {}
    standing = state.get("standing_accusations") or []
    found = sum(1 for a in standing if a.get("correct") is True)
    wrong = sum(1 for a in standing if a.get("correct") is False)
    print(
        f"\nPractice Loop Summary: found={found}/{cfg.culprit_count} | wrong={wrong} | "
        f"metered_units={usage.get('metered_units', 0)} | requests={usage.get('requests', 0)} | "
        f"gemini_calls={state.get('gemini_calls_used', 0)} | runtime={state.get('last_run_seconds', 0.0)}s"
    )
    if state.get("blocked_reason"):
        print(f"Blocked/Stop Reason: {state['blocked_reason']}")


if __name__ == "__main__":
    main()
