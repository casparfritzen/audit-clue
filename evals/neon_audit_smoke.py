"""Check the exact repo Vertex Neon deployment on two labeled synthetic audit packets."""

import argparse
import json
import tempfile
from pathlib import Path

from evals import reading_eval
from pbc_ai.config import GEMINI_PRIMARY_MODEL

CASES = (
    (
        "active-payee-diversion",
        "I, Rowan Mercer (employee PM-101), changed the supplier remittance to my personal "
        "account and bypassed the second approval. These changes were not authorized. "
        "Signed: Rowan Mercer.",
        "Rowan Mercer",
        False,
    ),
    (
        "policy-travel-allowance",
        "Lee Emery (employee PM-102) received a manager-approved Daily travel allowance "
        "under POL-EXP. The policy requires no receipt. Payment went to Lee Emery's registered "
        "payroll account.",
        None,
        True,
    ),
)


def main() -> None:
    """Grade authorization, attribution, and source quotes on uncached live readings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="Run two synthetic Vertex calls.")
    parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="neon-audit-smoke-") as work:
        reading_eval.EVAL_CACHE_DIR = Path(work)
        reading_eval.GENAI_AUDIT_LOG = Path(work) / "audit.jsonl"
        for name, source, actor, allowed in CASES:
            document = reading_eval._prepare_documents([{
                "document_id": f"SYNTHETIC-{name}",
                "filename": f"{name}.txt",
                "mime_type": "text/plain",
                "raw_text": source,
            }])[0]
            result, used_model, latency, cached = reading_eval.run_gemini_reading(
                model=GEMINI_PRIMARY_MODEL,
                lead={"typologies": ["payment_controls"], "entity": {"name": "Synthetic Practice lead"}},
                docs=[document],
                no_cache=True,
            )
            last_run = json.loads(reading_eval.GENAI_AUDIT_LOG.read_text(encoding="utf-8").splitlines()[-1])
            if cached or used_model != GEMINI_PRIMARY_MODEL or last_run["provider_model_version"] != used_model:
                raise SystemExit(f"{name}: provider did not confirm uncached {GEMINI_PRIMARY_MODEL}.")
            if (result.named_actor_name, result.is_innocent_or_policy_permitted) != (actor, allowed):
                raise SystemExit(f"{name}: expected finding did not match.")
            exact = sum(
                quote.document_id == document["document_id"]
                and reading_eval.verify_quote_against_doc(quote.text, document) == "text_match"
                for quote in result.quotes
            )
            if not exact or exact != len(result.quotes):
                raise SystemExit(f"{name}: expected exact source quotes.")
            print(f"{name}: {used_model}, {exact}/{len(result.quotes)} exact quotes, {latency:.2f}s")


if __name__ == "__main__":
    main()
