本分支的有效评测与复现步骤请看[修订版报告](ECOM_SOP_V2.md)。

> **历史污染批次，禁止引用成绩。** 提示中的案例编号含目标决策，KYB 回包提供标准建议，履约回包含 expected_output，旧评分仅核对工具集合。以下内容保留作错误诊断。旧命令与旧源码对应 e832eaa。

# Benchmark Extension 3: Cross-Border E-Commerce SOP Governance (`feat/bench-ecom-sop-governance`)

> **Official Public Benchmark**: Grounded directly in Amazon Science **`amazon/sop-bench`** (HuggingFace, `gated=False`) across 3 e-commerce governance & fulfillment SOP domains: **`know_your_business`** (merchant KYB onboarding, 8 skills), **`content_flagging`** (moderation & bot risk, 4 skills), and **`order_fulfillment`** (4 skills). Mounts **ZERO Coding tools** (no `TerminalTool` / `FileEditorTool`).

## 1. Zero-Modification Core Reuse Matrix

| Module | Status in This Branch | Role |
| --- | :---: | --- |
| `src/safecoder_harness/condensers/observation_masking.py` | **0 lines modified** | Masks multi-KB governance evidence dossiers; `retrieve_observation` on demand |
| `src/safecoder_harness/telemetry/prefix_tracker.py` | **0 lines modified** | Measures exact char LCP & prefix breaks over long official SOP system prompts |
| `src/safecoder_harness/tools/safe_file_editor.py` | **0 lines modified** | Supplies `ActionReceiptLedger`, `ReceiptEntry`, `FaultInjector` verbatim |
| `src/safecoder_harness/tools/reliable_tool.py` | Reused verbatim from `feat/bench-mcp-aiops` | Generic `StateProbe` + `ReliableToolExecutor(inner, state_probe)` |
| `src/safecoder_harness/adapters/ecom_sop.py` & `ecom_sop_server.py` | Added (thin adapter + FastMCP Skills) | 16 official SOP investigation skills + 2 WAL-verified governance commit skills |

## 2. Real LLM Controlled Ablation (`openai/hy4-flash`, 18 runs, NO Coding Tools)

| Arm | Exact Decision | SOP Complete | Resolved | Mean Calls | Mean Prompt | Mean Cache Read | Cache Hit % | Local LCP % | Prefix Breaks | Commits | Offloaded | Retrieve | Ledger | Mean Sec |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `full_history` | 6/6 | 6/6 | 6/6 | 7.33 | 83853 | 68992 | 82.28% | 100.00% | 0 | 0 | 0 | 0 | 6 | 15.7 |
| `sliding_mask` | 6/6 | 6/6 | 6/6 | 10.00 | 100772 | 79861 | 79.25% | 91.20% | 31 | 31 | 31 | 20 | 6 | 19.2 |
| `batched_mask` | 6/6 | 6/6 | 6/6 | 8.17 | 83476 | 63371 | 75.92% | 92.51% | 8 | 8 | 24 | 21 | 6 | 19.1 |

### Per-Case Breakdown

| Case | Domain | Arm | Expected | Actual | SOP OK | Resolved | Calls | Prompt | Cache Read | LCP % | Breaks | Offload | Retrieve | Sec |
| --- | --- | --- | --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `kyb_biz_098_approve` | `know_your_business` | `full_history` | `approve` | `approve` | YES | YES | 10 | 140395 | 120128 | 100.00% | 0 | 0 | 0 | 18.8 |
| `kyb_biz_098_approve` | `know_your_business` | `sliding_mask` | `approve` | `approve` | YES | YES | 10 | 90851 | 65408 | 86.85% | 8 | 8 | 0 | 19.4 |
| `kyb_biz_098_approve` | `know_your_business` | `batched_mask` | `approve` | `approve` | YES | YES | 11 | 126015 | 98368 | 92.42% | 2 | 6 | 6 | 23.3 |
| `kyb_biz_028_escalate` | `know_your_business` | `full_history` | `escalate` | `escalate` | YES | YES | 10 | 140281 | 119808 | 100.00% | 0 | 0 | 0 | 24.1 |
| `kyb_biz_028_escalate` | `know_your_business` | `sliding_mask` | `escalate` | `escalate` | YES | YES | 16 | 220383 | 186816 | 94.71% | 7 | 7 | 7 | 29.3 |
| `kyb_biz_028_escalate` | `know_your_business` | `batched_mask` | `escalate` | `escalate` | YES | YES | 11 | 128282 | 99456 | 92.27% | 2 | 6 | 6 | 28.5 |
| `cf_C123456901_removed` | `content_flagging` | `full_history` | `removed` | `removed` | YES | YES | 6 | 57924 | 45440 | 100.00% | 0 | 0 | 0 | 10.8 |
| `cf_C123456901_removed` | `content_flagging` | `sliding_mask` | `removed` | `removed` | YES | YES | 10 | 100570 | 80768 | 93.54% | 4 | 4 | 4 | 19.8 |
| `cf_C123456901_removed` | `content_flagging` | `batched_mask` | `removed` | `removed` | YES | YES | 7 | 68590 | 50880 | 92.96% | 1 | 3 | 3 | 15.7 |
| `cf_C123456799_warning` | `content_flagging` | `full_history` | `warning` | `warning` | YES | YES | 6 | 58025 | 45504 | 100.00% | 0 | 0 | 0 | 11.8 |
| `cf_C123456799_warning` | `content_flagging` | `sliding_mask` | `warning` | `warning` | YES | YES | 8 | 76375 | 57984 | 91.12% | 4 | 4 | 3 | 16.0 |
| `cf_C123456799_warning` | `content_flagging` | `batched_mask` | `warning` | `warning` | YES | YES | 7 | 68593 | 50944 | 93.03% | 1 | 3 | 3 | 15.8 |
| `of_ORD001_fulfill_immediately` | `order_fulfillment` | `full_history` | `fulfill_immediately` | `fulfill_immediately` | YES | YES | 6 | 53716 | 41856 | 100.00% | 0 | 0 | 0 | 16.5 |
| `of_ORD001_fulfill_immediately` | `order_fulfillment` | `sliding_mask` | `fulfill_immediately` | `fulfill_immediately` | YES | YES | 8 | 58289 | 44032 | 89.85% | 4 | 4 | 3 | 13.1 |
| `of_ORD001_fulfill_immediately` | `order_fulfillment` | `batched_mask` | `fulfill_immediately` | `fulfill_immediately` | YES | YES | 6 | 46828 | 34496 | 91.45% | 1 | 3 | 0 | 15.9 |
| `of_ORD005_reject` | `order_fulfillment` | `full_history` | `reject` | `reject` | YES | YES | 6 | 52778 | 41216 | 100.00% | 0 | 0 | 0 | 12.3 |
| `of_ORD005_reject` | `order_fulfillment` | `sliding_mask` | `reject` | `reject` | YES | YES | 8 | 58162 | 44160 | 91.14% | 4 | 4 | 3 | 17.6 |
| `of_ORD005_reject` | `order_fulfillment` | `batched_mask` | `reject` | `reject` | YES | YES | 7 | 62546 | 46080 | 92.91% | 1 | 3 | 3 | 15.1 |

## 3. Deterministic Fault-Injection Matrix (24 Trials Across Both Write Skills, No LLM Calls)

| Write Skill | Scenario | Mode | Underlying Execs | Retry Error? | Drift Blocked | Outcome |
| --- | --- | --- | :---: | :---: | :---: | --- |
| `commit_governance_decision` | `normal_commit` | `blind_retry` | 1 | False | 0 | **`COMMITTED_OK`** |
| `commit_governance_decision` | `normal_commit` | `receipt_only` | 1 | False | 0 | **`COMMITTED_OK`** |
| `commit_governance_decision` | `normal_commit` | `receipt_and_verify` | 1 | False | 0 | **`COMMITTED_OK`** |
| `commit_governance_decision` | `post_write_pre_ack_crash` | `blind_retry` | 2 | False | 0 | **`DUP_WRITE`** |
| `commit_governance_decision` | `post_write_pre_ack_crash` | `receipt_only` | 1 | False | 0 | **`SAFE_REUSED`** |
| `commit_governance_decision` | `post_write_pre_ack_crash` | `receipt_and_verify` | 1 | False | 0 | **`SAFE_REUSED`** |
| `commit_governance_decision` | `pending_crash_before_commit_mark` | `blind_retry` | 2 | False | 0 | **`DUP_WRITE`** |
| `commit_governance_decision` | `pending_crash_before_commit_mark` | `receipt_only` | 2 | False | 0 | **`DUP_WRITE`** |
| `commit_governance_decision` | `pending_crash_before_commit_mark` | `receipt_and_verify` | 1 | False | 0 | **`RECONCILED_CLEAN`** |
| `commit_governance_decision` | `post_commit_external_drift` | `blind_retry` | 2 | False | 0 | **`SILENT_REAPPLY`** |
| `commit_governance_decision` | `post_commit_external_drift` | `receipt_only` | 1 | False | 0 | **`FALSE_SUCCESS`** |
| `commit_governance_decision` | `post_commit_external_drift` | `receipt_and_verify` | 1 | True | 1 | **`DRIFT_BLOCKED`** |
| `apply_merchant_enforcement` | `normal_commit` | `blind_retry` | 1 | False | 0 | **`COMMITTED_OK`** |
| `apply_merchant_enforcement` | `normal_commit` | `receipt_only` | 1 | False | 0 | **`COMMITTED_OK`** |
| `apply_merchant_enforcement` | `normal_commit` | `receipt_and_verify` | 1 | False | 0 | **`COMMITTED_OK`** |
| `apply_merchant_enforcement` | `post_write_pre_ack_crash` | `blind_retry` | 2 | False | 0 | **`DUP_WRITE`** |
| `apply_merchant_enforcement` | `post_write_pre_ack_crash` | `receipt_only` | 1 | False | 0 | **`SAFE_REUSED`** |
| `apply_merchant_enforcement` | `post_write_pre_ack_crash` | `receipt_and_verify` | 1 | False | 0 | **`SAFE_REUSED`** |
| `apply_merchant_enforcement` | `pending_crash_before_commit_mark` | `blind_retry` | 2 | False | 0 | **`DUP_WRITE`** |
| `apply_merchant_enforcement` | `pending_crash_before_commit_mark` | `receipt_only` | 2 | False | 0 | **`DUP_WRITE`** |
| `apply_merchant_enforcement` | `pending_crash_before_commit_mark` | `receipt_and_verify` | 1 | False | 0 | **`RECONCILED_CLEAN`** |
| `apply_merchant_enforcement` | `post_commit_external_drift` | `blind_retry` | 2 | False | 0 | **`SILENT_REAPPLY`** |
| `apply_merchant_enforcement` | `post_commit_external_drift` | `receipt_only` | 1 | False | 0 | **`FALSE_SUCCESS`** |
| `apply_merchant_enforcement` | `post_commit_external_drift` | `receipt_and_verify` | 1 | True | 1 | **`DRIFT_BLOCKED`** |

## 4. One-Click Reproduction

```bash
git checkout feat/bench-ecom-sop-governance
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/pytest -v
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python scripts/run_ecom_sop_governance.py --resume
```
