# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Licensed under the REXY V14-Pro Proprietary License.
# Unauthorized use, redistribution, or commercial deployment is prohibited.

from __future__ import annotations

import asyncio
import datetime
import html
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
)

from bot import Bot
from database.database import (
    get_all_managed_posts,
    total_indexed_posts_count
)
from plugins.managepost import safe_edit_panel, NO_PREVIEW

logger = logging.getLogger(__name__)

SEARCH_PIC = "https://iili.io/nwKpjn4.jpg"
SEARCH_PAGE_SIZE = 6
SESSION_TTL_SEC = 3600.0  # 1 hour sliding TTL cache
MAX_SESSIONS = 1000
MAX_QUERY_LEN = 100
POSTS_CACHE_TTL = 15.0   # 15s cache to eliminate duplicate DB scans across concurrent searches

# In-memory search session cache: search_id -> {"query": str, "scored": List[Tuple[float, dict]], "posts": List[dict], "sort": str, "ts": float, "last_active": float}
_search_sessions: Dict[str, Dict[str, Any]] = {}

# Active DM search wizard states: user_id -> {"expires_at": float}
_search_user_states: Dict[int, Dict[str, Any]] = {}

# Lightweight posts cache to avoid repeated full-table scans
_posts_cache: Optional[Tuple[List[dict], float]] = None
_posts_cache_lock = asyncio.Lock()


# ==============================================================================
# CACHING & SESSION LIFE-CYCLE ENGINE
# ==============================================================================

async def get_searchable_posts() -> List[dict]:
    """Retrieves all managed posts with lightweight TTL single-flight caching."""
    global _posts_cache
    now = time.time()
    if _posts_cache and (now - _posts_cache[1]) < POSTS_CACHE_TTL:
        return _posts_cache[0]

    async with _posts_cache_lock:
        now = time.time()
        if _posts_cache and (now - _posts_cache[1]) < POSTS_CACHE_TTL:
            return _posts_cache[0]
        try:
            posts = await get_all_managed_posts()
            # Capture timestamp after retrieval completes so DB latency doesn't consume TTL
            _posts_cache = (posts, time.time())
            return posts
        except Exception as e:
            logger.error(f"[search] Failed to fetch searchable posts: {e}")
            return _posts_cache[0] if _posts_cache else []


def invalidate_search_cache() -> None:
    """Invalidates the in-memory posts cache when posts are modified."""
    global _posts_cache
    _posts_cache = None


def _cleanup_expired_sessions() -> None:
    """Purges expired search sessions and DM wizard states, with balanced LRU eviction."""
    now = time.time()
    expired_sids = [
        sid for sid, data in _search_sessions.items()
        if (now - data.get("last_active", data.get("ts", 0))) > SESSION_TTL_SEC
    ]
    for sid in expired_sids:
        _search_sessions.pop(sid, None)

    expired_uids = [
        uid for uid, data in _search_user_states.items()
        if now > data.get("expires_at", 0)
    ]
    for uid in expired_uids:
        _search_user_states.pop(uid, None)

    # Precise LRU eviction: remove only excess entries + modest safety buffer
    if len(_search_sessions) > MAX_SESSIONS:
        excess = len(_search_sessions) - MAX_SESSIONS + 10
        sorted_sids = sorted(
            _search_sessions.keys(),
            key=lambda k: _search_sessions[k].get("last_active", 0)
        )
        for sid in sorted_sids[:excess]:
            _search_sessions.pop(sid, None)


def get_session(search_id: str) -> Optional[Dict[str, Any]]:
    """Retrieves an active search session, validating TTL and updating last_active."""
    session = _search_sessions.get(search_id)
    if not session:
        return None
    now = time.time()
    if (now - session.get("last_active", session.get("ts", 0))) > SESSION_TTL_SEC:
        _search_sessions.pop(search_id, None)
        return None
    session["last_active"] = now
    return session


def _post_timestamp(post: dict) -> float:
    """Extracts a reliable, comparable Unix timestamp from post record across all formats."""
    cat = post.get("created_at")
    if isinstance(cat, (int, float)):
        return float(cat)
    if hasattr(cat, "timestamp"):
        try:
            return cat.timestamp()
        except Exception:
            pass
    if isinstance(cat, str) and cat:
        try:
            clean_str = cat.replace("Z", "+00:00").replace(" ", "T")
            return datetime.datetime.fromisoformat(clean_str).timestamp()
        except Exception:
            pass
    oid = post.get("_id")
    if hasattr(oid, "generation_time"):
        try:
            return oid.generation_time.timestamp()
        except Exception:
            pass
    elif isinstance(oid, str) and len(oid) == 24:
        try:
            from bson import ObjectId
            return ObjectId(oid).generation_time.timestamp()
        except Exception:
            pass
    return 0.0


# ==============================================================================
# OPTIMIZED DAMERAU-LEVENSHTEIN & RELEVANCE ENGINE
# ==============================================================================

def damerau_levenshtein_ratio(s1: str, s2: str) -> float:
    """
    Computes Optimal String Alignment (restricted Damerau-Levenshtein) similarity ratio
    (0.0 to 1.0) with adjacent transposition support using a fast 2D matrix.
    """
    s1, s2 = s1.lower(), s2.lower()
    if s1 == s2:
        return 1.0
    len1, len2 = len(s1), len(s2)
    if not len1 or not len2:
        return 0.0

    max_dist = len1 + len2
    d = [[0] * (len2 + 2) for _ in range(len1 + 2)]
    d[0][0] = max_dist
    for i in range(len1 + 1):
        d[i + 1][0] = max_dist
        d[i + 1][1] = i
    for j in range(len2 + 1):
        d[0][j + 1] = max_dist
        d[1][j + 1] = j

    for i in range(1, len1 + 1):
        for j in range(1, len2 + 1):
            cost = 0 if s1[i - 1] == s2[j - 1] else 1
            d[i + 1][j + 1] = min(
                d[i][j + 1] + 1,        # deletion
                d[i + 1][j] + 1,        # insertion
                d[i][j] + cost          # substitution
            )
            if i > 1 and j > 1 and s1[i - 1] == s2[j - 2] and s1[i - 2] == s2[j - 1]:
                d[i + 1][j + 1] = min(d[i + 1][j + 1], d[i - 1][j - 1] + cost)  # adjacent transposition

    dist = d[len1 + 1][len2 + 1]
    return max(0.0, 1.0 - (dist / max(len1, len2)))


def calculate_relevance(query: str, post: dict) -> float:
    """
    Calculates multi-tier match relevance score (0.0 to 1000.0) for a post.
    Strictly enforces word boundaries to prevent short queries like 'hi' from
    falsely matching internal substrings inside words like 'hides'.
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

    # 2. Whole title starts with query phrase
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
            # Fuzzy typo tolerance for words with 4+ letters
            best_fuzzy = max((damerau_levenshtein_ratio(qw, pw) for pw in post_words), default=0.0)
            if best_fuzzy >= 0.75:
                matched += 1
                fuzzy_matches += 1

    if matched == len(q_words):
        # All query words matched
        base_score = 550.0 if fuzzy_matches == 0 else 450.0
        return base_score + (len(q_words) * 20.0)
    elif len(q_words) > 1 and (matched / len(q_words)) >= 0.5:
        # Partial multi-word match
        return 300.0 * (matched / len(q_words))

    # 5. Category exact or prefix match (strictly requiring >= 3 chars for prefix)
    if q == cat:
        return 150.0
    elif len(q) >= 3 and cat.startswith(q):
        return 120.0

    return 0.0


def find_fuzzy_suggestion(query: str, posts: List[dict]) -> Tuple[Optional[dict], float]:
    """
    Finds the closest fuzzy match suggestion when 0 direct matches are found.
    Uses candidate character-overlap pre-filtering and token alignment to reliably
    handle multi-word misspellings without scanning thousands of candidates.
    """
    q_clean = unicodedata.normalize('NFKD', query).lower().strip()
    if not q_clean or len(q_clean) < 3:
        return None, 0.0

    q_chars = set(q_clean.replace(" ", ""))
    q_words = [w for w in re.split(r'\W+', q_clean) if len(w) >= 3]
    min_overlap = min(2, len(q_chars))

    candidates: List[Tuple[int, dict]] = []
    for p in posts:
        name = unicodedata.normalize('NFKD', str(p.get("index_title") or p.get("name") or "")).lower().strip()
        if not name:
            continue
        p_chars = set(name.replace(" ", ""))
        overlap = len(q_chars.intersection(p_chars))
        if overlap >= min_overlap:
            candidates.append((overlap, p))

    # Sort by character overlap count descending and take top 50 most promising candidates
    candidates.sort(key=lambda c: -c[0])
    top_candidates = [c[1] for c in candidates[:50]]

    best_ratio = 0.0
    best_post = None

    for p in top_candidates:
        name = unicodedata.normalize('NFKD', str(p.get("index_title") or p.get("name") or "")).lower().strip()

        # 1. Compare against whole title
        whole_ratio = damerau_levenshtein_ratio(q_clean, name)

        # 2. Compare against title prefix of comparable length
        prefix_ratio = damerau_levenshtein_ratio(q_clean, name[:len(q_clean) + 2])

        # 3. Compare token by token
        post_words = [w for w in re.split(r'\W+', name) if len(w) >= 3]
        token_ratio = 0.0
        if q_words and post_words:
            matched_sum = 0.0
            for qw in q_words:
                best_w = max((damerau_levenshtein_ratio(qw, pw) for pw in post_words), default=0.0)
                matched_sum += best_w
            token_ratio = matched_sum / len(q_words)

        candidate_ratio = max(whole_ratio, prefix_ratio, token_ratio)
        if candidate_ratio > best_ratio:
            best_ratio = candidate_ratio
            best_post = p

    if best_ratio >= 0.65:
        return best_post, best_ratio
    return None, 0.0


def _sort_scored_posts(scored: List[Tuple[float, dict]], sort_by: str = "rel") -> List[dict]:
    """Sorts pre-scored posts in memory without re-evaluating fuzzy relevance scores."""
    if sort_by == "az":
        return [
            item[1] for item in sorted(
                scored,
                key=lambda item: unicodedata.normalize('NFKD', str(item[1].get("index_title") or item[1].get("name") or "")).lower()
            )
        ]
    elif sort_by == "new":
        return [
            item[1] for item in sorted(
                scored,
                key=lambda item: _post_timestamp(item[1]),
                reverse=True
            )
        ]
    else:  # "rel" (Default relevance score)
        return [
            item[1] for item in sorted(
                scored,
                key=lambda item: (
                    -item[0],
                    unicodedata.normalize('NFKD', str(item[1].get("index_title") or item[1].get("name") or "")).lower()
                )
            )
        ]


async def search_posts(
    query: str,
    all_posts: Optional[List[dict]] = None,
    sort_by: str = "rel"
) -> Tuple[List[dict], List[Tuple[float, dict]]]:
    """
    Ranks posts by relevance to query.
    Returns (sorted_posts, scored_tuples_list).
    """
    if all_posts is None:
        all_posts = await get_searchable_posts()

    scored: List[Tuple[float, dict]] = []
    for p in all_posts:
        score = calculate_relevance(query, p)
        if score > 0.0:
            scored.append((score, p))

    sorted_posts = _sort_scored_posts(scored, sort_by=sort_by)
    return sorted_posts, scored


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
        title = str(p.get("index_title") or p.get("name") or "Untitled")
        cat = p.get("category")
        badge = f" • [{cat}]" if cat else ""
        button_label = f"{title}{badge}"
        # Keep button labels readable and within Telegram line limits
        if len(button_label) > 58:
            button_label = button_label[:55] + "..."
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
        InlineKeyboardButton("ʙʀᴏᴡsᴇ", callback_data="idx_cats", style=ButtonStyle.PRIMARY),
        InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
    ])
    return InlineKeyboardMarkup(keyboard)


# ==============================================================================
# SEARCH EXECUTION & RESPONSE DISPATCHER
# ==============================================================================

async def _schedule_search_autodel(
    client: Client,
    chat_id: int,
    sent_panel_id: int,
    user_msg_id: Optional[int] = None,
    chat_type: Optional[ChatType] = None
) -> None:
    """Schedules auto-delete for search panel and user trigger message if autodel is active."""
    try:
        from plugins.autodel import autodel_svc
        autodel_enabled, autodel_timer = await autodel_svc.get_settings()
        if not autodel_enabled or autodel_timer <= 0:
            return
        from database.database import SHADOWEDTOMB
        msg_ids = [sent_panel_id]
        if user_msg_id and chat_type in (ChatType.GROUP, ChatType.SUPERGROUP):
            msg_ids.append(user_msg_id)
        await SHADOWEDTOMB.schedule_auto_delete(
            chat_id=chat_id,
            message_ids=msg_ids,
            delay=autodel_timer,
            client=client
        )
    except Exception as ad_err:
        logger.debug(f"[search] autodel schedule error: {ad_err}")


async def execute_search_and_reply(
    client: Bot,
    message: Message,
    query: str,
    sort_by: str = "rel"
):
    """Executes a search query, measures latency, and sends formatted rich media response."""
    _cleanup_expired_sessions()
    query = (query or "").strip()[:MAX_QUERY_LEN]
    if not query:
        return

    safe_query = html.escape(query)
    t_start = time.perf_counter()

    all_posts = await get_searchable_posts()
    results, scored = await search_posts(query, all_posts=all_posts, sort_by=sort_by)
    duration_ms = (time.perf_counter() - t_start) * 1000.0
    total_results = len(results)

    if total_results == 0:
        suggestion, conf = find_fuzzy_suggestion(query, all_posts)
        if suggestion:
            logger.info(f"[search] 0 matches for '{query}' (fuzzy suggestion: {suggestion.get('name')}, conf: {conf:.2f})")

        caption_lines = [
            "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 — 𝗡𝗢 𝗥𝗘𝗦𝗨𝗟𝗧𝗦</b>\n",
            f"<blockquote>◍ <b>ǫᴜᴇʀʏ</b> : <code>{safe_query}</code>",
            f"◍ <b>ᴍᴀᴛᴄʜᴇs ғᴏᴜɴᴅ</b> : 0",
            f"◍ <b>sᴘᴇᴇᴅ</b> : <code>{duration_ms:.2f}ms</code></blockquote>"
        ]

        buttons = []
        if suggestion:
            s_title = str(suggestion.get("index_title") or suggestion.get("name") or "Untitled")
            s_id = suggestion["_id"]
            # Constrain suggestion label to prevent exceeding Telegram caption limits
            s_title_display = s_title[:57] + "..." if len(s_title) > 60 else s_title
            safe_s_title = html.escape(s_title_display)
            caption_lines.append(f"\n<blockquote>◍ <b>ᴅɪᴅ ʏᴏᴜ ᴍᴇᴀɴ:</b> <code>{safe_s_title}</code>?</blockquote>")
            buttons.append([
                InlineKeyboardButton(s_title_display, callback_data=f"idx_send:{s_id}", style=ButtonStyle.PRIMARY)
            ])

        caption_lines.append("\n<blockquote>≡ ᴛʀʏ ᴀ ᴅɪғғᴇʀᴇɴᴛ ᴋᴇʏᴡᴏʀᴅ ᴏʀ ʙʀᴏᴡsᴇ ᴛʜᴇ ᴄᴀᴛᴇɢᴏʀɪᴇs ʙᴇʟᴏᴡ.</blockquote>")
        caption = "\n".join(caption_lines)

        buttons.append([
            InlineKeyboardButton("ʙʀᴏᴡsᴇ", callback_data="idx_cats", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton("Cʟᴏsᴇ", callback_data="close_str", style=ButtonStyle.DANGER)
        ])
        markup = InlineKeyboardMarkup(buttons)

        sent_msg = None
        try:
            sent_msg = await message.reply_photo(
                photo=SEARCH_PIC,
                caption=caption,
                reply_markup=markup,
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.warning(f"[search] reply_photo failed ({e}), falling back to text")
            sent_msg = await message.reply(
                caption,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW
            )

        if sent_msg:
            await _schedule_search_autodel(
                client=client,
                chat_id=message.chat.id,
                sent_panel_id=sent_msg.id,
                user_msg_id=message.id,
                chat_type=message.chat.type if message.chat else None
            )
        return

    # Store search session for instant pagination & sorting without DB rescans
    search_id = uuid.uuid4().hex[:8]
    now = time.time()
    _search_sessions[search_id] = {
        "query": query,
        "scored": scored,
        "posts": results,
        "sort": sort_by,
        "ts": now,
        "last_active": now
    }

    total_pages = max(1, (total_results + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
    sort_label = "Relevance" if sort_by == "rel" else ("A-Z" if sort_by == "az" else "Newest")

    caption = (
        "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 𝗣𝗥𝗢</b>\n\n"
        f"<blockquote>◍ <b>ǫᴜᴇʀʏ</b> : <code>{safe_query}</code>\n"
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
        await _schedule_search_autodel(
            client=client,
            chat_id=message.chat.id,
            sent_panel_id=sent_panel.id,
            user_msg_id=message.id,
            chat_type=message.chat.type if message.chat else None
        )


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
    query = parts[1].strip()[:MAX_QUERY_LEN] if len(parts) > 1 else ""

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
        if uid and message.chat and message.chat.type == ChatType.PRIVATE:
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
            [InlineKeyboardButton("ʙʀᴏᴡsᴇ", callback_data="idx_cats", style=ButtonStyle.PRIMARY)],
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
            await _schedule_search_autodel(
                client=client,
                chat_id=message.chat.id,
                sent_panel_id=sent_wiz.id,
                user_msg_id=message.id,
                chat_type=message.chat.type if message.chat else None
            )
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

    state = _search_user_states.pop(uid, None)
    if not state or time.time() > state.get("expires_at", 0):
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

    query = (message.text or "").strip()[:MAX_QUERY_LEN]
    if not query or query.startswith("/"):
        return

    await execute_search_and_reply(client, message, query)


# ==============================================================================
# CALLBACK QUERY CONTROLLERS
# ==============================================================================

@Bot.on_callback_query(filters.regex(r"^sch:([a-zA-Z0-9_-]+):(\d+)(?::([a-z]+))?$"))
async def cb_search_page(client: Bot, callback_query: CallbackQuery):
    """Handles pagination for search results with strict sort validation."""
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

    session = get_session(search_id)
    if not session:
        return await callback_query.answer("ⓘ sᴇᴀʀᴄʜ sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ. ᴘʟᴇᴀsᴇ sᴇᴀʀᴄʜ ᴀɢᴀɪɴ!", show_alert=True)

    # Strictly validate incoming sort parameter against allowed options and session state
    raw_sort = match.group(3)
    sort_by = raw_sort if raw_sort in ("rel", "az", "new") else session.get("sort", "rel")

    query = session["query"]
    safe_query = html.escape(query)
    results = session["posts"]
    total_results = len(results)
    total_pages = max(1, (total_results + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    sort_label = "Relevance" if sort_by == "rel" else ("A-Z" if sort_by == "az" else "Newest")

    caption = (
        "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 𝗣𝗥𝗢</b>\n\n"
        f"<blockquote>◍ <b>ǫᴜᴇʀʏ</b> : <code>{safe_query}</code>\n"
        f"◍ <b>ᴍᴀᴛᴄʜᴇs ғᴏᴜɴᴅ</b> : {total_results}\n"
        f"◍ <b>sᴏʀᴛ</b> : <code>{sort_label}</code>\n"
        f"◍ <b>ᴘᴀɢᴇ</b> : {page + 1}/{total_pages}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴘᴏsᴛ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴄᴇɪᴠᴇ ɪᴛs ᴄᴏɴᴛᴇɴᴛ:</blockquote>"
    )
    markup = build_search_keyboard(search_id, results, page=page, sort_by=sort_by)
    try:
        await safe_edit_panel(callback_query.message, caption, markup)
    except Exception as e:
        logger.debug(f"[search] cb_search_page edit: {e}")
    await callback_query.answer()


@Bot.on_callback_query(filters.regex(r"^sch_sort:([a-zA-Z0-9_-]+):([a-z]+):(\d+)$"))
async def cb_search_sort(client: Bot, callback_query: CallbackQuery):
    """Handles instant on-the-fly result sorting (Relevance, A-Z, Newest) from in-memory scores."""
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

    if new_sort not in ("rel", "az", "new"):
        new_sort = "rel"

    session = get_session(search_id)
    if not session:
        return await callback_query.answer("ⓘ sᴇᴀʀᴄʜ sᴇssɪᴏɴ ᴇxᴘɪʀᴇᴅ. ᴘʟᴇᴀsᴇ sᴇᴀʀᴄʜ ᴀɢᴀɪɴ!", show_alert=True)

    sort_label = "Relevance" if new_sort == "rel" else ("A-Z" if new_sort == "az" else "Newest")

    if session.get("sort") == new_sort:
        return await callback_query.answer(f"ᴀʟʀᴇᴀᴅʏ sᴏʀᴛᴇᴅ ʙʏ {sort_label.upper()}!")

    # Fast in-memory re-sort without database rescans or score recalculations
    sorted_posts = _sort_scored_posts(session["scored"], sort_by=new_sort)
    session["posts"] = sorted_posts
    session["sort"] = new_sort

    query = session["query"]
    safe_query = html.escape(query)
    total_results = len(sorted_posts)
    total_pages = max(1, (total_results + SEARCH_PAGE_SIZE - 1) // SEARCH_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))

    caption = (
        "✦ <b>𝗦𝗘𝗔𝗥𝗖𝗛 𝗗𝗜𝗥𝗘𝗖𝗧𝗢𝗥𝗬 𝗣𝗥𝗢</b>\n\n"
        f"<blockquote>◍ <b>ǫᴜᴇʀʏ</b> : <code>{safe_query}</code>\n"
        f"◍ <b>ᴍᴀᴛᴄʜᴇs ғᴏᴜɴᴅ</b> : {total_results}\n"
        f"◍ <b>sᴏʀᴛ</b> : <code>{sort_label}</code>\n"
        f"◍ <b>ᴘᴀɢᴇ</b> : {page + 1}/{total_pages}</blockquote>\n"
        "<blockquote>≡ sᴇʟᴇᴄᴛ ᴀ ᴘᴏsᴛ ʙᴇʟᴏᴡ ᴛᴏ ʀᴇᴄᴇɪᴠᴇ ɪᴛs ᴄᴏɴᴛᴇɴᴛ:</blockquote>"
    )
    markup = build_search_keyboard(search_id, sorted_posts, page=page, sort_by=new_sort)
    try:
        await safe_edit_panel(callback_query.message, caption, markup)
    except Exception as e:
        logger.debug(f"[search] cb_search_sort edit: {e}")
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
    if uid and callback_query.message.chat and callback_query.message.chat.type == ChatType.PRIVATE:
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
    raw_query = (inline_query.query or "").strip()[:MAX_QUERY_LEN]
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

    all_posts = await get_searchable_posts()

    if not raw_query:
        # Deterministic newest-first ordering for empty query
        display_posts = sorted(all_posts, key=lambda p: _post_timestamp(p), reverse=True)[:10]
    else:
        # Pass all_posts directly to eliminate duplicate database scan
        display_posts, _ = await search_posts(raw_query, all_posts=all_posts, sort_by="rel")
        display_posts = display_posts[:20]

    articles = []
    for p in display_posts:
        pid = p["_id"]
        title = str(p.get("index_title") or p.get("name") or "Untitled")
        cat = str(p.get("category") or "General")
        safe_title = html.escape(title)
        safe_cat = html.escape(cat)

        card_text = (
            f"✦ <b>{safe_title}</b>\n\n"
            f"<blockquote>◍ <b>ᴄᴀᴛᴇɢᴏʀʏ</b> : {safe_cat}\n"
            "◍ <b>sᴛᴀᴛᴜs</b> : ᴠᴇʀɪғɪᴇᴅ ɪɴᴅᴇx ᴘᴏsᴛ</blockquote>\n"
            "<blockquote>≡ ᴄʟɪᴄᴋ ʙᴇʟᴏᴡ ᴛᴏ ᴀᴄᴄᴇss ᴛʜɪs ᴘᴏsᴛ:</blockquote>"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("ɢᴇᴛ ᴘᴏsᴛ", callback_data=f"idx_send:{pid}")]
        ])

        articles.append(
            InlineQueryResultArticle(
                id=str(pid),
                title=title,
                description=f"Category: {cat} • Click to send",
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
