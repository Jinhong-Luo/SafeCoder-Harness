# Upstream Lock — OpenHands Software Agent SDK (V1)

- **Repository**: `https://github.com/OpenHands/software-agent-sdk`
- **Installed packages**:
  - `openhands-sdk==1.73.1`
  - `openhands-tools==1.73.1`
  - `litellm==1.108.33`
  - `pydantic==2.14.4`
  - `pytest==9.2.0`
- **Matching upstream tag / commit SHA**: `v1.73.1` (`4193e0421bc7cc2de24375888e46ff2985fbf751`)
- **Upstream `HEAD` observed at bootstrap**: `e677905b39d15d3a112caa5f046aa98a39c72a1a`
- **Python**: `3.12.3` (`luojinghong@ubuntu`, Linux 6.8.0-147-generic x86_64)
- **Dependency lockfile**: `requirements-lock.txt`

## Core Upstream Modules Used (V1 only)

| Component | Path under `site-packages/` | Key Symbols |
| --- | --- | --- |
| Conversation loop | `openhands/sdk/conversation/impl/local_conversation.py` | `Conversation`, `LocalConversation` |
| Agent loop | `openhands/sdk/agent/agent.py` | `Agent.step`, `self.condenser` |
| Message preparation | `openhands/sdk/agent/utils.py` | `prepare_llm_messages` |
| Event view & invariants | `openhands/sdk/context/view/view.py` | `View`, `View.append_event`, `View.enforce_properties` |
| Condenser contract | `openhands/sdk/context/condenser/base.py` | `CondenserBase` |
| Upstream baseline condensers | `openhands/sdk/context/condenser/no_op_condenser.py`, `llm_summarizing_condenser.py` | `NoOpCondenser`, `LLMSummarizingCondenser` |
| Event schema | `openhands/sdk/event/llm_convertible/observation.py`, `openhands/sdk/event/condenser.py` | `ObservationEvent`, `Condensation`, `CondensationRequest` |
| LLM & metrics | `openhands/sdk/llm/llm.py`, `openhands/sdk/llm/utils/metrics.py` | `LLM`, `Metrics`, `TokenUsage` |
| File editor tool | `openhands/tools/file_editor/definition.py`, `impl.py` | `FileEditorTool`, `FileEditorAction`, `FileEditorObservation`, `FileEditorExecutor` |
| Terminal tool | `openhands/tools/terminal/definition.py` | `TerminalTool` |
