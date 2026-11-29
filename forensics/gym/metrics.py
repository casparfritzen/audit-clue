"""Score budgeted plans, dispositions, detector inputs and proof provenance offline."""

import sys
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from functools import lru_cache, wraps
from importlib.util import module_from_spec, spec_from_file_location
from unittest.mock import patch

from forensics.gym.config import DECISIVE_PLAN_ENTRIES, PROJECT_ROOT


class DetectorRows:
    """Count filtered SQL rows consumed by a detector on pre-profile revisions."""

    def __init__(self, cursor):
        """Wrap a cursor while retaining the chained execute/fetch interface of the scanner connection."""
        self.cursor = cursor
        self.rows = 0

    def execute(self, *args, **kwargs):
        """Execute a detector query and preserve the counting wrapper."""
        self.cursor.execute(*args, **kwargs)
        return self

    def fetchall(self):
        """Count the rows retrieved by the detector."""
        result = self.cursor.fetchall()
        self.rows += len(result)
        return result

    def fetchone(self):
        """Count a retrieved row, excluding a missing result."""
        result = self.cursor.fetchone()
        self.rows += result is not None
        return result

    def __getattr__(self, key):
        """Forward other cursor operations."""
        return getattr(self.cursor, key)


@contextmanager
def observe_detectors(module):
    """Observe detector calls when the scanner lacks its native data profile."""
    observed = {}

    def observe(name, detector):
        """Capture raw lead counts and filtered SQL or grouped inputs."""
        @wraps(detector)
        def measure(ctx, *args, **kwargs):
            """Keep the detector's decision and record its measured inputs."""
            cursors = [DetectorRows(arg) if hasattr(arg, "fetchall") else arg for arg in args]
            result = detector(ctx, *cursors, **kwargs)
            leads = result[0] if isinstance(result, tuple) else result
            rows = sum(arg.rows if isinstance(arg, DetectorRows) else len(arg)
                       if isinstance(arg, (list, tuple)) else 0 for arg in cursors)
            observed[name] = {"rows_examined": rows, "leads_produced": len(leads)}
            return result
        return measure

    with ExitStack() as stack:
        for name, fn in vars(module).copy().items():
            if name.startswith("_detect_") and callable(fn):
                stack.enter_context(patch.object(module, name, observe(name.removeprefix("_detect_"), fn)))
        yield observed


def detector_metrics(bundle, observed):
    """Prefer the scanner's native counts and normalize the row field name."""
    profile = (bundle.get("data_profile") or {}).get("detectors")
    if profile is None:
        return observed
    return {
        name: {
            "rows_examined": item.get("rows_examined", item.get("rows_matched")),
            "leads_produced": item["leads_produced"],
        }
        for name, item in profile.items()
    }


def planned_entries(leads, pick, batch_size):
    """Take the first unique initial entries in the shipped lead order."""
    entries = {}
    for lead in leads:
        for entry in pick(lead, batch_size):
            entries[entry] = None
            if len(entries) == DECISIVE_PLAN_ENTRIES:
                return list(entries)
    return list(entries)


def decisive_coverage(culprits, plan, documents):
    """Count schemes with a proving-type bundle among the initial planned entries."""
    by_entry = defaultdict(set)
    for scheme in culprits:
        proving = set(scheme.get("proving_document_types") or ())
        for entry in set(scheme["entry_numbers"]) & set(plan):
            by_entry[entry].update(proving)
    types = {entry: {doc["document_type"] for doc in documents(entry)} for entry in by_entry}
    return sum(
        any(types[entry] & set(scheme.get("proving_document_types") or ())
            for entry in set(scheme["entry_numbers"]) & types.keys())
        for scheme in culprits
    )


def dispositions(culprits, examined_entries, outcomes, accusations, at_cap):
    """Follow each examined scheme through clearances and subsequent proven recoveries."""
    examined = set(examined_entries)
    proven = {acc["accusation_id"]: acc["proven_scheme_id"] for acc in accusations
              if acc.get("proven_scheme_id")}
    counts = dict(examined=0, wrongly_cleared=0, never_examined=0, unresolved_at_cap=0,
                  unresolved=0, recovered=0)
    for scheme in culprits:
        entries = set(scheme["entry_numbers"])
        if not entries & examined:
            counts["never_examined"] += 1
            continue
        counts["examined"] += 1
        cleared = found = recovered = False
        for outcome in outcomes.values():
            if proven.get(outcome.get("accusation_id")) == scheme["scheme_id"]:
                found = True
                recovered = cleared
            elif not found and outcome.get("verdict") == "cleared" and entries.intersection(outcome.get("entries_pulled", ())):
                cleared = True
        if recovered:
            counts["recovered"] += 1
        elif cleared:
            counts["wrongly_cleared"] += 1
        elif not found:
            counts["unresolved"] += 1
            counts["unresolved_at_cap"] += int(at_cap)
    return counts


@lru_cache(maxsize=1)
def proof_reader():
    """Load the judge's typed parsers separately from the evaluated pipeline."""
    path = PROJECT_ROOT / "pbc_ai" / "docparse"
    spec = spec_from_file_location(
        "forensics.gym._proof_docparse", path / "__init__.py",
        submodule_search_locations=[str(path)],
    )
    reader = module_from_spec(spec)
    sys.modules[spec.name] = reader
    spec.loader.exec_module(reader)
    return reader


def supported_actor(accusation, held):
    """Require an unambiguous typed actor in a held document on a cited entry."""
    reader = proof_reader()
    candidate = reader.PersonRef(str(accusation["name"]), employee_id=accusation.get("employee_id"))
    cited_entries = set(accusation["transaction_ids"])
    for doc_id in accusation["document_ids"]:
        document = held.get(doc_id)
        if not document or document["entry_number"] not in cited_entries:
            continue
        analysis = reader.analyze_bundle([{
            **document,
            "doc_type": document["document_type"],
            "transaction_id": document["entry_number"],
            "raw_bytes": document["content"],
        }])
        matches = [profile for profile in analysis.people.values() if profile.person.matches(candidate)]
        if len(matches) == 1 and matches[0].has_active_role:
            return True
    return False
