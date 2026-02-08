"""Claude CLI wrapper for code generation tasks.

Replaces Aider with direct Claude CLI agent execution,
giving the coder full access to Bash, file read/write, etc.
"""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from shared.claude_cli import ClaudeCLI

logger = logging.getLogger(__name__)

SHARED_CODE_DIR = os.environ.get("SHARED_DIR", "/tmp/maestro-shared") + "/code"
WORKSPACE_DIR = os.environ.get("WORKSPACE_DIR", "/tmp/maestro-workspace")


@dataclass
class CoderResult:
    success: bool
    files_created: list[str] = field(default_factory=list)
    files_modified: list[str] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    return_code: int = 0


class CoderCLI:
    """Executes coding tasks using Claude CLI in agent mode."""

    def __init__(
        self,
        workspace: str = WORKSPACE_DIR,
        shared_dir: str = SHARED_CODE_DIR,
    ) -> None:
        self.workspace = Path(workspace)
        self.shared_dir = Path(shared_dir)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.shared_dir.mkdir(parents=True, exist_ok=True)
        self.cli = ClaudeCLI(workdir=str(self.workspace), max_turns=20)

    def execute(
        self,
        message: str,
        files: list[str] | None = None,
        requirements: list[str] | None = None,
    ) -> CoderResult:
        """Run Claude CLI in agent mode to execute a coding task."""
        before_files = self._snapshot()

        prompt = message
        if requirements:
            prompt += "\n\nRequirements:\n" + "\n".join(f"- {r}" for r in requirements)
        if files:
            prompt += "\n\nRelevant files:\n" + "\n".join(f"- {f}" for f in files)

        prompt += (
            f"\n\nWork in {self.workspace}. "
            f"When done, copy final files to {self.shared_dir}/ preserving directory structure."
        )

        logger.info("Claude CLI agent: %s", prompt[:100])

        result = self.cli.run_agent(
            prompt=prompt,
            workdir=str(self.workspace),
            tools=["Bash", "Read", "Write", "Edit", "Glob", "Grep"],
            timeout=300,
        )

        after_files = self._snapshot()
        created = sorted(after_files - before_files)

        coder_result = CoderResult(
            success=result.success,
            files_created=created,
            files_modified=[],
            stdout=result.stdout,
            stderr=result.stderr,
            return_code=result.return_code,
        )

        if coder_result.success:
            self._sync_to_shared(created)

        logger.info(
            "Claude CLI result: success=%s, created=%d",
            coder_result.success, len(created),
        )
        return coder_result

    def run_tests(self, test_path: str | None = None) -> CoderResult:
        """Run pytest via Claude CLI agent."""
        prompt = "Run pytest in the current workspace and report results."
        if test_path:
            prompt = f"Run pytest on {test_path} and report results."

        result = self.cli.run_agent(
            prompt=prompt,
            workdir=str(self.workspace),
            tools=["Bash", "Read"],
            max_turns=5,
            timeout=120,
        )

        return CoderResult(
            success=result.success,
            stdout=result.stdout,
            stderr=result.stderr,
            return_code=result.return_code,
        )

    def run_lint(self, files: list[str] | None = None) -> CoderResult:
        """Run flake8 via Claude CLI agent."""
        target = " ".join(files) if files else str(self.workspace)
        prompt = f"Run flake8 on {target} and report results."

        result = self.cli.run_agent(
            prompt=prompt,
            workdir=str(self.workspace),
            tools=["Bash"],
            max_turns=3,
            timeout=60,
        )

        return CoderResult(
            success=result.success,
            stdout=result.stdout,
            stderr=result.stderr,
            return_code=result.return_code,
        )

    def _snapshot(self) -> set[str]:
        if not self.workspace.exists():
            return set()
        return {str(f) for f in self.workspace.rglob("*") if f.is_file()}

    def _sync_to_shared(self, files: list[str]) -> None:
        for file_path in files:
            src = Path(file_path)
            if not src.exists():
                continue
            try:
                rel = src.relative_to(self.workspace)
            except ValueError:
                rel = Path(src.name)
            dest = self.shared_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dest))
            logger.info("Synced %s -> %s", src, dest)
