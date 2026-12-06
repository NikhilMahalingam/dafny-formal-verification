"""Read the shared local benchmark manifest."""

import json
from pathlib import Path


def load_benchmarks(root: Path, benchmark_id: str | None = None) -> list[dict]:
    manifest = json.loads((root / "evaluation/benchmark_manifest.json").read_text(encoding="utf-8"))
    selected = [
        benchmark for benchmark in manifest["benchmarks"]
        if benchmark_id is None or benchmark["id"] == benchmark_id
    ]
    if not selected:
        if benchmark_id is not None:
            raise ValueError(f"Unknown benchmark ID: {benchmark_id}")
        raise ValueError("The benchmark manifest has no benchmarks.")
    if not any(benchmark["variants"] for benchmark in selected):
        raise ValueError("The selected benchmarks contain no variants.")
    return selected
