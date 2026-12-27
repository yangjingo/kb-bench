"""Small, deterministic checks for the comparison harness itself."""

import tracemalloc
from types import SimpleNamespace

from recheck_concurrency import baseline_reference, comparisons, measure
from source_size import inventory


def test_classification_and_comments():
    files = {"website/backend/app/foo.py": b'"""help"""\n\n# note\nx = 1\n',
             "docker/Dockerfile.dev": b"# note\nRUN true\n",
             "tests/a.ts": b"/* note */\nassert(x)\n", "src/evaluation.generated.ts": b"// note\nconst x = 1\n"}
    counts = inventory(files, files.__getitem__)
    assert counts["production"] == {"files": 2, "physical": 6, "effective": 2}
    assert counts["tests"]["effective"] == counts["generated"]["effective"] == 1


def test_memory_replay_separate_from_timing():
    calls = []

    def request():
        calls.append(tracemalloc.is_tracing())
        return SimpleNamespace(status_code=200)

    row = measure(request, 2, 3, lambda: None)
    assert calls == [False] * 8 + [True] * 3
    assert len(row["latencies_ms"]) == 3
    assert row["alloc_peak_bytes"] > 0 and not tracemalloc.is_tracing()


def test_comparisons_separate_smoke_from_gates():
    def paths(peak):
        return {n: {"review": {"p95_ms": 1, "throughput_rps": 100, "alloc_peak_bytes": peak}}
                for n in ("1", "8", "32")}

    report = {"rounds": 1, "samples": 100, "scale": 20, "sources": {}, "paths": paths(106),
              "fixed": {}, "mixed": {}, "baseline": {"paths": paths(100), "fixed": {}, "mixed": {}}}
    assert not comparisons(report)
    assert report["phase3_regression"][0]["verdict"] == "smoke"
    assert report["rfc_historical"]["review"]["verdict"] == "unverified"
    assert baseline_reference(20, "groups")["p95_ms_old"] == 11.39
    assert baseline_reference(20, "review")["p95_ms_old"] == 13.5065
    report["rounds"] = 3
    assert len(comparisons(report)) == 3
    report["paths"] = paths(105)
    assert not comparisons(report)
