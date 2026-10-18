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
    "<blockquote>›› <b>Hᴇʏ {mention}</b></blockquote>\n"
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


import sys
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s - %(levelname)s] - %(name)s - %(message)s",
    datefmt='%d-%b-%y %H:%M:%S',
    handlers=[
        RotatingFileHandler(
            LOG_FILE_NAME,
            maxBytes=50000000,
            backupCount=10,
            encoding="utf-8"
        ),
        logging.StreamHandler(sys.stdout)
    ]
)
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

