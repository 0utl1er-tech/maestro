#!/usr/bin/env python3
"""Integration test: verifies the full message flow through Redis.

Requires: Redis running on localhost:6379 (use `docker run -d -p 6379:6379 redis:7-alpine`)
No Claude API key needed - this tests the infrastructure layer.
"""

import json
import sys
import threading
import time

# Add shared lib to path
sys.path.insert(0, "/Users/bitcat/.claude-worktrees/maestro/amazing-hopper/images/base")

from shared.models import (
    EventMessage,
    EventType,
    ResultMessage,
    TaskContext,
    TaskMessage,
    TaskOutput,
    TaskStatus,
    TaskType,
    WorkerStatus,
)
from shared.redis_client import RedisClient


class Colors:
    GREEN = "\033[92m"
    RED = "\033[91m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


def log(icon: str, msg: str) -> None:
    print(f"  {icon} {msg}")


def header(msg: str) -> None:
    print(f"\n{Colors.BOLD}{Colors.BLUE}{'='*60}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.BLUE}  {msg}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.BLUE}{'='*60}{Colors.RESET}")


def ok(msg: str) -> None:
    log(f"{Colors.GREEN}✓{Colors.RESET}", msg)


def fail(msg: str) -> None:
    log(f"{Colors.RED}✗{Colors.RESET}", msg)


def info(msg: str) -> None:
    log(f"{Colors.CYAN}→{Colors.RESET}", msg)


def warn(msg: str) -> None:
    log(f"{Colors.YELLOW}⚠{Colors.RESET}", msg)


passed = 0
failed = 0


def check(condition: bool, msg: str) -> None:
    global passed, failed
    if condition:
        ok(msg)
        passed += 1
    else:
        fail(msg)
        failed += 1


def test_redis_connection(redis: RedisClient) -> None:
    header("Test 1: Redis Connection")
    check(redis.ping(), "Redis is reachable")


def test_task_message_serialization() -> None:
    header("Test 2: Message Serialization")

    task = TaskMessage(
        content="Implement FizzBuzz in Python",
        task_type=TaskType.CODE,
        priority=1,
        context=TaskContext(
            related_files=["/shared/code/utils.py"],
            requirements=["Use pytest for testing"],
        ),
        assigned_by="manager",
        assigned_to="coder-1",
    )

    json_str = task.to_json()
    parsed = json.loads(json_str)
    check(parsed["content"] == "Implement FizzBuzz in Python", "TaskMessage → JSON: content preserved")
    check(parsed["task_type"] == "code", "TaskMessage → JSON: task_type serialized as string")
    check(parsed["context"]["related_files"] == ["/shared/code/utils.py"], "TaskMessage → JSON: context preserved")

    restored = TaskMessage.from_json(json_str)
    check(restored.content == task.content, "JSON → TaskMessage: round-trip content")
    check(restored.task_type == TaskType.CODE, "JSON → TaskMessage: round-trip task_type as enum")
    check(restored.context.requirements == ["Use pytest for testing"], "JSON → TaskMessage: round-trip context")

    result = ResultMessage(
        task_id=task.task_id,
        worker_id="coder-1",
        status=TaskStatus.COMPLETED,
        output=TaskOutput(
            files_created=["/shared/code/fizzbuzz.py"],
            summary="FizzBuzz implemented, tests pass",
        ),
    )
    result_json = result.to_json()
    restored_result = ResultMessage.from_json(result_json)
    check(restored_result.status == TaskStatus.COMPLETED, "ResultMessage round-trip: status")
    check(restored_result.output.files_created == ["/shared/code/fizzbuzz.py"], "ResultMessage round-trip: output")

    event = EventMessage(
        event_type=EventType.TASK_COMPLETED,
        message="FizzBuzz done",
        task_id=task.task_id,
        worker_id="coder-1",
    )
    event_json = event.to_json()
    restored_event = EventMessage.from_json(event_json)
    check(restored_event.event_type == EventType.TASK_COMPLETED, "EventMessage round-trip: event_type")


def test_task_queue(redis: RedisClient) -> None:
    header("Test 3: Task Queue (push/pop)")

    # Clean up first
    redis.clear_worker_queue("test-worker")

    task1 = TaskMessage(content="Task Alpha", task_type=TaskType.CODE, assigned_to="test-worker")
    task2 = TaskMessage(content="Task Beta", task_type=TaskType.TEST, assigned_to="test-worker")

    redis.push_task("test-worker", task1)
    redis.push_task("test-worker", task2)

    check(redis.task_queue_length("test-worker") == 2, "Queue length is 2 after pushing 2 tasks")

    peeked = redis.peek_tasks("test-worker")
    check(len(peeked) == 2, "Peek returns 2 tasks without consuming")
    check(peeked[0].content == "Task Alpha", "Peek order: FIFO (Alpha first)")

    popped = redis.pop_task("test-worker", timeout=1)
    check(popped is not None, "Pop returns a task")
    check(popped.content == "Task Alpha", "Pop returns first task (FIFO)")
    check(redis.task_queue_length("test-worker") == 1, "Queue length is 1 after popping")

    popped2 = redis.pop_task("test-worker", timeout=1)
    check(popped2.content == "Task Beta", "Second pop returns Beta")
    check(redis.task_queue_length("test-worker") == 0, "Queue empty after popping all")

    popped_empty = redis.pop_task("test-worker", timeout=1)
    check(popped_empty is None, "Pop on empty queue returns None")


def test_result_store(redis: RedisClient) -> None:
    header("Test 4: Result Store")

    result = ResultMessage(
        task_id="test-result-001",
        worker_id="coder-1",
        status=TaskStatus.COMPLETED,
        output=TaskOutput(
            files_created=["/shared/code/hello.py"],
            summary="Hello world created",
        ),
    )

    redis.push_result("test-result-001", result)
    fetched = redis.get_result("test-result-001")
    check(fetched is not None, "Result stored and retrieved")
    check(fetched.status == TaskStatus.COMPLETED, "Result status preserved")
    check(fetched.output.summary == "Hello world created", "Result output preserved")

    missing = redis.get_result("nonexistent-task-xyz")
    check(missing is None, "Missing result returns None")


def test_pubsub_events(redis: RedisClient) -> None:
    header("Test 5: Pub/Sub Events")

    received_events: list[EventMessage] = []
    ready_event = threading.Event()

    def listener() -> None:
        pubsub = redis.conn.pubsub()
        pubsub.subscribe(RedisClient.EVENT_CHANNEL)
        ready_event.set()
        for message in pubsub.listen():
            if message["type"] != "message":
                continue
            event = EventMessage.from_json(message["data"])
            received_events.append(event)
            if len(received_events) >= 2:
                break

    t = threading.Thread(target=listener, daemon=True)
    t.start()
    ready_event.wait(timeout=3)
    time.sleep(0.3)  # Let subscription stabilize

    redis.publish_event(EventMessage(
        event_type=EventType.TASK_STARTED,
        message="Coding started",
        task_id="pub-001",
        worker_id="coder-1",
    ))
    redis.publish_event(EventMessage(
        event_type=EventType.TASK_COMPLETED,
        message="Coding done",
        task_id="pub-001",
        worker_id="coder-1",
    ))

    t.join(timeout=5)
    check(len(received_events) >= 2, f"Received {len(received_events)} events via pub/sub")
    if received_events:
        check(received_events[0].event_type == EventType.TASK_STARTED, "First event is TASK_STARTED")
        check(received_events[0].worker_id == "coder-1", "Event has correct worker_id")
    if len(received_events) >= 2:
        check(received_events[1].event_type == EventType.TASK_COMPLETED, "Second event is TASK_COMPLETED")


def test_worker_heartbeat(redis: RedisClient) -> None:
    header("Test 6: Worker Heartbeat / Status")

    ws = WorkerStatus(worker_id="coder-1", status="busy", current_task="task-007")
    redis.update_status(ws)

    fetched = redis.get_worker_status("coder-1")
    check(fetched is not None, "Worker status stored")
    check(fetched.status == "busy", "Worker status: busy")
    check(fetched.current_task == "task-007", "Worker current task preserved")

    ws2 = WorkerStatus(worker_id="coder-2", status="idle")
    redis.update_status(ws2)

    all_workers = redis.get_all_workers()
    worker_ids = {w.worker_id for w in all_workers}
    check("coder-1" in worker_ids, "coder-1 in worker list")
    check("coder-2" in worker_ids, "coder-2 in worker list")


def test_pause_resume(redis: RedisClient) -> None:
    header("Test 7: System Pause/Resume")

    redis.set_paused(False)
    check(not redis.is_paused(), "System is not paused initially")

    redis.set_paused(True)
    check(redis.is_paused(), "System is paused after set_paused(True)")

    redis.set_paused(False)
    check(not redis.is_paused(), "System resumed after set_paused(False)")


def test_full_flow_simulation(redis: RedisClient) -> None:
    header("Test 8: Full Flow Simulation (Manager → Worker → Result)")
    info("Simulating: Human submits task → Manager decomposes → Workers execute → Results collected")

    redis.clear_worker_queue("coder-1")
    redis.clear_worker_queue("coder-2")
    redis.clear_worker_queue("reviewer")

    # Step 1: Manager creates and assigns subtasks
    info("Step 1: Manager assigns subtasks to workers")
    subtask_a = TaskMessage(
        content="Implement authentication logic",
        task_type=TaskType.CODE,
        parent_task_id="main-task-001",
        assigned_to="coder-1",
        context=TaskContext(requirements=["Use bcrypt for password hashing"]),
    )
    subtask_b = TaskMessage(
        content="Create database schema for users",
        task_type=TaskType.CODE,
        parent_task_id="main-task-001",
        assigned_to="coder-2",
    )

    redis.push_task("coder-1", subtask_a)
    redis.push_task("coder-2", subtask_b)

    check(redis.task_queue_length("coder-1") == 1, "coder-1 has 1 task queued")
    check(redis.task_queue_length("coder-2") == 1, "coder-2 has 1 task queued")

    # Step 2: Workers pop tasks
    info("Step 2: Workers pick up tasks")
    popped_a = redis.pop_task("coder-1", timeout=1)
    popped_b = redis.pop_task("coder-2", timeout=1)

    check(popped_a.content == "Implement authentication logic", "coder-1 received auth task")
    check(popped_b.content == "Create database schema for users", "coder-2 received DB task")

    # Step 3: Workers report results
    info("Step 3: Workers push results")
    result_a = ResultMessage(
        task_id=subtask_a.task_id,
        worker_id="coder-1",
        status=TaskStatus.COMPLETED,
        output=TaskOutput(
            files_created=["/shared/code/auth/authenticator.py", "/shared/code/auth/test_auth.py"],
            summary="Auth logic implemented with bcrypt. 5/5 tests pass.",
        ),
    )
    result_b = ResultMessage(
        task_id=subtask_b.task_id,
        worker_id="coder-2",
        status=TaskStatus.COMPLETED,
        output=TaskOutput(
            files_created=["/shared/code/db/schema.py", "/shared/code/db/migrations/001.sql"],
            summary="User schema created with migrations.",
        ),
    )

    redis.push_result(subtask_a.task_id, result_a)
    redis.push_result(subtask_b.task_id, result_b)

    # Step 4: Manager collects results
    info("Step 4: Manager retrieves results")
    fetched_a = redis.get_result(subtask_a.task_id)
    fetched_b = redis.get_result(subtask_b.task_id)

    check(fetched_a.status == TaskStatus.COMPLETED, "Result A: completed")
    check(len(fetched_a.output.files_created) == 2, "Result A: 2 files created")
    check(fetched_b.status == TaskStatus.COMPLETED, "Result B: completed")

    # Step 5: Manager sends review task
    info("Step 5: Manager requests review")
    all_files = fetched_a.output.files_created + fetched_b.output.files_created
    review_task = TaskMessage(
        content=f"Review: {', '.join(all_files)}",
        task_type=TaskType.REVIEW,
        parent_task_id="main-task-001",
        assigned_to="reviewer",
        context=TaskContext(related_files=all_files),
    )
    redis.push_task("reviewer", review_task)
    popped_review = redis.pop_task("reviewer", timeout=1)
    check(popped_review is not None, "Reviewer received review task")
    check(len(popped_review.context.related_files) == 4, "Review task has all 4 files")

    # Step 6: Reviewer returns result
    info("Step 6: Reviewer submits review result")
    review_result = ResultMessage(
        task_id=review_task.task_id,
        worker_id="reviewer",
        status=TaskStatus.COMPLETED,
        output=TaskOutput(
            summary="Score: 8/10. Minor: add docstrings. No critical issues.",
            details={"approved": True, "score": 8},
        ),
    )
    redis.push_result(review_task.task_id, review_result)
    fetched_review = redis.get_result(review_task.task_id)
    check(fetched_review.output.details["approved"] is True, "Review approved")
    check(fetched_review.output.details["score"] == 8, "Review score: 8/10")

    ok(f"{Colors.BOLD}Full flow simulation complete!{Colors.RESET}")


def main() -> None:
    header("Maestro Integration Test")
    info("Testing multi-agent infrastructure (Redis messaging layer)")
    info("No Claude API key required\n")

    redis = RedisClient(host="localhost", port=6379)

    info("Connecting to Redis...")
    try:
        redis.wait_for_connection(max_retries=5, base_delay=1.0)
    except ConnectionError:
        fail("Cannot connect to Redis on localhost:6379")
        print(f"\n  {Colors.YELLOW}Start Redis with:{Colors.RESET}")
        print(f"    docker run -d --name maestro-redis -p 6379:6379 redis:7-alpine\n")
        sys.exit(1)

    test_redis_connection(redis)
    test_task_message_serialization()
    test_task_queue(redis)
    test_result_store(redis)
    test_pubsub_events(redis)
    test_worker_heartbeat(redis)
    test_pause_resume(redis)
    test_full_flow_simulation(redis)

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
