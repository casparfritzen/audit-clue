"""Replay paired Practice exports with the same cached documents and private scheme key."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from forensics.gym.case_loader import read_json
from forensics.gym.config import PROJECT_ROOT, SUITE_CACHE
from forensics.gym.local_api import LocalCorteaAPI
from forensics.gym.run_suite import score_case


class VariantPracticeAPI(LocalCorteaAPI):
    """Translate only ledger references at the mock API boundary."""

    def __init__(self, original, variant):
        """Use verified Practice evidence for the generated ledger aliases."""
        super().__init__(original)
        self.canonical = read_json(variant / "variant-map.json")["entries"]
        self.aliases = {old: new for new, old in self.canonical.items()}

    def post_pbc(self, body, **kwargs):
        """Serve the same underlying document via a variant entry reference."""
        entries = body.get("transaction_ids", [])
        translated = [self.canonical.get(entry, entry) for entry in entries]
        status, payload = super().post_pbc({**body, "transaction_ids": translated}, **kwargs)
        if status == 200:
            payload = {**payload, "resolved_scope": {**payload["resolved_scope"], "transaction_ids": entries}}
        return status, payload

    def post_accuse(self, body):
        """Grade canonical entries and keep scheme identifiers comparable."""
        entries = [self.canonical.get(entry, entry) for entry in body.get("transaction_ids", [])]
        return super().post_accuse({**body, "transaction_ids": entries})

    def list_accusations(self):
        """Return ledger references in the variant namespace."""
        data = super().list_accusations()
        for row in data["accusations"]:
            row["transaction_ids"] = [self.aliases.get(entry, entry) for entry in row["transaction_ids"]]
        return data


def same_schemes(original, scrambled):
    """Require a nonempty reference signal and identical stable scheme identifiers."""
    ids = lambda card: {scheme["scheme_id"] for scheme in card["found_schemes"]}
    return bool(ids(original)) and ids(original) == ids(scrambled)


def check_portability(fixture, baseline, candidate, mode, cap):
    """Build one variant on the baseline and verify each revision's replay parity."""
    module = Path("forensics/tests/make_variant.py")
    builder = PROJECT_ROOT if (PROJECT_ROOT / module).is_file() else baseline
    if not (builder / module).is_file():
        return {"passed": False, "reason": "The trusted Practice variant builder is unavailable."}
    if not all((fixture / path).is_file() for path in (
        "ledger.csv.gz", "records/index.csv", "documents/manifest.json", "truth.json", "case.json",
    )):
        return {"passed": False, "reason": "The verified Practice replay fixture is unavailable."}

    with TemporaryDirectory(prefix="gym-practice-variant-") as directory:
        variant = Path(directory) / "scrambled"
        generated = subprocess.run(
            [sys.executable, "-m", "forensics.tests.make_variant", str(fixture), str(variant)],
            cwd=builder, env={**os.environ, "PYTHONPATH": str(builder)},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if generated.returncode:
            return {"passed": False, "reason": "The Practice variant could not be built."}
        result = {}
        for label, target in (("baseline", baseline), ("candidate", candidate)):
            task = ("practice", 0, target, mode, SUITE_CACHE, cap)
            try:
                plain = score_case(task, fixture=fixture)["score"]
                changed = score_case(task, fixture=variant, variant_origin=fixture)["score"]
            except (RuntimeError, ValueError, OSError):
                return {"passed": False, "reason": f"Practice portability failed to run on {label}."}
            result[label] = {
                "original_found": plain["found_culprits"], "variant_found": changed["found_culprits"],
                "same_schemes": same_schemes(plain, changed),
            }
        passed = all(report["same_schemes"] for report in result.values())
        return {"passed": passed, **result,
                "reason": "Practice schemes matched." if passed else "Practice scheme parity failed or had no reference findings."}
