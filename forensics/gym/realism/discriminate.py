"""Offline, grouped hold-out tests for journal entries, document bodies and PBC bundles."""

import argparse
import calendar
import hashlib
import io
import json
import math
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# Allow the documented standalone invocation to load the original core case renderer.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from forensics.ch_engine import open_ledger_connection, read_ledger_file
from forensics.ledger_roles import resolve_ledger_roles
from forensics.records_parser import read_case_records

SEED = 73419
ENTRY_LIMIT = 3500
CORE_BACKGROUND = 800
MAX_DEPTH = 4
MIN_LEAF = 2
DOC_WORDS = set(
    "approval approved archive attached attachment beneficiary by change claimant company confirmation contact date department director further holder incorporated invoice mail message messages none note number order original payment person posted purchase receipt recorded reference registration request search settlement since status supplier synthetic voucher".split()
)


def read_json(path):
    """Load an existing local JSON artifact."""
    return json.loads(path.read_bytes())


def band(n):
    """Use coarse powers of two to avoid encoding individual values."""
    return int(math.log2(1 + abs(n)))


def shape(text):
    """Keep separators and digit widths without a company year or literal ID."""
    return re.sub(r"[A-Za-z]+", "A", re.sub(r"\d", "9", text))


def ledger(path):
    """Load canonical dates and aggregate entries in physical posting order."""
    records = read_case_records(path / "records")
    chart = [
        row for name in records["by_kind"].get("chart_of_accounts", ())
        for row in records["tables"].get(name, ())
    ]
    entries = {}
    ledger_path = path / "ledger.csv.gz"
    con = open_ledger_connection(ledger_path)
    try:
        roles = resolve_ledger_roles(con, chart)
    finally:
        con.close()
    # Rows come from the file in Python so they keep physical posting order.
    columns, rows, _ = read_ledger_file(ledger_path)
    headers = ["Entry number", "Posting date", "Source", "Account", "Debit",
               "Memo", "Document number", "Preparer ID", "Approver ID"]
    picks = [columns.index(name) for name in headers]
    for row in rows:
        key, *values = (row[i] for i in picks)
        if key is None:
            continue
        if key not in entries:
            entries[key] = [dict(zip(headers[1:], values)), [], 0.0]
        entries[key][1].append(values[2] or "")
        entries[key][2] += float(values[3] or 0)

    by_journal = defaultdict(list)
    for role, names in roles["journal"].items():
        for name in names:
            by_journal[name].append(role)
    financing_accounts = set().union(*(roles["account"][role] for role in (
        "debt", "interest_expense", "dividends_payable",
    )))
    for row, accounts, _ in entries.values():
        candidates = by_journal.get(row["Source"], [])
        if {"treasury", "bank"} <= set(candidates):
            role = "treasury" if financing_accounts.intersection(accounts) else "bank"
        else:
            role = candidates[0] if len(candidates) == 1 else "unresolved"
        row["Source"] = role
        for field in ("Memo", "Document number", "Preparer ID", "Approver ID"):
            row[field] = row[field] or ""
    return entries


def entry_features(entries, wanted):
    """Summarize dates, amounts, references, posting roles and journal vocabulary."""
    approvals = defaultdict(set)
    refs = defaultdict(set)
    daily = Counter()
    prefix_prev = {}
    ref_pattern = re.compile(r"\b[A-Za-z]{2,}[-#._]?\d{3,}\b")
    for row, _, _ in entries.values():
        date = row["Posting date"]
        approvals[row["Preparer ID"]].add(row["Approver ID"])
        daily[row["Source"], date] += 1
        for ref in set(ref_pattern.findall(row["Memo"] + " " + row["Document number"])):
            refs[ref].add((date, row["Source"]))
    result = {}
    prev = None
    for key, (row, accounts, amt) in entries.items():
        doc, memo = row["Document number"], row["Memo"]
        date, source = row["Posting date"], row["Source"]
        match = re.search(r"(\d+)$", doc)
        prefix = re.sub(r"\d+", "#", doc)
        seq = int(match[1]) if match else 0
        if key in wanted:
            tokens = re.findall(r"\b[a-z][a-z-]+\b", memo)
            links = [
                other
                for ref in set(ref_pattern.findall(memo + " " + doc))
                for other, _ in refs[ref]
                if date and other and other != date
            ]
            invoice_lags = [
                (date - other).days
                for ref in set(ref_pattern.findall(memo))
                for other, journal in refs[ref]
                if source == "supplier_payments"
                and journal == "supplier_invoices"
                and date and other and other <= date
            ]
            feats = dict(
                lines=len(accounts),
                accounts="|".join(accounts),
                source=source,
                doc_format=shape(doc),
                doc_prefix=prefix,
                memo_length=band(len(memo)),
                memo_shape=shape(memo),
                cents=round(amt * 100) % 100,
                leading_digit=next((c for c in f"{amt:.2f}" if c in "123456789"), "0"),
                amount_band=band(amt),
                whole=amt.is_integer(),
                weekday=date.weekday() if date else "unknown",
                month_end=date.day == calendar.monthrange(date.year, date.month)[1] if date else "unknown",
                posting_gap=band((date - prev).days) if date and prev else "unknown" if not date else "first",
                day_volume=band(daily[source, date]),
                sequence_gap=band(seq - prefix_prev.get(prefix, seq)),
                approvers=band(len(approvals[row["Preparer ID"]])),
                self_approved=bool(row["Preparer ID"])
                and row["Preparer ID"] == row["Approver ID"],
                approver_missing=not row["Approver ID"],
                ref_count=band(len(links)),
                invoice_payment_days=band(min(invoice_lags))
                if invoice_lags
                else "unlinked",
                ref_lag=band(min(abs((date - d).days) for d in links))
                if links
                else "none",
                memo_amount=f"{source}|{tokens[:1]}|{band(amt)}",
            )
            result[key] = {f"{k}={v}" for k, v in feats.items()} | {
                "memo:" + w for w in tokens
            }
        prev = date
        prefix_prev[prefix] = seq
    return result


def doc_features(raw, ext):
    """Describe layout, field labels, whitespace, ID/date formats and references."""
    s = raw.decode("utf-8", errors="replace")
    if ext == ".pdf" and raw.startswith(b"%PDF"):
        from pypdf import PdfReader

        s = "\n".join(
            page.extract_text() or "" for page in PdfReader(io.BytesIO(raw)).pages
        )
    css = re.findall(r"<style\b[^>]*>(.*?)</style>", s, re.I | re.S)
    body = re.sub(r"<style\b[^>]*>.*?</style>|<[^>]*>", " ", s, flags=re.I | re.S)
    tags = re.findall(r"<(\w+)\b", s.lower())
    words = re.findall(r"[a-z]+", body.lower())
    feats = dict(
        size=band(len(raw)),
        lines=band(s.count("\n")),
        crlf="\r\n" in s,
        indent=band(len(re.findall(r"\n +", s))),
        css_size=band(sum(map(len, css))),
        tag_order="/".join(tags[:12]),
        text_words=band(len(words)),
        iso_date=bool(re.search(r"\d{4}-\d\d-\d\d", body)),
        us_date=bool(re.search(r"\d\d/\d\d/\d{4}", body)),
        person_id=bool(re.search(r"\bp-\d+", body)),
        middle_initial=bool(re.search(r"\b[A-Z][a-z]+ [A-Z]\. [A-Z]", body)),
        refs=band(len(set(re.findall(r"\b[A-Z]{2,}-\d+", body)))),
        label_order="/".join(w for w in words[:30] if w in DOC_WORDS),
    )
    return (
        {f"{k}={v}" for k, v in feats.items()}
        | {"word:" + w for w in DOC_WORDS.intersection(words)}
        | {"tag:" + t for t in tags}
        | {"css:" + p for p in re.findall(r"([\w-]+)\s*:", " ".join(css))}
    )


def practice_bundles(real):
    """Use single-entry ready responses only. Missing cache rows have unknown coverage."""
    cache = real.parent / "pbc_cache" / real.name
    bundles = {}
    for path in sorted((cache / "entries").glob("*.json")):
        entry = read_json(path)
        if entry["status"] == "ready" and entry["scope_transaction_ids"] == [
            entry["transaction_id"]
        ]:
            docs = []
            for d in entry["documents"]:
                f = cache / "documents" / (d["document_id"] + ".bin")
                docs.append((d["filename"], f.read_bytes() if f.exists() else None))
            bundles[entry["transaction_id"]] = docs
    if not bundles:
        raise ValueError(f"No single-entry ready responses under {cache}/entries")
    return bundles


def case_bundles(case, planted):
    """Read all disk bundles or render core through its offline API implementation."""
    manifest = case / "documents/manifest.json"
    if manifest.exists():
        m = read_json(manifest)
        return {
            k: [
                (d["filename"], (manifest.parent / k / d["filename"]).read_bytes())
                for d in docs
            ]
            for k, docs in m.items()
        }, set(k for k, v in m.items() if v)
    from forensics.gym.local_api import LocalCorteaAPI

    api = LocalCorteaAPI(case)
    keys = sorted(set(api._entries) - planted)
    keys = sorted(
        planted | set(random.Random(SEED).sample(keys, min(CORE_BACKGROUND, len(keys))))
    )
    bundles = {
        k: [(d["filename"], d["content"]) for d in api._get_entry_docs(k)] for k in keys
    }
    return bundles, None


def doc_type(filename):
    """Normalize the organizer's type-name prefix and file format symmetrically."""
    return Path(filename).stem.split("-")[0].lower(), Path(filename).suffix.lower()


def packet_rows(bundles, entries, groups):
    """Use each unique document body once and retain its entry as the holdout group."""
    docs, packets, seen = [], [], set()
    for k, items in sorted(bundles.items()):
        types = []
        source = entries[k][0]["Source"]
        for filename, raw in items:
            typ, ext = doc_type(filename)
            types.append(typ)
            if raw is not None:
                digest = hashlib.sha256(raw).digest()
                if digest not in seen:
                    docs.append((groups.get(k, k), (typ, ext), doc_features(raw, ext)))
                    seen.add(digest)
        features = {"size=" + str(len(items)), "set=" + ",".join(sorted(types))}
        for typ in types:
            features.update({"holds:" + typ, source + " holds:" + typ})
        packets.append((groups.get(k, k), source, features))
    return docs, packets


def split(rows):
    """Assign whole groups to folds before balancing document types or journals."""
    keys = sorted({r[0] for r in rows})
    random.Random(SEED).shuffle(keys)
    hold = set(keys[: max(1, round(len(keys) / 3))])
    return [[r for r in rows if (r[0] in hold) == test] for test in [False, True]]


def match(left, right):
    """Sample equal counts per shared stratum in this fold without replacement."""
    sides = []
    rng = random.Random(SEED)
    for rows in (left, right):
        side = defaultdict(list)
        for _, kind, features in rows:
            if kind != "unresolved":
                side[kind].append(features)
        sides.append(side)
    out = []
    for kind in sorted(sides[0].keys() & sides[1].keys()):
        n = min(len(s[kind]) for s in sides)
        for label, side in enumerate(sides):
            out.extend((x, label) for x in rng.sample(side[kind], n))
    return out


def fit(rows, depth, rules):
    """Fit a shallow binary tree by weighted Gini decrease on training rows only."""
    n = len(rows)
    pos = sum(y for _, y in rows)
    if not depth or pos in (0, n):
        return int(2 * pos > n)
    counts = [Counter(), Counter()]
    for features, y in rows:
        counts[y].update(features)
    best = (0, "")
    for f in counts[0].keys() | counts[1].keys():
        hits = counts[1][f]
        total = hits + counts[0][f]
        if min(total, n - total) >= MIN_LEAF:
            gain = 2 * (hits - total * pos / n) ** 2 * n / (total * (n - total))
            best = max(best, (gain, f))
    gain, f = best
    if not gain:
        return int(2 * pos > n)
    rules[f] += gain
    return (
        f,
        fit([(x, y) for x, y in rows if f in x], depth - 1, rules),
        fit([(x, y) for x, y in rows if f not in x], depth - 1, rules),
    )


def evaluate(left, right):
    """Report balanced accuracy, support, class recalls and strongest training splits."""
    train, test = [match(a, b) for a, b in zip(split(left), split(right))]
    report = {"train_per_class": len(train) // 2, "test_per_class": len(test) // 2}
    if not train or not test:
        return dict(report, balanced_accuracy=None, top_features=[])
    rules = Counter()
    tree = fit(train, MAX_DEPTH, rules)
    hits = [0, 0]
    for x, y in test:
        node = tree
        while isinstance(node, tuple):
            node = node[1] if node[0] in x else node[2]
        hits[y] += node == y
    return dict(
        report,
        balanced_accuracy=round(sum(hits) / len(test), 5),
        recall=[round(2 * h / len(test), 5) for h in hits],
        top_features=[k for k, _ in rules.most_common(6)],
    )


def truth_groups(truth):
    """Keep all entries sharing a planted participant or vignette in one fold."""
    neighbors = defaultdict(set)
    for actor in truth["culprits"] + truth["lookalikes"]:
        person = ("person", actor["employee_id"])
        for entry in actor["entry_numbers"]:
            node = ("entry", entry)
            neighbors[node].add(person)
            neighbors[person].add(node)
    groups = {}
    visited = set()
    for start in sorted(neighbors):
        if start in visited:
            continue
        stack = [start]
        while stack:
            node = stack.pop()
            if node in visited:
                continue
            visited.add(node)
            if node[0] == "entry":
                groups[node[1]] = "actor-group:" + start[1]
            stack.extend(neighbors[node] - visited)
    return groups


def amount_profile(entries, keys):
    """Describe leading-digit distance from Benford and the prevalence of round amounts."""
    digits = Counter()
    cents = Counter()
    for key in keys:
        total = round(entries[key][2] * 100)
        if total:
            digits[int(str(abs(total))[0])] += 1
        cents[abs(total) % 100] += 1
    n = sum(digits.values())
    frequencies = [digits[d] / n for d in range(1, 10)] if n else []
    return {
        "entries": len(keys),
        "first_digit_fraction": [round(v, 4) for v in frequencies],
        "benford_mean_absolute_difference": round(
            sum(abs(v - math.log10(1 + 1 / d)) for d, v in enumerate(frequencies, 1))
            / 9,
            5,
        )
        if n
        else None,
        "whole_dollar_fraction": round(cents[0] / len(keys), 4) if keys else None,
        "most_common_cents": cents.most_common(5),
    }


def run(real, case):
    """Compare generated background, plants, like-for-like documents and bundles."""
    groups = truth_groups(read_json(case / "truth.json"))
    samples, docs, bundles, planted_rows = [], [], [], []
    coverage = {}
    amount_profiles = {}
    for label, path in enumerate((real, case)):
        entries = ledger(path)
        plants = groups if label else {}
        background = sorted(entries.keys() - plants.keys())
        amount_profiles["case_background" if label else "practice"] = amount_profile(
            entries, background
        )
        if label:
            amount_profiles["planted"] = amount_profile(entries, plants)
        rng = random.Random(SEED)
        selected = rng.sample(background, min(ENTRY_LIMIT, len(background)))
        features = entry_features(entries, set(selected) | plants.keys())
        samples.append([(k, entries[k][0]["Source"], features[k]) for k in selected])
        if label:
            planted_rows = [
                (v, entries[k][0]["Source"], features[k]) for k, v in plants.items()
            ]
            packets, available = case_bundles(path, set(plants))
            coverage = {
                "background_entries": len(background),
                "planted_entries": len(plants),
                "background_bundles_materialized": len(available - plants.keys())
                if available is not None
                else None,
                "background_bundles_observed": sum(
                    bool(v) for k, v in packets.items() if k not in plants
                ),
                "background_entries_examined": len(background)
                if available is not None
                else len(packets.keys() - plants.keys()),
            }
        else:
            packets = practice_bundles(path)
        d, b = packet_rows(packets, entries, plants)
        docs.append(d)
        bundles.append(b)
    return dict(
        ledger=evaluate(*samples),
        planted=evaluate(samples[1], planted_rows),
        documents=evaluate(*docs),
        bundles=evaluate(*bundles),
        coverage=coverage,
        amount_profiles=amount_profiles,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", type=Path, required=True)
    parser.add_argument("--case", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.real, args.case), indent=2))
