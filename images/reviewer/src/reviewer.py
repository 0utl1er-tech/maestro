"""Reviewer agent: performs code review using Claude CLI."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from shared.claude_cli import ClaudeCLI

logger = logging.getLogger(__name__)

REVIEW_PROMPT_TEMPLATE = """\
You are a senior code reviewer. Analyze the provided code files and produce a structured review.

Focus on:
1. Correctness: bugs, logic errors, edge cases
2. Security: injection, data exposure, unsafe operations
3. Style: readability, naming, Python conventions (PEP 8)
4. Performance: unnecessary allocations, O(n^2) patterns, blocking calls
5. Testing: coverage gaps, missing edge case tests

Also run static analysis if flake8 and mypy are available:
- flake8 --max-line-length=100 <files>
- mypy --ignore-missing-imports <files>

Review the following files: {files}

Respond with ONLY valid JSON in this exact format:
{{
  "approved": true/false,
  "summary": "brief review summary",
  "issues": [
    {{
      "severity": "critical|major|minor|suggestion",
      "file": "filename",
      "line": 0,
      "description": "what's wrong",
      "suggestion": "how to fix"
    }}
  ],
  "score": 1-10,
  "lint_output": "flake8 output or empty",
  "type_check_output": "mypy output or empty"
}}"""


@dataclass
class ReviewIssue:
    severity: str
    description: str
    file: str = ""
    line: int = 0
    suggestion: str = ""


@dataclass
class ReviewResult:
    approved: bool
    summary: str
    issues: list[ReviewIssue] = field(default_factory=list)
    score: int = 0
    lint_output: str = ""
    type_check_output: str = ""


class Reviewer:
    """Code reviewer using Claude CLI with tool access for static analysis."""

    def __init__(self) -> None:
        self.cli = ClaudeCLI(max_turns=10)

    def review_files(self, file_paths: list[str]) -> ReviewResult:
        files_str = " ".join(file_paths)
        prompt = REVIEW_PROMPT_TEMPLATE.format(files=files_str)

        result = self.cli.run_agent(
            prompt=prompt,
            tools=["Bash", "Read", "Glob", "Grep"],
            max_turns=10,
            timeout=180,
        )

        if not result.success:
            return ReviewResult(
                approved=False,
                summary=f"Review failed: {result.stderr[:200]}",
                score=0,
            )

        text = result.text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1]
        if text.endswith("```"):
            text = text.rsplit("```", 1)[0]
        text = text.strip()

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r'\{[\s\S]*\}', text)
            if match:
                try:
                    data = json.loads(match.group())
                except json.JSONDecodeError:
                    return ReviewResult(approved=False, summary="Could not parse review output", score=0)
            else:
                return ReviewResult(approved=False, summary="Could not parse review output", score=0)

        issues = [
            ReviewIssue(
                severity=i.get("severity", "minor"),
                description=i.get("description", ""),
                file=i.get("file", ""),
                line=i.get("line", 0),
                suggestion=i.get("suggestion", ""),
            )
            for i in data.get("issues", [])
        ]

        return ReviewResult(
            approved=data.get("approved", False),
            summary=data.get("summary", ""),
            issues=issues,
            score=data.get("score", 0),
            lint_output=data.get("lint_output", ""),
            type_check_output=data.get("type_check_output", ""),
        )

    def format_review(self, result: ReviewResult) -> str:
        icon = "\u2705" if result.approved else "\u274c"
        lines = [f"**Review Score: {result.score}/10** {icon}"]
        lines.append(f"Summary: {result.summary}")

        if result.issues:
            lines.append("\n**Issues:**")
            for issue in result.issues:
                sev_icon = {
                    "critical": "\U0001f534",
                    "major": "\U0001f7e0",
                    "minor": "\U0001f7e1",
                    "suggestion": "\U0001f4a1",
                }.get(issue.severity, "\u2753")
                loc = f"{issue.file}:{issue.line}" if issue.file else ""
                lines.append(f"  {sev_icon} [{issue.severity}] {loc} {issue.description}")
                if issue.suggestion:
                    lines.append(f"     -> {issue.suggestion}")

        if result.lint_output:
            lines.append(f"\n**Lint:** {len(result.lint_output.splitlines())} issue(s)")
        if result.type_check_output:
            last_line = result.type_check_output.splitlines()[-1] if result.type_check_output.strip() else "OK"
            lines.append(f"**Types:** {last_line}")

        return "\n".join(lines)
