"""Minimal OpenHands Software Agent SDK V1 smoke test.

Verifies that:
1. Conversation / Agent / Event / Tool / LocalWorkspace / NoOpCondenser work end-to-end.
2. CloudBase OpenAI-compatible endpoint (hy4 / hy4-flash) completes real tool calls.
3. Exact token & cache metrics are read from llm.metrics.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv
from pydantic import SecretStr

from openhands.sdk import LLM, Agent, Conversation, Tool
from openhands.sdk.context.condenser import NoOpCondenser
from openhands.tools.file_editor import FileEditorTool
from openhands.tools.terminal import TerminalTool


def main() -> int:
    os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")

    api_key = os.getenv("LLM_API_KEY")
    base_url = os.getenv("LLM_BASE_URL")
    model = os.getenv("LLM_MODEL", "openai/hy4")
    if not api_key or not base_url:
        raise RuntimeError("Missing LLM_API_KEY or LLM_BASE_URL in .env")

    with tempfile.TemporaryDirectory(prefix="safecoder_smoke_") as tmpdir:
        repo = Path(tmpdir)
        (repo / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a - b\n",
            encoding="utf-8",
        )
        (repo / "test_calc.py").write_text(
            "from calc import add\n\n"
            "def test_add():\n"
            "    assert add(2, 3) == 5\n"
            "    assert add(-1, 4) == 3\n",
            encoding="utf-8",
        )

        llm = LLM(
            usage_id="smoke-agent",
            model=model,
            api_key=SecretStr(api_key),
            base_url=base_url,
            drop_params=True,
            max_output_tokens=2048,
        )
        agent = Agent(
            llm=llm,
            tools=[
                Tool(name=TerminalTool.name),
                Tool(name=FileEditorTool.name),
            ],
            condenser=NoOpCondenser(),
        )
        conversation = Conversation(
            agent=agent,
            workspace=str(repo),
            max_iteration_per_run=10,
        )
        conversation.send_message(
            "Fix the bug in calc.py so that test_calc.py passes. "
            "Run pytest to verify, then give a one-sentence summary."
        )
        conversation.run()

        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=30,
        )
        usage = llm.metrics.accumulated_token_usage
        events_count = len(conversation.state.events)
        print(f"model={model}")
        print(f"events_count={events_count}")
        print(f"pytest_rc={proc.returncode} output={proc.stdout.strip()}")
        print(
            f"prompt_tokens={usage.prompt_tokens} "
            f"completion_tokens={usage.completion_tokens} "
            f"cache_read_tokens={usage.cache_read_tokens} "
            f"reasoning_tokens={usage.reasoning_tokens}"
        )
        print(f"calc.py:\n{(repo / 'calc.py').read_text(encoding='utf-8').strip()}")
        return 0 if proc.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
