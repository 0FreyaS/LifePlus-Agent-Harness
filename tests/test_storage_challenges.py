import json
from pathlib import Path

from evaluations.readback_faults import CLEAN, FAULTS, evaluate


async def test_real_writes_reproduce_the_controlled_fault_matrix():
    path = Path(__file__).resolve().parents[1]/"evaluations/learning/36-storage-challenges.json"
    data = await evaluate()
    assert data == json.loads(path.read_text())
    assert data["model_calls"] == 0 and data["writes"] == 2
    assert {(r["condition"], r["kind"]) for r in data["rows"]} == {
        (name, shape) for name in CLEAN + FAULTS for shape in ("item", "list")}
    for case in data["rows"]:
        assert case["accepted"] == (case["condition"] in CLEAN)
        if case["condition"] == "other_owner":
            assert case["proof"] == "missing"
        if case["condition"] == "boolean_as_number":
            assert case["proof"] == "mismatch"
        if case["condition"] == "id_only":
            assert not case["echo"] and case["accepted"]
