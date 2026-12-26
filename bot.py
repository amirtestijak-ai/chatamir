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
from telegram import KeyboardButton as KBtn, ReplyKeyboardMarkup, Update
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
  receiving INTEGER DEFAULT 1, created INTEGER);
CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS blocks(owner INTEGER, blocked INTEGER, PRIMARY KEY(owner, blocked));
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, sender INTEGER, recipient INTEGER,
  src_msg INTEGER, seen INTEGER DEFAULT 0, reported INTEGER DEFAULT 0, created INTEGER);
CREATE TABLE IF NOT EXISTS pairs(user INTEGER PRIMARY KEY, partner INTEGER);
CREATE TABLE IF NOT EXISTS queue(user INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS channels(username TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS button_styles(key TEXT PRIMARY KEY, style TEXT NOT NULL DEFAULT 'primary');
""")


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


def is_blocked(owner, sender):
    return one("SELECT 1 FROM blocks WHERE owner=? AND blocked=?", owner, sender) is not None


def partner_of(uid):
    row = one("SELECT partner FROM pairs WHERE user=?", uid)
    return row["partner"] if row else None


# ---------- کیبوردها ----------
B_LINK, B_RANDOM, B_SETTINGS, B_HELP = "🔗 لینک ناشناس من", "🎲 چت تصادفی", "⚙️ تنظیمات", "❓ راهنما"
B_ADMIN, B_CANCEL, B_END = "🛠 پنل مدیریت", "❌ انصراف", "⛔️ پایان چت"


# Button colors are stored in SQLite and can be changed from the admin panel.
BUTTON_LABELS = {
    "link": B_LINK, "random": B_RANDOM, "settings": B_SETTINGS,
    "help": B_HELP, "admin": B_ADMIN, "cancel": B_CANCEL, "end": B_END,
}
BUTTON_COLORS = {"primary": "آبی", "success": "سبز", "danger": "قرمز"}

def button_style(key):
    row = one("SELECT style FROM button_styles WHERE key=?", key)
    return row["style"] if row and row["style"] in BUTTON_COLORS else "primary"

def styled_button(key):
    return KBtn(BUTTON_LABELS[key], style=button_style(key))

def main_kb(uid):
    rows = [[styled_button("link"), styled_button("random")],
            [styled_button("settings"), styled_button("help")]]
    if is_admin(uid):
        rows.append([styled_button("admin")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

def cancel_kb():
    return ReplyKeyboardMarkup([[styled_button("cancel")]], resize_keyboard=True)

def end_kb():
    return ReplyKeyboardMarkup([[styled_button("end")]], resize_keyboard=True)

def button_color_kb():
    rows = [[Btn(f"{BUTTON_LABELS[k]} — {BUTTON_COLORS[button_style(k)]}", callback_data=f"a:pickcolor:{k}")]
            for k in BUTTON_LABELS]
    return Markup(rows)


def msg_buttons(mid):
    return Markup([
        [Btn("✍️ پاسخ", callback_data=f"reply:{mid}", style="primary"), Btn("👁 دیدم", callback_data=f"seen:{mid}", style="success")],
        [Btn("🚫 بلاک", callback_data=f"block:{mid}", style="danger"), Btn("⚠️ گزارش", callback_data=f"report:{mid}", style="danger")],
    ])


def admin_kb(uid):
    rows = [
        [Btn("📊 آمار", callback_data="a:stats"), Btn("📣 پیام همگانی", callback_data="a:broadcast")],
        [Btn("⛔️ مسدود کردن", callback_data="a:ban"), Btn("✅ رفع مسدودی", callback_data="a:unban")],
        [Btn("⚠️ گزارش‌ها", callback_data="a:reports"), Btn("📢 عضویت اجباری", callback_data="a:channels")],
        [Btn("🎨 رنگ دکمه‌ها", callback_data="a:buttoncolors")],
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
        await update.message.reply_text("اول چت تصادفی را تمام کن.", reply_markup=end_kb())
        return
    q("DELETE FROM queue WHERE user=?", uid)
    if not code:
        await update.message.reply_text(
            "🖤 به دنیای چت ناشناس خوش اومدی!\n\n"
            "اینجا می‌تونی بدون اینکه هویتت مشخص بشه پیام بفرستی،\n"
            "از لینک اختصاصی خودت پیام ناشناس بگیری یا با یک نفر تصادفی چت کنی.\n\n"
            "✨ آماده‌ای؟ از دکمه‌های پایین شروع کن.", reply_markup=main_kb(uid))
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
            reply_markup=cancel_kb())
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


async def join_random(update, context):
    uid = update.effective_user.id
    if partner_of(uid):
        return
    other = one("""SELECT user FROM queue WHERE user!=?
                   AND user NOT IN (SELECT blocked FROM blocks WHERE owner=?)
                   AND user NOT IN (SELECT owner FROM blocks WHERE blocked=?)
                   AND user NOT IN (SELECT id FROM users WHERE banned=1) LIMIT 1""", uid, uid, uid)
    if not other:
        q("INSERT OR IGNORE INTO queue VALUES(?)", uid)
        await update.message.reply_text("⏳ دنبال یه نفر می‌گردم...", reply_markup=end_kb())
        return
    pid = other["user"]
    q("DELETE FROM queue WHERE user IN (?,?)", uid, pid)
    q("INSERT OR REPLACE INTO pairs VALUES(?,?)", uid, pid)
    q("INSERT OR REPLACE INTO pairs VALUES(?,?)", pid, uid)
    for user in (uid, pid):
        context.application.user_data[user].pop("state", None)
        try:
            await context.bot.send_message(
                user, "✅ وصل شدی! برای گزارش طرف مقابل /report بزن.", reply_markup=end_kb())
        except TelegramError:
            pass


async def end_random(context, uid):
    pid = partner_of(uid)
    q("DELETE FROM queue WHERE user=?", uid)
    q("DELETE FROM pairs WHERE user IN (?,?)", uid, pid or uid)
    for user in filter(None, (uid, pid)):
        try:
            await context.bot.send_message(user, "چت تموم شد.", reply_markup=main_kb(user))
        except TelegramError:
            pass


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

    pid = partner_of(uid)
    if not pid:
        if text == B_CANCEL:
            data.pop("state", None)
            await msg.reply_text("لغو شد.", reply_markup=main_kb(uid))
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
                                 "زیر هر پیام می‌تونی پاسخ بدی، بلاک یا گزارش کنی.")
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
                await say("پاسخت رو بنویس:", reply_markup=cancel_kb())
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
        if value == "buttoncolors":
            await say("🎨 تنظیم رنگ دکمه‌ها\n\nدکمه‌ای که می‌خوای رنگش رو عوض کنی انتخاب کن:", reply_markup=button_color_kb())
        elif value.startswith("pickcolor:"):
            key = value.split(":", 1)[1]
            if key not in BUTTON_LABELS:
                note = "دکمه معتبر نیست."
            else:
                colors = Markup([[
                    Btn("🔵 آبی", callback_data=f"a:setcolor:{key}:primary"),
                    Btn("🟢 سبز", callback_data=f"a:setcolor:{key}:success"),
                    Btn("🔴 قرمز", callback_data=f"a:setcolor:{key}:danger"),
                ]])
                await say(f"رنگ جدید برای «{BUTTON_LABELS[key]}» رو انتخاب کن:", reply_markup=colors)
        elif value.startswith("setcolor:"):
            parts = value.split(":")
            if len(parts) == 3 and parts[1] in BUTTON_LABELS and parts[2] in BUTTON_COLORS:
                q("INSERT OR REPLACE INTO button_styles(key, style) VALUES(?,?)", parts[1], parts[2])
                note = f"رنگ «{BUTTON_LABELS[parts[1]]}» روی {BUTTON_COLORS[parts[2]]} تنظیم شد."
                await say(note, reply_markup=main_kb(uid))
            else:
                note = "تنظیم رنگ نامعتبره."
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
                    await say(prompts[value], reply_markup=cancel_kb())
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
