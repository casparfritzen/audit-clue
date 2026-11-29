"""Score one fixed fixture with pipeline code from the requested checkout."""

from __future__ import annotations

import contextlib
import json
import sys
import tempfile
from pathlib import Path


def main():
    """Load trusted Gym modules and resolve production imports from the target tree."""
    import forensics.gym

    target, generator, source, mode, output, cap, *variant = sys.argv[1:]
    sys.path.insert(0, target)
    forensics.__path__.insert(0, str(Path(target) / "forensics"))

    from forensics.gym.adapter import run_practice_loop_on_gym_case
    from forensics.gym.config import SUITE_MAX_GEMINI_CALLS_PER_CASE

    with tempfile.TemporaryDirectory(prefix="gym-case-") as directory:
        work = Path(directory)
        case = Path(source)
        api = None
        if variant:
            from forensics.gym.portability import VariantPracticeAPI
            api = VariantPracticeAPI(Path(variant[0]), case)
        elif generator == "external":
            from forensics.gym.external import ExternalCaseAPI
            api = ExternalCaseAPI(case, work / "external")
            case = case / "dataset"
        with contextlib.redirect_stdout(sys.stderr):
            score, _, state = run_practice_loop_on_gym_case(
                case_dir=case, eval_work_dir=work / "pipeline", max_wrong_accusations=0,
                max_gemini_calls=SUITE_MAX_GEMINI_CALLS_PER_CASE, verbose=False, mode=mode,
                api=api, document_cap=int(cap), track_metrics=not variant,
            )
        Path(output).write_text(json.dumps({
            "score": score, "decisions": state["outcomes_by_lead"] if generator != "external" else {},
        }), encoding="utf-8")


if __name__ == "__main__":
    main()
