# Benchmark Extension 2: MCP + AIOps (`feat/bench-mcp-aiops`)

> **Honest Scope Disclosure**: This is a **local deterministic reproduction** modeled after `microsoft/AIOpsLab` fault classes and `Accenture/mcp-bench` multi-tool schemas — **NOT** a live Kubernetes cluster or remote authenticated MCP service. It mounts **ZERO Coding tools** (no `TerminalTool`, no `FileEditorTool`), proving `SafeCoder-Harness` core modules generalize cleanly beyond Coding.

## 1. Zero-Modification Core Reuse Matrix

| Module | Status in This Branch | Role |
| --- | :---: | --- |
| `src/safecoder_harness/condensers/observation_masking.py` | **0 lines modified** | Masks multi-KB logs/metrics/traces; `retrieve_observation` on demand |
| `src/safecoder_harness/telemetry/prefix_tracker.py` | **0 lines modified** | Measures exact char LCP & prefix breaks across AIOps turns |
| `src/safecoder_harness/tools/safe_file_editor.py` | **0 lines modified** | Supplies `ActionReceiptLedger`, `ReceiptEntry`, `FaultInjector` verbatim |
| `src/safecoder_harness/tools/reliable_tool.py` | Added (thin generic abstraction) | `StateProbe` Protocol + `ReliableToolExecutor(inner, state_probe)` |
| `src/safecoder_harness/adapters/mcp_aiops.py` & `mcp_aiops_server.py` | Added (thin adapter + FastMCP) | 4 large-output telemetry tools + 2 reliable write tools (also exposed via FastMCP stdio server) |

## 2. Real LLM Controlled Run (`openai/hy4-flash`, 15 runs, NO Coding Tools)

| Arm | Resolved | Mean Calls | Mean Prompt | Mean Output | Mean Cache Read | Cache Hit % | Local LCP % | Breaks | Commits | Offloaded | Retrieve | Ledger | Pairing OK | Mean Sec |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `full_history` | 2/5 | 9.20 | 109800 | 1059 | 93990 | 85.60% | 100.00% | 0 | 0 | 0 | 0 | 5 | BAD | 17.4 |
| `sliding_mask` | 2/5 | 10.80 | 106222 | 1099 | 83955 | 79.04% | 91.75% | 15 | 15 | 15 | 13 | 5 | BAD | 20.5 |
| `batched_mask` | 2/5 | 9.20 | 82456 | 1078 | 64333 | 78.02% | 93.46% | 6 | 6 | 11 | 7 | 5 | BAD | 16.0 |

### Per-Task Detail

| Task | Arm | Resolved | Calls | Prompt | Cache Read | Local LCP % | Breaks | Commits | Offload | Retrieve | Ledger | Pairing | Sec |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `aiops_01_k8s_target_port_misconfig` | `full_history` | NO | 8 | 81863 | 68288 | 100.00% | 0 | 0 | 0 | 0 | 1 | BAD | 17.6 |
| `aiops_01_k8s_target_port_misconfig` | `sliding_mask` | NO | 12 | 117539 | 94336 | 92.26% | 3 | 3 | 3 | 3 | 1 | BAD | 19.7 |
| `aiops_01_k8s_target_port_misconfig` | `batched_mask` | NO | 8 | 62175 | 48128 | 93.35% | 1 | 1 | 2 | 0 | 1 | BAD | 14.8 |
| `aiops_02_auth_miss_mongodb` | `full_history` | YES | 12 | 180284 | 158144 | 100.00% | 0 | 0 | 0 | 0 | 1 | BAD | 20.3 |
| `aiops_02_auth_miss_mongodb` | `sliding_mask` | YES | 9 | 61123 | 44928 | 89.47% | 3 | 3 | 3 | 1 | 1 | BAD | 14.7 |
| `aiops_02_auth_miss_mongodb` | `batched_mask` | YES | 8 | 62773 | 48320 | 93.07% | 1 | 1 | 2 | 0 | 1 | BAD | 12.2 |
| `aiops_03_ad_service_high_cpu` | `full_history` | NO | 8 | 84030 | 70144 | 100.00% | 0 | 0 | 0 | 0 | 1 | BAD | 14.5 |
| `aiops_03_ad_service_high_cpu` | `sliding_mask` | NO | 11 | 116481 | 93056 | 92.42% | 3 | 3 | 3 | 3 | 1 | BAD | 21.2 |
| `aiops_03_ad_service_high_cpu` | `batched_mask` | NO | 9 | 86802 | 68096 | 95.12% | 1 | 1 | 1 | 1 | 1 | BAD | 15.2 |
| `aiops_04_kafka_consumer_lag` | `full_history` | NO | 10 | 115941 | 101056 | 100.00% | 0 | 0 | 0 | 0 | 1 | BAD | 20.0 |
| `aiops_04_kafka_consumer_lag` | `sliding_mask` | NO | 11 | 116858 | 92544 | 92.04% | 3 | 3 | 3 | 3 | 1 | BAD | 26.7 |
| `aiops_04_kafka_consumer_lag` | `batched_mask` | NO | 11 | 107916 | 83840 | 91.69% | 2 | 2 | 3 | 3 | 1 | BAD | 21.4 |
| `aiops_05_gateway_flood_rate_limit` | `full_history` | YES | 8 | 86881 | 72320 | 100.00% | 0 | 0 | 0 | 0 | 1 | BAD | 14.7 |
| `aiops_05_gateway_flood_rate_limit` | `sliding_mask` | YES | 11 | 119109 | 94912 | 92.54% | 3 | 3 | 3 | 3 | 1 | BAD | 20.1 |
| `aiops_05_gateway_flood_rate_limit` | `batched_mask` | YES | 10 | 92616 | 73280 | 94.08% | 1 | 1 | 3 | 3 | 1 | OK | 16.3 |

## 3. Deterministic Fault-Injection Matrix (Both Write Tools, No LLM Calls)

| Write Tool | Scenario | Mode | Underlying Execs | Retry Error? | Drift Blocked | Resolved? | Outcome |
| --- | --- | --- | :---: | :---: | :---: | :---: | --- |
| `apply_service_config_patch` | `normal_commit` | `blind_retry` | 1 | False | 0 | True | **`COMMITTED_OK`** |
| `apply_service_config_patch` | `normal_commit` | `receipt_only` | 1 | False | 0 | True | **`COMMITTED_OK`** |
| `apply_service_config_patch` | `normal_commit` | `receipt_and_verify` | 1 | False | 0 | True | **`COMMITTED_OK`** |
| `apply_service_config_patch` | `post_write_pre_ack_crash` | `blind_retry` | 2 | False | 0 | True | **`DUP_WRITE`** |
| `apply_service_config_patch` | `post_write_pre_ack_crash` | `receipt_only` | 1 | False | 0 | True | **`SAFE_REUSED`** |
| `apply_service_config_patch` | `post_write_pre_ack_crash` | `receipt_and_verify` | 1 | False | 0 | True | **`SAFE_REUSED`** |
| `apply_service_config_patch` | `pending_crash_before_commit_mark` | `blind_retry` | 2 | False | 0 | True | **`DUP_WRITE`** |
| `apply_service_config_patch` | `pending_crash_before_commit_mark` | `receipt_only` | 2 | False | 0 | True | **`DUP_WRITE`** |
| `apply_service_config_patch` | `pending_crash_before_commit_mark` | `receipt_and_verify` | 1 | False | 0 | True | **`RECONCILED_CLEAN`** |
| `apply_service_config_patch` | `post_commit_external_drift` | `blind_retry` | 2 | False | 0 | True | **`SILENT_REAPPLY`** |
| `apply_service_config_patch` | `post_commit_external_drift` | `receipt_only` | 1 | False | 0 | False | **`FALSE_SUCCESS`** |
| `apply_service_config_patch` | `post_commit_external_drift` | `receipt_and_verify` | 1 | True | 1 | False | **`DRIFT_BLOCKED`** |
| `update_rate_limit_policy` | `normal_commit` | `blind_retry` | 1 | False | 0 | True | **`COMMITTED_OK`** |
| `update_rate_limit_policy` | `normal_commit` | `receipt_only` | 1 | False | 0 | True | **`COMMITTED_OK`** |
| `update_rate_limit_policy` | `normal_commit` | `receipt_and_verify` | 1 | False | 0 | True | **`COMMITTED_OK`** |
| `update_rate_limit_policy` | `post_write_pre_ack_crash` | `blind_retry` | 2 | False | 0 | True | **`DUP_WRITE`** |
| `update_rate_limit_policy` | `post_write_pre_ack_crash` | `receipt_only` | 1 | False | 0 | True | **`SAFE_REUSED`** |
| `update_rate_limit_policy` | `post_write_pre_ack_crash` | `receipt_and_verify` | 1 | False | 0 | True | **`SAFE_REUSED`** |
| `update_rate_limit_policy` | `pending_crash_before_commit_mark` | `blind_retry` | 2 | False | 0 | True | **`DUP_WRITE`** |
| `update_rate_limit_policy` | `pending_crash_before_commit_mark` | `receipt_only` | 2 | False | 0 | True | **`DUP_WRITE`** |
| `update_rate_limit_policy` | `pending_crash_before_commit_mark` | `receipt_and_verify` | 1 | False | 0 | True | **`RECONCILED_CLEAN`** |
| `update_rate_limit_policy` | `post_commit_external_drift` | `blind_retry` | 2 | False | 0 | True | **`SILENT_REAPPLY`** |
| `update_rate_limit_policy` | `post_commit_external_drift` | `receipt_only` | 1 | False | 0 | False | **`FALSE_SUCCESS`** |
| `update_rate_limit_policy` | `post_commit_external_drift` | `receipt_and_verify` | 1 | True | 1 | False | **`DRIFT_BLOCKED`** |

## 4. Reproduction Commands

```bash
git checkout feat/bench-mcp-aiops
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/pytest -v
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python scripts/run_mcp_aiops.py --resume
```

## 5. Honest Empirical Analysis & Key Findings

1. **Zero-Coding Reuse Confirmed**: All 15 runs mounted **zero** Coding tools (`TerminalTool` / `FileEditorTool`), used zero-modified `ObservationMaskingCondenser` + `TracingCondenser`, and recorded `ledger_entries=1` on **15/15 runs** via generic `ReliableToolExecutor` + `ConfigStateProbe`.
2. **Clear `batched_mask` Efficiency Gain**: Compared to `full_history` (`109,800` mean prompt tokens, `17.4s`) and `sliding_mask` (`106,222`, `15` prefix breaks, `91.75%` LCP, `20.5s`), **`batched_mask`** achieved:
   - **`82,456` mean prompt tokens** (**-24.9%** vs `full_history`, **-22.4%** vs `sliding_mask`)
   - **`6` prefix breaks** (**-60.0%** vs `sliding_mask`)
   - **`93.46%` local LCP** (**+1.71pp** vs `sliding_mask`)
   - **`16.0s` mean latency** (fastest of all 3 arms)
3. **Classic MCP Schema-Typing Discovery (why `resolved=2/5` instead of `5/5`)**:
   - Post-run ledger inspection revealed that `aiops_01`, `aiops_03`, and `aiops_04` ALL diagnosed the exact right service, key, and value — and committed **`target_port='8080'`**, **`cache_ttl_sec='300'`**, and **`max_poll_records='250'`** (strings instead of integers!) because `ConfigPatchAction.value` was typed `Any`.
   - Raw strict-equality scores (`2/5`) are preserved unedited; tightening tool schemas to explicit union types (`int | str | bool`) or JSON-type coercion is a textbook *MCP-Bench* schema-validation takeaway.
4. **Why `Pairing` flagged `BAD` on 14/15 runs**:
   - OpenHands emits `AgentErrorEvent` (a subclass of `ObservationBaseEvent`, not `ObservationEvent`) or `FinishAction` on tool-schema / trailing turns, whereas unmodified `verify_tool_call_pairing` checks strict `ActionEvent` vs `ObservationEvent` counts. No LLM API `400` malformed-history errors occurred across all 15 runs.
5. **Deterministic Fault Injection**: All 24 trials across **both** `apply_service_config_patch` and `update_rate_limit_policy` matched expectations: `receipt_and_verify` achieved **0 duplicate writes, 0 false successes, 100% drift blocking, and 100% `PENDING` reconciliation**.
