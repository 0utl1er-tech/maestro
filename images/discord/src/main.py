"""Discord bot entry point: handles mention-based commands and event notifications."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path

import discord

from shared.claude_cli import ClaudeCLI
from shared.models import EventMessage, EventType, TaskContext, TaskMessage, TaskType
from shared.redis_client import RedisClient

from .notifier import DiscordNotifier

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [discord] %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# ── System prompt ───────────────────────────────────────────────
_SYSTEM_PROMPT = """\
あなたはDiscord上で動くAI開発チームのマネージャーbot「Maestro」です。
複数のAIエージェント（coder, reviewer, docsなど）を束ねて、ユーザーからの開発タスクを処理します。

応答のルール:
- 日本語で、同僚に話すようなカジュアルなトーンで書く
- 簡潔に。Discordなので長文は避ける（最大でも5-6行程度）
- 絵文字は控えめに。使っても1-2個まで
- 内部ID、JSON、システムログのような機械的な情報は出さない
- ユーザーの指示をそのままオウム返ししない
- 自然な言い回しで、状況に応じた返答をする
- 必要なら次に何をすべきか提案する
"""

# ── Intent classification prompt ────────────────────────────────
_CLASSIFY_PROMPT = """\
You are a router for a multi-agent development system Discord bot.
Classify the user's message into one of these categories:

- "task": A request to build, create, implement, fix, or generate something new.
  The user wants actual development work done (writing code, creating files, etc.)
  Examples: "REST APIを作って", "FizzBuzzを実装して", "バグを修正して"

- "conversation": A question, follow-up, or request that can be answered by
  looking at existing files, running a command, or explaining something.
  Does NOT require new development work.
  Examples: "さっき作ったファイルの内容を見せて", "実行結果を教えて",
  "このコードどうなってる？", "何が動いてる？", casual chat, greetings

- "command:<name>": A system command. Only use these exact names:
  "command:status", "command:workers", "command:cancel",
  "command:pause", "command:resume", "command:review", "command:help"

Respond with ONLY the classification (e.g. "task" or "conversation" or "command:status").
No explanation.

User message: {message}
"""

WORKSPACE_DIR = os.environ.get("WORKSPACE_DIR", "/tmp/maestro-workspace")
SHARED_DIR = os.environ.get("SHARED_DIR", "/tmp/maestro-shared")


class PendingTask:
    """Tracks a submitted task and where to reply."""

    __slots__ = ("task_id", "channel_id", "message_id", "instruction")

    def __init__(
        self, task_id: str, channel_id: int, message_id: int, instruction: str
    ) -> None:
        self.task_id = task_id
        self.channel_id = channel_id
        self.message_id = message_id
        self.instruction = instruction


class MaestroBot(discord.Client):
    """Discord bot for the multi-agent system."""

    SUBCOMMANDS = {"status", "workers", "cancel", "pause", "resume", "review", "help"}

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)

        self.redis = RedisClient()
        self.guild_id = int(os.environ.get("DISCORD_GUILD_ID", "0"))
        self.notifier: DiscordNotifier | None = None
        self.cli = ClaudeCLI(max_turns=1)
        self.agent_cli = ClaudeCLI(max_turns=5)

        self._pending_tasks: dict[str, PendingTask] = {}

    async def setup_hook(self) -> None:
        self.redis.wait_for_connection()

    async def on_ready(self) -> None:
        logger.info("Bot logged in as %s (ID: %s)", self.user, self.user.id)
        self.notifier = DiscordNotifier(self, self.guild_id)
        await self.notifier.ensure_channels()

        loop = asyncio.get_event_loop()
        threading.Thread(
            target=self._redis_listener, args=(loop,), daemon=True
        ).start()
        logger.info("Discord bot ready. Mention me to interact!")

    # ── Helpers ─────────────────────────────────────────────────

    async def _humanize(self, situation: str, fallback: str) -> str:
        """Ask Claude CLI to generate a natural response given the situation."""
        prompt = f"{_SYSTEM_PROMPT}\n\n現在の状況:\n{situation}\n\n上記を踏まえてDiscordに投稿する応答を書いてください。"
        try:
            result = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self.cli.run_text(prompt, timeout=30),
            )
            if result.startswith("[ERROR]") or not result.strip():
                return fallback
            if len(result) > 2000:
                result = result[:1997] + "..."
            return result
        except Exception:
            logger.exception("Humanize failed")
            return fallback

    # ── File upload helpers ───────────────────────────────────

    # Discord free tier limit: 25 MB
    MAX_FILE_SIZE = 25 * 1024 * 1024

    # Extensions that are safe/useful to upload
    _UPLOADABLE_EXTENSIONS = {
        # Code
        ".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".java", ".c", ".cpp",
        ".h", ".hpp", ".rb", ".php", ".swift", ".kt", ".scala", ".sh", ".bash",
        ".zsh", ".ps1", ".bat", ".cmd",
        # Config
        ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env", ".conf",
        # Docs
        ".md", ".txt", ".rst", ".html", ".css", ".xml", ".csv",
        # Data
        ".sql", ".graphql", ".proto",
        # Build
        ".dockerfile", ".makefile", ".cmake",
        # Other
        ".log", ".diff", ".patch",
    }

    def _extract_file_paths(self, text: str) -> list[str]:
        """Extract plausible file paths from text (agent response or event details)."""
        paths: list[str] = []
        # Match absolute paths
        for m in re.finditer(r"(?:^|\s|`|'|\")((?:/[\w.\-]+)+)", text):
            paths.append(m.group(1))
        # Match relative paths that look like files (contain a dot extension)
        for m in re.finditer(r"(?:^|\s|`|'|\")((?:[\w.\-]+/)*[\w.\-]+\.\w+)", text):
            paths.append(m.group(1))
        return list(dict.fromkeys(paths))  # deduplicate, preserve order

    def _collect_uploadable_files(
        self, file_paths: list[str], max_files: int = 10
    ) -> list[discord.File]:
        """Resolve file paths to discord.File objects, respecting size limits."""
        files: list[discord.File] = []
        total_size = 0

        for fp in file_paths:
            if len(files) >= max_files:
                break

            # Resolve the path — could be absolute or relative to workspace
            p = Path(fp)
            if not p.is_absolute():
                # Try workspace first, then shared
                candidates = [
                    Path(WORKSPACE_DIR) / fp,
                    Path(SHARED_DIR) / fp,
                    Path(SHARED_DIR) / "code" / fp,
                ]
                p = next((c for c in candidates if c.is_file()), None)
                if p is None:
                    continue
            else:
                p = Path(fp)

            if not p.is_file():
                continue

            # Security: only allow files under workspace or shared dirs
            resolved = str(p.resolve())
            workspace_resolved = str(Path(WORKSPACE_DIR).resolve())
            shared_resolved = str(Path(SHARED_DIR).resolve())
            if not (resolved.startswith(workspace_resolved) or resolved.startswith(shared_resolved)):
                logger.warning("Skipping file outside allowed dirs: %s", resolved)
                continue

            # Check extension — allow files without extension (like Makefile, Dockerfile)
            suffix = p.suffix.lower()
            name_lower = p.name.lower()
            if suffix and suffix not in self._UPLOADABLE_EXTENSIONS:
                # Still allow common files without standard extensions
                if name_lower not in {"makefile", "dockerfile", "cmakelists.txt", "rakefile", "gemfile"}:
                    continue

            # Check size
            size = p.stat().st_size
            if size > self.MAX_FILE_SIZE:
                logger.info("Skipping file too large for Discord: %s (%d bytes)", p, size)
                continue
            if size == 0:
                continue

            # Check total size (Discord has a combined limit too)
            total_size += size
            if total_size > self.MAX_FILE_SIZE:
                break

            files.append(discord.File(str(p), filename=p.name))
            logger.info("Prepared file for upload: %s (%d bytes)", p.name, size)

        return files

    def _scan_workspace_artifacts(self, details_text: str) -> list[str]:
        """Scan for artifact files mentioned in task result details."""
        paths = self._extract_file_paths(details_text)

        # Also try to find recently modified files in workspace
        # (within last 5 minutes — likely created by the task)
        cutoff = time.time() - 300
        for search_dir in [WORKSPACE_DIR, os.path.join(SHARED_DIR, "code")]:
            search_path = Path(search_dir)
            if not search_path.is_dir():
                continue
            try:
                for f in search_path.rglob("*"):
                    if f.is_file() and f.stat().st_mtime > cutoff:
                        fstr = str(f)
                        if fstr not in paths:
                            paths.append(fstr)
            except OSError:
                pass

        return paths

    async def _classify_intent(self, text: str) -> str:
        """Classify user message as task, conversation, or command."""
        prompt = _CLASSIFY_PROMPT.format(message=text[:500])
        try:
            result = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self.cli.run_text(prompt, timeout=15),
            )
            result = result.strip().lower().strip('"').strip("'")
            logger.info("Intent classified: '%s' -> '%s'", text[:50], result)
            # Validate
            if result in ("task", "conversation"):
                return result
            if result.startswith("command:"):
                cmd = result.split(":", 1)[1]
                if cmd in self.SUBCOMMANDS:
                    return result
            # fallback: if it looks like a question or reference, treat as conversation
            return "task"
        except Exception:
            logger.exception("Classification failed, defaulting to task")
            return "task"

    async def _run_conversation(self, message: discord.Message, text: str) -> None:
        """Handle a conversational message by running Claude agent directly."""
        # Check if user is asking to share/show/send a file
        wants_file = any(kw in text for kw in [
            "共有", "アップロード", "送って", "見せて", "ファイル",
            "upload", "share", "send", "attach", "show file",
        ])

        # Build context about what's available
        context = (
            f"{_SYSTEM_PROMPT}\n\n"
            f"ユーザーからのメッセージ: {text}\n\n"
            f"あなたはワークスペースにアクセスできます。\n"
            f"作業ディレクトリ: {WORKSPACE_DIR}\n"
            f"共有コードディレクトリ: {SHARED_DIR}/code\n"
            f"ファイルを読んだり、コマンドを実行したりして、ユーザーの質問に答えてください。\n"
            f"回答はDiscordに投稿されます。2000文字以内で、日本語でカジュアルに答えてください。\n"
            f"コードや実行結果を見せる場合はDiscordのmarkdown（```で囲む）を使ってください。\n"
            f"ファイルを共有・アップロードする場合は、ファイルのフルパス（絶対パス）を回答に含めてください。\n"
            f"例: 「以下のファイルを共有します: /tmp/maestro-workspace/src/main.py」"
        )

        try:
            result = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self.agent_cli.run_agent(
                    prompt=context,
                    workdir=WORKSPACE_DIR,
                    max_turns=5,
                    timeout=120,
                ),
            )

            if result.success:
                reply = result.text
                if not reply.strip():
                    reply = result.stdout[:1900] if result.stdout else "確認したけど特に情報が見つからなかった。もう少し詳しく教えてもらえる？"
            else:
                reply = f"ちょっと確認しようとしたんだけど、うまくいかなかった。\n{result.stderr[:500] if result.stderr else ''}"

            if len(reply) > 2000:
                reply = reply[:1997] + "..."

            # Detect file paths in the agent's response and attach them
            file_paths = self._extract_file_paths(reply)
            attachments = self._collect_uploadable_files(file_paths)

            if attachments:
                await message.reply(reply, files=attachments)
            else:
                await message.reply(reply)

        except Exception:
            logger.exception("Conversation agent failed")
            await message.reply("ごめん、ちょっとエラーが起きちゃった。もう一回試してみて。")

    # ── Redis listener ──────────────────────────────────────────

    def _redis_listener(self, loop: asyncio.AbstractEventLoop) -> None:
        def callback(event: EventMessage) -> None:
            asyncio.run_coroutine_threadsafe(self._handle_event(event), loop)

        try:
            self.redis.subscribe_events(callback)
        except Exception:
            logger.exception("Redis event listener crashed")

    async def _handle_event(self, event: EventMessage) -> None:
        if event.task_id and event.task_id in self._pending_tasks:
            await self._reply_task_result(event)
        if self.notifier:
            await self.notifier.post_event(event)

    # ── Reply to original message ───────────────────────────────

    async def _reply_task_result(self, event: EventMessage) -> None:
        pending = self._pending_tasks.get(event.task_id)
        if pending is None:
            return

        terminal_events = {
            EventType.TASK_COMPLETED,
            EventType.TASK_FAILED,
            EventType.TASK_CANCELLED,
            EventType.REVIEW_RESULT,
            EventType.SYSTEM_ERROR,
        }
        progress_events = {
            EventType.TASK_STARTED,
            EventType.TASK_ASSIGNED,
        }
        is_progress = event.event_type in progress_events
        is_terminal = event.event_type in terminal_events

        if not is_progress and not is_terminal:
            return

        try:
            channel = self.get_channel(pending.channel_id)
            if channel is None:
                channel = await self.fetch_channel(pending.channel_id)
            original_msg = channel.get_partial_message(pending.message_id)

            if is_progress:
                reply = await self._make_progress_reply(event, pending)
                await original_msg.reply(reply)

            elif is_terminal:
                reply = await self._make_terminal_reply(event, pending)

                # On task completion, try to find and attach artifact files
                attachments = []
                if event.event_type == EventType.TASK_COMPLETED:
                    search_text = f"{event.message or ''}\n{event.details or ''}"
                    artifact_paths = self._scan_workspace_artifacts(search_text)
                    attachments = self._collect_uploadable_files(artifact_paths)
                    if attachments:
                        logger.info(
                            "Attaching %d files to task %s result",
                            len(attachments), event.task_id,
                        )

                if attachments:
                    await original_msg.reply(reply, files=attachments)
                else:
                    await original_msg.reply(reply)
                del self._pending_tasks[event.task_id]
                logger.info(
                    "Replied result for task %s (pending remaining: %d)",
                    event.task_id, len(self._pending_tasks),
                )

        except discord.NotFound:
            logger.warning("Original message not found for task %s", event.task_id)
            if is_terminal:
                self._pending_tasks.pop(event.task_id, None)
        except Exception:
            logger.exception("Failed to reply for task %s", event.task_id)

    async def _make_progress_reply(self, event: EventMessage, pending: PendingTask) -> str:
        situation = (
            f"ユーザーが依頼したタスク: {pending.instruction[:200]}\n"
            f"イベント種別: {event.event_type.value}\n"
            f"担当ワーカー: {event.worker_id or '不明'}\n"
            f"メッセージ: {event.message or 'なし'}\n"
            f"これは進捗の中間報告です。1-2行で短く状況を伝えてください。"
        )
        worker = event.worker_id or "?"
        msg = event.message or ""
        m = re.search(r"\((\d+)/(\d+)\)", msg)
        if m:
            fallback = f"進捗 {m.group(1)}/{m.group(2)} 完了 ({worker})"
        else:
            fallback = f"{worker} が作業中..."
        return await self._humanize(situation, fallback)

    async def _make_terminal_reply(self, event: EventMessage, pending: PendingTask) -> str:
        status_label = {
            EventType.TASK_COMPLETED: "成功",
            EventType.TASK_FAILED: "失敗",
            EventType.TASK_CANCELLED: "キャンセル",
            EventType.REVIEW_RESULT: "レビュー完了",
            EventType.SYSTEM_ERROR: "システムエラー",
        }.get(event.event_type, event.event_type.value)

        raw_parts = []
        if event.message:
            raw_parts.append(event.message)
        if event.details:
            raw_parts.append(event.details)
        raw = "\n".join(raw_parts) or "(詳細なし)"
        if len(raw) > 2000:
            raw = raw[:2000] + "\n..."

        situation = (
            f"ユーザーが依頼したタスク: {pending.instruction[:300]}\n"
            f"結果: {status_label}\n"
            f"エージェントからの生データ:\n{raw}\n\n"
            f"上記の結果をユーザーに分かりやすく伝えてください。"
            f"成功なら何ができたか、失敗なら何が問題だったかを簡潔に。"
        )
        fallback_lines = [f"**{status_label}**"]
        if event.message:
            fallback_lines.append(event.message[:500])
        return await self._humanize(situation, "\n".join(fallback_lines))

    # ── Message handler ─────────────────────────────────────────

    async def on_message(self, message: discord.Message) -> None:
        if message.author == self.user:
            return
        if self.user not in message.mentions:
            return

        text = self._strip_mention(message.content).strip()

        if not text:
            await self._cmd_help(message)
            return

        # First check explicit subcommands (exact match)
        parts = text.split(maxsplit=1)
        first_word = parts[0].lower()
        args = parts[1] if len(parts) > 1 else ""

        handlers = {
            "status": self._cmd_status,
            "workers": self._cmd_workers,
            "cancel": self._cmd_cancel,
            "pause": self._cmd_pause,
            "resume": self._cmd_resume,
            "review": self._cmd_review,
            "help": lambda msg, _: self._cmd_help(msg),
        }

        handler = handlers.get(first_word)
        if handler:
            await handler(message, args)
            return

        # Classify intent using Claude
        intent = await self._classify_intent(text)
        logger.info("Message from %s: intent=%s, text=%s", message.author, intent, text[:80])

        if intent == "conversation":
            await self._run_conversation(message, text)
        elif intent.startswith("command:"):
            cmd = intent.split(":", 1)[1]
            handler = handlers.get(cmd)
            if handler:
                await handler(message, args)
            else:
                await self._cmd_task(message, text)
        else:
            # Default: task
            await self._cmd_task(message, text)

    def _strip_mention(self, content: str) -> str:
        if self.user is None:
            return content
        pattern = rf"<@!?{self.user.id}>"
        return re.sub(pattern, "", content).strip()

    # ── Commands ────────────────────────────────────────────────

    async def _cmd_help(self, message: discord.Message) -> None:
        situation = (
            "ユーザーがbotにメンションしたが、何も指示を書かなかった。\n"
            "このbotの使い方を説明してほしい。\n"
            "利用可能な機能:\n"
            "- メンション + 開発指示 → タスクとしてAI開発チームに回す\n"
            "- メンション + 質問/会話 → 直接対話で答える（ファイルの確認、実行結果など）\n"
            "- status → システム状態を確認\n"
            "- workers → ワーカー一覧\n"
            "- cancel <task_id> → タスクをキャンセル\n"
            "- pause / resume → 一時停止/再開\n"
            "- review <file> → コードレビュー依頼\n"
            "自己紹介も兼ねて簡潔に説明してください。"
        )
        fallback = (
            "Maestro - AI開発チームマネージャー\n"
            "開発指示はタスクとして処理、質問には直接答えます。\n"
            "コマンド: status, workers, cancel, pause, resume, review, help"
        )
        reply = await self._humanize(situation, fallback)
        await message.reply(reply)

    async def _cmd_task(self, message: discord.Message, text: str) -> None:
        task = TaskMessage(content=text, assigned_to="manager")
        self.redis.push_task("manager", task)

        self._pending_tasks[task.task_id] = PendingTask(
            task_id=task.task_id,
            channel_id=message.channel.id,
            message_id=message.id,
            instruction=text[:500],
        )

        situation = (
            f"ユーザーから新しい開発タスクを受け取った。\n"
            f"指示内容: {text[:300]}\n"
            f"タスクをマネージャーエージェントに渡して処理を開始した。\n"
            f"ユーザーにタスクを受け付けたことと、完了したら報告する旨を伝えてください。"
        )
        fallback = "タスクを受け付けました。完了したら報告します。"
        reply = await self._humanize(situation, fallback)
        await message.reply(reply)

    async def _cmd_status(self, message: discord.Message, args: str) -> None:
        workers = self.redis.get_all_workers()
        paused = self.redis.is_paused()

        worker_info = []
        for w in workers:
            task_info = f"（{w.current_task}を処理中）" if w.current_task else ""
            worker_info.append(f"- {w.worker_id}: {w.status}{task_info}")

        pending_info = []
        for pt in list(self._pending_tasks.values())[:5]:
            pending_info.append(f"- {pt.instruction[:80]}")

        situation = (
            f"ユーザーがシステムの状態を知りたがっている。\n"
            f"システム状態: {'一時停止中' if paused else '稼働中'}\n"
            f"オンラインワーカー ({len(workers)}人):\n"
            + ("\n".join(worker_info) if worker_info else "  なし") + "\n"
            f"処理待ちタスク ({len(self._pending_tasks)}件):\n"
            + ("\n".join(pending_info) if pending_info else "  なし") + "\n"
            f"この情報を分かりやすく伝えてください。データはそのまま見せて構いません。"
        )
        fallback_lines = [f"状態: {'一時停止中' if paused else '稼働中'}", f"ワーカー: {len(workers)}人"]
        reply = await self._humanize(situation, "\n".join(fallback_lines))
        await message.reply(reply)

    async def _cmd_workers(self, message: discord.Message, args: str) -> None:
        workers = self.redis.get_all_workers()

        worker_info = []
        for w in workers:
            worker_info.append(f"- {w.worker_id}: {w.status} (最終応答: {w.last_heartbeat})")

        situation = (
            f"ユーザーがワーカーの一覧を知りたがっている。\n"
            f"オンラインワーカー ({len(workers)}人):\n"
            + ("\n".join(worker_info) if worker_info else "  誰もオンラインじゃない") + "\n"
            f"各ワーカーの状態を伝えてください。"
        )
        fallback = "\n".join(worker_info) if worker_info else "ワーカーがいません"
        reply = await self._humanize(situation, fallback)
        await message.reply(reply)

    async def _cmd_cancel(self, message: discord.Message, args: str) -> None:
        if not args:
            await message.reply("キャンセルするタスクのIDを指定してね。例: `cancel task_abc123`")
            return
        task_id = args.strip()
        self.redis.publish_event(
            EventMessage(
                event_type=EventType.TASK_CANCELLED,
                message=f"Task cancel requested: {task_id}",
                task_id=task_id,
                worker_id="human",
            )
        )
        self._pending_tasks.pop(task_id, None)

        situation = (
            f"ユーザーがタスク {task_id} のキャンセルをリクエストした。\n"
            f"キャンセルリクエストをシステムに送信済み。\n"
            f"キャンセルしたことを伝えてください。"
        )
        fallback = f"{task_id} のキャンセルをリクエストしました。"
        reply = await self._humanize(situation, fallback)
        await message.reply(reply)

    async def _cmd_pause(self, message: discord.Message, args: str) -> None:
        self.redis.set_paused(True)

        situation = (
            "ユーザーがシステムの一時停止をリクエストした。\n"
            "システムを一時停止した。作業中のタスクは最後まで完了するが、新しいタスクの開始は止まる。\n"
            "一時停止したことを伝えてください。"
        )
        fallback = "システムを一時停止しました。"
        reply = await self._humanize(situation, fallback)
        await message.reply(reply)

    async def _cmd_resume(self, message: discord.Message, args: str) -> None:
        self.redis.set_paused(False)

        situation = (
            "ユーザーがシステムの再開をリクエストした。\n"
            "一時停止を解除してシステムを再開した。\n"
            "再開したことを伝えてください。"
        )
        fallback = "システムを再開しました。"
        reply = await self._humanize(situation, fallback)
        await message.reply(reply)

    async def _cmd_review(self, message: discord.Message, args: str) -> None:
        if not args:
            await message.reply("レビューしたいファイルのパスを指定してね。例: `review src/main.py`")
            return

        task = TaskMessage(
            content=f"Review the following: {args}",
            task_type=TaskType.REVIEW,
            assigned_to="reviewer",
            context=TaskContext(related_files=args.split()),
        )
        self.redis.push_task("reviewer", task)

        self._pending_tasks[task.task_id] = PendingTask(
            task_id=task.task_id,
            channel_id=message.channel.id,
            message_id=message.id,
            instruction=f"Review: {args[:400]}",
        )

        situation = (
            f"ユーザーがコードレビューを依頼した。\n"
            f"対象ファイル: {args}\n"
            f"レビュー担当エージェントにタスクを送信した。\n"
            f"レビューを受け付けたことを伝えてください。"
        )
        fallback = f"{args} のレビューを依頼しました。"
        reply = await self._humanize(situation, fallback)
        await message.reply(reply)


def main() -> None:
    token = os.environ.get("DISCORD_BOT_TOKEN")
    if not token:
        logger.error("DISCORD_BOT_TOKEN not set")
        sys.exit(1)

    bot = MaestroBot()
    bot.run(token)


if __name__ == "__main__":
    main()
