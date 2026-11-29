#!/usr/bin/env python3
"""Pre-flight Aikido security, secret-leak (including JWTs), and Council UI honesty audit.

Use cases:
- Run locally or in CI before every PR merge and before Sunday's Aikido vulnerability scan.
- Guarantees zero leaked API keys or Cortea JWT tokens in tracked code.
- Enforces Council §3 deletions in `frontend/src` (zero raw HTML `srcDoc`/`dangerouslySetInnerHTML`/`innerHTML`,
  browser PDF.js only as a text-layer reader in `utils/readPdfText.ts` (no page rendering), zero deleted `/graph`/`/copilot`/`/demo-mode` calls, zero confidence `%` / `risk_score` /
  `evoi_score` slop, zero fabricated offline receipts).
- Optional `--check-dist` flag verifies `frontend/dist/` production bundle contains zero mock fixture strings.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
FRONTEND_SRC = APP_DIR / "frontend" / "src"
FRONTEND_DIST = APP_DIR / "frontend" / "dist"

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Google API Key", re.compile(r"AIza[0-9A-Za-z_-]{20,}")),
    ("Google OAuth client secret", re.compile(r"GOCSPX-[A-Za-z0-9_-]{20,}")),
    ("sk- API Key", re.compile(r"sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{24,}")),
    ("GitHub Token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("Tavily Key", re.compile(r"tvly-[A-Za-z0-9_-]{16,}")),
    ("JWT Token", re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("Private Key Block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
]

FRONTEND_FORBIDDEN: list[tuple[str, re.Pattern[str]]] = [
    ("Raw HTML iframe srcDoc", re.compile(r"\bsrcDoc\s*=")),
    ("dangerouslySetInnerHTML", re.compile(r"\bdangerouslySetInnerHTML\b")),
    ("Direct innerHTML write", re.compile(r"\.innerHTML\s*=")),
    ("Direct outerHTML write", re.compile(r"\.outerHTML\s*=")),
    ("document.write call", re.compile(r"\bdocument\.write\s*\(")),
    ("javascript: URI literal", re.compile(r"['\"]javascript:")),
    ("Browser PDF.js import outside the text-layer reader", re.compile(r"\bpdfjs-dist\b")),
    ("Fabricated offline PBC doc", re.compile(r"DOC-SIM-")),
    ("Fabricated offline accusation receipt", re.compile(r"ACC-OFFLINE-")),
    ("Fabricated Final fixture", re.compile(r"\bFINAL_LEADS\b")),
    ("Raw SQL editor toggle", re.compile(r"Custom Read-Only SELECT SQL")),
    ("Decorative Sparkles AI-slop icon", re.compile(r"<Sparkles\b")),
]

# CONTRACT.md section 3: pdf.js may read a PDF's text layer in this one module, never render pages.
PDFJS_TEXT_MODULE = "utils/readPdfText.ts"
PDFJS_TEXT_FORBIDDEN: list[tuple[str, re.Pattern[str]]] = [
    ("PDF.js page rendering", re.compile(r"\.render\s*\(|\bgetViewport\b|\b(?:TextLayer|AnnotationLayer|XfaLayer)\b")),
    ("PDF.js font faces enabled", re.compile(r"\bdisableFontFace\s*:\s*false\b")),
    ("PDF.js XFA enabled", re.compile(r"\benableXfa\s*:\s*true\b")),
]
PDFJS_TEXT_REQUIRED = ("disableFontFace: true", "enableXfa: false")


def frontend_guard_errors(rel: Path, text: str, strict_v2: bool) -> list[str]:
    """Returns frontend guard findings for one source file, applying the pdf.js text-reader exception."""
    pdf_reader = rel.as_posix().endswith(PDFJS_TEXT_MODULE)
    patterns = list(FRONTEND_FORBIDDEN) + (list(COUNCIL_V2_FORBIDDEN) if strict_v2 else [])
    if pdf_reader:
        patterns = [(label, pattern) for label, pattern in patterns if "pdfjs-dist" not in pattern.pattern]
        patterns += PDFJS_TEXT_FORBIDDEN
    found = []
    for label, pattern in patterns:
        for match in pattern.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            found.append(f"[FRONTEND-GUARD] {label} in {rel}:{line_no}")
    if pdf_reader:
        found += [f"[FRONTEND-GUARD] PDF.js reader must set `{option}` in {rel}" for option in PDFJS_TEXT_REQUIRED if option not in text]
    return found


COUNCIL_V2_FORBIDDEN: list[tuple[str, re.Pattern[str]]] = [
    ("Deleted /graph route", re.compile(r"/api/datasets/[^\"']+/graph\b")),
    ("Deleted /copilot route", re.compile(r"/api/datasets/[^\"']+/copilot\b")),
    ("Deleted /demo-mode route", re.compile(r"/api/datasets/[^\"']+/demo-mode\b")),
    ("Deleted offline_heuristic mode", re.compile(r"\boffline_heuristic\b")),
    ("Deleted risk_score/evoi_score UI field", re.compile(r"\b(?:risk_score|evoi_score|prosecutor_confidence|defense_benign_score)\b")),
]

MOCK_DIST_LEAK_MARKERS: tuple[str, ...] = (
    "VITE_MOCK",
    "VITE_FIXTURES",
    "DOC-MOCK-",
    "MOCK_OTP_CODE",
    "mockAdapter",
    "Dorway Propellant",
    "http://localhost:8000",
)

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "dist", "__pycache__", "raw_data"}


def iter_source_files(root: Path) -> list[Path]:
    """Return text source files under root while skipping ignored runtime/dataset dirs."""
    files: list[Path] = []
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if path.name.startswith(".env") and path.name != ".env.example":
            continue
        files.append(path)
    return files


def run_audit(*, strict_v2: bool = False, check_dist: bool = False, frontend_root: Path | None = None) -> int:
    """Execute secret, Aikido, and Council UI assertions; return 0 on clean pass."""
    errors: list[str] = []
    fe_src = (frontend_root / "src") if frontend_root else FRONTEND_SRC
    fe_dist = (frontend_root / "dist") if frontend_root else FRONTEND_DIST

    for fpath in iter_source_files(APP_DIR):
        if fpath.resolve() == Path(__file__).resolve():
            continue
        try:
            text = fpath.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue

        rel = fpath.relative_to(APP_DIR)
        for label, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(text):
                line_no = text.count("\n", 0, match.start()) + 1
                errors.append(f"[SECRET] {label} detected in {rel}:{line_no}")

        if fe_src in fpath.parents:
            errors.extend(frontend_guard_errors(rel, text, strict_v2))

    # Also scan an external frontend_root if passed (e.g. checking a worktree before merge)
    if frontend_root and fe_src.is_dir() and fe_src.resolve() != FRONTEND_SRC.resolve():
        for fpath in iter_source_files(fe_src):
            try:
                text = fpath.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            rel = fpath.relative_to(frontend_root)
            errors.extend(frontend_guard_errors(rel, text, strict_v2))

    if check_dist:
        if not fe_dist.is_dir():
            errors.append(f"[DIST-GUARD] Production bundle not found at {fe_dist}")
        else:
            for asset in fe_dist.rglob("*.js"):
                text = asset.read_text(encoding="utf-8", errors="replace")
                for marker in MOCK_DIST_LEAK_MARKERS:
                    if marker in text:
                        errors.append(f"[DIST-GUARD] Mock marker '{marker}' leaked into {asset.name}")

    if errors:
        print("Aikido & Hardening Pre-Flight FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    mode_note = " (strict Council v2 + dist verified)" if (strict_v2 and check_dist) else (" (strict Council v2)" if strict_v2 else "")
    print(f"[PASS] Aikido & frontend hardening pre-flight passed{mode_note} (0 secrets, 0 JWTs, 0 forbidden UI patterns).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Aikido & Council UI security pre-flight")
    parser.add_argument("--strict-v2", action="store_true", help="Enforce Council §3 deletions in frontend/src")
    parser.add_argument("--check-dist", action="store_true", help="Verify frontend/dist contains zero mock fixture leaks")
    parser.add_argument("--frontend-root", type=Path, default=None, help="Optional alternate frontend/ directory to audit")
    args = parser.parse_args()
    return run_audit(strict_v2=args.strict_v2, check_dist=args.check_dist, frontend_root=args.frontend_root)


if __name__ == "__main__":
    raise SystemExit(main())
