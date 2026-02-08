"""Claude CLI wrapper for the Manager agent."""

from __future__ import annotations

import json
import logging

from shared.claude_cli import ClaudeCLI

logger = logging.getLogger(__name__)

DECOMPOSE_PROMPT_TEMPLATE = """\
You are the Manager agent in a multi-agent development system.

Available workers:
- coder-1, coder-2: Write code, run tests, debug. Full Claude CLI agent with Bash/file access.
- reviewer: Review code quality, suggest improvements.
- docs: Generate documentation, READMEs, API specs.

Decompose the following task into sub-tasks for the worker agents.
Each sub-task should be a JSON object with these fields:
  - type: one of "code", "review", "docs", "test", "fix"
  - content: description of what to do
  - assigned_to: worker id (e.g. "coder-1", "coder-2", "reviewer", "docs")
  - dependencies: list of sub-task indices (0-based) that must complete first
  - priority: 1 (highest) to 5 (lowest)
  - related_files: list of file paths (optional)
  - requirements: list of additional requirements (optional)

Respond with ONLY valid JSON in this exact format, nothing else:
{{"subtasks": [...], "summary": "brief plan description"}}

Task: {task}
{context}"""

EVALUATE_PROMPT_TEMPLATE = """\
Evaluate the following task result and decide the next action.

Original task: {task}

Result: {result}

Respond with ONLY valid JSON in this exact format, nothing else:
{{"approved": true/false, "feedback": "your feedback", "next_action": "accept|request_fix|request_review|request_docs|escalate", "fix_instructions": "instructions if requesting fix"}}"""


class ClaudeClient:
    """Claude CLI client for the Manager agent (no tools needed, pure reasoning)."""

    def __init__(self) -> None:
        self.cli = ClaudeCLI(max_turns=1)

    def decompose_task(self, task_description: str, context: str = "") -> dict:
        """Ask Claude to decompose a task into sub-tasks."""
        context_section = f"\nContext:\n{context}" if context else ""
        prompt = DECOMPOSE_PROMPT_TEMPLATE.format(
            task=task_description,
            context=context_section,
        )

        result = self.cli.run_text(prompt, timeout=120)

        try:
            # Strip markdown code fences if present
            text = result.strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[1]
            if text.endswith("```"):
                text = text.rsplit("```", 1)[0]
            text = text.strip()

            parsed = json.loads(text)
            if "subtasks" in parsed:
                return parsed
        except (json.JSONDecodeError, KeyError):
            logger.error("Failed to parse decomposition: %s", result[:200])

        return {"subtasks": [], "summary": "Failed to decompose task"}

    def evaluate_result(self, task_description: str, result_summary: str) -> dict:
        """Ask Claude to evaluate a worker's result."""
        prompt = EVALUATE_PROMPT_TEMPLATE.format(
            task=task_description,
            result=result_summary,
        )

        result = self.cli.run_text(prompt, timeout=60)

        try:
            text = result.strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[1]
            if text.endswith("```"):
                text = text.rsplit("```", 1)[0]
            text = text.strip()

            parsed = json.loads(text)
            if "next_action" in parsed:
                return parsed
        except (json.JSONDecodeError, KeyError):
            logger.error("Failed to parse evaluation: %s", result[:200])

        return {"approved": False, "feedback": "Could not evaluate", "next_action": "escalate"}

    def summarize_project(self, tasks_and_results: list[dict]) -> str:
        """Generate a project summary from completed tasks."""
        items = "\n".join(
            f"- Task: {item.get('task', 'N/A')}\n  Result: {item.get('result', 'N/A')}"
            for item in tasks_and_results
        )
        prompt = (
            "Summarize the following completed project tasks and their results "
            "into a concise project completion report.\n\n"
            f"{items}"
        )

        return self.cli.run_text(prompt, timeout=120)
