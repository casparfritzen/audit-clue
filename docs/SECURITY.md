# Repository security checks

Aikido monitors `casparfritzen/audit-clue` on `main`, with all paths included. At 13:06 CET on 29 November 2026, its most recent scan reported **zero open findings for monitored open-source dependencies** and **zero exposed-secret findings**. The repository had **19 open findings overall**, including two high-severity findings. The README’s dependency CVE badge refers to this scan. [Aikido repository dashboard (sign-in required)](https://app.aikido.dev/repositories/3956321)

## Reproduce the local preflight

From the repository root, run the source checks with Python. To include the compiled JavaScript bundle, first build the frontend with its committed lockfile.

```bash
python3 -I -B evals/security_preflight.py --strict-v2
(cd frontend && pnpm install --frozen-lockfile && pnpm run build)
python3 -I -B evals/security_preflight.py --strict-v2 --check-dist
```

The preflight checks credential signatures, unsafe document rendering and retired frontend behavior. The bundle check also detects development fixture strings. [Preflight implementation](../evals/security_preflight.py)
