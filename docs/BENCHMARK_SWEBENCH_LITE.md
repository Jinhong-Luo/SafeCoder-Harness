# Benchmark Extension 1: SWE-bench Lite (`feat/bench-swebench-lite`)

Validating **zero-modification cross-benchmark reuse** of `SafeCoder-Harness` core modules on 4 real, Oracle-verified `princeton-nlp/SWE-bench_Lite` instances (Docker-free Python 3.12).

## 1. Zero-Modification Core Reuse Matrix

| Core Module | Status in This Branch | Role |
| --- | :---: | --- |
| `src/safecoder_harness/condensers/observation_masking.py` | **0 lines modified** | `ObservationMaskingCondenser`, `ObservationOffloadStore`, `RetrieveObservationTool`, `verify_tool_call_pairing` |
| `src/safecoder_harness/telemetry/prefix_tracker.py` | **0 lines modified** | `TracingCondenser`, `PrefixTracker` |
| `src/safecoder_harness/tools/safe_file_editor.py` | **0 lines modified** | `SafeFileEditorTool`, `SafeFileEditorExecutor`, `ActionReceiptLedger`, `FaultInjector` |
| `src/safecoder_harness/adapters/swebench_lite.py` | Added (thin adapter) | Instance loader, blobless git checkout, isolated pytest venv, post-run `test_patch` evaluation |

## 2. Selected Real Instances (Oracle-Verified on Python 3.12)

| `instance_id` | Repo | `base_commit` | F2P | P2P | Deps |
| --- | --- | --- | :---: | :---: | --- |
| `pallets__flask-4992` | `pallets/flask` | `4c288bc97e` | 1 | 18 | `pytest==7.4.4 werkzeug==2.3.7 jinja2==3.1.2 click==8.1.3 itsdangerous==2.1.2 blinker==1.6.2` |
| `sympy__sympy-24909` | `sympy/sympy` | `d3b4158dea` | 1 | 2 | `pytest mpmath` |
| `sympy__sympy-24213` | `sympy/sympy` | `e8c22f6eac` | 1 | 31 | `pytest mpmath` |
| `sympy__sympy-24066` | `sympy/sympy` | `514579c655` | 1 | 30 | `pytest mpmath` |

## 3. Real LLM Controlled Run (`openai/hy4-flash`, 12 runs)

| Arm | F2P | P2P | Resolved | Mean Calls | Mean Prompt | Mean Output | Mean Cache Read | Cache Hit % | Local LCP % | Breaks | Commits | Offloaded | Retrieve | Ledger | Pairing OK | Mean Sec |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `full_history` | 1/4 | 2/4 | 1/4 | 16.00 | 224285 | 3947 | 204096 | 91.00% | 100.00% | 0 | 0 | 0 | 0 | 8 | OK | 66.8 |
| `sliding_mask` | 1/4 | 3/4 | 1/4 | 16.00 | 169309 | 3540 | 120176 | 70.98% | 85.30% | 41 | 41 | 41 | 12 | 5 | OK | 43.0 |
| `batched_mask` | 0/4 | 3/4 | 0/4 | 16.00 | 170470 | 3579 | 135824 | 79.68% | 89.58% | 18 | 18 | 46 | 9 | 4 | OK | 50.9 |

### Per-Instance Detail

| `instance_id` | Arm | F2P | P2P | Resolved | Diff Lines | Calls | Prompt | Cache Read | Local LCP % | Breaks | Commits | Offload | Retrieve | Ledger | Sec | Error |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |
| `pallets__flask-4992` | `full_history` | PASS | PASS | YES | 43 | 16 | 185714 | 169408 | 100.00% | 0 | 0 | 0 | 0 | 1 | 92.7 |  |
| `pallets__flask-4992` | `sliding_mask` | FAIL | FAIL | NO | 67 | 16 | 137927 | 111040 | 91.59% | 10 | 10 | 10 | 2 | 4 | 32.3 |  |
| `pallets__flask-4992` | `batched_mask` | FAIL | PASS | NO | 0 | 16 | 159073 | 140672 | 95.40% | 3 | 3 | 9 | 6 | 0 | 33.2 |  |
| `sympy__sympy-24909` | `full_history` | FAIL | FAIL | NO | 56 | 16 | 218770 | 199488 | 100.00% | 0 | 0 | 0 | 0 | 4 | 69.8 |  |
| `sympy__sympy-24909` | `sliding_mask` | FAIL | PASS | NO | 0 | 16 | 173124 | 129664 | 82.45% | 10 | 10 | 10 | 3 | 0 | 41.9 |  |
| `sympy__sympy-24909` | `batched_mask` | FAIL | PASS | NO | 0 | 16 | 178932 | 132160 | 86.02% | 5 | 5 | 10 | 2 | 0 | 62.3 |  |
| `sympy__sympy-24213` | `full_history` | FAIL | FAIL | NO | 30 | 16 | 272645 | 248128 | 100.00% | 0 | 0 | 0 | 0 | 3 | 51.5 |  |
| `sympy__sympy-24213` | `sliding_mask` | PASS | PASS | YES | 23 | 16 | 195848 | 139136 | 83.18% | 10 | 10 | 10 | 5 | 1 | 52.5 |  |
| `sympy__sympy-24213` | `batched_mask` | FAIL | PASS | NO | 40 | 16 | 182877 | 141056 | 87.97% | 6 | 6 | 16 | 1 | 3 | 53.7 |  |
| `sympy__sympy-24066` | `full_history` | FAIL | PASS | NO | 0 | 16 | 220012 | 199360 | 100.00% | 0 | 0 | 0 | 0 | 0 | 53.2 |  |
| `sympy__sympy-24066` | `sliding_mask` | FAIL | PASS | NO | 0 | 16 | 170338 | 100864 | 83.97% | 11 | 11 | 11 | 2 | 0 | 45.2 |  |
| `sympy__sympy-24066` | `batched_mask` | FAIL | FAIL | NO | 18 | 16 | 160997 | 129408 | 88.91% | 4 | 4 | 11 | 0 | 1 | 54.5 |  |

## 4. Deterministic Fault Injection on Real `pallets__flask-4992` (`src/flask/config.py`)

| Target File | Scenario | Mode | Underlying Execs | Marker Count | Retry Error? | Drift Blocked | Outcome |
| --- | --- | --- | :---: | :---: | :---: | :---: | --- |
| `config.py` | `post_write_pre_ack_crash_insert` | `blind_retry` | 2 | 2 | False | 0 | **`DUP_WRITE`** |
| `config.py` | `post_write_pre_ack_crash_insert` | `receipt_only` | 1 | 1 | False | 0 | **`SAFE_REUSED`** |
| `config.py` | `post_write_pre_ack_crash_insert` | `receipt_and_verify` | 1 | 1 | False | 0 | **`SAFE_REUSED`** |
| `config.py` | `post_commit_external_revert` | `blind_retry` | 2 | 1 | False | 0 | **`SILENT_REAPPLY`** |
| `config.py` | `post_commit_external_revert` | `receipt_only` | 1 | 0 | False | 0 | **`FALSE_SUCCESS`** |
| `config.py` | `post_commit_external_revert` | `receipt_and_verify` | 1 | 0 | True | 1 | **`DRIFT_BLOCKED`** |
| `config.py` | `pending_crash_before_commit_mark` | `blind_retry` | 2 | 2 | False | 0 | **`DUP_WRITE`** |
| `config.py` | `pending_crash_before_commit_mark` | `receipt_only` | 2 | 2 | False | 0 | **`DUP_WRITE`** |
| `config.py` | `pending_crash_before_commit_mark` | `receipt_and_verify` | 1 | 1 | False | 0 | **`RECONCILED_CLEAN`** |

## 5. Reproduction Commands

```bash
git checkout feat/bench-swebench-lite
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/pytest -v
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python scripts/run_swebench_lite.py --resume
```

## 6. Honest Limitations

- Only **4 pure-Python instances** out of 300 in `SWE-bench_Lite` are run (Docker-free execution validates Harness module reuse, NOT full-benchmark leaderboard scores).
- Older Flask instance `pallets__flask-5063` hit `pytest` / `werkzeug` collection incompatibilities and was excluded during Oracle pre-flight verification.
- Section 4 fault-injection results are **local deterministic** (no LLM calls), strictly separated from Section 3 real-LLM runs.
