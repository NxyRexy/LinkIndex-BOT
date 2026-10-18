# Shadowed Tomb — LinkShare Platform

High-performance, observable Telegram link-sharing, force-subscription, channel management, and durable message orchestration bot.

---

## 📋 Command Reference

### 👤 1. Public / User Commands

| Command | Aliases | Access | Description |
| :--- | :--- | :--- | :--- |
| `/start` | — | All Users | Starts the bot and displays the main dashboard with About and Dev info. |
| `/start <payload>` | — | All Users | Delivers the requested private post or channel invite link with automated link expiry and self-destruct countdowns. |
| `/index` | — | All Users | Opens an interactive, alphabetized A–Z directory of indexed public channels and posts. |
| `/stats` | `/system`, `/systerm` | All Users | Displays system status: Uptime, CPU, RAM, Disk, DB ping latency, and registered user count with a live **Refresh** button. |

---

### 📢 2. Channel & Post Management

| Command | Aliases | Access | Description |
| :--- | :--- | :--- | :--- |
| `/addchnl <id>` | `/addch`, `/addchat` | Admin / Owner | Registers a target channel or chat into the database for link sharing and automated invite generation. |
| `/remchnl <id>` | `/remch`, `/delchnl`, `/delch`, `/delchat` | Admin / Owner | Unregisters and deletes a channel from the database. |
| `/storedlinks` | — | Admin / Owner | Opens the paginated interactive directory of all stored channels to manage invite links, view titles, and check stats. |
| `/managepost` | — | Admin / Owner | Interactive Post Manager to create, edit (photo, text, buttons, alerts), preview, toggle auto-reply, or delete posts. |
| `/connect` | `/cgc` | Admin / Owner | *(Run in Groups)* Connects a discussion group (CGC — Connected Group Chat) to receive automated post replies. |

---

### ⏳ 3. Auto-Delete & Link Expiry Control

| Command | Aliases | Access | Description |
| :--- | :--- | :--- | :--- |
| `/autodel` | `/autodelete` | Admin / Owner | Opens the Auto-Delete control panel to configure message self-destruct timers and dynamic invite link expiration intervals. |

---

### 🔒 4. Force-Subscription (FSub)

| Command | Aliases | Access | Description |
| :--- | :--- | :--- | :--- |
| `/addfsub <id>` | — | Owner / Sudo | Adds a channel to the required Force-Subscription gatekeeper. |
| `/remfsub <id>` | `/delfsub` | Owner / Sudo | Removes a channel from the Force-Subscription list. |
| `/fsublist` | `/listfsub`, `/channels` | Owner / Sudo | Interactive list of all active ForceSub channels, their modes, and join links. |
| `/reqfsub` | — | Owner / Sudo | Toggles ForceSub mode between direct join and join-request modes globally. |

---

### 🚀 5. Broadcast Platform

| Command | Aliases | Access | Description |
| :--- | :--- | :--- | :--- |
| `/broadcast` | — | Owner / Sudo | *(Reply to a message)* Initiates a high-throughput broadcast campaign to all registered users with rate limiting, pause, resume, and real-time live progress tracker. |

---

### 🛡️ 6. User Moderation & Bans

| Command | Aliases | Access | Description |
| :--- | :--- | :--- | :--- |
| `/ban <id>` | — | Admin / Owner | Bans a user by ID or reply from accessing bot services. |
| `/unban <id>` | — | Admin / Owner | Unbans a user by ID or reply. |
| `/banlist` | `/banned_users`, `/bans` | Admin / Owner | Paginated management dashboard of all currently banned users with quick-unban buttons. |

---

### 👑 7. Admin Delegation & Diagnostics

| Command | Aliases | Access | Description |
| :--- | :--- | :--- | :--- |
| `/add_admin <id>` | `/addadmin` | Owner / Sudo | Grants bot admin privileges to a user by ID or reply. |
| `/remove_admin <id>` | `/remadmin`, `/deladmin` | Owner / Sudo | Revokes admin privileges from a user or wipes all delegated admins (`/remove_admin all`). |
| `/admins_list` | `/adminlist`, `/admins` | Admin / Owner | Interactive list of all registered bot administrators. |
| `/check_channels` | — | Admin / Owner | Runs permission and accessibility diagnostics across all configured database and ForceSub channels. |
| `/metrics` | — | Admin / Owner | Displays real-time operational and memory metrics of the bot process. |

---

## ⚙️ Configuration Variables

| Variable | Description |
| :--- | :--- |
| `TG_BOT_TOKEN` | Telegram Bot Token from [@BotFather](https://t.me/BotFather). |
| `APP_ID` | Telegram API ID from [my.telegram.org](https://my.telegram.org). |
| `API_HASH` | Telegram API Hash from [my.telegram.org](https://my.telegram.org). |
| `OWNER_ID` | Telegram User ID of the primary bot owner. |
| `DB_URI` | MongoDB Connection URI string. |
| `DB_NAME` | MongoDB database name (default: `LinkShare`). |
| `DATABASE_CHANNEL`| Telegram channel ID where post media and metadata are archived. |
| `TG_BOT_WORKERS` | Number of concurrent Pyrogram update workers (default: `40`). |
| `PORT` | Health check and web server bind port (default: `8080`). |

---

## 🚀 Running Locally

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Run the bot
python bot.py
```
