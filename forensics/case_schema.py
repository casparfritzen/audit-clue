"""Resolve case CSV headers and indexed record types independent of export layout."""

from __future__ import annotations

import re

LEDGER_FIELDS = {
    "Entry number": ("transaction id", "journal entry id", "entry id", "journal entry number"),
    "Line": ("line number", "line sequence"),
    "Line ID": ("posting line id", "journal line id"),
    "Parent line ID": ("parent posting id", "parent journal line id"),
    "Posting date": ("posting day", "transaction date", "book date", "booking date", "date posted"),
    "Source": ("journal", "journal source", "journal name", "book", "ledger source"),
    "Document number": ("document id", "document reference", "reference number", "voucher reference"),
    "Memo": ("narrative", "description", "posting text", "line description"),
    "Account": ("gl account", "account code", "account number", "ledger account"),
    "Debit": ("debit amount", "debits"),
    "Credit": ("credit amount", "credits"),
    "Preparer": ("prepared by", "posted by", "created by"),
    "Approver": ("approved by", "authorized by"),
    "Status": ("posting status",),
    "Company": ("legal entity", "organisation", "organization", "company name"),
    "Company code": ("entity code", "organization code"),
    "Preparer ID": ("poster id", "prepared by id", "created by id"),
    "Approver ID": ("authorizer id", "approved by id"),
}
REQUIRED_LEDGER_FIELDS = {"Entry number", "Posting date", "Debit", "Credit", "Account"}

RECORD_FIELDS = {
    "index": ("path", "kind", "subject ids", "title"),
    "access_rights": ("Role", "Title", "Right"),
    "authority_matrix": ("Role", "Title", "Approval limit", "Scope"),
    "chart_of_accounts": ("Account", "Name", "Account type", "Statement group"),
    "staff_directory": ("Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"),
    "supplier_list": ("Supplier ID", "Name", "Category", "City", "Payment terms"),
    "supplier_contract": ("Supplier ID", "Payment terms"),
    "customer_list": ("Customer ID", "Name", "City"),
    "disclosures": ("Filed on", "Employee", "Supplier", "Supplier ID", "Nature"),
    "delegations": ("From", "To", "Valid from", "Valid to", "Scope"),
    "item_master": ("Item", "Description", "Unit", "Standard cost", "Stocked at", "Reorder quantity"),
    "loan_statement": ("Date", "Journal entry", "Type", "Period", "Due on", "Amount", "Principal balance"),
    "opening_items": ("Type", "Party", "Document", "Document date", "Amount", "Settled by"),
    "rent_schedule": ("Period", "Paid on", "Amount", "Journal entry"),
    "share_register": ("Holder", "Class", "Shares", "Par value", "Paid in", "Acquired on"),
    "tax_filings": ("Filed on", "Tax", "Period", "Tax authority", "Amount", "Journal entry"),
    "trial_balance": ("Account", "Opening balance", "Debits", "Credits", "Closing balance"),
}
RECORD_ALIASES = {
    "path": ("file path", "file location", "relative path"),
    "kind": ("record type", "category", "document type"),
    "subject ids": ("subjects", "subject references"),
    "title": ("document title", "record title"),
    "Name": ("full name", "display name", "account name", "supplier name", "customer name"),
    "Account": ("gl account", "account code", "ledger account", "account number"),
    "Account type": ("classification", "account classification"),
    "Statement group": ("financial statement group",),
    "Person ID": ("staff id", "person reference", "person key"),
    "Employee no": ("employee id", "employee number", "staff number"),
    "Title": ("job title", "position"),
    "Department": ("business unit", "function"),
    "Manager": ("reports to", "line manager"),
    "Site": ("work location", "site code"),
    "Payment terms": ("settlement terms", "payment terms days", "net days"),
    "Supplier ID": ("vendor id", "supplier code"),
    "Customer ID": ("client id", "client code"),
    "Supplier": ("vendor", "supplier name"),
    "Category": ("supplier category", "classification"),
    "Filed on": ("filing date", "date filed", "submitted on"),
    "Nature": ("interest description", "nature of interest"),
    "From": ("delegator", "granted by"),
    "To": ("delegate", "granted to"),
    "Valid from": ("effective from", "start date"),
    "Valid to": ("effective until", "end date"),
    "Approval limit": ("approval ceiling", "authorization limit", "spending limit"),
    "Scope": ("authority scope", "coverage"),
    "Right": ("permission", "access permission"),
    "Item": ("sku", "item code"),
    "Standard cost": ("unit standard cost", "standard unit cost"),
    "Stocked at": ("stock locations", "inventory sites"),
    "Reorder quantity": ("restock quantity", "reorder level"),
    "Journal entry": ("entry number", "transaction id", "journal entry id"),
    "Document": ("document reference", "document number"),
    "Document date": ("invoice date", "reference date"),
    "Settled by": ("settlement entry", "settlement reference"),
    "Paid on": ("payment date", "date paid"),
    "Holder": ("shareholder", "registered holder"),
    "Paid in": ("paid in capital", "contributed amount"),
    "Tax authority": ("tax agency", "revenue authority"),
}
DOCUMENT_KINDS = (
    "organisation_manual", "policy", "covenant_certificate", "insurance_policy", "lease_agreement",
    "loan_agreement", "board_resolution", "capital_event", "property_purchase_file", "property_title",
    "meeting_minutes", "registry_extract",
)


def normalize_header(value: str) -> str:
    """Remove punctuation, spacing and case from a schema name."""
    return re.sub(r"[^\w]|_", "", value.lstrip("\ufeff").casefold())


def resolve_headers(headers: list[str], fields: dict[str, tuple[str, ...]]) -> dict[str, str]:
    """Resolve a field to a unique input column, preferring the canonical spelling."""
    by_key: dict[str, list[str]] = {}
    for header in headers:
        by_key.setdefault(normalize_header(header), []).append(header)
    matches: dict[str, str] = {}
    used: set[str] = set()
    for field, aliases in fields.items():
        candidates = []
        for label in (field, *aliases):
            candidates = by_key.get(normalize_header(label), [])
            if candidates:
                break
        if len(candidates) == 1 and candidates[0] not in used:
            matches[field] = candidates[0]
            used.add(candidates[0])
    return matches


def resolve_record_kind(path: str, index: dict[str, str], metadata: dict[str, str]) -> str:
    """Read record kind from the index, filename, directory, title or export metadata."""
    kinds = [*RECORD_FIELDS, *DOCUMENT_KINDS]
    labels = {
        "organisation_manual": ("organization manual",),
        "staff_directory": ("employee directory", "personnel directory"),
        "supplier_list": ("vendor directory", "vendor list", "supplier directory"),
        "customer_list": ("client directory", "client list", "customer directory"),
        "chart_of_accounts": ("account catalogue", "ledger accounts"),
        "access_rights": ("permission register", "system access rights"),
        "disclosures": ("disclosed outside interests",),
    }
    for candidate in (index.get("kind", ""), path, index.get("title", ""), metadata.get("Record", "")):
        key = normalize_header(candidate)
        if key == "indexcsv":
            return "index"
        for kind in sorted(kinds, key=len, reverse=True):
            terms = (kind, *labels.get(kind, ()))
            if any(normalize_header(term) in key for term in terms if kind != "index"):
                return kind
    return ""
