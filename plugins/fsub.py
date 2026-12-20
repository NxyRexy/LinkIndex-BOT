import asyncio
import html
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Optional

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ChatMemberStatus, ParseMode
from pyrogram.errors import (
    ChannelInvalid,
    ChannelPrivate,
    ChatAdminRequired,
    FloodWait,
    PeerIdInvalid,
    UserNotParticipant,
)
from pyrogram.types import (
    CallbackQuery,
    ChatJoinRequest,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import FORCE_PIC, OWNER_ID
from database.database import SHADOWEDTOMB
from plugins.admin import _admin_or_sudo_filter, _on_cooldown, admin_svc, safe_delete_message, safe_edit

logger = logging.getLogger(__name__)

FSUB_LINK_EXPIRY = int(os.environ.get("FSUB_LINK_EXPIRY", "0"))
FSUB_LIST_PHOTO = "https://iili.io/nwKyGfV.jpg"
REQFSUB_PHOTO = "https://iili.io/nwKywba.jpg"
ITEMS_PER_PAGE = 5

_CHAT_CACHE_TTL = 1800.0
_INVITE_CACHE_TTL = 3600.0


class AccessOutcome(str, Enum):
    ALLOW = "allow"
    DENY = "deny"


@dataclass(slots=True)
class VerificationDecision:
    outcome: AccessOutcome
    missing_channels: list[int] = field(default_factory=list)


class FSubService:
    """Force-subscription service with TTL caching and standard/request modes."""

    def __init__(self) -> None:
        self._chat_cache: dict[int, tuple[Any, float]] = {}
        self._invite_cache: dict[tuple[int, bool], tuple[str, float]] = {}

    async def get_channels(self) -> list[int]:
        try:
            return await SHADOWEDTOMB.show_channels()
        except Exception as e:
            logger.error(f"[fsub] get_channels failed: {e}")
            return []

    async def is_request_mode(self, chat_id: Optional[int] = None) -> bool:
        try:
            if await SHADOWEDTOMB.get_request_fsub():
                return True
            if chat_id is not None:
                return str(await SHADOWEDTOMB.get_channel_mode(chat_id)).lower() == "on"
            return False
        except Exception:
            return False

    async def get_chat_info(self, client: Client, cid: int) -> Optional[Any]:
        now = time.monotonic()
        cached = self._chat_cache.get(cid)
        if cached and now - cached[1] < _CHAT_CACHE_TTL:
            return cached[0]
        try:
            chat = await client.get_chat(cid)
            self._chat_cache[cid] = (chat, now)
            return chat
        except Exception:
            return None

    def invalidate_channel(self, cid: int) -> None:
        self._chat_cache.pop(cid, None)
        for key in [k for k in self._invite_cache if k[0] == cid]:
            self._invite_cache.pop(key, None)

    async def check_access(self, client: Client, user_id: int) -> VerificationDecision:
        if user_id == OWNER_ID:
            return VerificationDecision(outcome=AccessOutcome.ALLOW)

        channels = await self.get_channels()
        if not channels:
            return VerificationDecision(outcome=AccessOutcome.ALLOW)

        missing: list[int] = []
        for cid in channels:
            try:
                member = await client.get_chat_member(cid, user_id)
                if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
                    if await self.is_request_mode(cid) and await SHADOWEDTOMB.req_user_exist(cid, user_id):
                        continue
                    missing.append(cid)
            except UserNotParticipant:
                if await self.is_request_mode(cid) and await SHADOWEDTOMB.req_user_exist(cid, user_id):
                    continue
                missing.append(cid)
            except (ChannelPrivate, ChannelInvalid, ChatAdminRequired, PeerIdInvalid) as e:
                logger.warning(f"[fsub] Skipping inaccessible channel {cid}: {e}")
                continue
            except FloodWait as e:
                await asyncio.sleep(e.value + 0.5)
                continue
            except Exception as e:
                logger.error(f"[fsub] check_access error for {user_id} in {cid}: {e}")
                continue

        if missing:
            return VerificationDecision(outcome=AccessOutcome.DENY, missing_channels=missing)
        return VerificationDecision(outcome=AccessOutcome.ALLOW)

    async def _build_invite_link(self, client: Client, cid: int) -> Optional[str]:
        req_mode = await self.is_request_mode(cid)
        chat = await self.get_chat_info(client, cid)
        if not req_mode and chat and getattr(chat, "username", None):
            return f"https://t.me/{chat.username}"

        now = time.monotonic()
        key = (cid, req_mode)
        cached = self._invite_cache.get(key)
        if cached and now < cached[1]:
            return cached[0]

        try:
            expire_dt = None
            ttl = _INVITE_CACHE_TTL
            if FSUB_LINK_EXPIRY > 0:
                expire_dt = datetime.now(timezone.utc) + timedelta(seconds=max(10, FSUB_LINK_EXPIRY))
                ttl = min(ttl, max(10.0, FSUB_LINK_EXPIRY * 0.75))

            invite = await client.create_chat_invite_link(
                cid,
                creates_join_request=req_mode,
                expire_date=expire_dt,
            )
            link = invite.invite_link
            if link:
                self._invite_cache[key] = (link, now + ttl)
            return link
        except Exception as e:
            logger.warning(f"[fsub] Failed to create invite link for {cid}: {e}")
            return None

    async def render_not_joined(
        self,
        client: Client,
        message: Message,
        user_id: Optional[int] = None,
        payload: Optional[str] = None,
        decision: Optional[VerificationDecision] = None,
        action_data: Optional[dict[str, Any]] = None,
    ):
        missing = decision.missing_channels if decision else await self.get_channels()
        buttons: list[list[InlineKeyboardButton]] = []
        row: list[InlineKeyboardButton] = []

        for idx, cid in enumerate(missing, start=1):
            link = await self._build_invite_link(client, cid)
            if not link:
                continue
            chat = await self.get_chat_info(client, cid)
            label = getattr(chat, "title", None) or f"Channel {idx}"
            if len(label) > 22:
                label = label[:21] + "…"
            row.append(InlineKeyboardButton(label, url=link))
            if len(row) == 2:
                buttons.append(row)
                row = []
        if row:
            buttons.append(row)

        if payload:
            me = await client.get_me()
            buttons.append([
                InlineKeyboardButton(
                    "ᴛʀʏ ᴀɢᴀɪɴ",
                    url=f"https://t.me/{me.username}?start={payload}",
                    style=ButtonStyle.PRIMARY,
                )
            ])
        elif action_data and action_data.get("command") == "index":
            buttons.append([InlineKeyboardButton("ᴛʀʏ ᴀɢᴀɪɴ", callback_data="idx_alpha", style=ButtonStyle.PRIMARY)])
        else:
            buttons.append([InlineKeyboardButton("ᴛʀʏ ᴀɢᴀɪɴ", callback_data="fsub:recheck", style=ButtonStyle.PRIMARY)])

        caption = (
            "<blockquote><b>✦ ᴊᴏɪɴ ᴛʜᴇ ʀᴇǫᴜɪʀᴇᴅ ᴄʜᴀɴɴᴇʟ(s) ᴛᴏ ᴄᴏɴᴛɪɴᴜᴇ</b></blockquote>\n\n"
            "<blockquote>›› Join all channels below, then tap <b>Try Again</b>.</blockquote>"
        )
        markup = InlineKeyboardMarkup(buttons)

        try:
            if FORCE_PIC:
                return await message.reply_photo(
                    photo=FORCE_PIC,
                    caption=caption,
                    reply_markup=markup,
                    parse_mode=ParseMode.HTML,
                )
        except Exception:
            pass

        return await message.reply(
            caption,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


fsub_svc = FSubService()


def _close_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="fsub:close", style=ButtonStyle.DANGER)]
    ])


def _reqfsub_markup(enabled: bool) -> tuple[str, InlineKeyboardMarkup]:
    state_txt = "ᴇɴᴀʙʟᴇᴅ" if enabled else "ᴅɪsᴀʙʟᴇᴅ"
    toggle_label = "ᴅɪsᴀʙʟᴇ" if enabled else "ᴇɴᴀʙʟᴇ"
    toggle_style = ButtonStyle.DANGER if enabled else ButtonStyle.PRIMARY

    caption = (
        "<b><blockquote>✦ 𝗥𝗘𝗤𝗨𝗘𝗦𝗧 𝗙𝗦𝗨𝗕 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦</blockquote></b>\n"
        f"<blockquote>›› <b>ʀᴇǫᴜᴇsᴛ ᴍᴏᴅᴇ :</b> <code>{state_txt}</code></blockquote>\n"
        "<blockquote>≡ Tap the button below to toggle request Force-Sub mode.</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton(toggle_label, callback_data="fsub:req_toggle", style=toggle_style)],
        [InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="fsub:close", style=ButtonStyle.DANGER)],
    ])
    return caption, markup


async def _render_fsub_list_page(client: Client, page: int) -> tuple[str, InlineKeyboardMarkup]:
    channels = await fsub_svc.get_channels()
    if not channels:
        return "<blockquote>ⓘ No Force-Sub channels configured.</blockquote>", _close_kb()

    total = len(channels)
    total_pages = max(1, (total + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(1, min(page, total_pages))

    chunk = channels[(page - 1) * ITEMS_PER_PAGE: page * ITEMS_PER_PAGE]
    lines = [f"✦ <b>𝗙𝗢𝗥𝗖𝗘-𝗦𝗨𝗕 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 — ({total})</b>\n"]
    for cid in chunk:
        chat = await fsub_svc.get_chat_info(client, cid)
        title = html.escape(getattr(chat, "title", None) or "Inaccessible")
        uname = getattr(chat, "username", None)
        display = f"<a href='https://t.me/{uname}'>{title}</a>" if uname else title
        req_mode = "ʀᴇǫᴜᴇsᴛ" if await fsub_svc.is_request_mode(cid) else "ᴅɪʀᴇᴄᴛ"
        lines.append(f"<blockquote><b>ᴄʜᴀɴɴᴇʟ</b> : {display}\n<b>ɪᴅ</b> : <code>{cid}</code> | <b>ᴍᴏᴅᴇ</b> : <code>{req_mode}</code></blockquote>")

    buttons: list[list[InlineKeyboardButton]] = []
    if total_pages > 1:
        nav = []
        if page > 1:
            nav.append(InlineKeyboardButton("‹‹ ʙᴀᴄᴋ", callback_data=f"fsub:list:{page - 1}"))
        nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data=f"fsub:list:{page}"))
        if page < total_pages:
            nav.append(InlineKeyboardButton("ɴᴇxᴛ ››", callback_data=f"fsub:list:{page + 1}"))
        buttons.append(nav)

    buttons.append([InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="fsub:close", style=ButtonStyle.DANGER)])
    return "\n".join(lines), InlineKeyboardMarkup(buttons)


@Client.on_chat_join_request()
async def on_join_request(_, request: ChatJoinRequest):
    cid = request.chat.id
    uid = request.from_user.id
    try:
        if cid in await fsub_svc.get_channels():
            await SHADOWEDTOMB.req_user(cid, uid)
    except Exception as e:
        logger.debug(f"[fsub] join request record error: {e}")


@Client.on_message(filters.command("addfsub") & _admin_or_sudo_filter())
async def add_fsub_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "addfsub"):
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        return await message.reply(
            "<blockquote><b>ᴜsᴀɢᴇ</b> : <code>/addfsub &lt;channel_id or @username&gt;</code></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    raw = parts[1].strip()
    target = int(raw) if raw.lstrip("-").isdigit() else raw

    try:
        chat = await client.get_chat(target)
        cid = chat.id
    except Exception as e:
        return await message.reply(
            f"<blockquote>✗ Could not access channel: <code>{html.escape(str(e))}</code></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    if await SHADOWEDTOMB.channel_exist(cid):
        return await message.reply(
            f"<blockquote>ⓘ Channel <code>{cid}</code> is already in Force-Sub.</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=_close_kb(),
        )

    await SHADOWEDTOMB.add_channel(cid)
    fsub_svc.invalidate_channel(cid)
    title = html.escape(getattr(chat, "title", None) or str(cid))
    await message.reply(
        f"<blockquote>✓ Added <b>{title}</b> (<code>{cid}</code>) to Force-Sub.</blockquote>",
        parse_mode=ParseMode.HTML,
        reply_markup=_close_kb(),
    )


@Client.on_message(filters.command(["remfsub", "delfsub"]) & _admin_or_sudo_filter())
async def rem_fsub_cmd(_, message: Message):
    if _on_cooldown(message.from_user.id, "remfsub"):
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().lstrip("-").isdigit():
        return await message.reply(
            "<blockquote><b>ᴜsᴀɢᴇ</b> : <code>/remfsub &lt;channel_id&gt;</code></blockquote>",
            parse_mode=ParseMode.HTML,
        )

    cid = int(parts[1].strip())
    if not await SHADOWEDTOMB.channel_exist(cid):
        return await message.reply(
            f"<blockquote>ⓘ Channel <code>{cid}</code> is not in Force-Sub.</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=_close_kb(),
        )

    await SHADOWEDTOMB.rem_channel(cid)
    fsub_svc.invalidate_channel(cid)
    await message.reply(
        f"<blockquote>✓ Removed <code>{cid}</code> from Force-Sub.</blockquote>",
        parse_mode=ParseMode.HTML,
        reply_markup=_close_kb(),
    )


@Client.on_message(filters.command(["listfsub", "channels"]) & _admin_or_sudo_filter())
async def list_fsub_cmd(client: Client, message: Message):
    if _on_cooldown(message.from_user.id, "listfsub"):
        return

    text, markup = await _render_fsub_list_page(client, 1)
    try:
        if FSUB_LIST_PHOTO:
            return await message.reply_photo(
                photo=FSUB_LIST_PHOTO,
                caption=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        pass
    await message.reply(text, reply_markup=markup, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


@Client.on_message(filters.command("reqfsub") & _admin_or_sudo_filter())
async def req_fsub_cmd(_, message: Message):
    if _on_cooldown(message.from_user.id, "reqfsub"):
        return

    enabled = await SHADOWEDTOMB.get_request_fsub()
    caption, markup = _reqfsub_markup(enabled)
    try:
        if REQFSUB_PHOTO:
            return await message.reply_photo(
                photo=REQFSUB_PHOTO,
                caption=caption,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        pass
    await message.reply(caption, reply_markup=markup, parse_mode=ParseMode.HTML)


@Client.on_callback_query(filters.regex(r"^fsub:list:(\d+)$"))
async def fsub_list_page_cb(client: Client, cq: CallbackQuery):
    if not await admin_svc.is_admin(cq.from_user.id):
        return await cq.answer("Admin access required.", show_alert=True)

    page = int(cq.matches[0].group(1))
    text, markup = await _render_fsub_list_page(client, page)
    await safe_edit(cq.message, text, reply_markup=markup, parse_mode=ParseMode.HTML)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^fsub:req_toggle$"))
async def fsub_req_toggle_cb(_, cq: CallbackQuery):
    if not await admin_svc.is_admin(cq.from_user.id):
        return await cq.answer("Admin access required.", show_alert=True)

    new_val = not await SHADOWEDTOMB.get_request_fsub()
    await SHADOWEDTOMB.set_request_fsub(new_val)
    fsub_svc._invite_cache.clear()
    caption, markup = _reqfsub_markup(new_val)
    await safe_edit(cq.message, caption, reply_markup=markup, parse_mode=ParseMode.HTML)
    await cq.answer("Updated.")


@Client.on_callback_query(filters.regex(r"^fsub:recheck$"))
async def fsub_recheck_cb(client: Client, cq: CallbackQuery):
    decision = await fsub_svc.check_access(client, cq.from_user.id)
    if decision.outcome == AccessOutcome.ALLOW:
        await safe_delete_message(cq)
        await cq.answer("Verified! You can continue now.", show_alert=True)
    else:
        await cq.answer("Please join all required channels first.", show_alert=True)


@Client.on_callback_query(filters.regex(r"^fsub:close$"))
async def fsub_close_cb(_, cq: CallbackQuery):
    await safe_delete_message(cq)
    try:
        await cq.answer()
    except Exception:
        pass


__all__ = ["fsub_svc", "AccessOutcome", "VerificationDecision"]
