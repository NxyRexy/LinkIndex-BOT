# +++ Modified By [telegram username: @Codeflix_Bots
import asyncio
import functools
import inspect
import sys
from datetime import datetime
from typing import Any, Dict, Tuple
from aiohttp import web
from pyrogram import Client
from pyrogram.enums import ParseMode
import pyrogram.utils
from config import API_HASH, APP_ID, LOGGER, TG_BOT_TOKEN, TG_BOT_WORKERS, PORT, OWNER_ID
import helper_func

pyrogram.utils.MIN_CHANNEL_ID = -1009147483647

# ─────────────────────────────────────────────────────────────
#  | KURIGRAM / PYROFORK ANTI-QUOTE & ANTI-REPLY ENFORCER |
# ─────────────────────────────────────────────────────────────

def _strip_reply_context_from_call(fn: Any, args: tuple, kwargs: Dict[str, Any]) -> Tuple[tuple, Dict[str, Any]]:
    """Strips reply_to_message_id, reply_parameters, and quote headers from kwargs and positional args."""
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
            from pyrogram.types import LinkPreviewOptions
            kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
    if args:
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
    Globally enforces clean, non-quoted messages across all Kurigram / Pyrofork / Pyrogram
    transmission methods by intercepting and stripping reply headers (reply_to_message_id,
    reply_parameters, quote) before MTProto serialization. Zero overhead, zero speed loss.
    """
    from pyrogram import Client
    from pyrogram.types import Message

    if getattr(Client, "_rexy_anti_quote_enforced", False):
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
        native_fn = getattr(Client, method_name, None)
        if not native_fn:
            continue

        @functools.wraps(native_fn)
        async def _clean_sender(self, *args, __orig=native_fn, **kwargs):
            args, kwargs = _strip_reply_context_from_call(__orig, args, kwargs)
            return await __orig(self, *args, **kwargs)

        setattr(Client, method_name, _clean_sender)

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
        if not native_reply:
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
        if not native_edit:
            continue
        @functools.wraps(native_edit)
        async def _clean_msg_editor(self, *args, __orig_edit=native_edit, **kwargs):
            if "disable_web_page_preview" in kwargs:
                if kwargs.pop("disable_web_page_preview", False):
                    from pyrogram.types import LinkPreviewOptions
                    kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
            return await __orig_edit(self, *args, **kwargs)
        setattr(Message, edit_name, _clean_msg_editor)

    _CLIENT_EDIT_METHODS = ("edit_message_text", "edit_message_caption")
    for c_edit_name in _CLIENT_EDIT_METHODS:
        native_c_edit = getattr(Client, c_edit_name, None)
        if not native_c_edit:
            continue
        @functools.wraps(native_c_edit)
        async def _clean_client_editor(self, *args, __orig_c_edit=native_c_edit, **kwargs):
            if "disable_web_page_preview" in kwargs:
                if kwargs.pop("disable_web_page_preview", False):
                    from pyrogram.types import LinkPreviewOptions
                    kwargs["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
            return await __orig_c_edit(self, *args, **kwargs)
        setattr(Client, c_edit_name, _clean_client_editor)

    Client._rexy_anti_quote_enforced = True


_install_anti_quote_enforcer()

name = """
Links Sharing Started
"""

# Web server setup
routes = web.RouteTableDef()

@routes.get("/", allow_head=True)
async def root_route_handler(request):
    return web.json_response("Bot is Running")

async def web_server():
    web_app = web.Application(client_max_size=30000000)
    web_app.add_routes(routes)
    return web_app

class Bot(Client):
    current = None

    def __init__(self):
        super().__init__(
            name="Bot",
            api_hash=API_HASH,
            api_id=APP_ID,
            plugins={"root": "plugins"},
            workers=TG_BOT_WORKERS,
            bot_token=TG_BOT_TOKEN,
        )
        self.LOGGER = LOGGER
        Bot.current = self

    async def start(self, *args, **kwargs):
        await super().start()
        helper_func.startup()
        from database.database import DARKXSIDE78, init_mongo_indexes
        helper_func.create_safe_task(init_mongo_indexes())
        DARKXSIDE78.start_worker(self)
        try:
            from plugins.ban import init as ban_init
            helper_func.create_safe_task(ban_init())
        except Exception as e:
            self.LOGGER(__name__).warning(f"Failed to initialize ban plugin: {e}")
        try:
            from plugins.autodel import init as autodel_init
            helper_func.create_safe_task(autodel_init(self))
        except Exception as e:
            self.LOGGER(__name__).warning(f"Failed to initialize autodel plugin: {e}")
        try:
            from plugins.stats import init as stats_init
            helper_func.create_safe_task(stats_init(self))
        except Exception as e:
            self.LOGGER(__name__).warning(f"Failed to initialize stats plugin: {e}")
        usr_bot_me = await self.get_me()
        self.uptime = datetime.now()

        # Notify owner of bot restart
        try:
            await self.send_message(
                chat_id=OWNER_ID,
                text="<b><blockquote>🤖 Bot Restarted</blockquote></b>",
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            self.LOGGER(__name__).warning(f"Failed to notify owner ({OWNER_ID}) of bot start: {e}")

        self.set_parse_mode(ParseMode.HTML)
        self.LOGGER(__name__).info("Bot Running..!\n\nCreated by \nhttps://t.me/ProObito")
        self.LOGGER(__name__).info(f"{name}")
        self.username = usr_bot_me.username

        # Web-response
        try:
            app = web.AppRunner(await web_server())
            await app.setup()
            bind_address = "0.0.0.0"
            await web.TCPSite(app, bind_address, PORT).start()
            self.LOGGER(__name__).info(f"Web server started on {bind_address}:{PORT}")
        except Exception as e:
            self.LOGGER(__name__).error(f"Failed to start web server: {e}")

    async def stop(self, *args):
        helper_func.shutdown()
        try:
            from plugins.broadcast import broadcast_svc
            await broadcast_svc.shutdown_all()
        except Exception:
            pass
        try:
            from plugins.ban import shutdown as ban_shutdown
            await ban_shutdown()
        except Exception:
            pass
        try:
            from plugins.autodel import shutdown as autodel_shutdown
            await autodel_shutdown()
        except Exception:
            pass
        try:
            from plugins.stats import shutdown as stats_shutdown
            await stats_shutdown()
        except Exception:
            pass
        await super().stop()
        self.LOGGER(__name__).info("Bot stopped.")

# Global cancel flag for broadcast
is_canceled = False
cancel_lock = asyncio.Lock()

if __name__ == "__main__":
    Bot().run()
