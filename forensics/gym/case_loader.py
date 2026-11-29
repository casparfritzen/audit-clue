"""Read Gym evidence through one interface, including older core generator cases."""

from __future__ import annotations

import csv
import gzip
import json
from importlib import import_module
from pathlib import Path
from typing import Any

from forensics.records_parser import parse_metadata_csv
from forensics.gym.doc_renderer import _doc_record, render_entry_documents


def read_json(path: Path) -> Any:
    """Read a UTF-8 JSON artifact."""
    return json.loads(path.read_text(encoding="utf-8"))



def _routine_item(item):
    """Accept a routine document as a (filename, mime, type, content) tuple or a dict with those fields."""
    if isinstance(item, dict):
        return item["filename"], item["mime_type"], item["document_type"], item["content"]
    filename, mime, doc_type, content = item
    return filename, mime, doc_type, content

class CaseEvidence:
    """Serve stored bundles or synthesize routine evidence from public case inputs."""

    def __init__(self, root: Path, dataset: str, use_gemini_text: bool) -> None:
        """Index evidence independently of the answer key."""
        self.root = root
        self.dataset = dataset
        self.use_gemini_text = use_gemini_text
        contract = root / "documents" / "manifest.json"
        self.entries: dict[str, Any] = {}
        self.bundles = {}
        self.routine_renderer = None
        self.records: dict[str, Any] = {}
        if not contract.is_file():
            with gzip.open(root / "pbc_manifest.json.gz", "rt", encoding="utf-8") as stream:
                self.records = json.load(stream)
            self.entries = self.records.pop("entries")
            self.records.pop("seed", None)
            self.metadata = {"generator": "core", **self.records["company"]}
            return

        self.metadata = read_json(root / "case.json")
        self.routine_renderer = self._resolve_routine_renderer()
        self.bundles = read_json(contract)
        with gzip.open(root / "ledger.csv.gz", "rt", encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                self.entries.setdefault(row["Entry number"], []).append(row)
        records = root / "records" / "company"
        for filename, key, id_column in (
            ("staff-directory.csv", "staff_by_pid", "Person ID"),
            ("supplier-list.csv", "suppliers_by_id", "Supplier ID"),
            ("customer-list.csv", "customers_by_id", "Customer ID"),
        ):
            path = records / filename
            rows = parse_metadata_csv(path)[1] if path.is_file() else []
            self.records[key] = {
                row[id_column]: {**row, **{k.casefold(): v for k, v in row.items()}}
                for row in rows if row.get(id_column)
            }
        self.records["company"] = {
            "company_name": self.metadata["company"],
            "fiscal_year": self.metadata["fiscal_year"],
            "company_reg_no": "",
            "company_address": "",
            "company_city": "",
            "bank_name": "Company bank",
            "main_bank_account": "",
        }

    def _resolve_routine_renderer(self):
        """Resolve the generator's declared routine interface from trusted app code."""
        generator = self.metadata.get("generator")
        if generator not in {"inject", "patterns", "adversary"}:
            return None
        module_name = f"forensics.gym.generators.{generator}.routine_renderer"
        entrypoint = self.metadata.get("routine_renderer", f"{module_name}:render_routine_bundle")
        if entrypoint != f"{module_name}:render_routine_bundle":
            return None
        try:
            return import_module(module_name).render_routine_bundle
        except ModuleNotFoundError as exc:
            if exc.name != module_name:
                raise
            return None

    def documents(self, entry: str) -> list[dict[str, Any]]:
        """Return the complete bundle for a known ledger entry."""
        specs = self.bundles.get(entry)
        if specs:
            directory = (self.root / "documents").resolve()
            documents = []
            for spec in specs:
                path = (directory / entry / spec["filename"]).resolve()
                if path.parent != directory / entry or not path.is_relative_to(directory):
                    raise ValueError("Invalid Gym document path")
                documents.append({
                    **_doc_record(self.dataset, entry, path.name, spec["mime_type"], path.read_bytes()),
                    "document_type": spec["document_type"],
                })
            return documents

        metadata = self.entries[entry]
        if self.routine_renderer:
            documents = [
                {**_doc_record(self.dataset, entry, filename, mime, content), "document_type": doc_type}
                for filename, mime, doc_type, content in map(_routine_item, self.routine_renderer(entry, self.root))
            ]
            if documents:
                return documents
        if isinstance(metadata, list):
            metadata = self._routine_metadata(metadata)
        return render_entry_documents(
            dataset=self.dataset, entry_number=entry, entry_meta=metadata,
            use_gemini_text=self.use_gemini_text, **self.records,
        )

    def _routine_metadata(self, rows: list[dict[str, str]]) -> dict[str, Any]:
        """Map ledger fields to the normal journal bundle without inventing suspicious activity."""
        row = rows[0]
        source = row["Source"].strip().casefold()
        bundle = {
            "accounts payable": "ap_cycle",
            "cash disbursements": "ap_cycle",
            "expense claims": "expense_claim",
            "inventory": "inventory_adj",
            "sales": "sales_cycle",
        }.get(source, "general_journal")
        document = row["Document number"]
        date = row["Posting date"]
        amount = sum(float((line["Debit"] or "0").replace(",", "").replace("$", "")) for line in rows)
        memo = row["Memo"]
        parties = self.records["suppliers_by_id"] if bundle == "ap_cycle" else self.records["customers_by_id"]
        party_id = next((pid for pid in parties if pid.casefold() in memo.casefold()), "")
        facts = {
            "amount": amount, "claimed_amount": amount, "gross": amount,
            "expense_account": row["Account"], "category": row["Account"],
            "supplier_id": party_id, "customer_id": party_id,
            "posting_date": date, "inv_date": date, "claim_date": date, "adj_date": date,
            "pay_date": date, "purpose": memo,
            "ledger_lines": [[line["Account"], line["Debit"], line["Credit"]] for line in rows],
            "gl_clerk_pid": row["Preparer ID"],
        }
        return {"doc_bundle_type": bundle, "doc_facts": facts,
                "document_number": document, "posting_date": date, "memo": memo}
