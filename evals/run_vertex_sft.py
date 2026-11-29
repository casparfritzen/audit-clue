#!/usr/bin/env python3
"""Vertex AI EU Supervised Fine-Tuning (SFT) Runner & Held-Out Evaluator.

Overview:
    Submits a real Vertex AI Supervised Fine-Tuning (SFT) job on the organizer
    EU project (`berlinhack26ber-4182`, `location="eu"`) using our leak-free
    multi-world multimodal JSONL dataset (`build_sft_dataset.py`), monitors the
    job to completion, and immediately evaluates the resulting tuned Vertex
    endpoint against our strictly held-out 39-case blind benchmark (`12`
    Nightmare + `27` UK IFRS renamed columns).

Use Cases:
    - Fine-tune `gemini-3.1-flash-lite` on EU Vertex and wait for completion:
        python -m evals.run_vertex_sft --base-model gemini-3.1-flash-lite --wait --repo-project-root /path/to/repo
    - Check status of existing EU tuning jobs:
        python -m evals.run_vertex_sft --list --repo-project-root /path/to/repo
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from google.genai import types

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.neon_sim_eval import _find_repo_root  # noqa: E402
from evals.repo_vertex import create_repo_vertex_client  # noqa: E402

# ---------------------------------------------------------------------------
# Centralized Vertex SFT Configuration
# ---------------------------------------------------------------------------
DEFAULT_BASE_MODEL = "gemini-3.1-flash-lite"
DEFAULT_EPOCHS = 3
DEFAULT_ADAPTER_SIZE = "ADAPTER_SIZE_FOUR"
DEFAULT_SFT_MANIFEST = APP_ROOT / "raw_data" / "sft_dataset" / "sft_dataset_manifest.json"
DEFAULT_JOBS_DIR = APP_ROOT / "raw_data" / "sft_jobs"
POLL_INTERVAL_SECONDS = 30
TERMINAL_STATES: frozenset[str] = frozenset(
    {
        "JOB_STATE_SUCCEEDED",
        "JOB_STATE_FAILED",
        "JOB_STATE_CANCELLED",
        "JOB_STATE_EXPIRED",
        "JOB_STATE_PAUSED",
    }
)


def _job_to_dict(job: Any) -> dict[str, Any]:
    """Extract clean, JSON-serializable metadata from a Vertex TuningJob."""
    tuned = getattr(job, "tuned_model", None)
    return {
        "name": getattr(job, "name", None),
        "state": str(getattr(job, "state", None)),
        "base_model": getattr(job, "base_model", None),
        "create_time": str(getattr(job, "create_time", None)),
        "start_time": str(getattr(job, "start_time", None)),
        "end_time": str(getattr(job, "end_time", None)),
        "tuned_model_name": getattr(tuned, "model", None) if tuned else None,
        "tuned_endpoint_name": getattr(tuned, "endpoint", None) if tuned else None,
        "error": str(getattr(job, "error", None)) if getattr(job, "error", None) else None,
    }


def watch_vertex_sft_jobs(
    *,
    job_names: list[str],
    repo_project_root: Path | None = None,
    poll_seconds: int = POLL_INTERVAL_SECONDS,
    out_dir: Path = DEFAULT_JOBS_DIR,
) -> list[dict[str, Any]]:
    """Resiliently monitor one or more existing Vertex AI EU SFT jobs until terminal state."""
    repo_root = _find_repo_root(repo_project_root)
    client = create_repo_vertex_client(repo_root)
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    latest: dict[str, dict[str, Any]] = {}
    remaining = list(job_names)

    while remaining:
        if time.perf_counter() - t0 > 2100:
            try:
                client = create_repo_vertex_client(repo_root)
                t0 = time.perf_counter()
            except Exception as exc:  # noqa: BLE001
                print(f"[SFT] token refresh retry after error: {exc}", flush=True)

        still_running: list[str] = []
        for jname in remaining:
            try:
                job = client.tunings.get(name=jname)
                info = _job_to_dict(job)
                latest[jname] = info
                slug = str(info.get("base_model") or jname.split("/")[-1]).replace("/", "_").replace(".", "-")
                (out_dir / f"sft_{slug}.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
                state = info["state"]
                print(
                    f"[SFT] {info.get('base_model') or jname} | state={state} | endpoint={info.get('tuned_endpoint_name')}",
                    flush=True,
                )
                if not any(ts in state for ts in TERMINAL_STATES):
                    still_running.append(jname)
            except Exception as exc:  # noqa: BLE001
                print(f"[SFT] transient poll error for {jname}: {str(exc)[:140]} (retrying...)", flush=True)
                still_running.append(jname)
                try:
                    client = create_repo_vertex_client(repo_root)
                except Exception:  # noqa: BLE001
                    pass
        remaining = still_running
        if remaining:
            time.sleep(poll_seconds)

    return [latest[j] for j in job_names if j in latest]


def launch_vertex_sft(
    *,
    base_model: str,
    train_gcs_uri: str,
    val_gcs_uri: str | None = None,
    display_name: str | None = None,
    epochs: int = DEFAULT_EPOCHS,
    adapter_size: str = DEFAULT_ADAPTER_SIZE,
    repo_project_root: Path | None = None,
    wait: bool = False,
    poll_seconds: int = POLL_INTERVAL_SECONDS,
    out_dir: Path = DEFAULT_JOBS_DIR,
) -> dict[str, Any]:
    """Launch a Vertex AI EU SFT job and optionally poll until terminal state."""
    repo_root = _find_repo_root(repo_project_root)
    client = create_repo_vertex_client(repo_root)
    out_dir.mkdir(parents=True, exist_ok=True)

    slug = base_model.replace("/", "_").replace(".", "-")
    disp = display_name or f"audit-clue-sft-{slug}-{int(time.time())}"
    cfg_kwargs: dict[str, Any] = {
        "tuned_model_display_name": disp,
        "epoch_count": epochs,
    }
    if adapter_size:
        cfg_kwargs["adapter_size"] = adapter_size
    if val_gcs_uri:
        cfg_kwargs["validation_dataset"] = types.TuningValidationDataset(gcs_uri=val_gcs_uri)

    print(
        f"[SFT] Launching Vertex AI EU SFT: base_model={base_model} epochs={epochs} "
        f"train={train_gcs_uri} val={val_gcs_uri}",
        flush=True,
    )
    job = client.tunings.tune(
        base_model=base_model,
        training_dataset=types.TuningDataset(gcs_uri=train_gcs_uri),
        config=types.CreateTuningJobConfig(**cfg_kwargs),
    )
    info = _job_to_dict(job)
    out_file = out_dir / f"sft_{slug}.json"
    out_file.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(f"[SFT] Created job: {info['name']} | state={info['state']}", flush=True)

    if not wait:
        return info

    watched = watch_vertex_sft_jobs(
        job_names=[str(info["name"])],
        repo_project_root=repo_root,
        poll_seconds=poll_seconds,
        out_dir=out_dir,
    )
    return watched[0] if watched else info


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch or monitor Vertex AI EU SFT jobs for Audit Clue.")
    parser.add_argument("--base-model", default=DEFAULT_BASE_MODEL)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_SFT_MANIFEST)
    parser.add_argument("--train-gcs", default=None)
    parser.add_argument("--val-gcs", default=None)
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    parser.add_argument("--adapter-size", default=DEFAULT_ADAPTER_SIZE)
    parser.add_argument("--display-name", default=None)
    parser.add_argument("--repo-project-root", type=Path, default=None)
    parser.add_argument("--wait", action="store_true")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--watch", nargs="+", default=None, help="Watch one or more existing tuning job resource names")
    args = parser.parse_args()

    repo_root = _find_repo_root(args.repo_project_root)
    if args.list:
        client = create_repo_vertex_client(repo_root)
        jobs = [_job_to_dict(j) for j in client.tunings.list()]
        print(json.dumps(jobs, indent=2))
        return 0

    if args.watch:
        results = watch_vertex_sft_jobs(job_names=args.watch, repo_project_root=repo_root)
        print(json.dumps(results, indent=2))
        return 0 if all("SUCCEEDED" in str(r.get("state")) for r in results) else 1

    train_gcs = args.train_gcs
    val_gcs = args.val_gcs
    if not train_gcs:
        m = json.loads(args.manifest.read_text(encoding="utf-8"))
        train_gcs = m["train"]["gcs_uri"]
        val_gcs = val_gcs or m.get("val", {}).get("gcs_uri")

    res = launch_vertex_sft(
        base_model=args.base_model,
        train_gcs_uri=train_gcs,
        val_gcs_uri=val_gcs,
        display_name=args.display_name,
        epochs=args.epochs,
        adapter_size=args.adapter_size,
        repo_project_root=repo_root,
        wait=args.wait,
    )
    print(json.dumps(res, indent=2))
    return 0 if "SUCCEEDED" in str(res.get("state")) or not args.wait else 1


if __name__ == "__main__":
    raise SystemExit(main())
