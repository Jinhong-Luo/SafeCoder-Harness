# Context Management Ablation Report (Real LLM API)

- **Model**: `openai/hy4-flash`
- **Tasks**: 6 isolated Python repair repos (including `task_01_timeguard_cutoff` read-only copy)
- **Runs**: 24 (6 tasks × 4 arms)
- **Masking config**: `recent_window=1`, `keep_first=2`, `min_mask_chars=150`, `batch_k=3`, `char_threshold=8000`, `summary_max_size=8`

## Per-Arm Aggregate Results

| Arm | Public Pass | Hidden Pass | Overall Pass | Mean LLM Calls | Mean Prompt Tokens | Mean Output Tokens | Mean API Cache Read | Mean Cache Hit % | Mean Local LCP % | Total Prefix Breaks | Total Condense/Mask Commits | Retrieve Calls | Mean Elapsed (s) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `full_history` | 6/6 | 5/6 | 5/6 | 11.83 | 123745 | 5817 | 108224 | 87.46% | 100.00% | 0 | 0 | 0 | 52.8 |
| `upstream_summary` | 0/6 | 0/6 | 0/6 | 9.17 | 63171 | 2080 | 24320 | 38.50% | 89.22% | 28 | 29 | 0 | 91.3 |
| `sliding_mask` | 6/6 | 5/6 | 5/6 | 13.67 | 132930 | 4236 | 114837 | 86.39% | 96.52% | 47 | 50 | 24 | 46.0 |
| `batched_mask` | 6/6 | 5/6 | 5/6 | 12.83 | 123142 | 3544 | 102283 | 83.06% | 93.60% | 16 | 16 | 27 | 37.9 |

## Per-Task Detail

| Task | Arm | Pub | Hid | Calls | Prompt | Output | API Cache Read | Local LCP % | Breaks | Commits | Pairing OK | Sec | Error |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |
| `task_01_timeguard_cutoff` | `full_history` | PASS | FAIL | 14 | 153515 | 7094 | 127424 | 100.00% | 0 | 0 | OK | 64.5 |  |
| `task_01_timeguard_cutoff` | `upstream_summary` | FAIL | FAIL | 9 | 59585 | 1690 | 19008 | 89.24% | 5 | 5 | OK | 107.7 |  |
| `task_01_timeguard_cutoff` | `sliding_mask` | PASS | FAIL | 14 | 144911 | 1954 | 116864 | 92.75% | 10 | 11 | OK | 37.0 |  |
| `task_01_timeguard_cutoff` | `batched_mask` | PASS | FAIL | 13 | 136400 | 4086 | 110144 | 92.32% | 3 | 3 | OK | 43.8 |  |
| `task_02_interval_merger` | `full_history` | PASS | PASS | 11 | 109768 | 5175 | 96896 | 100.00% | 0 | 0 | OK | 45.8 |  |
| `task_02_interval_merger` | `upstream_summary` | FAIL | FAIL | 8 | 50827 | 1225 | 5824 | 91.12% | 6 | 6 | OK | 83.0 |  |
| `task_02_interval_merger` | `sliding_mask` | PASS | PASS | 13 | 128570 | 2497 | 111936 | 97.44% | 6 | 6 | OK | 33.2 |  |
| `task_02_interval_merger` | `batched_mask` | PASS | PASS | 12 | 113231 | 3639 | 98176 | 96.21% | 2 | 2 | OK | 34.6 |  |
| `task_03_lru_ttl_cache` | `full_history` | PASS | PASS | 12 | 125492 | 3160 | 111232 | 100.00% | 0 | 0 | OK | 34.3 |  |
| `task_03_lru_ttl_cache` | `upstream_summary` | FAIL | FAIL | 9 | 61459 | 1428 | 18752 | 87.91% | 5 | 5 | OK | 90.8 |  |
| `task_03_lru_ttl_cache` | `sliding_mask` | PASS | PASS | 14 | 149440 | 6062 | 130816 | 97.78% | 8 | 8 | OK | 58.6 |  |
| `task_03_lru_ttl_cache` | `batched_mask` | PASS | PASS | 13 | 131222 | 4476 | 106048 | 92.29% | 2 | 2 | OK | 37.0 |  |
| `task_04_csv_ledger_reconciler` | `full_history` | PASS | PASS | 10 | 102513 | 6491 | 89472 | 100.00% | 0 | 0 | OK | 52.9 |  |
| `task_04_csv_ledger_reconciler` | `upstream_summary` | FAIL | FAIL | 10 | 70971 | 1636 | 34752 | 88.86% | 4 | 4 | OK | 74.0 |  |
| `task_04_csv_ledger_reconciler` | `sliding_mask` | PASS | PASS | 14 | 136819 | 6999 | 121856 | 98.57% | 6 | 7 | OK | 61.4 |  |
| `task_04_csv_ledger_reconciler` | `batched_mask` | PASS | PASS | 11 | 117978 | 4188 | 94080 | 89.74% | 3 | 3 | OK | 44.0 |  |
| `task_05_dep_graph_scheduler` | `full_history` | PASS | PASS | 10 | 96759 | 4216 | 85184 | 100.00% | 0 | 0 | OK | 40.7 |  |
| `task_05_dep_graph_scheduler` | `upstream_summary` | FAIL | FAIL | 9 | 63922 | 1294 | 33792 | 87.70% | 4 | 5 | OK | 90.6 |  |
| `task_05_dep_graph_scheduler` | `sliding_mask` | PASS | PASS | 14 | 134702 | 3981 | 120128 | 97.85% | 7 | 8 | OK | 44.6 |  |
| `task_05_dep_graph_scheduler` | `batched_mask` | PASS | PASS | 14 | 120498 | 3203 | 101440 | 94.17% | 4 | 4 | OK | 38.6 |  |
| `task_06_rate_limiter_token_bucket` | `full_history` | PASS | PASS | 14 | 154421 | 8768 | 139136 | 100.00% | 0 | 0 | OK | 78.5 |  |
| `task_06_rate_limiter_token_bucket` | `upstream_summary` | FAIL | FAIL | 10 | 72260 | 5206 | 33792 | 90.48% | 4 | 4 | OK | 102.1 |  |
| `task_06_rate_limiter_token_bucket` | `sliding_mask` | PASS | PASS | 13 | 103135 | 3923 | 87424 | 94.72% | 10 | 10 | OK | 41.1 |  |
| `task_06_rate_limiter_token_bucket` | `batched_mask` | PASS | PASS | 14 | 119520 | 1670 | 103808 | 96.87% | 2 | 2 | OK | 29.5 |  |
