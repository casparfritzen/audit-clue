"""Test obvious synthetic artifacts with a source-matched, group-held-out classifier."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import math
import random
import re

from . import config as cfg

TOKEN = re.compile(r"[a-z]+")
REF = re.compile(r"(\d+)$")


def features(row: dict[str, str], position: int, ledger_lines: int, year: int) -> tuple[str, ...]:
    """Extract observable bins and memo tokens while dropping names' numeric references."""
    bins = cfg.ENTRY_BINS
    day = datetime.strptime(row["Posting date"], "%m/%d/%Y").date()
    serial = int(row["Entry number"].split("-")[-1])
    doc_suffix = REF.search(row["Document number"])
    doc_bin = int(doc_suffix[1]) // 100_000 if doc_suffix else "none"
    amount = int(round(float(row["Debit"]) * 100))
    memo = row["Memo"].lower()
    return (
        f"id/{serial * bins // (ledger_lines // 2 + 1)}",
        f"order/{position * bins // ledger_lines}",
        f"document-range/{doc_bin}",
        f"day/{day.day // 5}",
        f"month/{day.month}",
        f"year-offset/{day.year - year}",
        f"weekday/{day.weekday()}",
        f"amount/{int(math.log2(max(1, amount // 100)))}",
        f"round/{amount % 100 == 0}",
        f"round-ten/{amount % 1000 == 0}",
        f"memo-length/{len(memo) // 15}",
        *(f"memo/{token}" for token in sorted(set(TOKEN.findall(memo)))),
    )


def classify(
    train: list[tuple[bool, tuple[str, ...]]], vector: tuple[str, ...], tie: bool,
) -> bool:
    """Predict using smoothed Bernoulli presence odds with equal label priors."""
    totals = Counter(label for label, _ in train)
    counts = Counter((label, value) for label, values in train for value in values)
    scores = [
        sum(math.log((counts[label, value] + 1) / (totals[label] + 2)) for value in vector)
        for label in (False, True)
    ]
    return tie if math.isclose(*scores, abs_tol=1e-12) else scores[1] > scores[0]


def artifact_test(
    planted: dict[str, list[tuple[str, tuple[str, ...]]]],
    background: dict[str, list[tuple[dict[str, str], int]]],
    ledger_lines: int,
    year: int,
    seed: int,
) -> dict:
    """Score balanced accuracy on plant groups unseen during training, using matched journals."""
    rng = random.Random(seed)
    groups = sorted(planted)
    rng.shuffle(groups)
    folds: list[list[tuple[bool, tuple[str, ...]]]] = [[] for _ in range(min(len(groups), cfg.ARTIFACT_FOLDS))]
    pools = {source: rng.sample(rows, len(rows)) for source, rows in background.items()}
    for index, group in enumerate(groups):
        fold = folds[index % len(folds)]
        for source, vector in planted[group]:
            fold.append((True, vector))
            for _ in range(cfg.ARTIFACT_CONTROLS):
                if not pools.get(source):
                    raise ValueError(f"Insufficient artifact controls for {source}")
                row, position = pools[source].pop()
                fold.append((False, features(row, position, ledger_lines, year)))
    correct: Counter = Counter()
    tested: Counter = Counter()
    for index, fold in enumerate(folds):
        train = [sample for j, other in enumerate(folds) if j != index for sample in other]
        for label, vector in fold:
            verdict = classify(train, vector, bool(rng.getrandbits(1)))
            tested[label] += 1
            correct[label] += verdict == label
    sensitivity = correct[True] / tested[True]
    specificity = correct[False] / tested[False]
    return {
        "balanced_accuracy": round((sensitivity + specificity) / 2, 4),
        "planted_recall": round(sensitivity, 4),
        "background_recall": round(specificity, 4),
        "planted_entries": tested[True],
        "background_entries": tested[False],
        "folds": len(folds),
    }


def inspect_artifacts(rows, groups: dict[str, str], public: dict) -> dict:
    """Collect plants and a fixed-size random reservoir of controls per journal."""
    rng = random.Random(public["seed"])
    planted = defaultdict(list)
    background = defaultdict(list)
    seen = Counter()
    row_count, year = public["ledger_lines"], public["fiscal_year"]
    reservoir = len(groups) * cfg.ARTIFACT_CONTROLS
    for position, row in enumerate(rows):
        if row["Line"] != "1":
            continue
        source = row["Source"]
        group = groups.get(row["Entry number"])
        if group is not None:
            planted[group].append((source, features(row, position, row_count, year)))
            continue
        seen[source] += 1
        if len(background[source]) < reservoir:
            background[source].append((row, position))
        else:
            index = rng.randrange(seen[source])
            if index < reservoir:
                background[source][index] = row, position
    return artifact_test(planted, background, row_count, year, public["seed"])
