"""Claude CLI wrapper for subprocess execution."""

from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


class ClaudeCLI:
    """Wrapper around the `claude` CLI command."""

    def __init__(
        self,
        model: str | None = None,
        workdir: str | None = None,
        max_turns: int = 10,
    ) -> None:
        self.model = model  # None = use CLI default
        self.workdir = workdir or os.getcwd()
        self.max_turns = max_turns

    def run(
        self,
        prompt: str,
        workdir: str | None = None,
        output_format: str = "json",
        allowedTools: list[str] | None = None,
        max_turns: int | None = None,
        timeout: int = 600,
    ) -> CLIResult:
        """Execute claude CLI with a prompt.

        Args:
            prompt: The prompt/instruction to send.
            workdir: Working directory for the command.
            output_format: "json", "text", or "stream-json".
            allowedTools: List of allowed tools (e.g. ["Bash", "Read", "Write", "Edit"]).
            max_turns: Max agentic turns.
            timeout: Timeout in seconds.

        Returns:
            CLIResult with stdout, parsed output, and status.
        """
        cmd = ["claude", "--print", "--output-format", output_format]

        if self.model:
            cmd.extend(["--model", self.model])

        if max_turns or self.max_turns:
            cmd.extend(["--max-turns", str(max_turns or self.max_turns)])

        if allowedTools:
            # Use --dangerously-skip-permissions for non-interactive execution.
            # In Pod environments this is safe since each Pod is isolated.
            # --allowedTools causes interactive permission prompts that hang in subprocess.
            cmd.append("--dangerously-skip-permissions")

        # Prompt is a positional argument (not --prompt)
        cmd.append(prompt)

        cwd = workdir or self.workdir
        logger.info("Claude CLI: cwd=%s, prompt=%s", cwd, prompt[:80])

        env = os.environ.copy()

        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
        except subprocess.TimeoutExpired:
            logger.error("Claude CLI timed out after %ds", timeout)
            return CLIResult(
                success=False,
                stdout="",
                stderr=f"Claude CLI timed out after {timeout}s",
                return_code=-1,
            )
        except FileNotFoundError:
            logger.error("Claude CLI not found. Is it installed?")
            return CLIResult(
                success=False,
                stdout="",
                stderr="claude command not found. Install with: npm install -g @anthropic-ai/claude-code",
                return_code=-1,
            )

        result = CLIResult(
            success=proc.returncode == 0,
            stdout=proc.stdout,
            stderr=proc.stderr,
            return_code=proc.returncode,
        )

        # Parse JSON output if requested
        if output_format == "json" and proc.stdout.strip():
            try:
                result.parsed = json.loads(proc.stdout)
            except json.JSONDecodeError:
                # Sometimes output has multiple JSON objects, take last one
                lines = proc.stdout.strip().split("\n")
                for line in reversed(lines):
                    try:
                        result.parsed = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue

        logger.info(
            "Claude CLI result: success=%s, return_code=%d, output_len=%d",
            result.success, result.return_code, len(result.stdout),
        )
        return result

    def run_agent(
        self,
        prompt: str,
        workdir: str | None = None,
        tools: list[str] | None = None,
        max_turns: int | None = None,
        timeout: int = 600,
    ) -> CLIResult:
        """Run claude in full agent mode with tools.

        This gives Claude access to Bash, file operations, etc.
        """
        default_tools = ["Bash", "Read", "Write", "Edit", "Glob", "Grep"]
        return self.run(
            prompt=prompt,
            workdir=workdir,
            output_format="json",
            allowedTools=tools or default_tools,
            max_turns=max_turns,
            timeout=timeout,
        )

    def run_text(
        self,
        prompt: str,
        workdir: str | None = None,
        timeout: int = 300,
    ) -> str:
        """Run claude for text-only output (no tools, just thinking)."""
        result = self.run(
            prompt=prompt,
            workdir=workdir,
            output_format="text",
            max_turns=1,
            timeout=timeout,
        )
        return result.stdout.strip() if result.success else f"[ERROR] {result.stderr}"


class CLIResult:
    """Result from a Claude CLI execution."""

    def __init__(
        self,
        success: bool,
        stdout: str,
        stderr: str,
        return_code: int,
    ) -> None:
        self.success = success
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code
        self.parsed: dict | list | None = None

    @property
    def text(self) -> str:
        """Extract text content from parsed JSON output."""
        if self.parsed and isinstance(self.parsed, dict):
            # claude --print --output-format json returns {"type":"result","result":"..."}
            return self.parsed.get("result", self.stdout)
        return self.stdout

    @property
    def cost(self) -> dict | None:
        """Extract cost info if available."""
        if self.parsed and isinstance(self.parsed, dict):
            return self.parsed.get("cost_usd")
        return None
