#!/usr/bin/env python3
"""Agent execution test: verifies Claude CLI actually runs tasks end-to-end.

Requires:
- Redis running on localhost:6379
- Claude CLI installed and authenticated
"""

import json
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "images", "base"))

from shared.claude_cli import ClaudeCLI
from shared.models import (
    EventMessage,
    EventType,
    ResultMessage,
    TaskContext,
    TaskMessage,
    TaskOutput,
    TaskStatus,
    TaskType,
)
from shared.redis_client import RedisClient


class Colors:
    GREEN = "\033[92m"
    RED = "\033[91m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RESET = "\033[0m"


def header(msg: str) -> None:
    print(f"\n{Colors.BOLD}{Colors.BLUE}{'='*60}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.BLUE}  {msg}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.BLUE}{'='*60}{Colors.RESET}")


def ok(msg: str) -> None:
    print(f"  {Colors.GREEN}✓{Colors.RESET} {msg}")


def fail(msg: str) -> None:
    print(f"  {Colors.RED}✗{Colors.RESET} {msg}")


def info(msg: str) -> None:
    print(f"  {Colors.CYAN}→{Colors.RESET} {msg}")


def dim(msg: str) -> None:
    print(f"    {Colors.DIM}{msg}{Colors.RESET}")


passed = 0
failed = 0


def check(condition: bool, msg: str) -> bool:
    global passed, failed
    if condition:
        ok(msg)
        passed += 1
    else:
        fail(msg)
        failed += 1
    return condition


# ----------------------------------------------------------------
# Test 1: Claude CLI basic execution
# ----------------------------------------------------------------
def test_claude_cli_basic() -> None:
    header("Test 1: Claude CLI Basic Execution")
    cli = ClaudeCLI(max_turns=1)

    info("Running: claude -p 'Reply with exactly: PONG'")
    result = cli.run_text("Reply with exactly the word PONG and nothing else", timeout=30)

    dim(f"Output: {result[:100]}")
    check("PONG" in result.upper(), "Claude CLI responds correctly")


# ----------------------------------------------------------------
# Test 2: Claude CLI JSON output
# ----------------------------------------------------------------
def test_claude_cli_json() -> None:
    header("Test 2: Claude CLI JSON Output")
    cli = ClaudeCLI(max_turns=1)

    result = cli.run(
        prompt='Reply with exactly: {"status":"ok","value":42}',
        output_format="json",
        max_turns=1,
        timeout=30,
    )

    dim(f"Success: {result.success}")
    dim(f"Parsed type: {type(result.parsed)}")
    check(result.success, "Claude CLI returns successfully")
    check(result.parsed is not None, "JSON output parsed")


# ----------------------------------------------------------------
# Test 3: Claude CLI agent mode (file creation)
# ----------------------------------------------------------------
def test_claude_cli_agent() -> None:
    header("Test 3: Claude CLI Agent Mode (File Creation)")

    with tempfile.TemporaryDirectory(prefix="maestro_test_") as tmpdir:
        cli = ClaudeCLI(workdir=tmpdir, max_turns=5)

        info(f"Workspace: {tmpdir}")
        info("Asking Claude to create a Python file...")

        result = cli.run_agent(
            prompt=(
                f"Create a file called hello.py in {tmpdir} that contains a function "
                f"greet(name) which returns 'Hello, <name>!'. "
                f"Then create test_hello.py with a test for it."
            ),
            workdir=tmpdir,
            tools=["Bash", "Write", "Read"],
            max_turns=5,
            timeout=60,
        )

        dim(f"Success: {result.success}")
        dim(f"Return code: {result.return_code}")

        hello_exists = os.path.exists(os.path.join(tmpdir, "hello.py"))
        test_exists = os.path.exists(os.path.join(tmpdir, "test_hello.py"))

        check(result.success, "Claude CLI agent execution succeeded")
        check(hello_exists, "hello.py was created")
        check(test_exists, "test_hello.py was created")

        if hello_exists:
            content = open(os.path.join(tmpdir, "hello.py")).read()
            dim(f"hello.py content:\n{content[:200]}")
            check("def greet" in content, "hello.py contains greet function")


# ----------------------------------------------------------------
# Test 4: Manager decomposition via Claude CLI
# ----------------------------------------------------------------
def test_manager_decomposition() -> None:
    header("Test 4: Manager Task Decomposition via Claude CLI")
    cli = ClaudeCLI(max_turns=1)

    prompt = """\
You are the Manager agent in a multi-agent development system.

Available workers:
- coder-1, coder-2: Write code, run tests, debug.
- reviewer: Review code quality.
- docs: Generate documentation.

Decompose the following task into sub-tasks.
Respond with ONLY valid JSON:
{"subtasks": [{"type": "code|review|docs", "content": "description", "assigned_to": "worker-id", "priority": 1}], "summary": "plan"}

Task: Create a FizzBuzz implementation in Python with tests"""

    info("Asking Claude to decompose a task...")
    result = cli.run_text(prompt, timeout=30)

    dim(f"Output: {result[:300]}")

    # Try to parse
    text = result.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1]
    if text.endswith("```"):
        text = text.rsplit("```", 1)[0]
    text = text.strip()

    try:
        data = json.loads(text)
        has_subtasks = "subtasks" in data and len(data["subtasks"]) > 0
        check(has_subtasks, f"Decomposed into {len(data.get('subtasks', []))} subtasks")
        if has_subtasks:
            for st in data["subtasks"]:
                dim(f"  - [{st.get('type')}] {st.get('assigned_to')}: {st.get('content', '')[:60]}")
    except json.JSONDecodeError:
        check(False, "Failed to parse decomposition JSON")


# ----------------------------------------------------------------
# Test 5: Full flow with Redis + Claude CLI
# ----------------------------------------------------------------
def test_full_flow_with_cli(redis: RedisClient) -> None:
    header("Test 5: Full Flow (Redis + Claude CLI)")

    redis.clear_worker_queue("coder-1")

    info("Step 1: Push a coding task to coder-1 queue")
    task = TaskMessage(
        content="Create a Python function that calculates fibonacci numbers",
        task_type=TaskType.CODE,
        assigned_to="coder-1",
        context=TaskContext(requirements=["Include type hints", "Handle edge cases"]),
    )
    redis.push_task("coder-1", task)
    check(redis.task_queue_length("coder-1") == 1, "Task queued for coder-1")

    info("Step 2: Pop task (simulating worker)")
    popped = redis.pop_task("coder-1", timeout=1)
    check(popped is not None, "Task popped successfully")
    check(popped.content == task.content, "Task content matches")

    info("Step 3: Execute task with Claude CLI")
    with tempfile.TemporaryDirectory(prefix="maestro_fib_") as tmpdir:
        cli = ClaudeCLI(workdir=tmpdir, max_turns=5)

        agent_result = cli.run_agent(
            prompt=(
                f"Create a file fibonacci.py in {tmpdir} with a function fibonacci(n) "
                f"that returns the nth fibonacci number. Include type hints. Handle n < 0."
            ),
            workdir=tmpdir,
            tools=["Write", "Read", "Bash"],
            max_turns=5,
            timeout=60,
        )

        check(agent_result.success, "Claude CLI agent executed task")

        fib_exists = os.path.exists(os.path.join(tmpdir, "fibonacci.py"))
        check(fib_exists, "fibonacci.py created by Claude CLI")

        if fib_exists:
            content = open(os.path.join(tmpdir, "fibonacci.py")).read()
            dim(f"fibonacci.py:\n{content[:300]}")

        info("Step 4: Push result back to Redis")
        result = ResultMessage(
            task_id=task.task_id,
            worker_id="coder-1",
            status=TaskStatus.COMPLETED if agent_result.success else TaskStatus.FAILED,
            output=TaskOutput(
                files_created=["fibonacci.py"] if fib_exists else [],
                summary="Fibonacci function implemented" if agent_result.success else "Failed",
            ),
        )
        redis.push_result(task.task_id, result)

        fetched = redis.get_result(task.task_id)
        check(fetched is not None, "Result stored in Redis")
        check(fetched.status == TaskStatus.COMPLETED, "Result status: COMPLETED")

    info("Step 5: Publish completion event")
    redis.publish_event(EventMessage(
        event_type=EventType.TASK_COMPLETED,
        message="Fibonacci implementation complete",
        task_id=task.task_id,
        worker_id="coder-1",
    ))
    ok("Event published")

    ok(f"{Colors.BOLD}Full flow with Claude CLI complete!{Colors.RESET}")


def main() -> None:
    header("Maestro Agent Execution Test")
    info("Testing actual Claude CLI agent execution")
    info("Requires: Redis + Claude CLI authenticated\n")

    # Test 1-2: Claude CLI only (no Redis)
    test_claude_cli_basic()
    test_claude_cli_json()
    test_claude_cli_agent()
    test_manager_decomposition()

    # Test 5: Full flow with Redis
    info("\nConnecting to Redis for full flow test...")
    redis = RedisClient(host="localhost", port=6379)
    try:
        redis.wait_for_connection(max_retries=3, base_delay=1.0)
        test_full_flow_with_cli(redis)
    except ConnectionError:
        print(f"\n  {Colors.YELLOW}Redis not available - skipping full flow test{Colors.RESET}")
        print(f"  Start with: docker run -d --name maestro-redis -p 6379:6379 redis:7-alpine\n")

    header("Results")
    print(f"\n  {Colors.GREEN}Passed: {passed}{Colors.RESET}")
    print(f"  {Colors.RED}Failed: {failed}{Colors.RESET}")
    print()

    if failed > 0:
        fail(f"{failed} test(s) failed!")
        sys.exit(1)
    else:
        ok(f"{Colors.BOLD}All {passed} tests passed!{Colors.RESET}")


if __name__ == "__main__":
    main()
