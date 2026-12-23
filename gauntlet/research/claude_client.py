"""The only place this project uses AI.

Claude runs headless with every tool switched off, in an empty folder. It receives text and returns
text, so it has no way to read or change the engine, the locked data or the trial log.
"""

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from gauntlet.config import settings

TOKEN_FILE = Path.home() / ".config" / "gauntlet" / "claude_token"


class ClaudeError(RuntimeError):
    pass


@dataclass
class Budget:
    """Hard cap on calls in one run. Weekly usage cannot be read reliably, so calls are counted."""

    calls_left: int
    calls: int = 0
    output_tokens: int = 0
    list_price_usd: float = 0.0
    models: set[str] = field(default_factory=set)

    def spend(self, reply: dict) -> None:
        self.output_tokens += reply.get("usage", {}).get("output_tokens", 0)
        self.list_price_usd += reply.get("total_cost_usd", 0.0)
        self.models |= set(reply.get("modelUsage", {}))

    def as_dict(self) -> dict:
        return {"calls": self.calls, "output_tokens": self.output_tokens,
                "list_price_usd": round(self.list_price_usd, 3), "models": sorted(self.models)}


def environment() -> dict:
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LANG") if k in os.environ}
    env["PATH"] = f"{Path.home() / '.local' / 'bin'}:{env.get('PATH', '')}"
    env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(settings()["research"]["max_output_tokens_per_call"])
    env["DISABLE_AUTOUPDATER"] = "1"
    if TOKEN_FILE.exists():
        env["CLAUDE_CODE_OAUTH_TOKEN"] = TOKEN_FILE.read_text().strip()
    return env


def ask(prompt: str, schema: dict, budget: Budget) -> dict:
    """One question, one structured answer."""
    cfg = settings()["research"]
    if not cfg["enabled"]:
        raise ClaudeError("AI use is switched off in config/settings.toml")
    if budget.calls_left <= 0:
        raise ClaudeError("this run has used all its Claude calls")
    budget.calls_left -= 1
    budget.calls += 1
    command = [
        "claude", "-p", "--model", cfg["model"], "--tools", "", "--disallowedTools", "mcp__*",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--setting-sources", "",
        "--permission-mode", "dontAsk", "--no-session-persistence", "--max-turns", "4",
        "--output-format", "json", "--json-schema", json.dumps(schema),
    ]
    with tempfile.TemporaryDirectory() as empty:
        try:
            done = subprocess.run(command, input=prompt, capture_output=True, text=True, cwd=empty,
                                  env=environment(), timeout=cfg["claude_timeout_seconds"])
        except FileNotFoundError as e:
            raise ClaudeError("Claude Code is not installed") from e
        except subprocess.TimeoutExpired as e:
            raise ClaudeError("Claude did not answer in time") from e
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError as e:
        raise ClaudeError((done.stderr or done.stdout).strip()[:300] or "no answer") from e
    budget.spend(reply)
    if reply.get("is_error") or not isinstance(reply.get("structured_output"), dict):
        raise ClaudeError(str(reply.get("result") or reply.get("subtype"))[:300])
    return reply["structured_output"]
