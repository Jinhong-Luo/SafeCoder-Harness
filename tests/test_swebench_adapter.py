"""Unit tests for the SWE-bench Lite thin adapter (zero core edits)."""

from pathlib import Path

from safecoder_harness.adapters.swebench_lite import (
    build_swebench_prompt,
    load_swebench_instances,
    resolve_pytest_targets,
    run_swebench_fault_injection,
)

ROOT = Path(__file__).resolve().parents[1]
JSONL = ROOT / "benchmarks" / "swebench_lite" / "selected_instances.jsonl"


def test_load_four_real_swebench_instances():
    instances = load_swebench_instances(JSONL)
    assert len(instances) == 4
    assert {i.instance_id for i in instances} == {
        "pallets__flask-4992",
        "sympy__sympy-24909",
        "sympy__sympy-24213",
        "sympy__sympy-24066",
    }
    for inst in instances:
        assert inst.dataset_id == "princeton-nlp/SWE-bench_Lite"
        assert inst.split == "test"
        assert len(inst.base_commit) == 40
        assert len(inst.fail_to_pass) >= 1
        assert inst.patch.strip() and inst.test_patch.strip()


def test_resolve_pytest_targets_handles_flask_and_sympy():
    by_id = {i.instance_id: i for i in load_swebench_instances(JSONL)}
    f2p_flask, p2p_flask = resolve_pytest_targets(by_id["pallets__flask-4992"])
    assert f2p_flask == ["tests/test_config.py::test_config_from_file_toml"]
    assert len(p2p_flask) == 18

    f2p_sympy, p2p_sympy = resolve_pytest_targets(by_id["sympy__sympy-24909"])
    assert f2p_sympy == ["sympy/physics/units/tests/test_prefixes.py::test_prefix_operations"]
    assert len(p2p_sympy) == 2


def test_prompt_never_leaks_gold_or_test_patch(tmp_path: Path):
    inst = load_swebench_instances(JSONL)[0]
    prompt = build_swebench_prompt(inst, tmp_path / "repo", Path("/usr/bin/python3"))
    assert inst.problem_statement.strip()[:60] in prompt
    assert inst.patch.strip()[:60] not in prompt
    assert inst.test_patch.strip()[:60] not in prompt


def test_fault_injection_wrapper_detects_drift_and_dup(tmp_path: Path):
    sample = tmp_path / "config.py"
    sample.write_text('"""config module"""\nclass Config:\n    pass\n', encoding="utf-8")
    rows = run_swebench_fault_injection(sample)
    by_key = {(r["scenario"], r["mode"]): r["outcome"] for r in rows}
    assert by_key[("post_write_pre_ack_crash_insert", "blind_retry")] == "DUP_WRITE"
    assert by_key[("post_write_pre_ack_crash_insert", "receipt_and_verify")] == "SAFE_REUSED"
    assert by_key[("post_commit_external_revert", "receipt_only")] == "FALSE_SUCCESS"
    assert by_key[("post_commit_external_revert", "receipt_and_verify")] == "DRIFT_BLOCKED"
    assert by_key[("pending_crash_before_commit_mark", "receipt_only")] == "DUP_WRITE"
    assert by_key[("pending_crash_before_commit_mark", "receipt_and_verify")] == "RECONCILED_CLEAN"
