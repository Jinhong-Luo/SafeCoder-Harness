# SafeCoder-Harness

[Retail context replay](docs/TAU2_RETAIL_CONTEXT.md) · [Aggregate results](results/tau2_retail_context.json). On 114 fixed τ-Bench retail traces, sliding and batched masking reduced serialized history by 35.10% and 24.23%, respectively. Across 1,312 consecutive turn pairs, the previous prompt prefix changed 142 times with batching and 544 times with sliding. This offline comparison measures history size and prefix stability only.

[Revised e-commerce SOP study](docs/ECOM_SOP_V2.md) · [Run summary](results/ecom_sop_v2_summary.json) · [Independent audit](results/ecom_sop_v2_audit.json). Across nine public cases and three context modes, 19/27 runs met both the CSV decision and the workflow checks. One content case conflicts with the local scoring rules. This small adaptation uses simulated tools and does not establish a general model ranking.

Minimal, reproducible Coding Agent research harness built strictly on **OpenHands Software Agent SDK V1** (`openhands-sdk==1.73.1`, tag `v1.73.1`, SHA `4193e0421bc7cc2de24375888e46ff2985fbf751`).

Implements **3 focused, toggleable paper-inspired improvements** with clean controlled experiments and zero over-engineering (no web UI, no FastAPI gateway, no Graphiti, no plugin registry):

1. **Observation Masking** (*The Complexity Trap*, `arXiv:2508.21433`) — `src/safecoder_harness/condensers/observation_masking.py` (`mode="sliding"`): non-destructively masks older large `ObservationEvent` payloads while preserving `keep_first`, recent window `M`, and strict `tool_call_id` pairing; offloaded outputs remain recoverable via `retrieve_observation(event_id)`.
2. **Batched Prefix-Cache-Preserving Masking** (*Residency Is Not Enough*, `arXiv:2612.11419`) — `src/safecoder_harness/condensers/observation_masking.py` (`mode="batched"`): maintains a monotonic `committed_masked_ids` high-water mark, committing masks only after `K` eligible observations accumulate or pending chars exceed `char_threshold` so the prompt prefix stays unchanged between commits.
3. **Action-Receipt Ledger & Postcondition Hash Verification** (*Idempotency Is Not Recovery*, `arXiv:2611.23353` & *Safe Continuation*, `arXiv:2612.02524`) — `src/safecoder_harness/tools/safe_file_editor.py`: atomic write-ahead JSON ledger (`PENDING` → `COMMITTED` / `DRIFT_DETECTED`) wrapping upstream `FileEditorExecutor`, preventing duplicate writes after post-write/pre-ack crashes and blocking false success when disk SHA-256 diverges from receipts.

## Architecture & Event Flow

```text
User Task Prompt
       │
       ▼
OpenHands Conversation (V1) ──► EventLog (append-only, never mutated)
       │
       ▼
Agent.step() ──► prepare_llm_messages(state.view, condenser=TracingCondenser)
       │                                      │
       │                        ┌─────────────┴─────────────────────────┐
       │                        │ 1. full_history   (NoOpCondenser)     │
       │                        │ 2. upstream_summary (LLMSummarizing)  │
       │                        │ 3. sliding_mask   (arXiv:2508.21433)  │
       │                        │ 4. batched_mask   (arXiv:2612.11419)  │
       │                        └─────────────┬─────────────────────────┘
       │                                      ▼
       │                        ObservationOffloadStore ◄── retrieve_observation(event_id)
       │                                      │
       ▼                                      ▼
   LLM API (hy4-flash) ◄──── PrefixTracker (exact char LCP & break counter)
       │
       ▼
   Tool Execution: TerminalTool | SafeFileEditorTool
                                       │
                                       ▼
                              ActionReceiptLedger (atomic JSON + fsync)
                              + SHA-256 postcondition verification
```

## Locked Environment (`luojinghong@ubuntu`)

- OS: Linux `6.8.0-147-generic` x86_64
- Python: `3.12.3` (`.venv` via `uv 0.13.6`)
- Upstream SDK: `openhands-sdk==1.73.1`, `openhands-tools==1.73.1` (see `docs/UPSTREAM_LOCK.md` & `requirements-lock.txt`)
- Experiment LLM: `openai/hy4-flash` via CloudBase OpenAI-compatible gateway (returns real `prompt_tokens_details.cached_tokens` & `completion_tokens_details.reasoning_tokens`)
- Smoke-test LLM: `openai/hy4` (`examples/smoke_upstream.py`, Milestone ①)
- Benchmark suite: 6 isolated offline Python repos under `benchmarks/tasks/` (each with public + post-run hidden pytest suites), including an isolated read-only copy of `TimeGuard-RAG-Refactor/backend/timeguard/retrieval/scope.py` (original SHA-256 verified unmodified by `tests/test_benchmarks_integrity.py`).

## One-Command Reproduction

```bash
cd /home/luojinghong/LLM_Proj/SafeCoder-Harness

# 1. Unit tests (no LLM calls, offline)
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/pytest -v

# 2. Upstream OpenHands SDK V1 smoke test (requires .env)
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python examples/smoke_upstream.py

# 3. Deterministic fault-injection matrix (15 trials) + 1 live SafeFileEditorTool check
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python scripts/run_fault_injection.py

# 4. Controlled 4-arm real-LLM context ablation (6 tasks x 4 arms = 24 runs, resumable)
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python scripts/run_context_ablation.py \
  --model openai/hy4-flash \
  --recent-window 1 \
  --min-mask-chars 150 \
  --batch-k 3 \
  --char-threshold 8000 \
  --summary-max-size 8 \
  --max-iterations 14 \
  --resume
```

## Real Experimental Results

### A. Real LLM API — 4-Arm Context Management Ablation (`results/context_ablation_report.md`)

Model: `openai/hy4-flash` (24 real runs, `tool_call_pairing_ok = True` across **24/24** runs):

| Arm | Public Pass | Hidden Pass | Overall Pass | Mean Calls | Mean Prompt Tokens | Mean Output Tokens | Mean API Cache Read | Mean Cache Hit % | Mean Local LCP % | Prefix Breaks | Commits | Retrieve Calls | Mean Elapsed (s) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `full_history` | 6/6 | 5/6 | 5/6 | 11.83 | 123,745 | 5,817 | 108,224 | 87.46% | 100.00% | 0 | 0 | 0 | 52.8 |
| `upstream_summary` | 0/6 | 0/6 | 0/6 | 9.17 | 63,171 | 2,080 | 24,320 | 38.50% | 89.22% | 28 | 29 | 0 | 91.3 |
| `sliding_mask` | 6/6 | 5/6 | 5/6 | 13.67 | 132,930 | 4,236 | 114,837 | 86.39% | 96.52% | 47 | 50 | 24 | 46.0 |
| `batched_mask` | 6/6 | 5/6 | 5/6 | 12.83 | 123,142 | 3,544 | 102,283 | 83.06% | 93.60% | 16 | 16 | 27 | 37.9 |

**Honest Findings & Boundaries**:
- `batched_mask` matched `full_history` and `sliding_mask` solve rate (`6/6` public, `5/6` hidden), cut **prefix breaks by 66.0%** (`16` vs `47`) and **commits by 68.0%** (`16` vs `50`), used the **lowest mean prompt tokens** (`123,142` vs `123,745` full / `132,930` sliding), and was **fastest** (`37.9s`, `-28.2%` vs `full_history`, `-58.5%` vs `upstream_summary`).
- **Why `sliding_mask` had slightly higher `Mean Cache Hit %` (`86.39%` vs `83.06%`) on these short 12–14 turn runs**: each single-item sliding mask only rewrites one late observation (~2–4% suffix), whereas a batch commit of `K=3` rewrites slightly earlier (~6–10% once per batch). Over longer 40–100 turn sessions, batched commits amortize more strongly.
- **Why `upstream_summary` scored `0/6`**: `summary_max_size=8` is deliberately aggressive compared to OpenHands' default (`240`), forcing 29 summary LLM calls, dropping cache hit rate to `38.50%`, adding serial latency (`91.3s`), and losing exact edit/test signals under tight iteration limits. Earlier probing on `openai/hy4` with `max_output_tokens=2048` also showed reasoning tokens saturating the summary budget and triggering cache resets (`0%`).
- **Audit note on `task_01_timeguard_cutoff` (`pub=PASS, hid=FAIL` across all 3 passing arms)**: post-run inspection against the unmodified original `TimeGuard-RAG-Refactor` `scope.py` confirmed that the hidden test string `"截至2021年2月16日CVS营收"` lacks a space around `CVS`, so Python's Unicode `\w` boundary regex `(?<!\w)CVS(?!\w)` returns `companies=[]` even on the unmodified oracle. Raw numbers (`5/6` hidden) are preserved unedited.

### B. Fault-Injection & Recovery Matrix (`results/fault_injection_report.md`)

- **Deterministic local matrix (no LLM calls, 15 trials = 5 scenarios × 3 modes)**:
  - `blind_retry`: `DUP_WRITE` (`F1a`, `F3`), `FALSE_RETRY_ERROR` (`F1b`), `SILENT_REAPPLY` (`F2a`), `OLD_STR_NOT_FOUND` (`F2b`).
  - `receipt_only`: `SAFE_REUSED` (`F1a`, `F1b`), **`FALSE_SUCCESS` (`F2a`, `F2b`)**, **`DUP_WRITE` (`F3` PENDING crash)**.
  - `receipt_and_verify`: **`SAFE_REUSED` (`F1a`, `F1b`), `DRIFT_BLOCKED` (`F2a`, `F2b`), `RECONCILED_CLEAN` (`F3`)**.
- **Live real-LLM integration check (`openai/hy4-flash`, `SafeFileEditorTool` + `batched_mask`)**:
  - Task: `task_01_timeguard_cutoff`, `Public Passed: True`, `Hidden Passed: False` (same CJK regex oracle mismatch noted above), `LLM Calls: 14`, `Prompt Tokens: 138,511`, `Cache Read Tokens: 108,416` (`78.3%`), `Ledger Entries Recorded: 1`, `Elapsed: 38.44s`.

## Configuration Switches

All three modifications are toggled via `HarnessConfig` in `src/safecoder_harness/config.py`:
- `condenser_mode`: `"full_history" | "upstream_summary" | "sliding_mask" | "batched_mask"`
- `masking`: `recent_window`, `keep_first`, `min_mask_chars`, `batch_k`, `char_threshold`, `summary_max_size`, `enable_retrieve_tool`
- `recovery.mode`: `"blind_retry" | "receipt_only" | "receipt_and_verify"`

## References

- *The Complexity Trap: Simple Observation Masking Is as Efficient as LLM Summarization for Agent Context Management* (`arXiv:2508.21433`)
- *Residency Is Not Enough: Where Agent Prompts Lose the Prefix Cache, and What the Serving Layer Can Recover* (`arXiv:2612.11419`)
- *Idempotency Is Not Recovery: A Fault-Injection Study of Language-Model Agent Tool Actions* (`arXiv:2611.23353`)
- *Safe Continuation in LLM Agents: Runtime and Tool-Contract Boundaries* (`arXiv:2612.02524`)
