"""Documentation generator using Claude CLI."""

from __future__ import annotations

import logging
from pathlib import Path

from shared.claude_cli import ClaudeCLI

logger = logging.getLogger(__name__)

SHARED_DOCS_DIR = "/shared/docs"


class DocGenerator:
    """Generates documentation from code using Claude CLI agent mode."""

    def __init__(self) -> None:
        self.cli = ClaudeCLI(max_turns=10)
        self.docs_dir = Path(SHARED_DOCS_DIR)
        self.docs_dir.mkdir(parents=True, exist_ok=True)

    def generate_readme(self, file_paths: list[str], project_description: str = "") -> str:
        files_str = " ".join(file_paths)
        desc = f"\nProject description: {project_description}" if project_description else ""

        prompt = (
            f"Read the following source files and generate a comprehensive README.md.{desc}\n\n"
            f"Source files: {files_str}\n\n"
            f"Write the README.md to {self.docs_dir}/README.md"
        )

        result = self.cli.run_agent(
            prompt=prompt,
            tools=["Bash", "Read", "Write", "Glob"],
            timeout=180,
        )

        output_path = self.docs_dir / "README.md"
        if output_path.exists():
            logger.info("Generated README.md at %s", output_path)
            return str(output_path)

        if result.success and result.text:
            output_path.write_text(result.text, encoding="utf-8")
            logger.info("Generated README.md from text output at %s", output_path)

        return str(output_path)

    def generate_api_docs(self, file_paths: list[str]) -> str:
        files_str = " ".join(file_paths)

        prompt = (
            f"Read the following source files and generate API documentation in Markdown.\n"
            f"Include endpoints, request/response formats, and examples.\n\n"
            f"Source files: {files_str}\n\n"
            f"Write the documentation to {self.docs_dir}/API.md"
        )

        result = self.cli.run_agent(
            prompt=prompt,
            tools=["Bash", "Read", "Write", "Glob"],
            timeout=180,
        )

        output_path = self.docs_dir / "API.md"
        if output_path.exists():
            logger.info("Generated API.md at %s", output_path)
            return str(output_path)

        if result.success and result.text:
            output_path.write_text(result.text, encoding="utf-8")

        return str(output_path)

    def generate_module_docs(self, file_paths: list[str]) -> list[str]:
        generated = []

        for file_path in file_paths:
            module_name = Path(file_path).stem
            output_path = self.docs_dir / f"{module_name}.md"

            prompt = (
                f"Read {file_path} and generate module documentation in Markdown.\n"
                f"Include function/class descriptions, parameters, return types, and usage examples.\n\n"
                f"Write the documentation to {output_path}"
            )

            result = self.cli.run_agent(
                prompt=prompt,
                tools=["Bash", "Read", "Write"],
                max_turns=5,
                timeout=120,
            )

            if output_path.exists():
                generated.append(str(output_path))
                logger.info("Generated docs for %s at %s", file_path, output_path)
            elif result.success and result.text:
                output_path.write_text(result.text, encoding="utf-8")
                generated.append(str(output_path))

        return generated
