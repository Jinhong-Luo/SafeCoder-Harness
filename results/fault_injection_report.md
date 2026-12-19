# Fault-Injection & Recovery Report

## 1. Deterministic Local Fault-Injection Matrix (No LLM Calls)

| Scenario | Mode | Crash Injected | Underlying Execs | Target Occurrences | Retry Error? | Drift Blocked | Outcome |
| --- | --- | :---: | :---: | :---: | :---: | :---: | --- |
| `F1a_insert_post_write_pre_ack_crash` | `blind_retry` | True | 2 | 2 | False | 0 | **`DUP_WRITE`** |
| `F1a_insert_post_write_pre_ack_crash` | `receipt_only` | True | 1 | 1 | False | 0 | **`SAFE_REUSED`** |
| `F1a_insert_post_write_pre_ack_crash` | `receipt_and_verify` | True | 1 | 1 | False | 0 | **`SAFE_REUSED`** |
| `F1b_str_replace_post_write_pre_ack_crash` | `blind_retry` | True | 2 | 1 | True | 0 | **`FALSE_RETRY_ERROR`** |
| `F1b_str_replace_post_write_pre_ack_crash` | `receipt_only` | True | 1 | 1 | False | 0 | **`SAFE_REUSED`** |
| `F1b_str_replace_post_write_pre_ack_crash` | `receipt_and_verify` | True | 1 | 1 | False | 0 | **`SAFE_REUSED`** |
| `F2a_reverted_file_after_commit` | `blind_retry` | False | 2 | 1 | False | 0 | **`SILENT_REAPPLY`** |
| `F2a_reverted_file_after_commit` | `receipt_only` | False | 1 | 0 | False | 0 | **`FALSE_SUCCESS`** |
| `F2a_reverted_file_after_commit` | `receipt_and_verify` | False | 1 | 0 | True | 1 | **`DRIFT_BLOCKED`** |
| `F2b_external_edit_drift_after_commit` | `blind_retry` | False | 2 | 0 | True | 0 | **`OLD_STR_NOT_FOUND`** |
| `F2b_external_edit_drift_after_commit` | `receipt_only` | False | 1 | 0 | False | 0 | **`FALSE_SUCCESS`** |
| `F2b_external_edit_drift_after_commit` | `receipt_and_verify` | False | 1 | 0 | True | 1 | **`DRIFT_BLOCKED`** |
| `F3_crash_before_commit_mark_pending` | `blind_retry` | True | 2 | 2 | False | 0 | **`DUP_WRITE`** |
| `F3_crash_before_commit_mark_pending` | `receipt_only` | True | 2 | 2 | False | 0 | **`DUP_WRITE`** |
| `F3_crash_before_commit_mark_pending` | `receipt_and_verify` | True | 1 | 1 | False | 0 | **`RECONCILED_CLEAN`** |

## 2. Live Real-LLM Integration Check (`SafeFileEditorTool` + `batched_mask`)

- **Task**: `task_01_timeguard_cutoff` | **Model**: `openai/hy4-flash`
- **Public Passed**: `True` | **Hidden Passed**: `False`
- **LLM Calls**: `14` | **Prompt Tokens**: `138511` | **Cache Read Tokens**: `108416`
- **Ledger Entries Recorded**: `1` | **Elapsed**: `38.44s`
