"""
ربات چت ناشناس تلگرام
اجرا:
    pip install "python-telegram-bot>=21"
    export BOT_TOKEN="توکن از BotFather"
    export OWNER_ID="آیدی عددی خودت"
    python bot.py
"""
import asyncio
import logging
import os
import secrets
import sqlite3
import time

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup
from telegram import KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

OWNER_ID = int(os.getenv("OWNER_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "anon.db")
FLOOD_SECONDS = 1.5

db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, code TEXT UNIQUE, banned INTEGER DEFAULT 0,
  receiving INTEGER DEFAULT 1, created INTEGER, global_mode INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS blocks(owner INTEGER, blocked INTEGER, PRIMARY KEY(owner, blocked));
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, sender INTEGER, recipient INTEGER,
  src_msg INTEGER, seen INTEGER DEFAULT 0, reported INTEGER DEFAULT 0, created INTEGER);
CREATE TABLE IF NOT EXISTS pairs(user INTEGER PRIMARY KEY, partner INTEGER);
CREATE TABLE IF NOT EXISTS queue(user INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS reveals(user INTEGER PRIMARY KEY, partner INTEGER);
CREATE TABLE IF NOT EXISTS channels(username TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS bot_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO bot_settings(key, value) VALUES('enabled', '1');
CREATE TABLE IF NOT EXISTS labels(key TEXT PRIMARY KEY, text TEXT);
CREATE TABLE IF NOT EXISTS button_styles(button_key TEXT PRIMARY KEY, style TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS buttons(
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT UNIQUE, chat INTEGER, msg INTEGER);
""")
# دیتابیس‌های قدیمی ستون حالت جهانی را ندارند
if "global_mode" not in [c["name"] for c in db.execute("PRAGMA table_info(users)")]:
    db.execute("ALTER TABLE users ADD COLUMN global_mode INTEGER DEFAULT 0")
    db.commit()

# سازگاری با دیتابیس‌های قدیمی که جدول button_styles ستون button_key نداشتند
_style_columns = [c["name"] for c in db.execute("PRAGMA table_info(button_styles)")]
if "button_key" not in _style_columns:
    # اگر جدول قدیمی ستون key و style داشته باشد، تنظیمات قبلی را منتقل می‌کنیم.
    if "key" in _style_columns and "style" in _style_columns:
        db.execute("ALTER TABLE button_styles RENAME TO button_styles_legacy")
        db.execute("CREATE TABLE button_styles(button_key TEXT PRIMARY KEY, style TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO button_styles(button_key, style) SELECT key, style FROM button_styles_legacy")
    else:
        db.execute("ALTER TABLE button_styles RENAME TO button_styles_legacy")
        db.execute("CREATE TABLE button_styles(button_key TEXT PRIMARY KEY, style TEXT NOT NULL)")
    db.commit()


def q(sql, *args):
    cur = db.execute(sql, args)
    db.commit()
    return cur


def one(sql, *args):
    return db.execute(sql, args).fetchone()


def get_user(uid):
    row = one("SELECT * FROM users WHERE id=?", uid)
    if not row:
        q("INSERT INTO users(id, code, created) VALUES(?,?,?)",
          uid, secrets.token_urlsafe(8), int(time.time()))
        row = one("SELECT * FROM users WHERE id=?", uid)
    return row


def is_admin(uid):
    return uid == OWNER_ID or one("SELECT 1 FROM admins WHERE id=?", uid) is not None


def bot_enabled():
    row = one("SELECT value FROM bot_settings WHERE key='enabled'")
    return bool(row and row["value"] == "1")

def set_bot_enabled(enabled):
    q("INSERT OR REPLACE INTO bot_settings(key, value) VALUES('enabled', ?)",
      "1" if enabled else "0")


def is_blocked(owner, sender):
    return one("SELECT 1 FROM blocks WHERE owner=? AND blocked=?", owner, sender) is not None


def partner_of(uid):
    row = one("SELECT partner FROM pairs WHERE user=?", uid)
    return row["partner"] if row else None


# ---------- کیبوردها ----------
B_GLOBAL_ON, B_GLOBAL_OFF = "🌍 حالت جهانی: روشن ✅", "🌍 حالت جهانی: خاموش ❌"
B_LINK, B_RANDOM, B_SETTINGS, B_HELP = "🔗 لینک ناشناس من", "🎲 چت تصادفی", "⚙️ تنظیمات", "❓ راهنما"
B_ADMIN, B_CANCEL, B_END = "🛠 پنل مدیریت", "❌ انصراف", "⛔️ پایان چت"
B_REVEAL = "🎭 رونمایی"
LABEL_KEYS = ("B_REVEAL", "B_LINK", "B_RANDOM", "B_GLOBAL_ON", "B_GLOBAL_OFF", "B_SETTINGS",
              "B_HELP", "B_ADMIN", "B_CANCEL", "B_END")


def styled_button(button_key, text):
    row = one("SELECT style FROM button_styles WHERE button_key=?", button_key)
    return KeyboardButton(text, style=row["style"] if row else None)


def main_kb(uid):
    glob_key = "B_GLOBAL_ON" if get_user(uid)["global_mode"] else "B_GLOBAL_OFF"
    glob = B_GLOBAL_ON if glob_key == "B_GLOBAL_ON" else B_GLOBAL_OFF
    rows = [
        [styled_button("B_LINK", B_LINK), styled_button("B_RANDOM", B_RANDOM)],
        [styled_button(glob_key, glob)],
        [styled_button("B_SETTINGS", B_SETTINGS), styled_button("B_HELP", B_HELP)],
    ]
    custom = db.execute("SELECT id, text FROM buttons ORDER BY id").fetchall()
    custom_buttons = [styled_button(f"custom_{b['id']}", b["text"]) for b in custom]
    rows += [custom_buttons[i:i + 2] for i in range(0, len(custom_buttons), 2)]
    if is_admin(uid):
        rows.append([styled_button("B_ADMIN", B_ADMIN)])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def load_labels():
    """نام‌هایی که ادمین عوض کرده را روی دکمه‌ها اعمال می‌کند."""
    global CANCEL_KB, WAIT_KB, CHAT_KB
    for row in db.execute("SELECT key, text FROM labels").fetchall():
        if row["key"] in LABEL_KEYS:
            globals()[row["key"]] = row["text"]
    CANCEL_KB = ReplyKeyboardMarkup([[styled_button("B_CANCEL", B_CANCEL)]], resize_keyboard=True)
    WAIT_KB = ReplyKeyboardMarkup([[styled_button("B_END", B_END)]], resize_keyboard=True)
    CHAT_KB = ReplyKeyboardMarkup([[styled_button("B_REVEAL", B_REVEAL)],
                                   [styled_button("B_END", B_END)]], resize_keyboard=True)


load_labels()


def msg_buttons(mid):
    return Markup([
        [Btn("✍️ پاسخ", callback_data=f"reply:{mid}"), Btn("👁 دیدم", callback_data=f"seen:{mid}")],
        [Btn("🚫 بلاک", callback_data=f"block:{mid}"), Btn("⚠️ گزارش", callback_data=f"report:{mid}")],
    ])


def admin_kb(uid):
    rows = [
        [Btn("📊 آمار", callback_data="a:stats"), Btn("📣 پیام همگانی", callback_data="a:broadcast")],
        [Btn("⛔️ مسدود کردن", callback_data="a:ban"), Btn("✅ رفع مسدودی", callback_data="a:unban")],
        [Btn("⚠️ گزارش‌ها", callback_data="a:reports"), Btn("📢 عضویت اجباری", callback_data="a:channels")],
        [Btn("🎛 تغییر دکمه‌ها", callback_data="a:buttons")],
        [Btn("🎨 تغییر رنگ دکمه‌ها", callback_data="a:colors")],
        [Btn("⏸ خاموش کردن ربات" if bot_enabled() else "▶️ روشن کردن ربات",
             callback_data="a:togglebot")],
    ]
    if uid == OWNER_ID:
        rows.append([Btn("➕ افزودن ادمین", callback_data="a:addadmin"),
                     Btn("➖ حذف ادمین", callback_data="a:deladmin")])
        rows.append([Btn("👮 لیست ادمین‌ها", callback_data="a:admins")])
    return Markup(rows)


# ---------- عضویت اجباری ----------
async def missing_channels(bot, uid):
    missing = []
    for row in db.execute("SELECT username FROM channels").fetchall():
        try:
            member = await bot.get_chat_member(row["username"], uid)
            if member.status in ("left", "kicked"):
                missing.append(row["username"])
        except TelegramError as e:
            logging.warning("channel check failed for %s: %s", row["username"], e)
    return missing


async def guard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """کاربر را ثبت می‌کند؛ اگر اجازه ادامه ندارد False برمی‌گرداند."""
    uid = update.effective_user.id
    if get_user(uid)["banned"]:
        await context.bot.send_message(uid, "⛔️ حساب شما مسدود شده است.")
        return False
    if not bot_enabled() and not is_admin(uid):
        await context.bot.send_message(uid, "🛠 ربات موقتاً خاموشه و در حال به‌روزرسانیه. بعداً دوباره سر بزن.")
        return False
    if not is_admin(uid):
        missing = await missing_channels(context.bot, uid)
        if missing:
            rows = [[Btn(f"عضویت در {c}", url=f"https://t.me/{c[1:]}")] for c in missing]
            await context.bot.send_message(
                uid, "برای استفاده از ربات عضو شو و دوباره امتحان کن:", reply_markup=Markup(rows))
            return False
    return True


# ---------- دستورها ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    get_user(uid)
    # لینک را نگه می‌داریم تا بعد از عضویت در کانال هم گم نشود
    if context.args:
        context.user_data["pending"] = context.args[0]
    if not await guard(update, context):
        return
    context.user_data.pop("state", None)
    code = context.user_data.pop("pending", None)
    if partner_of(uid):
        await update.message.reply_text("اول چت تصادفی را تمام کن.", reply_markup=CHAT_KB)
        return
    q("DELETE FROM queue WHERE user=?", uid)
    if not code:
        await update.message.reply_text(
            "<b>به دنیای ناشناس‌ها خوش اومدی! 🌟</b>\n\n"
            "اینجا می‌تونی بدون معرفی خودت گفتگو کنی، پیام بفرستی و با افراد جدید آشنا بشی.\n\n"
            "شروع آشنایی فقط یه کلیک فاصله داره.",
            reply_markup=main_kb(uid),
            parse_mode="HTML",
        )
        return
    target = one("SELECT * FROM users WHERE code=?", code)
    if not target:
        text = "این لینک معتبر نیست."
    elif target["id"] == uid:
        text = "این لینک خودته 😄 برای بقیه بفرستش."
    elif not target["receiving"] or target["banned"] or is_blocked(target["id"], uid):
        text = "این کاربر فعلاً پیام ناشناس نمی‌گیره."
    else:
        context.user_data["state"] = ("send", target["id"])
        await update.message.reply_text(
            "💌 پیامت رو بنویس (متن، عکس، ویس، ویدیو، استیکر...). ناشناس می‌رسه.",
            reply_markup=CANCEL_KB)
        return
    await update.message.reply_text(text, reply_markup=main_kb(uid))


# ---------- ارسال پیام ----------
async def deliver(context, sender, recipient, src_msg, buttons=True):
    """پیام را کپی می‌کند (بدون نام فرستنده). شناسه رکورد یا None."""
    mid = q("INSERT INTO messages(sender, recipient, src_msg, created) VALUES(?,?,?,?)",
            sender, recipient, src_msg, int(time.time())).lastrowid
    try:
        await context.bot.copy_message(
            recipient, sender, src_msg,
            reply_markup=msg_buttons(mid) if buttons else None)
    except TelegramError as e:
        logging.info("delivery failed: %s", e)
        q("DELETE FROM messages WHERE id=?", mid)
        return None
    return mid


def find_partner(context, uid):
    """اول کسی که در صف منتظر است، وگرنه یک کاربر تصادفی که حالت جهانی‌اش روشن است."""
    allowed = """ AND u.id!=? AND u.banned=0
        AND u.id NOT IN (SELECT user FROM pairs)
        AND u.id NOT IN (SELECT blocked FROM blocks WHERE owner=?)
        AND u.id NOT IN (SELECT owner FROM blocks WHERE blocked=?)"""
    row = one("SELECT u.id FROM queue JOIN users u ON u.id=queue.user WHERE 1" + allowed
              + " ORDER BY RANDOM() LIMIT 1", uid, uid, uid)
    if row:
        return row["id"]
    rows = db.execute("SELECT u.id FROM users u WHERE u.global_mode=1" + allowed
                      + " ORDER BY RANDOM()", (uid, uid, uid)).fetchall()
    for row in rows:
        # کسی که وسط نوشتن پیام خصوصی است وصل نشود تا پیامش به غریبه نرسد
        if not context.application.user_data.get(row["id"], {}).get("state"):
            return row["id"]
    return None


async def join_random(update, context):
    uid = update.effective_user.id
    while not partner_of(uid):
        pid = find_partner(context, uid)
        if not pid:
            q("INSERT OR IGNORE INTO queue VALUES(?)", uid)
            await update.message.reply_text("⏳ دنبال یه نفر می‌گردم...", reply_markup=WAIT_KB)
            return
        # جفت قبل از ارسال ثبت می‌شود تا کس دیگری هم‌زمان او را نگیرد
        q("DELETE FROM queue WHERE user IN (?,?)", uid, pid)
        q("DELETE FROM reveals WHERE user IN (?,?)", uid, pid)
        q("INSERT OR REPLACE INTO pairs VALUES(?,?)", uid, pid)
        q("INSERT OR REPLACE INTO pairs VALUES(?,?)", pid, uid)
        try:
            await context.bot.send_message(
                pid, "✅ یه نفر بهت وصل شد! برای گزارش /report بزن.", reply_markup=CHAT_KB)
        except TelegramError as e:
            # مثلا ربات را بلاک کرده؛ از لیست خارجش کن و سراغ نفر بعدی برو
            logging.info("partner unreachable: %s", e)
            q("DELETE FROM pairs WHERE user IN (?,?)", uid, pid)
            if isinstance(e, Forbidden):
                q("UPDATE users SET global_mode=0 WHERE id=?", pid)
                continue
            await update.message.reply_text("وصل نشد، دوباره امتحان کن.", reply_markup=main_kb(uid))
            return
        context.user_data.pop("state", None)
        await update.message.reply_text(
            "✅ وصل شدی! برای گزارش طرف مقابل /report بزن.", reply_markup=CHAT_KB)


async def end_random(context, uid):
    pid = partner_of(uid)
    q("DELETE FROM queue WHERE user=?", uid)
    q("DELETE FROM pairs WHERE user IN (?,?)", uid, pid or uid)
    q("DELETE FROM reveals WHERE user IN (?,?)", uid, pid or uid)
    for user in filter(None, (uid, pid)):
        try:
            await context.bot.send_message(user, "چت تموم شد.", reply_markup=main_kb(user))
        except TelegramError:
            pass


async def reveal(update, context):
    """آیدی‌ها فقط وقتی رد و بدل می‌شوند که هر دو طرف همین چت خواسته باشند."""
    uid = update.effective_user.id
    msg = update.message
    pid = partner_of(uid)
    if not pid:
        await msg.reply_text("رونمایی فقط وسط چت تصادفیه.", reply_markup=main_kb(uid))
        return
    mine = update.effective_user.username
    if not mine:
        await msg.reply_text("برای رونمایی اول تو تنظیمات تلگرام یه آیدی (username) بساز، "
                             "بعد دوباره بزن.", reply_markup=CHAT_KB)
        return
    agreed = "SELECT 1 FROM reveals WHERE user=? AND partner=?"
    # پیام یکسان است تا معلوم نشود طرف مقابل زده یا نه
    waiting = "🤫 ثبت شد. اگه طرف مقابل هم بزنه، آیدی‌ها برای هر دو فرستاده می‌شه."
    already = one(agreed, uid, pid) is not None
    q("INSERT OR REPLACE INTO reveals VALUES(?,?)", uid, pid)
    if not one(agreed, pid, uid):
        await msg.reply_text(waiting, reply_markup=CHAT_KB)
        return
    if already:
        await msg.reply_text("آیدی‌ها قبلاً رد و بدل شده.", reply_markup=CHAT_KB)
        return
    try:
        theirs = (await context.bot.get_chat(pid)).username
        if not theirs:
            # طرف مقابل آیدی‌اش را برداشته؛ باید دوباره موافقت کند
            q("DELETE FROM reveals WHERE user=?", pid)
            await context.bot.send_message(
                pid, "برای رونمایی آیدی لازمه. بسازش و دوباره دکمه رو بزن.", reply_markup=CHAT_KB)
            await msg.reply_text(waiting, reply_markup=CHAT_KB)
            return
        text = "🎉 هر دو خواستید!\nآیدی طرف مقابل: @"
        await context.bot.send_message(pid, text + mine, reply_markup=CHAT_KB)
        await context.bot.send_message(uid, text + theirs, reply_markup=CHAT_KB)
    except TelegramError as e:
        logging.warning("reveal failed: %s", e)
        q("DELETE FROM reveals WHERE user=?", uid)
        await msg.reply_text("رونمایی انجام نشد، دوباره بزن.", reply_markup=CHAT_KB)


async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    pid = partner_of(uid)
    last = one("SELECT id FROM messages WHERE sender=? AND recipient=? ORDER BY id DESC LIMIT 1", pid, uid)
    if not last:
        await update.message.reply_text("پیامی برای گزارش نیست.")
        return
    q("UPDATE messages SET reported=1 WHERE id=?", last["id"])
    q("INSERT OR IGNORE INTO blocks VALUES(?,?)", uid, pid)
    await update.message.reply_text("گزارش ثبت شد.")
    await end_random(context, uid)


# ---------- مدیریت دکمه‌ها ----------
def label_taken(text):
    used = {globals()[k] for k in LABEL_KEYS}
    used |= {b["text"] for b in db.execute("SELECT text FROM buttons")}
    return text in used


def bad_label(text):
    return not text or len(text) > 40 or "\n" in text or text.startswith("/") or label_taken(text)


async def button_input(update, context, action):
    """مرحله‌های ساخت و ویرایش دکمه."""
    uid = update.effective_user.id
    msg = update.message
    text = (msg.text or "").strip()
    kind, ref = action
    if kind in ("btn_name", "btn_rename") and bad_label(text):
        context.user_data["state"] = ("admin", action)
        await msg.reply_text("یه اسم متنی و غیرتکراری تا ۴۰ حرف بفرست.", reply_markup=CANCEL_KB)
        return
    if kind == "btn_name":
        context.user_data["state"] = ("admin", ("btn_new", text))
        await msg.reply_text("حالا جواب این دکمه رو بفرست (متن، عکس، ویس...). "
                             "بعداً این پیام رو پاک نکن.", reply_markup=CANCEL_KB)
        return
    if kind == "btn_new":
        if label_taken(ref):
            result = "این اسم قبلاً استفاده شده."
        else:
            q("INSERT INTO buttons(text, chat, msg) VALUES(?,?,?)", ref, uid, msg.message_id)
            result = "✅ دکمه ساخته شد."
    elif kind == "btn_answer":
        q("UPDATE buttons SET chat=?, msg=? WHERE id=?", uid, msg.message_id, ref)
        result = "✅ جواب عوض شد."
    else:
        if ref in LABEL_KEYS:
            q("INSERT OR REPLACE INTO labels VALUES(?,?)", ref, text)
            load_labels()
            if ref in ("B_END", "B_REVEAL"):
                active = [(r["user"], CHAT_KB) for r in db.execute("SELECT user FROM pairs").fetchall()]
                active += [(r["user"], WAIT_KB) for r in db.execute("SELECT user FROM queue").fetchall()]
                for user, keyboard in active:
                    try:
                        await context.bot.send_message(user, "دکمه‌ها به‌روز شد.", reply_markup=keyboard)
                    except TelegramError:
                        pass
        else:
            q("UPDATE buttons SET text=? WHERE id=?", text, int(ref))
        result = "✅ اسم دکمه عوض شد."
    await msg.reply_text(result, reply_markup=main_kb(uid))


async def button_menu(context, uid, value):
    async def say(text, rows=None):
        await context.bot.send_message(uid, text, reply_markup=Markup(rows) if rows else None)

    async def ask(state, text):
        context.user_data["state"] = ("admin", state)
        await context.bot.send_message(uid, text, reply_markup=CANCEL_KB)

    custom = db.execute("SELECT * FROM buttons ORDER BY id").fetchall()
    op, _, ref = value.partition(":")
    if op == "add":
        await ask(("btn_name", None), "اسم دکمه جدید:")
    elif op in ("ren", "ans", "del") and not ref:
        items = [(str(b["id"]), b["text"]) for b in custom]
        if op == "ren":
            items = [(k, globals()[k]) for k in LABEL_KEYS] + items
        if items:
            await say("کدوم دکمه؟", [[Btn(t, callback_data=f"b:{op}:{k}")] for k, t in items])
        else:
            await say("هنوز دکمه‌ای نساختی.")
    elif op == "ren":
        await ask(("btn_rename", ref), "اسم جدید:")
    elif op == "ans":
        await ask(("btn_answer", int(ref)), "جواب جدید رو بفرست:")
    elif op == "del":
        q("DELETE FROM buttons WHERE id=?", int(ref))
        await context.bot.send_message(uid, "🗑 حذف شد.", reply_markup=main_kb(uid))


async def color_menu(context, uid, key=None):
    if key is None:
        items = [(k, globals()[k]) for k in LABEL_KEYS]
        items += [(f"custom_{b['id']}", b["text"])
                  for b in db.execute("SELECT id, text FROM buttons ORDER BY id").fetchall()]
        rows = [[Btn(name, callback_data=f"a:color:{button_key}")] for button_key, name in items]
        await context.bot.send_message(uid, "🎨 رنگ کدوم دکمه رو تغییر بدم؟", reply_markup=Markup(rows))
        return
    current = one("SELECT style FROM button_styles WHERE button_key=?", key)
    current_style = current["style"] if current else "default"
    choices = [("🔵 آبی", "primary"), ("🟢 سبز", "success"),
               ("🔴 قرمز", "danger"), ("⚪ پیش‌فرض", "default")]
    rows = [[Btn(("✅ " if style == current_style else "") + title,
                 callback_data=f"c:{key}:{style}")] for title, style in choices]
    await context.bot.send_message(uid, "رنگ جدید این دکمه رو انتخاب کن:", reply_markup=Markup(rows))


async def broadcast(context, admin, src_msg):
    sent = 0
    for row in db.execute("SELECT id FROM users WHERE banned=0").fetchall():
        for _ in range(2):
            try:
                await context.bot.copy_message(row["id"], admin, src_msg)
                sent += 1
                break
            except RetryAfter as e:
                wait = e.retry_after
                await asyncio.sleep(getattr(wait, "total_seconds", lambda: wait)() + 1)
            except (Forbidden, TelegramError):
                break
        await asyncio.sleep(0.05)
    await context.bot.send_message(admin, f"📣 ارسال شد به {sent} نفر.")


async def admin_input(update, context, action):
    uid = update.effective_user.id
    text = (update.message.text or "").strip()
    if isinstance(action, tuple):
        await button_input(update, context, action)
        return
    if action == "broadcast":
        context.application.create_task(broadcast(context, uid, update.message.message_id))
        result = "در حال ارسال..."
    elif action in ("addchannel", "delchannel"):
        if not text.startswith("@"):
            result = "یوزرنیم کانال باید با @ شروع بشه."
        elif action == "addchannel":
            q("INSERT OR IGNORE INTO channels VALUES(?)", text)
            result = "اضافه شد. ربات باید ادمین کانال باشه."
        else:
            q("DELETE FROM channels WHERE username=?", text)
            result = "حذف شد."
    elif not text.isdecimal():
        result = "آیدی عددی معتبر بفرست."
    else:
        target = int(text)
        if action in ("addadmin", "deladmin") and uid != OWNER_ID:
            result = "فقط مالک ربات می‌تونه."
        elif action == "addadmin":
            q("INSERT OR IGNORE INTO admins VALUES(?)", target)
            result = "✅ ادمین اضافه شد."
        elif action == "deladmin":
            q("DELETE FROM admins WHERE id=?", target)
            result = "ادمین حذف شد."
        elif action == "ban" and is_admin(target):
            result = "ادمین رو نمیشه مسدود کرد."
        else:
            get_user(target)
            q("UPDATE users SET banned=? WHERE id=?", int(action == "ban"), target)
            if action == "ban":
                await end_random(context, target)
            result = "انجام شد."
    await update.message.reply_text(result, reply_markup=main_kb(uid))


# ---------- پیام‌های معمولی ----------
async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update, context):
        return
    uid = update.effective_user.id
    msg = update.message
    text = msg.text
    data = context.user_data

    if text == B_END:
        await end_random(context, uid)
        return

    if text == B_REVEAL:
        await reveal(update, context)
        return

    pid = partner_of(uid)
    if not pid:
        if text == B_CANCEL:
            data.pop("state", None)
            await msg.reply_text("لغو شد.", reply_markup=main_kb(uid))
            return
        if text in (B_GLOBAL_ON, B_GLOBAL_OFF):
            data.pop("state", None)
            q("DELETE FROM queue WHERE user=?", uid)
            # دکمه وضعیت فعلی را نشان می‌دهد؛ زدنش آن را برعکس می‌کند
            enable = text == B_GLOBAL_OFF
            q("UPDATE users SET global_mode=? WHERE id=?", int(enable), uid)
            await msg.reply_text(
                "🌍 حالت جهانی روشن شد. هرکی چت تصادفی بزنه ممکنه ناشناس بهت وصل بشه."
                if enable else "حالت جهانی خاموش شد.", reply_markup=main_kb(uid))
            return
        custom = one("SELECT * FROM buttons WHERE text=?", text) if text else None
        if custom:
            data.pop("state", None)
            q("DELETE FROM queue WHERE user=?", uid)
            try:
                await context.bot.copy_message(
                    uid, custom["chat"], custom["msg"], reply_markup=main_kb(uid))
            except TelegramError:
                await msg.reply_text("جواب این دکمه در دسترس نیست.", reply_markup=main_kb(uid))
            return
        if text in (B_LINK, B_RANDOM, B_SETTINGS, B_HELP, B_ADMIN):
            data.pop("state", None)
            q("DELETE FROM queue WHERE user=?", uid)
        if text == B_LINK:
            link = f"https://t.me/{context.bot.username}?start={get_user(uid)['code']}"
            await msg.reply_text(f"این لینک ناشناس توئه، بذارش تو بیو:\n\n{link}", reply_markup=main_kb(uid))
            return
        if text == B_RANDOM:
            await join_random(update, context)
            return
        if text == B_SETTINGS:
            state = "روشن ✅" if get_user(uid)["receiving"] else "خاموش ❌"
            await msg.reply_text("تنظیمات:", reply_markup=Markup([
                [Btn(f"دریافت پیام: {state}", callback_data="s:toggle")],
                [Btn("♻️ ساخت لینک جدید", callback_data="s:newlink")],
                [Btn("🔓 رفع همه بلاک‌ها", callback_data="s:unblock")]]))
            return
        if text == B_HELP:
            await msg.reply_text("لینکت رو پخش کن تا بقیه ناشناس بهت پیام بدن. "
                                 "زیر هر پیام می‌تونی پاسخ بدی، بلاک یا گزارش کنی.\n"
                                 "🌍 با روشن کردن حالت جهانی، بقیه از چت تصادفی می‌تونن بهت وصل بشن.\n"
                                 "🎭 رونمایی: فقط اگه هر دو طرف بزنن، آیدی‌ها رد و بدل می‌شه.")
            return
        if text == B_ADMIN and is_admin(uid):
            await msg.reply_text("🛠 پنل مدیریت", reply_markup=admin_kb(uid))
            return

    now = time.monotonic()
    if now - data.get("last", 0) < FLOOD_SECONDS:
        await msg.reply_text("یه کم آروم‌تر 🙂 دوباره بفرست.")
        return
    data["last"] = now

    if pid:
        if not await deliver(context, uid, pid, msg.message_id, buttons=False):
            await msg.reply_text("پیام نرسید.")
        return

    state = data.pop("state", None)
    if not state:
        await msg.reply_text("از منو انتخاب کن 👇", reply_markup=main_kb(uid))
        return
    kind, value = state
    if kind == "admin":
        if is_admin(uid):
            await admin_input(update, context, value)
        return

    if kind == "reply":
        original = one("SELECT * FROM messages WHERE id=? AND recipient=?", value, uid)
        target = original["sender"] if original else None
    else:
        target = value
    user = one("SELECT * FROM users WHERE id=?", target) if target else None
    ok = (user and not user["banned"] and not is_blocked(target, uid)
          and (kind == "reply" or user["receiving"]))
    if ok:
        ok = await deliver(context, uid, target, msg.message_id)
    await msg.reply_text("✅ ارسال شد." if ok else "❌ ارسال نشد.", reply_markup=main_kb(uid))


# ---------- دکمه‌های شیشه‌ای ----------
async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await guard(update, context):
        await query.answer()
        return
    uid = query.from_user.id
    action, value = query.data.split(":", 1)
    note = None

    async def say(text, **kw):
        await context.bot.send_message(uid, text, **kw)

    if action in ("reply", "seen", "block", "report"):
        m = one("SELECT * FROM messages WHERE id=? AND recipient=?", int(value), uid)
        if not m:
            note = "پیام پیدا نشد."
        elif action == "reply":
            if partner_of(uid):
                note = "اول چت تصادفی رو تموم کن."
            else:
                context.user_data["state"] = ("reply", m["id"])
                await say("پاسخت رو بنویس:", reply_markup=CANCEL_KB)
        elif action == "seen":
            if not m["seen"]:
                q("UPDATE messages SET seen=1 WHERE id=?", m["id"])
                try:
                    await context.bot.send_message(
                        m["sender"], "👁 پیامت دیده شد.", reply_to_message_id=m["src_msg"])
                except TelegramError:
                    pass
            note = "ثبت شد."
        elif action == "block":
            q("INSERT OR IGNORE INTO blocks VALUES(?,?)", uid, m["sender"])
            note = "بلاک شد."
        else:
            q("UPDATE messages SET reported=1 WHERE id=?", m["id"])
            note = "گزارش برای ادمین‌ها ثبت شد."
    elif action == "s":
        if value == "toggle":
            q("UPDATE users SET receiving=1-receiving WHERE id=?", uid)
            note = "دریافت روشن شد" if get_user(uid)["receiving"] else "دریافت خاموش شد"
        elif value == "newlink":
            q("UPDATE users SET code=? WHERE id=?", secrets.token_urlsafe(8), uid)
            note = "لینک جدید ساخته شد؛ لینک قبلی باطل شد."
        else:
            q("DELETE FROM blocks WHERE owner=?", uid)
            note = "همه رفع بلاک شدن."
    elif action == "a" and is_admin(uid):
        if value == "togglebot":
            new_state = not bot_enabled()
            set_bot_enabled(new_state)
            note = "ربات روشن شد؛ کاربران می‌تونن دوباره استفاده کنن." if new_state else "ربات خاموش شد؛ فقط ادمین‌ها دسترسی دارن."
            await say("▶️ ربات روشنه." if new_state else "⏸ ربات خاموشه.",
                      reply_markup=admin_kb(uid))
        elif value == "colors":
            await color_menu(context, uid)
        elif value.startswith("color:"):
            await color_menu(context, uid, value.split(":", 1)[1])
        else:
            prompts = {"broadcast": "پیام همگانی رو بفرست:", "ban": "آیدی عددی کاربر:",
                       "unban": "آیدی عددی کاربر:", "addadmin": "آیدی عددی ادمین جدید:",
                       "deladmin": "آیدی عددی ادمین:", "addchannel": "یوزرنیم کانال (مثلا @mychannel):",
                       "delchannel": "یوزرنیم کانال برای حذف:"}
            owner_only = ("addadmin", "deladmin", "admins")
            if value in owner_only and uid != OWNER_ID:
                note = "فقط مالک ربات."
            elif value in prompts:
                if partner_of(uid):
                    note = "اول چت تصادفی رو تموم کن."
                else:
                    context.user_data["state"] = ("admin", value)
                    await say(prompts[value], reply_markup=CANCEL_KB)
            elif value == "buttons":
                await say("🎛 دکمه‌ها", reply_markup=Markup([
                    [Btn("➕ دکمه جدید", callback_data="b:add"), Btn("✏️ تغییر اسم", callback_data="b:ren")],
                    [Btn("💬 تغییر جواب", callback_data="b:ans"), Btn("🗑 حذف", callback_data="b:del")]]))
            elif value == "stats":
                count = lambda sql: one(sql)[0]
                await say(f"👤 کاربران: {count('SELECT COUNT(*) FROM users')}\n"
                          f"✉️ پیام‌ها: {count('SELECT COUNT(*) FROM messages')}\n"
                          f"⛔️ مسدود: {count('SELECT COUNT(*) FROM users WHERE banned=1')}\n"
                          f"⚠️ گزارش باز: {count('SELECT COUNT(*) FROM messages WHERE reported=1')}")
            elif value == "admins":
                ids = [str(r["id"]) for r in db.execute("SELECT id FROM admins")]
                await say("\n".join(ids) or "ادمینی اضافه نشده.")
            elif value == "channels":
                names = [r["username"] for r in db.execute("SELECT username FROM channels")]
                await say("کانال‌ها: " + (" ".join(names) or "هیچی"), reply_markup=Markup([[
                    Btn("➕ افزودن", callback_data="a:addchannel"),
                    Btn("➖ حذف", callback_data="a:delchannel")]]))
            elif value == "reports":
                rows = db.execute("SELECT * FROM messages WHERE reported=1 LIMIT 5").fetchall()
                if not rows:
                    await say("گزارشی نیست.")
                for m in rows:
                    buttons = Markup([[Btn("⛔️ مسدود کن", callback_data=f"r:ban:{m['id']}"),
                                       Btn("رد گزارش", callback_data=f"r:skip:{m['id']}")]])
                    try:
                        await context.bot.copy_message(uid, m["sender"], m["src_msg"], reply_markup=buttons)
                    except TelegramError:
                        await say(f"گزارش #{m['id']} (متن در دسترس نیست)", reply_markup=buttons)
    elif action == "b" and is_admin(uid):
        if partner_of(uid):
            note = "اول چت تصادفی رو تموم کن."
        else:
            await button_menu(context, uid, value)
    elif action == "c" and is_admin(uid):
        key, style = value.rsplit(":", 1)
        if style == "default":
            q("DELETE FROM button_styles WHERE button_key=?", key)
        elif style in ("primary", "success", "danger"):
            q("INSERT OR REPLACE INTO button_styles(button_key, style) VALUES(?,?)", key, style)
        await say("✅ رنگ ذخیره شد. برای دیدن رنگ جدید /start رو بزن.")
    elif action == "r" and is_admin(uid):
        verdict, mid = value.split(":")
        m = one("SELECT * FROM messages WHERE id=?", int(mid))
        if m:
            if verdict == "ban" and not is_admin(m["sender"]):
                q("UPDATE users SET banned=1 WHERE id=?", m["sender"])
                await end_random(context, m["sender"])
            q("UPDATE messages SET reported=0 WHERE id=?", m["id"])
        note = "انجام شد."
    await query.answer(note)


async def on_error(update, context):
    logging.error("error", exc_info=context.error)


def build_app(token):
    app = Application.builder().token(token).build()
    private = filters.ChatType.PRIVATE
    content = (filters.TEXT | filters.PHOTO | filters.VIDEO | filters.VOICE | filters.AUDIO
               | filters.Document.ALL | filters.Sticker.ALL | filters.ANIMATION | filters.VIDEO_NOTE)
    app.add_handler(CommandHandler("start", start, filters=private))
    app.add_handler(CommandHandler("report", report_cmd, filters=private))
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE & content & ~filters.COMMAND, on_message))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # توکن در لاگ نیفتد
    if not os.getenv("BOT_TOKEN") or not OWNER_ID:
        raise SystemExit("BOT_TOKEN و OWNER_ID را تنظیم کنید.")
    build_app(os.environ["BOT_TOKEN"]).run_polling()
