

from __future__ import annotations

# ============================================================================
# ZONE A & B: IMPORTS & CONFIGURATION VALIDATION
# ============================================================================

import asyncio
import enum
import functools
import inspect
import logging
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine, Dict, List, Optional, Set, Tuple, Union

from aiohttp import web
from pyrogram import Client
from pyrogram.enums import ParseMode, ButtonStyle
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
import pyrogram.utils

from config import (
    API_HASH,
    APP_ID,
    LOGGER,
    OWNER_ID,
    PORT,
    TG_BOT_TOKEN,
    TG_BOT_WORKERS,
)
import helper_func

# Compatibility setting: allow 64-bit Telegram channel IDs
MIN_CHANNEL_ID_COMPAT: int = -1009147483647
pyrogram.utils.MIN_CHANNEL_ID = MIN_CHANNEL_ID_COMPAT

logger = LOGGER(__name__)


def validate_runtime_config() -> None:
    """
    Validates essential credentials and parameters before opening network connections.
    Fails fast with concise, secret-safe error diagnostics.
    """
    errors: List[str] = []

    if not APP_ID or not isinstance(APP_ID, int) or APP_ID <= 0:
        errors.append("APP_ID must be a positive integer.")

    if not API_HASH or not isinstance(API_HASH, str) or not API_HASH.strip():
        errors.append("API_HASH must be a non-empty string.")

    if not TG_BOT_TOKEN or not isinstance(TG_BOT_TOKEN, str) or ":" not in TG_BOT_TOKEN:
        errors.append("TG_BOT_TOKEN is missing or invalid.")

    try:
        port_num = int(PORT)
        if not (1 <= port_num <= 65535):
            errors.append(f"PORT must be between 1 and 65535 (got {port_num}).")
    except (TypeError, ValueError):
        errors.append(f"PORT must be a valid integer (got {PORT!r}).")

    try:
        workers = int(TG_BOT_WORKERS)
        if workers < 1:
            errors.append(f"TG_BOT_WORKERS must be at least 1 (got {workers}).")
    except (TypeError, ValueError):
        errors.append(f"TG_BOT_WORKERS must be a valid integer (got {TG_BOT_WORKERS!r}).")

    if not OWNER_ID or not isinstance(OWNER_ID, int) or OWNER_ID <= 0:
        errors.append("OWNER_ID must be a positive integer.")

    if errors:
        raise ValueError("Configuration validation failed:\n - " + "\n - ".join(errors))


# ============================================================================
# ZONE C: LIFECYCLE STATES & ENUMS
# ============================================================================

class LifecycleState(str, enum.Enum):
    CREATED = "created"
    STARTING = "starting"
    CLIENT_READY = "client_ready"
    DB_READY = "db_ready"
    PLUGINS_READY = "plugins_ready"
    HTTP_READY = "http_ready"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


# ============================================================================
# ZONE D: ANTI-QUOTE & ANTI-REPLY COMPATIBILITY LAYER
# ============================================================================

def _strip_reply_context_from_call(
    fn: Any, args: tuple, kwargs: Dict[str, Any]
) -> Tuple[tuple, Dict[str, Any]]:
    """
    Strips reply_to_message_id, reply_parameters, and quote headers from kwargs
    and mapped positional arguments safely.
    """
    kwargs.pop("reply_to_message_id", None)
    kwargs.pop("reply_parameters", None)
    kwargs.pop("quote", None)
    kwargs.pop("quote_text", None)
    kwargs.pop("quote_entities", None)
    kwargs.pop("quote_offset", None)
    kwargs.pop("reply_to_chat_id", None)
    kwargs.pop("reply_to_story_id", None)

    if "disable_web_page_preview" in kwargs:
        if kwargs.pop("disable_web_page_preview", False):
            if "link_preview_options" not in kwargs:
                try:
                    from pyrogram.types import LinkPreviewOptions
                    kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
                except ImportError:
                    pass

    if args and callable(fn):
        try:
            sig = inspect.signature(fn)
            params = list(sig.parameters.keys())
            offset = 1 if params and params[0] == "self" else 0
            for p_name in (
                "reply_to_message_id",
                "reply_parameters",
                "quote",
                "quote_text",
                "quote_entities",
                "quote_offset",
                "reply_to_chat_id",
                "reply_to_story_id",
            ):
                if p_name in params:
                    idx = params.index(p_name) - offset
                    if 0 <= idx < len(args):
                        args_list = list(args)
                        args_list[idx] = None
                        args = tuple(args_list)
        except Exception:
            pass

    return args, kwargs


def _install_anti_quote_enforcer() -> None:
    """
    Globally enforces clean, non-quoted messages across all transmission methods
    by intercepting reply headers before MTProto serialization.
    Guaranteed idempotent.
    """
    from pyrogram import Client as BaseClient
    from pyrogram.types import Message

    if getattr(BaseClient, "_rexy_anti_quote_enforced", False):
        return

    _SEND_METHODS = (
        "send_message",
        "send_photo",
        "send_document",
        "send_video",
        "send_animation",
        "send_audio",
        "send_voice",
        "send_video_note",
        "send_sticker",
        "send_media_group",
        "send_cached_media",
    )

    for method_name in _SEND_METHODS:
        native_fn = getattr(BaseClient, method_name, None)
        if not native_fn or not callable(native_fn):
            continue

        @functools.wraps(native_fn)
        async def _clean_sender(self, *args, __orig=native_fn, **kwargs):
            args, kwargs = _strip_reply_context_from_call(__orig, args, kwargs)
            return await __orig(self, *args, **kwargs)

        setattr(BaseClient, method_name, _clean_sender)

    _REPLY_METHODS = (
        "reply",
        "reply_text",
        "reply_photo",
        "reply_document",
        "reply_video",
        "reply_animation",
        "reply_audio",
        "reply_voice",
        "reply_video_note",
        "reply_sticker",
        "reply_media_group",
        "reply_cached_media",
        "reply_contact",
        "reply_location",
        "reply_venue",
        "reply_poll",
        "reply_dice",
        "reply_game",
        "reply_invoice",
        "reply_live_photo",
        "reply_paid_media",
        "reply_checklist",
        "reply_rich",
    )
    for reply_name in _REPLY_METHODS:
        native_reply = getattr(Message, reply_name, None)
        if not native_reply or not callable(native_reply):
            continue

        try:
            sig = inspect.signature(native_reply)
            has_quote = "quote" in sig.parameters
        except Exception:
            has_quote = False

        @functools.wraps(native_reply)
        async def _clean_replier(self, *args, __orig_rep=native_reply, __has_quote=has_quote, **kwargs):
            args, kwargs = _strip_reply_context_from_call(__orig_rep, args, kwargs)
            if __has_quote:
                kwargs["quote"] = False
            return await __orig_rep(self, *args, **kwargs)

        setattr(Message, reply_name, _clean_replier)

    _MSG_EDIT_METHODS = ("edit_text", "edit_caption", "edit")
    for edit_name in _MSG_EDIT_METHODS:
        native_edit = getattr(Message, edit_name, None)
        if not native_edit or not callable(native_edit):
            continue

        @functools.wraps(native_edit)
        async def _clean_msg_editor(self, *args, __orig_edit=native_edit, **kwargs):
            if "disable_web_page_preview" in kwargs:
                if kwargs.pop("disable_web_page_preview", False):
                    if "link_preview_options" not in kwargs:
                        try:
                            from pyrogram.types import LinkPreviewOptions
                            kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
                        except ImportError:
                            pass
            return await __orig_edit(self, *args, **kwargs)

        setattr(Message, edit_name, _clean_msg_editor)

    _CLIENT_EDIT_METHODS = ("edit_message_text", "edit_message_caption")
    for c_edit_name in _CLIENT_EDIT_METHODS:
        native_c_edit = getattr(BaseClient, c_edit_name, None)
        if not native_c_edit or not callable(native_c_edit):
            continue

        @functools.wraps(native_c_edit)
        async def _clean_client_editor(self, *args, __orig_c_edit=native_c_edit, **kwargs):
            if "disable_web_page_preview" in kwargs:
                if kwargs.pop("disable_web_page_preview", False):
                    if "link_preview_options" not in kwargs:
                        try:
                            from pyrogram.types import LinkPreviewOptions
                            kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
                        except ImportError:
                            pass
            return await __orig_c_edit(self, *args, **kwargs)

        setattr(BaseClient, c_edit_name, _clean_client_editor)

    BaseClient._rexy_anti_quote_enforced = True


_install_anti_quote_enforcer()

name = "\nLinks Sharing Started\n"


# ============================================================================
# ZONE E: HTTP SERVER, HEALTHZ & READYZ
# ============================================================================

routes = web.RouteTableDef()


@routes.get("/", allow_head=True)
async def root_route_handler(request: web.Request) -> web.Response:
    """Backward-compatible health endpoint returning exact legacy string."""
    return web.json_response("Bot is Running")


@routes.get("/healthz", allow_head=True)
async def healthz_route_handler(request: web.Request) -> web.Response:
    """Liveness probe: verifies process event-loop responsiveness."""
    uptime_sec = 0.0
    state_str = "unknown"
    if Bot.current is not None:
        state_str = getattr(Bot.current, "state", LifecycleState.RUNNING).value
        if getattr(Bot.current, "_start_mono", 0.0) > 0.0:
            uptime_sec = time.monotonic() - Bot.current._start_mono

    return web.json_response(
        {
            "status": "alive",
            "uptime_seconds": round(uptime_sec, 2),
            "state": state_str,
        },
        status=200,
    )


@routes.get("/readyz", allow_head=True)
async def readyz_route_handler(request: web.Request) -> web.Response:
    """Readiness probe: verifies all services and workers are online."""
    is_ready = bool(
        Bot.current is not None
        and getattr(Bot.current, "state", None) == LifecycleState.RUNNING
    )
    state_str = (
        Bot.current.state.value
        if (Bot.current and hasattr(Bot.current, "state"))
        else "unknown"
    )
    uptime_sec = (
        round(time.monotonic() - Bot.current._start_mono, 2)
        if (Bot.current and getattr(Bot.current, "_start_mono", 0.0) > 0.0)
        else 0.0
    )
    return web.json_response(
        {
            "ready": is_ready,
            "state": state_str,
            "uptime_seconds": uptime_sec,
        },
        status=200 if is_ready else 503,
    )


async def web_server() -> web.Application:
    """Builds the aiohttp web application with defined routes and limits."""
    web_app = web.Application(client_max_size=30000000)
    web_app.add_routes(routes)
    return web_app


# ============================================================================
# ZONE F: BACKGROUND TASK REGISTRY & SUPERVISOR
# ============================================================================

class TaskSupervisor:
    """
    Maintains deterministic ownership over asynchronous background workers.
    Provides structured cancellation, timeout guards, and error visibility.
    """

    def __init__(self, log: logging.Logger) -> None:
        self._tasks: Set[asyncio.Task] = set()
        self._log = log
        self._lock = asyncio.Lock()

    def create_task(
        self,
        coro: Coroutine[Any, Any, Any],
        name: str,
        critical: bool = False,
    ) -> asyncio.Task:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)

        def _on_done(t: asyncio.Task) -> None:
            self._tasks.discard(t)
            if not t.cancelled():
                exc = t.exception()
                if exc:
                    level = logging.ERROR if critical else logging.WARNING
                    self._log.log(
                        level,
                        f"[task.supervisor] Background task '{t.get_name()}' encountered error: {exc}",
                        exc_info=exc,
                    )

        task.add_done_callback(_on_done)
        return task

    async def cancel_and_drain(self, timeout: float = 8.0) -> None:
        if not self._tasks:
            return
        pending_tasks = [t for t in self._tasks if not t.done()]
        for t in pending_tasks:
            t.cancel()
        if pending_tasks:
            done, not_done = await asyncio.wait(pending_tasks, timeout=timeout)
            if not_done:
                self._log.warning(
                    f"[task.supervisor] {len(not_done)} tasks failed to complete within {timeout}s."
                )
        self._tasks.clear()


# ============================================================================
# ZONE G: BOT CLASS (LIFECYCLE COORDINATOR)
# ============================================================================

def format_startup_banner(
    bot_name: str,
    username: str,
    bot_id: int,
    dc_id: Union[int, str],
    owner_id: int,
    port: Union[int, str],
    workers: Union[int, str],
    db_ping_ms: float,
    total_users: int,
    plugins_list: List[str],
    elapsed: float,
) -> str:
    """Formats an aesthetic, aligned, colorful ASCII banner with dynamic runtime metrics."""
    import platform
    import pyrogram
    import re

    # Cyberpunk/Neon Palette
    BORDER = "\033[38;5;39m"       # Neon cyan border
    RESET = "\033[0m"
    BOLD = "\033[1m"
    GRAY = "\033[90m"
    BULLET = "\033[38;5;207m"      # Hot pink bullet
    LABEL = "\033[38;5;222m"       # Warm golden label
    VAL_WHITE = "\033[97m"
    VAL_CYAN = "\033[38;5;51m"
    VAL_GREEN = "\033[38;5;82m"
    VAL_YELLOW = "\033[38;5;220m"
    VAL_BLUE = "\033[38;5;75m"
    VAL_MAGENTA = "\033[38;5;213m"

    _ansi_re = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")

    def _vis_len(text: str) -> int:
        return len(_ansi_re.sub("", text))

    def _pad(text: str, target_width: int, align: str = "left") -> str:
        v_len = _vis_len(text)
        pad_size = max(0, target_width - v_len)
        if align == "center":
            left = pad_size // 2
            right = pad_size - left
            return (" " * left) + text + (" " * right)
        return text + (" " * pad_size)

    card_w = 74
    inner_w = card_w - 2

    # Gradient ASCII Art across 4 lines: violet -> hot pink -> cyan -> bright cyan
    art_colors = ["\033[38;5;141m", "\033[38;5;207m", "\033[38;5;45m", "\033[38;5;51m"]
    ascii_art = [
        r"  ___ _  _   _   ___   _____      _____ ___    _____ ___  __  __ ___  ",
        r" / __| || | /_\ |   \ / _ \ \    / / __|   \  |_   _/ _ \|  \/  | _ ) ",
        r" \__ \ __ |/ _ \| |) | (_) \ \/\/ /| _|| |) |   | || (_) | |\/| | _ \ ",
        r" |___/_||_/_/ \_\___/ \___/ \_/\_/ |___|___/    |_| \___/|_|  |_|___/ ",
    ]

    lines = []
    lines.append(f"{BORDER}┌" + "─" * inner_w + f"┐{RESET}")
    for color, row in zip(art_colors, ascii_art):
        row_colored = f"{BOLD}{color}{row}{RESET}"
        lines.append(f"{BORDER}│{RESET}" + _pad(row_colored, inner_w, align="center") + f"{BORDER}│{RESET}")
    lines.append(f"{BORDER}├" + "─" * inner_w + f"┤{RESET}")

    def _make_row(label: str, val_colored: str) -> str:
        prefix = f" {BULLET}•{RESET} {LABEL}{label:<10}{RESET}{GRAY}:{RESET} "
        row_content = prefix + val_colored
        return f"{BORDER}│{RESET}" + _pad(row_content, inner_w) + f"{BORDER}│{RESET}"

    user_str = f"@{username}" if username else "N/A"
    account_str = f"{VAL_WHITE}{bot_name}{RESET} ({VAL_CYAN}{user_str}{RESET})"
    identity_str = f"{VAL_CYAN}ID: {bot_id}{RESET} {GRAY}|{RESET} {VAL_GREEN}DC: {dc_id}{RESET}"
    py_ver = platform.python_version()
    pyro_ver = getattr(pyrogram, "__version__", "2.x")
    runtime_str = f"{VAL_GREEN}Python {py_ver}{RESET} {GRAY}•{RESET} {VAL_CYAN}Pyrogram v{pyro_ver}{RESET} {GRAY}({platform.system()}){RESET}"
    db_str = f"{VAL_GREEN}MongoDB Online{RESET} {GRAY}({VAL_YELLOW}{db_ping_ms:.1f}ms{RESET} ping){RESET} {GRAY}•{RESET} {VAL_CYAN}{total_users} Users{RESET}"

    plugins_preview = ", ".join(plugins_list[:4])
    if len(plugins_list) > 4:
        plugins_preview += f", +{len(plugins_list) - 4} more"
    modules_str = f"{VAL_MAGENTA}{len(plugins_list)} loaded{RESET} {GRAY}({RESET}{VAL_WHITE}{plugins_preview}{RESET}{GRAY}){RESET}"

    web_str = f"{VAL_BLUE}http://0.0.0.0:{port}{RESET} {GRAY}(/healthz, /readyz){RESET}"
    exec_str = f"{VAL_GREEN}{elapsed:.2f}s{RESET} {GRAY}({VAL_WHITE}{workers} workers{RESET}){RESET}"

    lines.append(_make_row("Account", account_str))
    lines.append(_make_row("Identity", identity_str))
    lines.append(_make_row("Master", f"{VAL_YELLOW}{owner_id}{RESET}"))
    lines.append(_make_row("Runtime", runtime_str))
    lines.append(_make_row("Database", db_str))
    lines.append(_make_row("Modules", modules_str))
    lines.append(_make_row("Web Server", web_str))
    lines.append(_make_row("Bootstrap", exec_str))
    lines.append(f"{BORDER}└" + "─" * inner_w + f"┘{RESET}")

    return "\n" + "\n".join(lines)


class Bot(Client):
    """
    High-concurrency, observable lifecycle coordinator for LinkShare.
    Guarantees deterministic startup ordering, failure rollback, and clean shutdown.
    """

    current: Optional[Bot] = None

    def __init__(self) -> None:
        validate_runtime_config()

        super().__init__(
            name="Bot",
            api_hash=API_HASH,
            api_id=APP_ID,
            plugins={"root": "plugins"},
            workers=int(TG_BOT_WORKERS),
            bot_token=TG_BOT_TOKEN,
        )
        self.LOGGER = LOGGER
        self.state: LifecycleState = LifecycleState.CREATED
        self._start_mono: float = 0.0
        self._start_utc: Optional[datetime] = None
        self.uptime: Optional[datetime] = None  # Backward-compatible attribute
        self._web_runner: Optional[web.AppRunner] = None
        self._web_site: Optional[web.TCPSite] = None
        self._task_supervisor = TaskSupervisor(LOGGER("bot.supervisor"))
        self._lifecycle_lock = asyncio.Lock()
        Bot.current = self

    async def start(self, *args, **kwargs) -> None:
        """
        Ordered, transactional startup sequence with automated failure rollback:
          1. Validation & Base Client startup
          2. Helper runtime services
          3. Authoritative MongoDB bootstrap (ping + compound indexes)
          4. Durable auto-delete queue worker
          5. Plugin initialization (ban, autodel, stats)
          6. Identity fetch & parse mode setup
          7. HTTP server (health/readiness)
          8. State publication & owner notification
        """
        async with self._lifecycle_lock:
            if self.state in (LifecycleState.RUNNING, LifecycleState.STARTING):
                self.LOGGER(__name__).warning(
                    f"[lifecycle] Bot.start() ignored: already in state {self.state.value}"
                )
                return
            self.state = LifecycleState.STARTING
            self._start_mono = time.monotonic()
            self._start_utc = datetime.now(timezone.utc)
            self.uptime = datetime.now()

        client_started = False
        helper_started = False

        try:
            # 1. Base Pyrogram Client startup
            await super().start(*args, **kwargs)
            client_started = True
            self.state = LifecycleState.CLIENT_READY

            # 2. Helper background services
            helper_func.startup()
            helper_started = True

            # 3. Single authoritative database startup (ping + indexes)
            from database.database import SHADOWEDTOMB, database as mongo_db, startup_database
            t_db = time.monotonic()
            db_ready = await startup_database()
            if not db_ready:
                raise RuntimeError("Database bootstrap failed: MongoDB unreachable or index error.")
            db_ping_ms = (time.monotonic() - t_db) * 1000.0
            total_users = await SHADOWEDTOMB.total_users_count()
            self.state = LifecycleState.DB_READY

            # 4. Durable auto-delete queue worker
            SHADOWEDTOMB.start_worker(self)

            # 5. Plugin lifecycle bootstrap
            # Ban plugin
            try:
                from plugins.ban import init as ban_init
                self._task_supervisor.create_task(ban_init(), name="ban_init")
            except Exception as e:
                self.LOGGER(__name__).warning(f"[lifecycle] Ban plugin init warning: {e}")

            # Auto-delete plugin
            try:
                from plugins.autodel import init as autodel_init
                self._task_supervisor.create_task(autodel_init(self), name="autodel_init")
            except Exception as e:
                self.LOGGER(__name__).warning(f"[lifecycle] Autodel plugin init warning: {e}")

            # Stats plugin
            try:
                from plugins.stats import init as stats_init
                self._task_supervisor.create_task(stats_init(self), name="stats_init")
            except Exception as e:
                self.LOGGER(__name__).warning(f"[lifecycle] Stats plugin init warning: {e}")

            import pkgutil
            import plugins
            loaded_plugins = sorted([
                name for _, name, ispkg in pkgutil.iter_modules(plugins.__path__)
                if not ispkg
            ])

            self.state = LifecycleState.PLUGINS_READY

            # 6. Telegram Account metadata & ParseMode configuration
            usr_bot_me = await self.get_me()
            self.username = usr_bot_me.username
            self.set_parse_mode(ParseMode.HTML)

            # 7. HTTP server startup
            try:
                self._web_runner = web.AppRunner(await web_server())
                await self._web_runner.setup()
                bind_port = int(PORT)
                self._web_site = web.TCPSite(self._web_runner, "0.0.0.0", bind_port)
                await self._web_site.start()
                self.LOGGER(__name__).info(f"[http] Web server started on 0.0.0.0:{bind_port}")
                self.state = LifecycleState.HTTP_READY
            except Exception as web_err:
                self.LOGGER(__name__).error(f"[http] Failed to bind web server on port {PORT}: {web_err}")
                raise

            # 8. Mark fully RUNNING & emit startup banner
            self.state = LifecycleState.RUNNING
            elapsed = time.monotonic() - self._start_mono
            bot_display_name = getattr(usr_bot_me, "first_name", "Bot") or "Bot"
            banner_output = format_startup_banner(
                bot_name=bot_display_name,
                username=self.username or "",
                bot_id=usr_bot_me.id,
                dc_id=getattr(usr_bot_me, "dc_id", 1),
                owner_id=OWNER_ID,
                port=PORT,
                workers=TG_BOT_WORKERS,
                db_ping_ms=db_ping_ms,
                total_users=total_users,
                plugins_list=loaded_plugins,
                elapsed=elapsed,
            )
            self.LOGGER(__name__).info(banner_output)

            # 9. Non-critical restart notification
            try:
                import json
                from pathlib import Path
                restart_file = Path(".restart_notice.json")
                if restart_file.exists():
                    try:
                        with open(restart_file, "r", encoding="utf-8") as rf:
                            r_data = json.load(rf)
                        r_chat = r_data.get("chat_id")
                        r_msg_id = r_data.get("message_id")
                        r_time = r_data.get("time", 0.0)
                        diff = f"{time.time() - r_time:.2f}s" if r_time else "Instant"
                        if r_chat and r_msg_id:
                            await self.edit_message_text(
                                chat_id=r_chat,
                                message_id=r_msg_id,
                                text=(
                                    "<b><blockquote>✦ 𝗥𝗘𝗦𝗧𝗔𝗥𝗧𝗘𝗗</b></blockquote>\n"
                                    f"<blockquote>◍ <b>Sᴛᴀᴛᴜs :</b> <code>Oɴʟɪɴᴇ</code>\n"
                                    f"◍ <b>Rᴇsᴛᴀʀᴛ Tɪᴍᴇ :</b> <code>{diff}</code></blockquote>"
                                ),
                                reply_markup=InlineKeyboardMarkup([
                                    [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
                                ]),
                                parse_mode=ParseMode.HTML,
                            )
                    finally:
                        if restart_file.exists():
                            restart_file.unlink(missing_ok=True)
                else:
                    await self.send_message(
                        chat_id=OWNER_ID,
                        text="<b><blockquote>🤖 ʙᴏᴛ ʀᴇsᴛᴀʀᴛᴇᴅ</blockquote></b>",
                        parse_mode=ParseMode.HTML,
                    )
            except Exception as e:
                self.LOGGER(__name__).warning(f"[lifecycle] Non-critical notify owner ({OWNER_ID}) failure: {e}")

        except Exception as startup_err:
            self.LOGGER(__name__).critical(
                f"[lifecycle] Fatal startup error encountered: {startup_err}. Initiating rollback.",
                exc_info=True,
            )
            self.state = LifecycleState.FAILED

            # Rollback resources cleanly in reverse order
            if self._web_runner:
                try:
                    await self._web_runner.cleanup()
                except Exception:
                    pass
                self._web_runner = None
                self._web_site = None

            try:
                await self._task_supervisor.cancel_and_drain(timeout=5.0)
            except Exception:
                pass

            if helper_started:
                try:
                    helper_func.shutdown()
                except Exception:
                    pass

            if client_started:
                try:
                    await super().stop()
                except Exception:
                    pass

            raise

    async def stop(self, *args) -> None:
        """
        Orderly, idempotent shutdown sequence:
          1. Drain and stop broadcast and plugin subsystems
          2. Cancel and await supervised background tasks
          3. Cleanup HTTP web server runner
          4. Stop helper runtime services
          5. Close base Pyrogram Client
        """
        async with self._lifecycle_lock:
            if self.state in (LifecycleState.STOPPING, LifecycleState.STOPPED):
                return
            self.state = LifecycleState.STOPPING

        self.LOGGER(__name__).info("[lifecycle] Initiating graceful shutdown...")

        # 1. Plugin subsystems
        try:
            from plugins.broadcast import broadcast_svc
            await broadcast_svc.shutdown_all()
        except Exception as e:
            self.LOGGER(__name__).warning(f"[lifecycle] Broadcast shutdown error: {e}")

        try:
            from plugins.ban import shutdown as ban_shutdown
            await ban_shutdown()
        except Exception as e:
            self.LOGGER(__name__).warning(f"[lifecycle] Ban shutdown error: {e}")

        try:
            from plugins.autodel import shutdown as autodel_shutdown
            await autodel_shutdown()
        except Exception as e:
            self.LOGGER(__name__).warning(f"[lifecycle] Autodel shutdown error: {e}")

        try:
            from plugins.stats import shutdown as stats_shutdown
            await stats_shutdown()
        except Exception as e:
            self.LOGGER(__name__).warning(f"[lifecycle] Stats shutdown error: {e}")

        # 2. Cancel and drain owned background tasks
        try:
            await self._task_supervisor.cancel_and_drain(timeout=5.0)
        except Exception as e:
            self.LOGGER(__name__).warning(f"[lifecycle] Task supervisor drain error: {e}")

        # 3. Clean up HTTP web runner
        if self._web_runner:
            try:
                await self._web_runner.cleanup()
            except Exception as e:
                self.LOGGER(__name__).warning(f"[lifecycle] Web runner cleanup error: {e}")
            self._web_runner = None
            self._web_site = None

        # 4. Helper background tasks
        try:
            helper_func.shutdown()
        except Exception as e:
            self.LOGGER(__name__).warning(f"[lifecycle] Helper shutdown error: {e}")

        # 5. Base Pyrogram Client shutdown
        try:
            await super().stop()
        except Exception as e:
            self.LOGGER(__name__).error(f"[lifecycle] Client.stop() error: {e}")

        self.state = LifecycleState.STOPPED
        if Bot.current is self:
            Bot.current = None

        self.LOGGER(__name__).info("Bot stopped.")


# ============================================================================
# ZONE H: COMPATIBILITY EXPORTS & ENTRYPOINT
# ============================================================================

is_canceled: bool = False
cancel_lock: asyncio.Lock = asyncio.Lock()

if __name__ == "__main__":
    Bot().run()
