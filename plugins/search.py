# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.

from __future__ import annotations

import logging
import re
import time
import unicodedata
import uuid
from typing import Optional, List, Dict, Any, Tuple

from pyrogram import Client, filters
from pyrogram.enums import ParseMode, ButtonStyle, ChatType
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Message,
    CallbackQuery,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions
)

from bot import Bot
from database.database import (
    get_all_managed_posts,
    get_managed_post,
    total_indexed_posts_count
)
from plugins.managepost import safe_edit_panel, NO_PREVIEW

logger = logging.getLogger(__name__)

SEARCH_PIC = "https://iili.io/nwKpjn4.jpg"
SEARCH_PAGE_SIZE = 6
SESSION_TTL_SEC = 3600.0  # 1 hour cache

# In-memory search session cache: search_id -> {"query": str, "posts": List[dict], "sort": str, "ts": float}
_search_sessions: Dict[str, Dict[str, Any]] = {}

# Active DM search wizard states: user_id -> {"expires_at": float}
_search_user_states: Dict[int, Dict[str, Any]] = {}


def _cleanup_old_sessions():
    """Removes search sessions older than 1 hour to keep memory bounded."""
    now = time.time()
    if len(_search_sessions) > 500:
        expired = [sid for sid, data in _search_sessions.items() if now - data.get("ts", 0) > SESSION_TTL_SEC]
        for sid in expired:
            _search_sessions.pop(sid, None)

    if len(_search_user_states) > 500:
        expired_users = [uid for uid, data in _search_user_states.items() if now > data.get("expires_at", 0)]
        for uid in expired_users:
            _search_user_states.pop(uid, None)


# ==============================================================================
# ADVANCED DAMERAU-LEVENSHTEIN FUZZY MATCHING ENGINE
# ==============================================================================

def damerau_levenshtein_ratio(s1: str, s2: str) -> float:
    """
    Computes Damerau-Levenshtein similarity ratio (0.0 to 1.0) with transposition support.
    Ultra-fast dynamic programming matrix.
    """
    s1, s2 = s1.lower(), s2.lower()
    if s1 == s2:
        return 1.0
    len1, len2 = len(s1), len(s2)
    if not len1 or not len2:
        return 0.0

    d: Dict[Tuple[int, int], int] = {}
    for i in range(-1, len1 + 1):
        d[(i, -1)] = i + 1
    for j in range(-1, len2 + 1):
        d[(-1, j)] = j + 1

    for i in range(len1):
        for j in range(len2):
            cost = 0 if s1[i] == s2[j] else 1
            d[(i, j)] = min(
                d[(i - 1, j)] + 1,        # deletion
                d[(i, j - 1)] + 1,        # insertion
                d[(i - 1, j - 1)] + cost  # substitution
            )
            if i and j and s1[i] == s2[j - 1] and s1[i - 1] == s2[j]:
                d[(i, j)] = min(d[(i, j)], d[(i - 2, j - 2)] + cost)  # transposition

    dist = d[(len1 - 1, len2 - 1)]
    return 1.0 - (dist / max(len1, len2))


def calculate_relevance(query: str, post: dict) -> float:
    """
    Calculates multi-tier match relevance score (0.0 to 1000.0) for a post.
    Enforces word-boundaries and exact token matching so short queries
    like 'hi' never match internal substrings inside words like 'hides'.
    """
    title = unicodedata.normalize('NFKD', str(post.get("index_title") or post.get("name") or "")).lower().strip()
    name = unicodedata.normalize('NFKD', str(post.get("name") or "")).lower().strip()
    cat = unicodedata.normalize('NFKD', str(post.get("category") or "")).lower().strip()
    q = unicodedata.normalize('NFKD', query).lower().strip()

    if not q:
        return 0.0

    # 1. Exact full match on title or name (Absolute Top Priority)
    if q == title or q == name:
        return 1000.0

    # 2. Whole title starts with query phrase (e.g. "alya" starts "Alya Sometimes...")
    if title.startswith(q) or name.startswith(q):
        return 850.0

    # 3. Whole phrase boundary match (e.g. "sometimes hides" or "russian" as whole words)
    pattern = r'\b' + re.escape(q) + r'\b'
    if re.search(pattern, title) or re.search(pattern, name):
        return 700.0

    # 4. Token / Word matching
    q_words = [w for w in re.split(r'\W+', q) if w]
    post_words = [w for w in re.split(r'\W+', f"{title} {name}") if w]
    if not q_words or not post_words:
        return 0.0

    matched = 0
    fuzzy_matches = 0
    for qw in q_words:
        if qw in post_words:
            matched += 1
        elif len(qw) >= 3 and any(pw.startswith(qw) for pw in post_words):
            # Prefix match allowed ONLY for tokens of at least 3 letters
            matched += 1
        elif len(qw) >= 4:
            # Fuzzy typo tolerance for words with 4+ letters (e.g. "rusian" -> "russian", "alay" -> "alya")
            best_fuzzy = max((damerau_levenshtein_ratio(qw, pw) for pw in post_words), default=0.0)
            if best_fuzzy >= 0.75:
                matched += 1
                fuzzy_matches += 1

    if matched == len(q_words):
        # All query words matched!
        base_score = 550.0 if fuzzy_matches == 0 else 450.0
        return base_score + (len(q_words) * 20.0)
    elif len(q_words) > 1 and (matched / len(q_words)) >= 0.5:
        # Partial multi-word match
        return 300.0 * (matched / len(q_words))

    # 5. Category exact or prefix match
    if q == cat or (len(q) >= 3 and cat.startswith(q)):
        return 150.0

    return 0.0


def find_fuzzy_suggestion(query: str, posts: List[dict]) -> Tuple[Optional[dict], float]:
    """
    Finds the closest fuzzy match suggestion when 0 direct matches are found.
    Allows typo auto-suggestions like 'alay' -> 'Alya Sometimes Hides Her feelings in Russian'.
    """
    q_clean = unicodedata.normalize('NFKD', query).lower().strip()
    if not q_clean or len(q_clean) < 3:
        return None, 0.0

    best_ratio = 0.0
    best_post = None

    for p in posts:
        name = unicodedata.normalize('NFKD', str(p.get("index_title") or p.get("name") or "")).lower().strip()
        r = damerau_levenshtein_ratio(q_clean, name)
        # Check against individual words
        for w in re.split(r'\W+', name):
            if len(w) >= 3:
                wr = damerau_levenshtein_ratio(q_clean, w)
                if wr > r:
                    r = wr
        if r > best_ratio:
            best_ratio = r
            best_post = p

    if best_ratio >= 0.65:
        return best_post, best_ratio
    return None, 0.0


async def search_posts(query: str, sort_by: str = "rel") -> List[dict]:
    """
    Retrieves all managed posts and ranks them by relevance to the query.
    Supports sort_by: 'rel' (Relevance), 'az' (Alphabetical), 'new' (Newest).
    """
    all_posts = await get_all_managed_posts()
    scored = []
    for p in all_posts:
        score = calculate_relevance(query, p)
        if score > 0.0:
            scored.append((score, p))

    if sort_by == "az":
        scored.sort(
            key=lambda item: unicodedata.normalize('NFKD', str(item[1].get("index_title") or item[1].get("name") or "")).lower()
        )
    elif sort_by == "new":
        scored.sort(
            key=lambda item: str(item[1].get("created_at") or item[1].get("_id")),
            reverse=True
        )
    else:  # 'rel' (Default relevance score)
        scored.sort(
            key=lambda item: (
                -item[0],
                unicodedata.normalize('NFKD', str(item[1].get("index_title") or item[1].get("name") or "")).lower()
            )
        )

    return [item[1] for item in scored]


# ==============================================================================
# KEYBOARD BUILDERS
# ==============================================================================

def build_search_keyboard(
    search_id: str,
    posts: List[dict],
    page: int = 0,
    sort_by: str = "rel"
) -> InlineKeyboardMarkup:
    """Builds interactive inline keyboard with pagination, live sorting, and index integration."""
    total_items = len(posts)
    total_pages = max(1, (total_items + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    start = page * SEARCH_PAGE_SIZE
    page_items = posts[start:start + SEARCH_PAGE_SIZE]

    keyboard = []
    for p in page_items:
        pid = p["_id"]
        title = p.get("index_title") or p.get("name")
        cat = p.get("category")
        badge = f" • [{cat}]" if cat else ""
        button_label = f"{title}{badge}"
        keyboard.append([
            InlineKeyboardButton(button_label, callback_data=f"idx_send:{pid}")
        ])

    # Pagination controls
    if total_pages > 1:
        prev_p = page - 1 if page > 0 else total_pages - 1
        next_p = page + 1 if page < total_pages - 1 else 0
        keyboard.append([
            InlineKeyboardButton("‹‹", callback_data=f"sch:{search_id}:{prev_p}:{sort_by}", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="idx_noop"),
            InlineKeyboardButton("››", callback_data=f"sch:{search_id}:{next_p}:{sort_by}", style=ButtonStyle.PRIMARY)
        ])

    # Dynamic sorting controls row
    rel_mark = "• ʀᴇʟᴇᴠᴀɴᴄᴇ •" if sort_by == "rel" else "ʀᴇʟᴇᴠᴀɴᴄᴇ"
    az_mark = "• ᴀ-ᴢ •" if sort_by == "az" else "ᴀ-ᴢ"
    new_mark = "• ɴᴇᴡᴇsᴛ •" if sort_by == "new" else "ɴᴇᴡᴇsᴛ"
    keyboard.append([
        InlineKeyboardButton(rel_mark, callback_data=f"sch_sort:{search_id}:rel:{page}"),
        InlineKeyboardButton(az_mark, callback_data=f"sch_sort:{search_id}:az:{page}"),
        InlineKeyboardButton(new_mark, callback_data=f"sch_sort:{search_id}:new:{page}")
    ])

    # Bottom navigation row
    keyboard.append([
        InlineKeyboardButton("ʙʀᴏᴡsᴇ ɪɴᴅᴇ𝗫", callback_data="idx_cats", style=ButtonStyle.PRIMARY),
        InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
    ])
    return InlineKeyboardMarkup(keyboard)


# ==============================================================================
# SEARCH EXECUTION & RESPONSE DISPATCHER
# ==============================================================================

async def execute_search_and_reply(
    client: Bot,
    message: Message,
    query: str,
    sort_by: str = "rel"
):
    """Executes a search query, measures latency, and sends formatted rich media response."""
    _cleanup_old_sessions()
    t_start = time.perf_counter()

    results = await search_posts(query, sort_by=sort_by)
    duration_ms = (time.perf_counter() - t_start) * 1000.0
    total_results = len(results)

    if total_results == 0:
        all_posts = await get_all_managed_posts()
        suggestion, ratio = find_fuzzy_suggestion(query, all_posts)

        caption_lines = [
            "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 — 𝗡𝗢 𝗥𝗘𝗦𝗨𝗟𝗧𝗦</b>\n",
            f"<blockquote>◍ <b>ǫᴜᴇʀʏ</b> : <code>{query}</code>",
            f"◍ <b>ᴍᴀᴛᴄʜᴇs ғᴏᴜɴᴅ</b> : 0",
            f"◍ <b>sᴘᴇᴇᴅ</b> : <code>{duration_ms:.2f}ms</code></blockquote>"
        ]

        buttons = []
        if suggestion:
            s_title = suggestion.get("index_title") or suggestion.get("name")
            s_id = suggestion["_id"]
            caption_lines.append(f"\n<blockquote>◍ <b>ᴅɪᴅ ʏᴏᴜ ᴍᴇᴀɴ:</b> <code>{s_title}</code>?</blockquote>")
            buttons.append([
                InlineKeyboardButton(str(s_title), callback_data=f"idx_send:{s_id}", style=ButtonStyle.PRIMARY)
            ])

        caption_lines.append("\n<blockquote>≡ ᴛʀʏ ᴀ ᴅɪғғᴇʀᴇɴᴛ ᴋᴇʏᴡᴏʀᴅ ᴏʀ ʙʀᴏᴡsᴇ ᴛʜᴇ ᴄᴀᴛᴇɢᴏʀɪᴇs ʙᴇʟᴏᴡ.</blockquote>")
        caption = "\n".join(caption_lines)

        buttons.append([
            InlineKeyboardButton("ʙʀᴏᴡsᴇ ɪɴᴅᴇ𝗫", callback_data="idx_cats", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
        ])
        markup = InlineKeyboardMarkup(buttons)

        try:
            return await message.reply_photo(
                photo=SEARCH_PIC,
                caption=caption,
                reply_markup=markup,
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.warning(f"[search] reply_photo failed ({e}), falling back to text")
            return await message.reply(
                caption,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )

    # Store search session for instant pagination & sorting
    search_id = uuid.uuid4().hex[:8]
    _search_sessions[search_id] = {
        "query": query,
        "posts": results,
        "sort": sort_by,
        "ts": time.time()
    }

    total_pages = max(1, (total_results + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
    sort_label = "Relevance" if sort_by == "rel" else ("A-Z" if sort_by == "az" else "Newest")

    caption = (
        "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 𝗣𝗥𝗢</b>\n\n"
        f"<blockquote>◍ <b>ǫᴜᴇʀʏ</b> : <code>{query}</code>\n"
        f"◍ <b>ᴍᴀᴛᴄʜᴇs ғᴏᴜɴᴅ</b> : {total_results}\n"
        f"◍ <b>sᴘᴇᴇᴅ</b> : <code>{duration_ms:.2f}ms</code>\n"
        f"◍ <b>sᴏʀᴛ</b> : <code>{sort_label}</code>\n"
        f"◍ <b>ᴘᴀɢᴇ</b> : 1/{total_pages}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴘᴏsᴛ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴄᴇɪᴠᴇ ɪᴛs ᴄᴏɴᴛᴇɴᴛ:</blockquote>"
    )
    markup = build_search_keyboard(search_id, results, page=0, sort_by=sort_by)

    sent_panel = None
    try:
        sent_panel = await message.reply_photo(
            photo=SEARCH_PIC,
            caption=caption,
            reply_markup=markup,
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        logger.warning(f"[search] reply_photo failed ({e}), falling back to text")
        sent_panel = await message.reply(
            caption,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW
        )

    if sent_panel:
        try:
            from plugins.autodel import autodel_svc
            autodel_enabled, autodel_timer = await autodel_svc.get_settings()
            if autodel_enabled and autodel_timer > 0:
                from database.database import SHADOWEDTOMB
                msg_ids = [sent_panel.id]
                if message.chat and message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
                    msg_ids.append(message.id)
                await SHADOWEDTOMB.schedule_auto_delete(
                    chat_id=message.chat.id,
                    message_ids=msg_ids,
                    delay=autodel_timer,
                    client=client
                )
        except Exception as ad_err:
            logger.debug(f"[search] autodel schedule error: {ad_err}")


# ==============================================================================
# COMMANDS & INTERACTIVE HANDLERS
# ==============================================================================

@Bot.on_message(filters.command(['search', 'find']))
async def search_command(client: Bot, message: Message):
    """
    Public search command: searches across all managed directory posts.
    Usage: /search <query>
    """
    parts = message.text.split(None, 1) if message.text else []
    query = parts[1].strip() if len(parts) > 1 else ""

    user_id = message.from_user.id if message.from_user else None
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            action_data = {"command": "search", "query": query} if query else {"command": "search"}
            return await fsub_svc.render_not_joined(
                client,
                message,
                decision=decision,
                action_data=action_data
            )

    # If no query provided, show interactive search wizard
    if not query:
        uid = message.from_user.id if message.from_user else None
        if uid and message.chat.type.name == "PRIVATE":
            _search_user_states[uid] = {"expires_at": time.time() + 180}

        total_indexed = await total_indexed_posts_count()
        caption = (
            "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 𝗣𝗥𝗢</b>\n\n"
            "<blockquote>◍ <b>ʜᴏᴡ ᴛᴏ sᴇᴀʀᴄʜ</b> : <code>/search &lt;query&gt;</code>\n"
            "◍ <b>ᴇxᴀᴍᴘʟᴇ</b> : <code>/search alya</code>\n"
            f"◍ <b>ᴛᴏᴛᴀʟ ɪɴᴅᴇxᴇᴅ</b> : {total_indexed} ᴘᴏsᴛs</blockquote>\n"
            "<blockquote>◍ <b>ɪɴᴛᴇʀᴀᴄᴛɪᴠᴇ ᴍᴏᴅᴇ:</b> sᴇɴᴅ ᴀɴʏ ᴛɪᴛʟᴇ ᴏʀ ᴋᴇʏᴡᴏʀᴅ ɴᴏᴡ ɪɴ ᴄʜᴀᴛ ᴛᴏ sᴇᴀʀᴄʜ ɪɴsᴛᴀɴᴛʟʏ!</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("ʙʀᴏᴡsᴇ ɪɴᴅᴇ𝗫", callback_data="idx_cats", style=ButtonStyle.PRIMARY)],
            [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
        ])
        sent_wiz = None
        try:
            sent_wiz = await message.reply_photo(
                photo=SEARCH_PIC,
                caption=caption,
                reply_markup=markup,
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.warning(f"[search] reply_photo failed ({e}), falling back to text")
            sent_wiz = await message.reply(
                caption,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )

        if sent_wiz:
            try:
                from plugins.autodel import autodel_svc
                autodel_enabled, autodel_timer = await autodel_svc.get_settings()
                if autodel_enabled and autodel_timer > 0:
                    from database.database import SHADOWEDTOMB
                    msg_ids = [sent_wiz.id]
                    if message.chat and message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
                        msg_ids.append(message.id)
                    await SHADOWEDTOMB.schedule_auto_delete(
                        chat_id=message.chat.id,
                        message_ids=msg_ids,
                        delay=autodel_timer,
                        client=client
                    )
            except Exception:
                pass
        return

    await execute_search_and_reply(client, message, query)


@Bot.on_message(filters.private & ~filters.bot & ~filters.command(['search', 'find', 'start', 'index', 'cancel', 'managepost', 'stats', 'ping', 'help']), group=9)
async def handle_dm_interactive_search(client: Bot, message: Message):
    """
    Interactive search listener: allows sending raw text in DM when search wizard is active.
    """
    uid = message.from_user.id if message.from_user else None
    if not uid or uid not in _search_user_states:
        return

    from plugins.fsub import fsub_svc
    decision = await fsub_svc.check_access(client, uid)
    if decision.outcome.name != "ALLOW":
        return await fsub_svc.render_not_joined(
            client,
            message,
            decision=decision,
            action_data={"command": "search"}
        )

    state = _search_user_states.pop(uid, None)
    if not state or time.time() > state.get("expires_at", 0):
        return

    query = (message.text or "").strip()
    if not query or query.startswith("/"):
        return

    await execute_search_and_reply(client, message, query)


# ==============================================================================
# CALLBACK QUERY CONTROLLERS
# ==============================================================================

@Bot.on_callback_query(filters.regex(r"^sch:([a-zA-Z0-9_-]+):(\d+)(?::([a-z]+))?$"))
async def cb_search_page(client: Bot, callback_query: CallbackQuery):
    """Handles pagination for search results."""
    match = callback_query.matches[0]
    user_id = callback_query.from_user.id if callback_query.from_user else None
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            await callback_query.answer("ⓘ ʏᴏᴜ ᴍᴜsᴛ sᴜʙsᴄʀɪʙᴇ ᴛᴏ ᴏᴜʀ ᴄʜᴀɴɴᴇʟs ғɪʀsᴛ!", show_alert=True)
            return await fsub_svc.render_not_joined(
                client,
                callback_query.message,
                user_id=user_id,
                decision=decision,
                action_data={"command": "search"}
            )

    search_id = match.group(1)
    page = int(match.group(2))
    sort_by = match.group(3) or "rel"

    session = _search_sessions.get(search_id)
    if not session:
        return await callback_query.answer("ⓘ sᴇᴀʀᴄʜ sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ. ᴘʟᴇᴀsᴇ sᴇᴀʀᴄʜ ᴀɢᴀɪɴ!", show_alert=True)

    query = session["query"]
    results = session["posts"]
    total_results = len(results)
    total_pages = max(1, (total_results + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    sort_label = "Relevance" if sort_by == "rel" else ("A-Z" if sort_by == "az" else "Newest")

    caption = (
        "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 𝗣𝗥𝗢</b>\n\n"
        f"<blockquote>◍ <b>ǫᴜᴇʀʏ</b> : <code>{query}</code>\n"
        f"◍ <b>ᴍᴀᴛᴄʜᴇs ғᴏᴜɴᴅ</b> : {total_results}\n"
        f"◍ <b>sᴏʀᴛ</b> : <code>{sort_label}</code>\n"
        f"◍ <b>ᴘᴀɢᴇ</b> : {page + 1}/{total_pages}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴘᴏsᴛ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴄᴇɪᴠᴇ ɪᴛs ᴄᴏɴᴛᴇɴᴛ:</blockquote>"
    )
    markup = build_search_keyboard(search_id, results, page=page, sort_by=sort_by)
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^sch_sort:([a-zA-Z0-9_-]+):([a-z]+):(\d+)$"))
async def cb_search_sort(client: Bot, callback_query: CallbackQuery):
    """Handles on-the-fly result sorting (Relevance, A-Z, Newest)."""
    match = callback_query.matches[0]
    user_id = callback_query.from_user.id if callback_query.from_user else None
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            await callback_query.answer("ⓘ ʏᴏᴜ ᴍᴜsᴛ sᴜʙsᴄʀɪʙᴇ ᴛᴏ ᴏᴜʀ ᴄʜᴀɴɴᴇʟs ғɪʀsᴛ!", show_alert=True)
            return await fsub_svc.render_not_joined(
                client,
                callback_query.message,
                user_id=user_id,
                decision=decision,
                action_data={"command": "search"}
            )

    search_id = match.group(1)
    new_sort = match.group(2)
    page = int(match.group(3))

    session = _search_sessions.get(search_id)
    if not session:
        return await callback_query.answer("ⓘ sᴇᴀʀᴄʜ sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ. ᴘʟᴇᴀsᴇ sᴇᴀʀᴄʜ ᴀɢᴀɪɴ!", show_alert=True)

    query = session["query"]
    # Re-sort posts
    sorted_posts = await search_posts(query, sort_by=new_sort)
    session["posts"] = sorted_posts
    session["sort"] = new_sort

    total_results = len(sorted_posts)
    total_pages = max(1, (total_results + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    sort_label = "Relevance" if new_sort == "rel" else ("A-Z" if new_sort == "az" else "Newest")

    caption = (
        "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 𝗣𝗥𝗢</b>\n\n"
        f"<blockquote>◍ <b>ǫᴜᴇʀʏ</b> : <code>{query}</code>\n"
        f"◍ <b>ᴍᴀᴛᴄʜᴇs ғᴏᴜɴᴅ</b> : {total_results}\n"
        f"◍ <b>sᴏʀᴛ</b> : <code>{sort_label}</code>\n"
        f"◍ <b>ᴘᴀɢᴇ</b> : {page + 1}/{total_pages}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴘᴏsᴛ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴄᴇɪᴠᴇ ɪᴛs ᴄᴏɴᴛᴇɴᴛ:</blockquote>"
    )
    markup = build_search_keyboard(search_id, sorted_posts, page=page, sort_by=new_sort)
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer(f"sᴏʀᴛᴇᴅ ʙʏ {sort_label.upper()}!")


@Bot.on_callback_query(filters.regex(r"^idx_search_prompt$"))
async def cb_idx_search_prompt(client: Bot, callback_query: CallbackQuery):
    """Renders interactive search guidance prompt from /index panel."""
    uid = callback_query.from_user.id if callback_query.from_user else None
    if uid:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, uid)
        if decision.outcome.name != "ALLOW":
            await callback_query.answer("ⓘ ʏᴏᴜ ᴍᴜsᴛ sᴜʙsᴄʀɪʙᴇ ᴛᴏ ᴏᴜʀ ᴄʜᴀɴɴᴇʟs ғɪʀsᴛ!", show_alert=True)
            return await fsub_svc.render_not_joined(
                client,
                callback_query.message,
                user_id=uid,
                decision=decision,
                action_data={"command": "search"}
            )
    if uid and callback_query.message.chat.type.name == "PRIVATE":
        _search_user_states[uid] = {"expires_at": time.time() + 180}

    total_indexed = await total_indexed_posts_count()
    caption = (
        "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 𝗣𝗥𝗢</b>\n\n"
        "<blockquote>◍ <b>ʜᴏᴡ ᴛᴏ sᴇᴀʀᴄʜ:</b>\n"
        "ᴛʏᴘᴇ <code>/search &lt;query&gt;</code> ɪɴ ᴄʜᴀᴛ ᴛᴏ ғɪɴᴅ ᴀɴʏ ᴘᴏsᴛ ɪɴsᴛᴀɴᴛʟʏ!\n"
        "◍ <b>ᴇxᴀᴍᴘʟᴇ</b> : <code>/search alya</code>\n"
        f"◍ <b>ᴛᴏᴛᴀʟ ɪɴᴅᴇxᴇᴅ</b> : {total_indexed} ᴘᴏsᴛs</blockquote>\n"
        "<blockquote>◍ <b>ɪɴᴛᴇʀᴀᴄᴛɪᴠᴇ ᴍᴏᴅᴇ:</b> sᴇɴᴅ ᴀɴʏ ᴛɪᴛʟᴇ ᴏʀ ᴋᴇʏᴡᴏʀᴅ ɴᴏᴡ ɪɴ ᴄʜᴀᴛ!</blockquote>"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("‹‹ ʙᴀᴄᴋ ᴛᴏ ɪɴᴅᴇ𝗫", callback_data="idx_cats", style=ButtonStyle.PRIMARY)],
        [InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)]
    ])
    await safe_edit_panel(callback_query.message, caption, markup)
    await callback_query.answer()


# ==============================================================================
# TELEGRAM INLINE QUERY ENGINE (@BotUsername <query>)
# ==============================================================================

@Bot.on_inline_query()
async def inline_search_handler(client: Bot, inline_query: InlineQuery):
    """
    Enables searching the directory directly from any chat or group via inline mode.
    Example: @YourBot alya
    """
    raw_query = inline_query.query.strip()
    user_id = inline_query.from_user.id if inline_query.from_user else None
    if user_id:
        from plugins.fsub import fsub_svc
        decision = await fsub_svc.check_access(client, user_id)
        if decision.outcome.name != "ALLOW":
            bot_username = client.me.username if (client and client.me) else "bot"
            fsub_article = InlineQueryResultArticle(
                id="fsub_required",
                title="Sᴜʙsᴄʀɪᴘᴛɪᴏɴ Rᴇǫᴜɪʀᴇᴅ",
                description="Click here to join the required channels to unlock search.",
                thumb_url=SEARCH_PIC,
                input_message_content=InputTextMessageContent(
                    message_text=(
                        "✦ <b>𝗦𝗨𝗕𝗦𝗖𝗥𝗜𝗣𝗧𝗜𝗢𝗡 𝗥𝗘𝗤𝗨𝗜𝗥𝗘𝗗</b>\n\n"
                        "<blockquote>≡ ʏᴏᴜ ᴍᴜsᴛ ᴊᴏɪɴ ᴏᴜʀ ᴏғғɪᴄɪᴀʟ ᴄʜᴀɴɴᴇʟs ᴛᴏ ᴜsᴇ sᴇᴀʀᴄʜ.</blockquote>\n"
                        f"<blockquote>›› ᴄʟɪᴄᴋ /start ᴛᴏ ᴠᴇʀɪғʏ ʏᴏᴜʀ ᴍᴇᴍʙᴇʀsʜɪᴘ.</blockquote>"
                    ),
                    parse_mode=ParseMode.HTML
                ),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("ᴜɴʟᴏᴄᴋ ᴀᴄᴄᴇss", url=f"https://t.me/{bot_username}?start=fsub")]
                ])
            )
            return await inline_query.answer(
                results=[fsub_article],
                cache_time=5,
                is_personal=True,
                switch_pm_text="ᴊᴏɪɴ ᴄʜᴀɴɴᴇʟs ᴛᴏ sᴇᴀʀᴄʜ",
                switch_pm_parameter="fsub"
            )

    all_posts = await get_all_managed_posts()

    if not raw_query:
        # Show top 10 most recent posts when query is empty
        display_posts = all_posts[:10]
    else:
        display_posts = await search_posts(raw_query, sort_by="rel")
        display_posts = display_posts[:20]

    articles = []
    bot_username = client.me.username if (client and client.me) else "bot"

    for p in display_posts:
        pid = p["_id"]
        title = p.get("index_title") or p.get("name")
        cat = p.get("category") or "General"
        description = f"Category: {cat} • Click to send"

        card_text = (
            f"✦ <b>{title}</b>\n\n"
            f"<blockquote>◍ <b>ᴄᴀᴛᴇɢᴏʀʏ</b> : {cat}\n"
            "◍ <b>sᴛᴀᴛᴜs</b> : ᴠᴇʀɪғɪᴇᴅ ɪɴᴅᴇx ᴘᴏsᴛ</blockquote>\n"
            "<blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ᴛᴏ ᴀᴄᴄᴇss ᴛʜɪs ᴘᴏsᴛ:</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("ɢᴇᴛ ᴘᴏsᴛ", callback_data=f"idx_send:{pid}")]
        ])

        articles.append(
            InlineQueryResultArticle(
                id=str(pid),
                title=str(title),
                description=description,
                thumb_url=SEARCH_PIC,
                input_message_content=InputTextMessageContent(
                    message_text=card_text,
                    parse_mode=ParseMode.HTML
                ),
                reply_markup=markup
            )
        )

    await inline_query.answer(
        results=articles,
        cache_time=15,
        is_personal=True,
        switch_pm_text="sᴇᴀʀᴄʜ ᴅɪʀᴇᴄᴛᴏʀʏ",
        switch_pm_parameter="search"
    )
