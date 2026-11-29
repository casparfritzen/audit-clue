"""Offline unit tests for smaller-model benchmarking & Vertex AI SFT pipeline.

Overview:
    Validates leak-free dataset guards, synthetic edge-case generation,
    Vertex AI multimodal JSONL formatting, benchmark metric aggregation, and
    tuning-job metadata extraction with zero network or Gemini calls.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.build_sft_dataset import (
    FORBIDDEN_HELD_OUT_DATASETS,
    MAX_PDF_PARTS_PER_EXAMPLE,
    _build_synthetic_edge_sft_examples,
    _ensure_world_exists,
    write_and_upload_sft_jsonl,
)
from evals.reading_eval import ModelReadingPayload
from evals.run_vertex_sft import _job_to_dict
from evals.small_model_bench import summarize_model_run


def test_leak_guard_forbids_held_out_datasets() -> None:
    """Held-out evaluation worlds must never enter SFT training or validation."""
    for ds in FORBIDDEN_HELD_OUT_DATASETS:
        with pytest.raises(ValueError, match="held-out"):
            _ensure_world_exists(ds, seed=9999, chart="practice")


def test_synthetic_edge_examples_and_jsonl_serialization(tmp_path: Path) -> None:
    """Synthetic edge examples must produce valid payloads and Vertex multimodal JSONL."""
    media_dir = tmp_path / "edge_media"
    examples = _build_synthetic_edge_sft_examples(media_dir)
    assert len(examples) == 10

    # Every target must parse strictly as ModelReadingPayload
    for ex in examples:
        payload = ModelReadingPayload.model_validate_json(ex["target_json"])
        assert payload.summary
        assert len(payload.quotes) >= 1

    # At least one noisy PNG scan multimodal example must exist on disk
    png_examples = [ex for ex in examples if any(m["mime_type"] == "image/png" for m in ex["media_files"])]
    assert len(png_examples) == 1
    assert Path(png_examples[0]["media_files"][0]["local_path"]).is_file()

    # Multimodal JSONL export (offline, upload=False)
    mm_path = tmp_path / "train_mm.jsonl"
    mm_info = write_and_upload_sft_jsonl(
        examples=examples,
        jsonl_path=mm_path,
        gcs_bucket="unit-test-bucket",
        gcs_prefix="sft-test",
        repo_root=tmp_path,
        include_multimodal=True,
        upload=False,
    )
    assert mm_info["example_count"] == 10
    lines = [json.loads(line) for line in mm_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 10
    file_data_parts = [
        p
        for row in lines
        for p in row["contents"][0]["parts"]
        if "fileData" in p
    ]
    assert len(file_data_parts) == 1
    assert file_data_parts[0]["fileData"]["mimeType"] == "image/png"
    assert file_data_parts[0]["fileData"]["fileUri"].startswith("gs://unit-test-bucket/sft-test/media/")
    for row in lines:
        assert [c["role"] for c in row["contents"]] == ["user", "model"]

    # Text-only JSONL export must omit fileData parts
    txt_path = tmp_path / "train_txt.jsonl"
    write_and_upload_sft_jsonl(
        examples=examples,
        jsonl_path=txt_path,
        gcs_bucket="unit-test-bucket",
        gcs_prefix="sft-test",
        repo_root=tmp_path,
        include_multimodal=False,
        upload=False,
    )
    txt_lines = [json.loads(line) for line in txt_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert all("fileData" not in p for row in txt_lines for p in row["contents"][0]["parts"])


def test_vertex_pdf_part_cap_and_image_priority(tmp_path: Path) -> None:
    """Vertex SFT allows at most 4 PDF fileData parts per example; images must be preserved first."""
    pdfs = []
    for i in range(6):
        p = tmp_path / f"doc_{i}.pdf"
        p.write_bytes(f"%PDF-1.4 mock {i}".encode())
        pdfs.append({"local_path": str(p), "mime_type": "application/pdf"})
    png = tmp_path / "scan.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    ex = {
        "example_id": "cap_test",
        "prompt": "test prompt",
        "media_files": [*pdfs, {"local_path": str(png), "mime_type": "image/png"}],
        "target_json": '{"summary":"ok","quotes":[]}',
    }
    out = tmp_path / "capped.jsonl"
    write_and_upload_sft_jsonl(
        examples=[ex],
        jsonl_path=out,
        gcs_bucket="unit-test-bucket",
        gcs_prefix="sft-test",
        repo_root=tmp_path,
        include_multimodal=True,
        upload=False,
    )
    row = json.loads(out.read_text(encoding="utf-8").strip())
    fds = [p["fileData"] for p in row["contents"][0]["parts"] if "fileData" in p]
    pdf_fds = [f for f in fds if f["mimeType"] == "application/pdf"]
    img_fds = [f for f in fds if f["mimeType"] == "image/png"]
    assert len(pdf_fds) == MAX_PDF_PARTS_PER_EXAMPLE == 4
    assert len(img_fds) == 1
    assert fds[0]["mimeType"] == "image/png"


def test_summarize_model_run_metrics() -> None:
    """Benchmark summarizer must accurately compute recall, wrong accusations, vision, and latency."""
    rows = [
        {
            "dataset": "sim-final-nightmare",
            "case_id": "N01",
            "kind": "culprit",
            "has_image_scan": True,
            "has_pdf": False,
            "is_collusion": True,
            "passed": True,
            "decision_allow": True,
            "failure_mode": None,
            "collusion_both_caught": True,
            "verified_quotes": 2,
            "total_quotes": 2,
            "latency_s": 1.6,
        },
        {
            "dataset": "sim-final-uk-fcols",
            "case_id": "L01",
            "kind": "lookalike",
            "has_image_scan": False,
            "has_pdf": True,
            "is_collusion": False,
            "passed": False,
            "decision_allow": True,
            "failure_mode": "false_accusation_on_lookalike",
            "collusion_both_caught": None,
            "verified_quotes": 1,
            "total_quotes": 2,
            "latency_s": 2.4,
        },
        {
            "dataset": "sim-final-nightmare",
            "case_id": "N08",
            "kind": "abstain",
            "has_image_scan": False,
            "has_pdf": False,
            "is_collusion": False,
            "passed": True,
            "decision_allow": False,
            "failure_mode": None,
            "collusion_both_caught": None,
            "verified_quotes": 1,
            "total_quotes": 1,
            "latency_s": 1.2,
        },
    ]
    s = summarize_model_run(model_label="gemini-3.1-flash-lite", model_id="gemini-3.1-flash-lite", results=rows)
    assert s["overall_pass"] == 2
    assert s["total_cases"] == 3
    assert s["culprits_pass"] == 1
    assert s["lookalikes_cleared"] == 0
    assert s["abstains_pass"] == 1
    assert s["wrong_accusations"] == 1
    assert s["collusion_both_caught"] == 1
    assert s["png_scans_pass"] == 1
    assert s["quote_verified"] == 4
    assert s["quote_total"] == 5
    assert s["latency_p50_s"] == 1.6
    assert len(s["failures"]) == 1


def test_job_to_dict_extracts_tuned_endpoint() -> None:
    """Vertex tuning job extractor must cleanly serialize endpoint and model metadata."""
    fake_job = SimpleNamespace(
        name="projects/123/locations/eu/tuningJobs/999",
        state="JobState.JOB_STATE_SUCCEEDED",
        base_model="gemini-3.1-flash-lite",
        create_time="2026-11-29T10:00:00Z",
        start_time="2026-11-29T10:01:00Z",
        end_time="2026-11-29T10:15:00Z",
        tuned_model=SimpleNamespace(
            model="projects/123/locations/eu/models/777",
            endpoint="projects/123/locations/eu/endpoints/888",
        ),
        error=None,
    )
    info = _job_to_dict(fake_job)
    assert info["tuned_model_name"] == "projects/123/locations/eu/models/777"
    assert info["tuned_endpoint_name"] == "projects/123/locations/eu/endpoints/888"
    assert info["error"] is None
