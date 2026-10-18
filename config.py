# +++ Modified By [telegram username: @Codeflix_Bots
import os
from os import environ
import logging
from logging.handlers import RotatingFileHandler

# Recommended
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "8482432635:AAFZ32XWoH3Q-2X3ucJpQCNvtlGwOIEfSQQ")
APP_ID = int(os.environ.get("APP_ID", "28744454"))
API_HASH = os.environ.get("API_HASH", "debd37cef0ad1a1ce45d0be8e8c3c5e7")

# Main
OWNER_ID = int(os.environ.get("OWNER_ID", "8093380715"))
PORT = os.environ.get("PORT", "8080")

# Database
DB_URI = os.environ.get("DB_URI", "mongodb+srv://Animeweekend:Animeweekend@animeweekend.fltxjy4.mongodb.net/?appName=AnimeWeekend")
DB_NAME = os.environ.get("DB_NAME", "LinkShare")

# Default
TG_BOT_WORKERS = int(os.environ.get("TG_BOT_WORKERS", "40"))
#--- ---- ---- --- --- --- - -- -  - - - - - - - - - - - --  - -

# Start and About pic
START_PIC = os.environ.get("START_PIC", "https://iili.io/njmJBXn.jpg")
START_IMG = START_PIC
ABOUT_PIC = os.environ.get("ABOUT_PIC", "https://iili.io/njmJ82R.jpg")
FORCE_PIC = os.environ.get("FORCE_PIC", START_PIC)
# Messages
START_MSG: str = (
    "<blockquote>›› <b>ʜᴇʏ {mention}</b></blockquote>\n"
    "<blockquote>›› <b>ᴘᴜʀᴘᴏꜱᴇ ᴏꜰ ᴛʜᴇ ʙᴏᴛ</b> : ᴛʜɪꜱ ʙᴏᴛ ɪꜱ ᴜꜱᴇᴅ ᴛᴏ ꜱᴛᴏʀᴇ ᴀɴᴅ ꜱʜᴀʀᴇ ᴘᴏꜱᴛꜱ ᴜꜱɪɴɢ ꜱᴘᴇᴄɪᴀʟ ʟɪɴᴋꜱ.</blockquote>"
)

ABOUT_TXT: str = (
    "<pre>❐ 𝗨𝗡𝗜𝗧 𝗣𝗥𝗢𝗙𝗜𝗟𝗘</pre>\n"
    "<blockquote>"
    "◍ <b>ᴍᴀsᴛᴇʀ</b> : <a href='https://t.me/NyxRexy'>レクシー</a>\n"
    "◍ <b>ᴅᴇᴠᴇʟᴏᴘᴇʀ</b> : <a href='https://t.me/NyxRexy'>レクシー</a>\n"
    "◍ <b>ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟ</b> : <a href='https://t.me/ShadowedTomb'>ᴇɴᴛᴇʀ</a>\n"
    "◍ <b>ꜱᴜᴘᴘᴏʀᴛ</b> : <a href='https://t.me/iAvoidGay'>ɢᴇᴛ ʜᴇʟᴘ</a>\n"
    "◍ <b>ꜱᴏᴜʀᴄᴇ</b> : <a href='https://t.me/ShadowedTomb'>ᴇxᴘʟᴏʀᴇ</a>"
    "</blockquote>"
)

#--- ---- ---- --- --- --- - -- -  - - - - - - - - - - - --  - -
# Default
BOT_STATS_TEXT = "<b>BOT UPTIME</b>\n{uptime}"
USER_REPLY_TEXT = "ғᴜᴄᴋ ʏᴏᴜ, ʏᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴍʏ ᴍᴀsᴛᴇʀ. ɢᴏ ᴀᴡᴀʏ, ʙɪᴛᴄʜ !"

# Logging
LOG_FILE_NAME = "links-sharingbot.txt"
DATABASE_CHANNEL = int(os.environ.get("DATABASE_CHANNEL", "-1004302336045")) # Channel where user links are stored

#--- ---- ---- --- --- --- - -- -  - - - - - - - - - - - --  - -

try:
    ADMINS = []
    for x in (os.environ.get("ADMINS", "").split()):
        if x.strip():
            ADMINS.append(int(x))
except ValueError:
    raise Exception("Your Admins list does not contain valid integers.")

# Admin includes OWNER_ID
if OWNER_ID not in ADMINS:
    ADMINS.append(OWNER_ID)


import os
import sys
import re

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

if os.name == "nt":
    try:
        os.system("")
    except Exception:
        pass


class _ColoredConsoleFormatter(logging.Formatter):
    """Vibrant, aesthetic ANSI colored formatter for terminal console output."""
    RESET = "\033[0m"
    GRAY = "\033[90m"
    CYAN = "\033[36m"
    BRIGHT_CYAN = "\033[96m"
    BLUE = "\033[94m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"

    LEVEL_MAP = {
        logging.DEBUG: ("\033[35mDEBUG   ", RESET),
        logging.INFO: ("\033[1;36mINFO    ", RESET),
        logging.WARNING: ("\033[1;33mWARNING ", RESET),
        logging.ERROR: ("\033[1;31mERROR   ", RESET),
        logging.CRITICAL: ("\033[1;41;97mCRITICAL", RESET),
    }

    def format(self, record: logging.LogRecord) -> str:
        asctime = self.formatTime(record, self.datefmt)
        lvl_prefix, lvl_suffix = self.LEVEL_MAP.get(record.levelno, (self.BRIGHT_CYAN, self.RESET))
        time_part = f"{self.GRAY}[{self.CYAN}{asctime}{self.GRAY}]{self.RESET}"
        lvl_part = f"{lvl_prefix}{lvl_suffix}"
        name_part = f"{self.BLUE}{record.name}{self.RESET}"
        msg = record.getMessage()
        if record.levelno >= logging.ERROR:
            msg = f"{self.RED}{msg}{self.RESET}"
        elif record.levelno == logging.WARNING:
            msg = f"{self.YELLOW}{msg}{self.RESET}"

        res = f"{time_part} {self.GRAY}•{self.RESET} {lvl_part} {self.GRAY}•{self.RESET} {name_part} {self.GRAY}»{self.RESET} {msg}"
        if record.exc_info:
            res += "\n" + self.formatException(record.exc_info)
        return res


class _PlainFileFormatter(logging.Formatter):
    """Strips all ANSI escape sequences so log files stay clean plain text."""
    _ANSI_RE = re.compile(r'\x1b\[[0-9;]*[a-zA-Z]')

    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        return self._ANSI_RE.sub('', msg)


_file_handler = RotatingFileHandler(
    LOG_FILE_NAME,
    maxBytes=50000000,
    backupCount=10,
    encoding="utf-8"
)
_file_handler.setFormatter(
    _PlainFileFormatter(
        "[%(asctime)s - %(levelname)s] - %(name)s - %(message)s",
        datefmt='%d-%b-%y %H:%M:%S'
    )
)

_console_handler = logging.StreamHandler(sys.stdout)
_console_handler.setFormatter(
    _ColoredConsoleFormatter(
        datefmt='%d-%b-%y %H:%M:%S'
    )
)

_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)
_root_logger.handlers.clear()
_root_logger.addHandler(_file_handler)
_root_logger.addHandler(_console_handler)

logging.getLogger("pyrogram").setLevel(logging.WARNING)

def LOGGER(name: str) -> logging.Logger:
    return logging.getLogger(name)

class Config:
    OWNER_ID = OWNER_ID
    ADMINS = ADMINS
    DB_URI = DB_URI
    DB_NAME = DB_NAME
    TG_BOT_TOKEN = TG_BOT_TOKEN
    APP_ID = APP_ID
    API_HASH = API_HASH
    TG_BOT_WORKERS = TG_BOT_WORKERS
    PORT = PORT
    START_PIC = START_PIC
    START_IMG = START_IMG
    ABOUT_PIC = ABOUT_PIC
    FORCE_PIC = FORCE_PIC
    DATABASE_CHANNEL = DATABASE_CHANNEL
    BOT_STATS_TEXT = BOT_STATS_TEXT
    USER_REPLY_TEXT = USER_REPLY_TEXT


__all__ = [
    "TG_BOT_TOKEN",
    "APP_ID",
    "API_HASH",
    "OWNER_ID",
    "PORT",
    "DB_URI",
    "DB_NAME",
    "TG_BOT_WORKERS",
    "START_PIC",
    "START_IMG",
    "ABOUT_PIC",
    "FORCE_PIC",
    "START_MSG",
    "ABOUT_TXT",
    "BOT_STATS_TEXT",
    "USER_REPLY_TEXT",
    "LOG_FILE_NAME",
    "DATABASE_CHANNEL",
    "ADMINS",
    "LOGGER",
    "Config",
]
