# Adversary generator

Run from the Audit Clue app directory with its Python environment active.

```bash
python -m forensics.gym.generators.adversary.generate --seed 101 --out /tmp/adversary-101
python -m forensics.gym.generators.adversary.validate --case /tmp/adversary-101
python -m forensics.gym.generators.adversary.scan_check --case /tmp/adversary-101 --iso-date-copy
```

Set `AUDIT_CLUE_PRACTICE` to the local Practice dataset directory if it lives outside the
default locations. The generator reads the free-record path and column schema from that directory
and writes fictional records for the case's fiscal year. The validator also uses the reference
identity directories to catch names that carried over. Scale 1 emits 120,000 ledger lines.
Use `--scale 10` for 1.2 million lines. Every case has eight culprits and eight look-alikes.
The document manifest covers every planted entry and additional benign controls. Routine background
entries outside the documented cohorts may have no bundle.

The validator reports balanced accuracy for the artifact classifier, where 50% is chance.
It samples three controls per planted entry from the same journal and holds entire planted
employee groups out of training. The check covers row-level position, date, memo, and amount
features. It is a screening test, so it cannot establish that every possible classifier fails.

The scan subprocess sees only the ledger and free records. A separate process scores its
suspect entries and named employees against truth. If DuckDB infers the Practice posting-date
column as text, `--iso-date-copy` stages an equivalent ISO-date ledger for the unchanged scanner.
`truth.json` stays outside the scan inputs.
