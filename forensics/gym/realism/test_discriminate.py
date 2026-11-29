"""Synthetic regression fixtures for matching, group isolation, and both cache formats."""
import csv
import gzip
import json
from forensics.gym.realism import discriminate as audit


def test_group_split_and_strata():
    """All related rows stay together. A source-exclusive type cannot earn points."""
    left = [
        (str(i), kind, {"common"}) for i in range(30) for kind in ("shared", "left")
    ]
    right = [
        (str(i), kind, {"common"}) for i in range(30) for kind in ("shared", "right")
    ]
    train, test = audit.split(left)
    assert {k for k, _, _ in train}.isdisjoint(k for k, _, _ in test)
    result = audit.evaluate(left, right)
    assert result["test_per_class"] == 10 and result["balanced_accuracy"] == 0.5
    assert (
        audit.evaluate(left, [(str(i), "other", set()) for i in range(20)])[
            "balanced_accuracy"
        ]
        is None
    )


def test_full_comparison(tmp_path):
    """Exercise physical files, planted labels, joint requests and identical document bytes."""
    real, case = tmp_path / "practice", tmp_path / "generated"
    cache = tmp_path / "pbc_cache/practice"
    for d in (real, case, cache / "entries", cache / "documents", case / "documents"):
        d.mkdir(parents=True)
    manifest, culprits = {}, []
    for path in [real, case]:
        with gzip.open(path / "ledger.csv.gz", "wt", newline="") as stream:
            fields = [
                "Entry number",
                "Posting date",
                "Source",
                "Account",
                "Debit",
                "Credit",
                "Memo",
                "Document number",
                "Preparer ID",
                "Approver ID",
            ]
            writer = csv.writer(stream)
            writer.writerow(fields)
            for i in range(60):
                k = f"GJ-2025-{i:07d}"
                writer.writerow(
                    [
                        k,
                        "01/03/2025" if path == real else "2025/01/03",
                        "Sales" if path == real else "Customer invoices",
                        "AR",
                        "69.12",
                        "0",
                        "customer invoice",
                        f"INV-{i}",
                        "p-a",
                        "p-b",
                    ]
                )
                f = f"invoice-{i}.csv"
                if path == real:
                    payload = {
                        "transaction_id": k,
                        "scope_transaction_ids": [k] if i else [k, "other"],
                        "status": "ready",
                        "documents": [{"document_id": str(i), "filename": f}],
                    }
                    (cache / "entries" / f"{i}.json").write_text(json.dumps(payload))
                    (cache / "documents" / f"{i}.bin").write_text(
                        f"approval,recorded\n{i},yes"
                    )
                elif i < 30:
                    (case / "documents" / k).mkdir()
                    (case / "documents" / k / f).write_text(f"invoice;amount\n{i};69")
                    manifest[k] = [{"filename": f}]
                    if i < 15:
                        culprits.append({"employee_id": str(i), "entry_numbers": [k]})
    (case / "truth.json").write_text(
        json.dumps({"culprits": culprits, "lookalikes": []})
    )
    (case / "documents/manifest.json").write_text(json.dumps(manifest))
    assert len(audit.practice_bundles(real)) == 59
    result = audit.run(real, case)
    assert result["documents"]["balanced_accuracy"] == 1
    assert result["coverage"]["background_bundles_materialized"] == 15
    assert result["ledger"]["test_per_class"] == 15
    assert result["bundles"]["balanced_accuracy"] == 0.5
    docs, _ = audit.packet_rows(
        {"a": [("invoice-a.csv", b"abc")], "b": [("invoice-b.csv", b"abc")]},
        {k: ({"Source": "Sales"}, [], 0) for k in "ab"},
        {},
    )
    assert len(docs) == 1


def test_core_on_demand(tmp_path):
    """The core adapter uses actual offline-rendered bytes for a routine transaction."""
    case = {"seed": 1, "scale": 1}
    (tmp_path / "truth.json").write_text(json.dumps(case))
    company = dict.fromkeys(
        [
            "company_name",
            "company_reg_no",
            "company_address",
            "company_city",
            "bank_name",
            "main_bank_account",
        ],
        "Example",
    )
    company["fiscal_year"] = 2025
    entry = "GJ-2025-0000001"
    manifest = {
        "entries": {entry: {}},
        "company": company,
        "staff_by_pid": {},
        "customers_by_id": {},
        "suppliers_by_id": {},
    }
    with gzip.open(tmp_path / "pbc_manifest.json.gz", "wt") as f:
        json.dump(manifest, f)
    packets, coverage = audit.case_bundles(tmp_path, set())
    assert coverage is None
    assert packets[entry]
    assert all(isinstance(raw, bytes) for _, raw in packets[entry])


def test_foreign_dates_and_resolved_roles_support_payment_lags(tmp_path):
    """A day-first receipt calendar and mnemonic references survive canonical loading."""
    with gzip.open(tmp_path / "ledger.csv.gz", "wt") as stream:
        stream.write(
            "Entry number,Posting date,Source,Account,Debit,Credit,Memo,Document number\n"
            "E1,03/01/2027,Purchase Ledger,Trade creditors,0,100,Purchase invoice,INV_123\n"
            "E1,03/01/2027,Purchase Ledger,Stock on hand,100,0,Purchase invoice,INV_123\n"
            "E2,18/01/2027,Payments,Trade creditors,100,0,Paid INV_123,PMT_100\n"
            "E2,18/01/2027,Payments,Operating bank,0,100,Paid INV_123,PMT_100\n"
        )
    entries = audit.ledger(tmp_path)
    assert entries["E1"][0]["Posting date"].isoformat() == "2027-01-03"
    assert entries["E1"][0]["Source"] == "supplier_invoices"
    assert entries["E2"][0]["Source"] == "supplier_payments"
    assert "invoice_payment_days=4" in audit.entry_features(entries, {"E2"})["E2"]
