# -*- coding: utf-8 -*-
"""
Starzone — from-scratch replica of @Starzone_Bot (visible behaviour only)
=========================================================================
Single-file bot built with aiogram 3.x + SQLite (stdlib sqlite3).

Clean-room re-implementation of everything a normal user can SEE in
@Starzone_Bot: forced-join gate (@Starzone + @StarzoneGP), welcome text,
the tatweel (kashida) reply keyboard, Stars / Gifts / Premium / TON-GRAM
shops, channel Boost shop, wallet & account levels, orders, referral
(Earn), support (Nexy AI stub + direct message), Starzone Cards and the
games centre, plus a functional admin panel.

Supplier / Fragment / payment backends are TODO stubs (see
deliver_order() and the payment handlers). Only visible behaviour is
replicated.

Coloured buttons (Bot API 9.x):
  Telegram inline/reply buttons support `style`:
      "success" -> green, "primary" -> blue/teal, "danger" -> red/brown-ish.
  In the original bot the brown buttons are Back / cancel / secondary
  actions; the Bot API has no dedicated "brown" style, so this replica
  maps the original's brown to "danger" (the closest Bot API style,
  which renders in the same warm red/brown family on current clients):

      COLOR_MAP = {
          "green": "success",   # buy / confirm / main shop rows
          "blue":  "primary",   # blue/teal service rows
          "brown": "danger",    # back / cancel / insufficient-balance rows
      }

  btn()/kbtn() pass style= and icon_custom_emoji_id= when the installed
  aiogram version supports them and silently fall back to plain buttons
  on older aiogram versions.

Custom (premium) emojis:
  The original bot decorates many labels with Telegram custom emojis.
  Their custom_emoji_id values CANNOT be extracted from Telegram Web, so
  CUSTOM_EMOJI_IDS ships EMPTY ({}) and labels keep their standard emoji
  prefixes. To use the real premium emojis: open your own bot, send
  yourself a message containing each premium emoji, read its
  custom_emoji_id (e.g. via a debug handler printing message.entities),
  fill CUSTOM_EMOJI_IDS and the buttons render them via
  icon_custom_emoji_id automatically (see btn()/kbtn()).
"""

import asyncio
import json
import logging
import os
import random
import sqlite3
import string
import time
from contextlib import closing
from html import escape

from aiogram.exceptions import TelegramMigrateToChat
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    ChatMemberUpdated,
    CopyTextButton,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

# ---------------------------------------------------------------------------
# Config (.env)
# ---------------------------------------------------------------------------

def _load_dotenv(path: str = ".env") -> None:
    """Tiny .env loader (no external dependency)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


_load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_IDS = {
    int(x) for x in os.environ.get(
        "ADMIN_IDS", "").replace(";", ",").replace("،", ",").split(",")
    if x.strip().lstrip("-").isdigit()
}
DB_PATH = os.environ.get("DB_PATH") or os.path.join(
    os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
    or os.path.dirname(os.path.abspath(__file__)), "bot.db")

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("starzone")

# ---------------------------------------------------------------------------
# Custom emoji IDs — EMPTY on purpose (see module docstring).
# IDs are NOT extractable from Telegram Web; standard emoji fallbacks are
# used in the labels. Fill this dict with real custom_emoji_id values and
# btn()/kbtn() will pass them as icon_custom_emoji_id automatically.
# ---------------------------------------------------------------------------
CUSTOM_EMOJI_IDS = {}

# Colour mapping observed in the original bot (see module docstring).
STYLE_SUCCESS = "success"   # green — buy / confirm / shop rows
STYLE_PRIMARY = "primary"   # blue/teal — service rows
STYLE_DANGER = "danger"     # brown-ish in the original — back / cancel


def btn(text, callback_data=None, *, style=None, emoji_key=None, url=None,
        web_app=None):
    """InlineKeyboardButton with optional Bot API style + custom emoji icon.

    Falls back to a plain button when the installed aiogram version does
    not know the style/icon_custom_emoji_id/web_app fields yet.
    """
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if web_app is not None:
        kwargs["web_app"] = web_app
    icon = CUSTOM_EMOJI_IDS.get(emoji_key) if emoji_key else None
    attempts = []
    full = dict(kwargs)
    if style is not None:
        full["style"] = style
    if icon:
        full["icon_custom_emoji_id"] = icon
    attempts.append(full)
    if icon:
        no_icon = dict(kwargs)
        if style is not None:
            no_icon["style"] = style
        attempts.append(no_icon)
    attempts.append(dict(kwargs))
    last_exc = None
    for att in attempts:
        try:
            return InlineKeyboardButton(**att)
        except Exception as exc:  # older aiogram without style/icon fields
            last_exc = exc
    raise last_exc


def kbtn(text, *, style=None, emoji_key=None, web_app=None,
         request_contact=False):
    """Reply KeyboardButton with optional Bot API style + custom emoji icon."""
    kwargs = {"text": text}
    if web_app is not None:
        kwargs["web_app"] = web_app
    if request_contact:
        kwargs["request_contact"] = True
    icon = CUSTOM_EMOJI_IDS.get(emoji_key) if emoji_key else None
    attempts = []
    full = dict(kwargs)
    if style is not None:
        full["style"] = style
    if icon:
        full["icon_custom_emoji_id"] = icon
    attempts.append(full)
    if icon:
        no_icon = dict(kwargs)
        if style is not None:
            no_icon["style"] = style
        attempts.append(no_icon)
    attempts.append(dict(kwargs))
    last_exc = None
    for att in attempts:
        try:
            return KeyboardButton(**att)
        except Exception as exc:
            last_exc = exc
    raise last_exc


def off_items() -> set:
    return set(filter(None, get_setting("off_items", "").split(",")))


def item_key(data: str) -> str:
    """کلید محصولِ پشت یک دکمه خرید (مطابق کلیدهای price_items)."""
    parts = (data or "").split(":")
    head = ":".join(parts[:2])
    if data == "stars:custom":
        return "per"
    prefix = {"stars:pack": "s", "gift:open": "g", "premium:plan": "m",
              "boost:plan": "b"}.get(head)
    if prefix:
        return prefix + parts[-1]
    return {"ton:method:wallet": "tw", "ton:method:direct": "td"}.get(data, "")


def ikb(rows):
    off = off_items()
    if off:
        rows = [[b for b in r if item_key(b.callback_data) not in off]
                for r in rows]
        rows = [r for r in rows if r]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def fmt(n) -> str:
    """Format a Toman amount with thousands separators (e.g. 225,500)."""
    try:
        return f"{int(round(float(n))):,}"
    except (TypeError, ValueError):
        return str(n)


# ---------------------------------------------------------------------------
# Static catalogue data (seeded from the exploration report; prices also
# live in the settings table and are admin-editable)
# ---------------------------------------------------------------------------

# Stars packs shown in the shop (custom amount: min 50, max 1000).
STARS_PACKS = [50, 100, 200, 500]
STARS_MIN, STARS_MAX = 50, 1000

# 11 star gifts: key -> (label, stars, toman price at report time).
# Prices float in the original; these are the observed snapshot values and
# the per-gift Toman price is recomputed from the star value when the
# admin changes `price_per_star` only if `gift_price_mode` is "auto"
# (default: fixed snapshot below, editable in the admin panel).
GIFTS = [
    # key,        label,                    stars, toman
    ("heart",     "💗 قلب",                 15,    68000),
    ("bear",      "🧸 تدی",                 15,    69000),
    ("giftbox",   "🎁 کادو",                25,    114000),
    ("rose",      "🌹 گل رز",               25,    114000),
    ("cake",      "🎂 کیک",                 50,    229000),
    ("bouquet",   "💐 گل",                  50,    229000),
    ("rocket",    "🚀 سفینه",               50,    229000),
    ("trophy",    "🏆 جام",                 100,   458000),
    ("ring",      "💍 حلقه",                100,   458000),
    ("bottle",    "🍾 بطری",                50,    229000),
    ("diamond",   "💎 الماس",               100,   458000),
]
GIFT_BY_KEY = {g[0]: g for g in GIFTS}

# Premium plans: months -> toman price (report snapshot, admin-editable).
PREMIUM_PLANS = {3: 3555500, 6: 4740500, 12: 8596000}

# Boost plans. duration_days -> list of plan dicts.
# Fields: key, label, style, price per boost (Toman), min, max, time text.
# NOTE (from the report): the plain 30-day «به‌صرفه» plan appears ONLY in
# the comparison table of the original — it has no price and no order
# button there. It is therefore comparison-only here as well
# (orderable=False).
BOOST_PLANS = {
    7: [
        {"key": "speed7", "label": "پلن سرعتی", "style": STYLE_SUCCESS,
         "price": 26000, "min": 1, "max": 100000, "time": "1 ساعت",
         "avg": "1 ساعت", "quality": "معمولی",
         "orderable": True},
        {"key": "vip7", "label": "پلن ویژه", "style": STYLE_SUCCESS,
         "price": 14300, "min": 2, "max": 100000, "time": "24 ساعت",
         "avg": "24 ساعت", "quality": "عالی - تضمینی",
         "orderable": True},
    ],
    30: [
        {"key": "speed30", "label": "پلن سرعتی", "style": STYLE_SUCCESS,
         "price": 79900, "min": 1, "max": 100000, "time": "30 دقیقه",
         "avg": "30 دقیقه", "quality": "معمولی",
         "orderable": True},
        {"key": "vip30", "label": "پلن ویژه", "style": STYLE_SUCCESS,
         "price": 55500, "min": 2, "max": 100000, "time": "18 ساعت",
         "avg": "18 ساعت", "quality": "بهترین - تضمینی",
         "orderable": True},
        {"key": "sav_speed30", "label": "پلن به‌صرفه - سرعتی",
         "style": STYLE_SUCCESS,
         "price": 47300, "min": 10, "max": 100000, "time": "1 ساعت",
         "avg": "1 ساعت", "quality": "معمولی",
         "orderable": True},
        # Comparison-only entry — no price / no order button in original.
        {"key": "sav30", "label": "پلن به‌صرفه", "style": STYLE_SUCCESS,
         "price": None, "min": 10, "max": 100000, "time": "3 ساعت",
         "avg": "3 ساعت", "quality": "معمولی",
         "orderable": False},
    ],
}

# Account levels: level -> (daily top-up limit in Toman, requirement text)
LEVELS = {
    1: (500_000, "احراز هویت سطح ۱ (شماره موبایل)"),
    2: (2_000_000, "تکمیل احراز هویت سطح ۲"),
    3: (8_000_000, "تکمیل احراز هویت سطح ۳"),
}

# Games centre: (key, label) — 6 games, 3 rows of 2.
GAMES = [
    ("doz", "⭕ دوز"),
    ("mine", "💣 مین یاب"),
    ("dice", "🎲 تاس"),
    ("rps", "✊ سنگ کاغذ قیچی"),
    ("dart", "🎯 دارت"),
    ("bowling", "🎳 بولینگ"),
]
GAME_BY_KEY = {g[0]: g[1] for g in GAMES}


# ---------------------------------------------------------------------------
# Database (SQLite)
# ---------------------------------------------------------------------------

DEFAULT_SETTINGS = {
    # Forced-join gate
    "gate_enabled": "0",
    "gate_channels": "",
    # Stars
    "price_per_star": "4512",          # Toman per star (floats in original)
    "stars_price_50": "225500",        # observed 50-star pack price
    # Premium (Toman)
    "premium_3": str(PREMIUM_PLANS[3]),
    "premium_6": str(PREMIUM_PLANS[6]),
    "premium_12": str(PREMIUM_PLANS[12]),
    # TON / GRAM (Toman per 1 TON)
    "ton_wallet_price": "328500",      # buy via personal wallet method
    "ton_direct_price": "329750",      # direct Telegram charge method
    "ton_wallet_address": "",          # admin sets the deposit address
    # Boost prices JSON: {"speed7": 26000, ...} — overrides BOOST_PLANS
    "boost_prices": "{}",
    # Card-to-card payment
    "card_number": "",
    "report_channel": "",
    "card_holder": "",
    # Referral
    "referral_percent": "2",
    # Support
    "support_username": "",
    # WebApp placeholders (NFT market / my referrals)
    "referrals_webapp_url": "https://starzone.example/referrals",
}


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with closing(db()) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                user_id     INTEGER PRIMARY KEY,
                username    TEXT,
                full_name   TEXT,
                balance     INTEGER NOT NULL DEFAULT 0,
                level       INTEGER NOT NULL DEFAULT 0,
                banned      INTEGER NOT NULL DEFAULT 0,
                referrer_id INTEGER,
                joined_at   INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings(
                key   TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS orders(
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                code        TEXT UNIQUE,
                user_id     INTEGER NOT NULL,
                kind        TEXT NOT NULL,
                title       TEXT NOT NULL,
                amount      INTEGER NOT NULL DEFAULT 0,
                price       INTEGER NOT NULL DEFAULT 0,
                recipient   TEXT,
                status      TEXT NOT NULL DEFAULT 'pending',
                created_at  INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS products(
                id     INTEGER PRIMARY KEY AUTOINCREMENT,
                name   TEXT NOT NULL,
                price  INTEGER NOT NULL,
                color  TEXT NOT NULL,
                miu    INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS discount_codes(
                code    TEXT PRIMARY KEY,
                percent INTEGER NOT NULL,
                active  INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS tickets(
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                text       TEXT,
                created_at INTEGER NOT NULL
            );
            """
        )
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
        if "pay_amount" not in cols:
            conn.execute("ALTER TABLE orders ADD COLUMN pay_amount INTEGER "
                         "NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE orders ADD COLUMN paid_by TEXT "
                         "NOT NULL DEFAULT ''")
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
        pcols = {r["name"] for r in
                 conn.execute("PRAGMA table_info(products)")}
        if "cat" not in pcols:
            conn.execute("ALTER TABLE products ADD COLUMN cat TEXT "
                         "NOT NULL DEFAULT 'shop'")
        if not conn.execute("SELECT 1 FROM settings WHERE key='teddy'"
                            ).fetchone():
            conn.execute("INSERT INTO products(name,price,color,active,cat) "
                         "VALUES('🧸 تدی آنجل',0,'success',0,'gift')")
            conn.execute("INSERT INTO settings VALUES('teddy','1')")
        if "miu" not in cols:
            conn.execute("ALTER TABLE orders ADD COLUMN miu INTEGER "
                         "NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE orders ADD COLUMN miu_card TEXT "
                         "NOT NULL DEFAULT ''")
        ocols = {r["name"] for r in
                 conn.execute("PRAGMA table_info(orders)")}
        if "discounted" not in ocols:
            conn.execute("ALTER TABLE orders ADD COLUMN discounted INTEGER "
                         "NOT NULL DEFAULT 0")
        for col in ("gift_text", "gift_hidden"):
            if col not in ocols:
                conn.execute(f"ALTER TABLE orders ADD COLUMN {col} TEXT "
                             "NOT NULL DEFAULT ''")
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
                (k, v))
        conn.commit()


def get_setting(key: str, default: str = "") -> str:
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with closing(db()) as conn:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        conn.commit()


def setting_int(key: str, default: int = 0) -> int:
    try:
        return int(float(get_setting(key, str(default))))
    except ValueError:
        return default


def parse_channel(entry: str):
    """(شناسه برای بررسی، لینک دکمه) از ورودی‌های @name / t.me / -100..|لینک"""
    target, _, url = entry.strip().partition("|")
    target, url = target.strip(), url.strip()
    if "t.me/" in target and "/+" not in target and "joinchat" not in target:
        target = target.split("t.me/")[1].split("/")[0].split("?")[0]
    if target and not target.startswith(("@", "-", "http")):
        target = "@" + target
    if not url and target.startswith("@"):
        url = f"https://t.me/{target[1:]}"
    return target, url


def gate_entries() -> list:
    raw = get_setting("gate_channels", "").replace("،", ",")
    return [parse_channel(c) for c in raw.split(",") if c.strip()]


def gate_channels() -> list:
    return [target for target, _ in gate_entries()]


def ensure_user(user_id: int, username: str = "", full_name: str = "",
                referrer_id: int = None) -> dict:
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO users(user_id,username,full_name,referrer_id,"
                "joined_at) VALUES(?,?,?,?,?)",
                (user_id, username or "", full_name or "", referrer_id,
                 int(time.time())))
            conn.commit()
            row = conn.execute(
                "SELECT * FROM users WHERE user_id=?",
                (user_id,)).fetchone()
        else:
            conn.execute(
                "UPDATE users SET username=?, full_name=? WHERE user_id=?",
                (username or row["username"], full_name or row["full_name"],
                 user_id))
            conn.commit()
    return dict(row)


def get_user(user_id: int):
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    return dict(row) if row else None


def change_balance(user_id: int, delta: int) -> int:
    with closing(db()) as conn:
        conn.execute(
            "UPDATE users SET balance=balance+? WHERE user_id=?",
            (delta, user_id))
        conn.commit()
        row = conn.execute(
            "SELECT balance FROM users WHERE user_id=?",
            (user_id,)).fetchone()
    return row["balance"] if row else 0


def new_order_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(random.choice(alphabet) for _ in range(8))


def create_order(user_id: int, kind: str, title: str, amount: int,
                 price: int, recipient: str = "") -> str:
    code = new_order_code()
    with closing(db()) as conn:
        while conn.execute("SELECT 1 FROM orders WHERE code=?",
                           (code,)).fetchone():
            code = new_order_code()
        conn.execute(
            "INSERT INTO orders(code,user_id,kind,title,amount,price,"
            "recipient,status,created_at) VALUES(?,?,?,?,?,?,?, 'pending', ?)",
            (code, user_id, kind, title, amount, price, recipient,
             int(time.time())))
        conn.commit()
    return code


def get_order(code: str):
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT * FROM orders WHERE code=?", (code.strip().upper(),)
        ).fetchone()
    return dict(row) if row else None


def user_orders(user_id: int, limit: int = 20) -> list:
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit)).fetchall()
    return [dict(r) for r in rows]


def discount_percent(code: str):
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT percent FROM discount_codes WHERE code=? AND active=1",
            (code.strip(),)).fetchone()
    return row["percent"] if row else None


for _days, _label in ((1, "یک‌روزه"), (14, "۱۴ روزه")):
    BOOST_PLANS[_days] = [
        dict(p, key=f"{p['key']}_{_days}d", price=0, avg="—")
        for p in BOOST_PLANS[7]]


def boost_price(plan: dict) -> int:
    """Boost price with admin override from the boost_prices JSON setting."""
    try:
        overrides = json.loads(get_setting("boost_prices", "{}") or "{}")
    except json.JSONDecodeError:
        overrides = {}
    if plan["key"] in overrides:
        return int(overrides[plan["key"]])
    return plan["price"] or 0


def stars_price(amount: int) -> int:
    """Price of a Stars amount. 50-pack uses its seeded price; other
    amounts are amount x price_per_star (both admin-editable)."""
    override = setting_int(f"price_stars_{amount}", 0)
    if override:
        return override
    if amount == 50:
        return setting_int("stars_price_50", 225500)
    return amount * setting_int("price_per_star", 4512)


async def deliver_order(bot: Bot, order_code: str) -> bool:
    """TODO stub: real delivery (Fragment / supplier API) is NOT
    implemented — in the original bot delivery is automatic after
    payment. This stub only marks the order as delivered so the flow
    can be tested end-to-end with wallet payments."""
    with closing(db()) as conn:
        conn.execute("UPDATE orders SET status='delivered' WHERE code=?",
                     (order_code,))
        conn.commit()
    return True


# ---------------------------------------------------------------------------
# Texts (verbatim from the exploration report where quoted there)
# ---------------------------------------------------------------------------

WELCOME_TEXT = (
    "سلام! اینجا Starzoneه، سریعترین و مطمئنترین برای خرید:\n"
    "⭐️ استارز تلگرام\n"
    "✅ تلگرام پرمیوم\n"
    "🪙 ارز تونکوین\n"
    "🎁 گیفتهای تلگرامی\n"
    "⚡ بوست کانال\n"
    "رفیق، سفارشت کاملاً خودکار و در سریعترین زمان ممکن انجام میشه. خیالت راحت!\n"
    "👇 لطفاً برای شروع، از منوی زیر استفاده کنید: 🎉"
)

GATE_TEXT = (
    "🔒 برای استفاده از ربات، ابتدا در کانال و گروه زیر عضو شوید و سپس "
    "دکمه «بررسی عضویت» را بزنید:"
)

STARS_INTRO = (
    "⭐ خرید استارز تلگرام\n\n"
    "تعداد استارز موردنظرت رو انتخاب کن یا روی «مقدار دلخواه» بزن و تعداد "
    "رو وارد کن.\n"
    "حداقل خرید: ۵۰ استارز | حداکثر خرید: ۱۰۰۰ استارز\n\n"
    "تحویل سفارش کاملاً خودکار و فوریه. 🚀"
)

GIFTS_INTRO = (
    "🎁 خرید گیفت‌های استارزی تلگرام\n\n"
    "گیفت موردنظرت رو انتخاب کن تا برای خودت یا دوستت ارسال بشه. ✨"
)

GIFT_SENDER_GATE_TEXT = (
    "❗️ عدم ثبت پیام گیرنده به اکانت فرستنده!\n\n"
    "کاربر گیرنده … هنوز به اکانت فرستنده پیامی ارسال نکرده است.\n\n"
    "💡 طبق قوانین اسپم تلگرام، برای ارسال گیفت، کاربر گیرنده باید "
    "حداقل یک پیام به اکانت فرستنده ارسال کرده باشد؛ تا زمانی که گیرنده "
    "به اکانت فرستنده پیام نداده باشد، تلگرام اجازه ارسال گیفت را "
    "نمی‌دهد. لطفاً از گیرنده بخواهید ابتدا یک پیام به اکانت فرستنده "
    "ارسال کند، سپس دکمه «پیام ارسال شد» را بزنید."
)

PREMIUM_INTRO = (
    "💎 خرید پرمیوم تلگرام\n\n"
    "پلن موردنظرت رو انتخاب کن. پرمیوم به‌صورت خودکار و فوری روی اکانت "
    "فعال می‌شه. 🚀"
)

PREMIUM_LOADING = "⏳ در حال بارگذاری پلن‌های پرمیوم..."

TON_INTRO = (
    "💠 خرید تون (TON) و گرام (GRAM)\n\n"
    "روش خرید رو انتخاب کن:\n\n"
    "۱) کیف پول شخصی: ارز به آدرس کیف پول خودت ارسال می‌شه.\n"
    "۲) شارژ مستقیم تلگرام: موجودی تون مستقیم روی اکانت تلگرامت شارژ می‌شه."
)

TON_WALLET_ADDRESS_PROMPT = (
    "💠 خرید تون با روش کیف پول شخصی\n\n"
    "آدرس کیف پول TON خودت رو ارسال کن.\n\n"
    "⚠️ هشدار: آدرس رو با دقت وارد کن؛ در صورت اشتباه بودن آدرس، ارز به "
    "کیف پول اشتباه ارسال می‌شه و امکان بازگشت وجود نداره!"
)

TON_DIRECT_INTRO = (
    "💠 شارژ مستقیم تون تلگرام\n\n"
    "تعداد تون موردنظرت رو به‌صورت عدد صحیح وارد کن (مثلاً 5)."
)

BOOST_INTRO = (
    "🚀 خرید بوست چنل\n\n"
    "مدت زمان بوست رو انتخاب کن:"
)

ACCOUNT_LEVELS_TEXT = (
    "🏅 سطوح کاربری Starzone\n\n"
    "سطح ۱ ← سقف افزایش موجودی روزانه: ۵۰۰,۰۰۰ تومان\n"
    "سطح ۲ ← سقف افزایش موجودی روزانه: ۲,۰۰۰,۰۰۰ تومان\n"
    "سطح ۳ ← سقف افزایش موجودی روزانه: ۸,۰۰۰,۰۰۰ تومان\n\n"
    "برای ارتقای سطح، احراز هویت رو کامل کنید."
)

KYC_BLOCK_TEXT = (
    "❗️ محدودیت خرید ریالی (نیاز به احراز هویت)\n"
    "کاربر گرامی، در حال حاضر خرید یا شارژ ریالی برای حساب شما غیرفعال است.\n"
    "لطفاً جهت فعالسازی و افزایش سقف تراکنشهای خود، شماره همراه خود را تایید کرده و به سطح 1 ارتقا یابید"
)

ORDERS_EMPTY_TEXT = (
    "🧾 سفارش‌های من\n\n"
    "هنوز سفارشی ثبت نکرده‌اید."
)

EARN_INTRO = (
    "💰 کسب درآمد با Starzone\n\n"
    "دوستانت رو با لینک اختصاصی خودت دعوت کن و از هر خرید اون‌ها ۲٪ "
    "کمیسیون بگیر!\n"
    "کمیسیون به‌صورت خودکار به کیف پولت اضافه می‌شه. 🎉"
)

SUPPORT_INTRO = (
    "🛎 پشتیبانی Starzone\n\n"
    "می‌تونید با دستیار هوشمند «نکسی» چت کنید یا پیام‌تون رو مستقیم برای "
    "تیم پشتیبانی ارسال کنید."
)

GAMES_TEXT = (
    "🎮 مرکز بازیهای Starzone\n"
    "• دوز • مین یاب • سنگ کاغذ قیچی • تاس، دارت و بولینگ\n"
    "💡 روش بازی:\n"
    "• تمامی بازیها در بستر گروهها با پرتابهای زنده اجرا میشوند.\n"
    "• با دکمه «افزودن به گروه» در زیر، ربات را به گروه خود اضافه کنید و با دوستان خود بازی کنید! 🎉"
)

CARDS_TEXT = (
    "💳 کارت‌های Starzone (Starzone Cards)\n\n"
    "کارت‌های اختصاصی Starzone رو جمع‌آوری کنید و از مزایای ویژه هر "
    "کارت بهره‌مند بشید. اطلاعات کارت‌های شما بعد از اولین خرید نمایش "
    "داده می‌شه."
)


def invoice_text(title: str, detail: str, price: int, balance: int,
                 code: str) -> str:
    """The shared invoice template (Stars / Premium / TON / gifts)."""
    return (
        f"🧾 پیش‌فاکتور خرید\n\n"
        f"📦 محصول: {title}\n"
        f"{detail}\n"
        f"💰 مبلغ قابل پرداخت: {fmt(price)} تومان\n"
        f"👛 موجودی کیف پول شما: {fmt(balance)} تومان\n"
        f"🔖 کد سفارش: {code}\n\n"
        f"⏰ این پیش‌فاکتور فقط ۱۵ دقیقه اعتبار دارد."
    )


# ---------------------------------------------------------------------------
# Main reply keyboard labels (tatweel / kashida stretched, as reported)
# ---------------------------------------------------------------------------

BTN_STARS = "⭐ خریـد استـارز"
BTN_GIFT = "🎁 خریـد گیفـت"
BTN_PREMIUM = "💎 خریـد پرمیـوم"
BTN_TON = "💠 خریـد تـون | گـرام"
BTN_BOOST = "🚀 خریـد بـوسـت چنـل"
BTN_ACCOUNT = "👤 حسـاب کـاربـری"
BTN_ORDERS = "🧾 سفـارش‌هـای مـن"
BTN_EARN = "💰 کسـب درآمـد"
BTN_SUPPORT = "🛎 پشتیبـانـی"
BTN_SHOP = "🛍 محصـولات"

MAIN_MENU_BUTTONS = {
    BTN_STARS, BTN_GIFT, BTN_PREMIUM, BTN_TON, BTN_BOOST,
    BTN_ACCOUNT, BTN_ORDERS, BTN_EARN, BTN_SUPPORT, BTN_SHOP,
}


# ---------------------------------------------------------------------------
# Keyboard builders (used by handlers AND by the smoke test)
# ---------------------------------------------------------------------------

TOGGLES = {
    "stars": BTN_STARS, "gift": BTN_GIFT, "premium": BTN_PREMIUM,
    "ton": BTN_TON, "boost": BTN_BOOST, "shop": BTN_SHOP,
    "account": BTN_ACCOUNT, "orders": BTN_ORDERS, "earn": BTN_EARN,
    "support": BTN_SUPPORT,
}


async def send_section_sticker(message: Message, key: str) -> None:
    sticker = get_setting(f"sticker_{key}", "")
    if sticker:
        try:
            await message.answer_sticker(sticker)
        except Exception as exc:
            log.warning("sticker %s failed: %s", key, exc)


def off_buttons() -> set:
    return set(filter(None, get_setting("off_buttons", "").split(",")))


def button_off(text: str) -> bool:
    off = off_buttons()
    return any(label == text for k, label in TOGGLES.items() if k in off)


def kb_main_reply():
    off = off_buttons()
    layout = [
        [("shop", STYLE_PRIMARY)],
        [("account", STYLE_SUCCESS), ("orders", STYLE_SUCCESS)],
        [("earn", STYLE_SUCCESS), ("support", STYLE_SUCCESS)],
        [("prices", STYLE_PRIMARY), ("offers", STYLE_PRIMARY)],
        [("nftreq", STYLE_SUCCESS), ("rules", STYLE_SUCCESS)],
    ]
    rows = [[kbtn(TOGGLES[k], style=st, emoji_key=k) for k, st in row
             if k not in off] for row in layout]
    return ReplyKeyboardMarkup(keyboard=[r for r in rows if r],
                               resize_keyboard=True)


def kb_gate():
    rows = []
    for i, (target, url) in enumerate(gate_entries(), 1):
        if url.startswith("http"):
            name = target if target.startswith("@") else f"کانال {i}"
            rows.append([btn(f"📢 عضویت در {name}", url=url,
                             style=STYLE_PRIMARY, emoji_key="channel")])
    rows.append([btn("✅ بررسی عضویت", callback_data="gate:check",
                     style=STYLE_SUCCESS, emoji_key="check")])
    return ikb(rows)


def kb_back_main():
    return ikb([[btn("🏠 منوی اصلی", callback_data="nav:main",
                     style=STYLE_DANGER)]])


CATS = {"shop": "🛍 محصولات", "stars": "⭐ استارز", "gift": "🎁 گیفت",
        "premium": "💎 پرمیوم", "ton": "🪙 تون", "boost": "🚀 بوست"}


def cat_rows(cat: str) -> list:
    return [[btn(f"{p['name']} — {fmt(p['price'])} تومان",
                 callback_data=f"shop:{p['id']}", style=p["color"])]
            for p in all_products(True) if p["cat"] == cat]


def kb_stars():
    rows = []
    row = []
    for amount in STARS_PACKS:
        row.append(btn(f"⭐ {amount} استارز — {fmt(stars_price(amount))} تومان",
                       callback_data=f"stars:pack:{amount}",
                       style=STYLE_SUCCESS, emoji_key="star"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("✏️ مقدار دلخواه", callback_data="stars:custom",
                     style=STYLE_PRIMARY)])
    rows.append([btn("🏠 منوی اصلی", callback_data="nav:main",
                     style=STYLE_DANGER)])
    rows[-1:-1] = cat_rows("stars")
    return ikb(rows)


def kb_recipient(prefix: str):
    """Recipient step used by stars/gift/premium/ton flows."""
    return ikb([
        [btn("👤 برای خودم", callback_data=f"{prefix}:self",
             style=STYLE_SUCCESS)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ])


def kb_invoice(code: str, balance: int, price: int):
    rows = []
    if balance >= price:
        rows.append([btn("👛 پرداخت با کیف پول", callback_data=f"pay:wallet:{code}",
                         style=STYLE_SUCCESS)])
    else:
        rows.append([btn("❌ موجودی کیف پول کافی نیست",
                         callback_data="pay:nobalance", style=STYLE_DANGER)])
    rows.append([btn("💳 کارت به کارت", callback_data=f"pay:card:{code}",
                     style=STYLE_SUCCESS)])
    rows.append([btn("🎟 اعمال کد تخفیف", callback_data=f"pay:discount:{code}",
                     style=STYLE_SUCCESS)])
    rows.append([btn("🔙 بازگشت", callback_data="nav:back",
                     style=STYLE_SUCCESS)])
    rows.append([btn("🏠 منوی اصلی", callback_data="nav:main",
                     style=STYLE_DANGER)])
    return ikb(rows)


def kb_gifts():
    rows = []
    row = []
    for key, label, stars, price in GIFTS:
        row.append(btn(f"{label} — {stars}⭐ ({fmt(price)} تومان)",
                       callback_data=f"gift:open:{key}",
                       style=STYLE_SUCCESS, emoji_key="gift"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("🏠 منوی اصلی", callback_data="nav:main",
                     style=STYLE_DANGER)])
    rows[-1:-1] = cat_rows("gift")
    return ikb(rows)


def kb_gift_detail(key: str):
    return ikb([
        [btn("🙂 مشخص", callback_data=f"gift:vis:{key}:named",
             style=STYLE_SUCCESS),
         btn("🕶 ناشناس", callback_data=f"gift:vis:{key}:anon",
             style=STYLE_SUCCESS)],
        [btn("🔙 بازگشت", callback_data="gift:list", style=STYLE_SUCCESS)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ])


def kb_premium():
    rows = []
    for months in (3, 6, 12):
        price = setting_int(f"premium_{months}", PREMIUM_PLANS[months])
        rows.append([btn(f"💎 پرمیوم {months} ماهه — {fmt(price)} تومان",
                         callback_data=f"premium:plan:{months}",
                         style=STYLE_SUCCESS, emoji_key="premium")])
    rows.append([btn("🏠 منوی اصلی", callback_data="nav:main",
                     style=STYLE_DANGER)])
    rows[-1:-1] = cat_rows("premium")
    return ikb(rows)


def kb_ton_methods():
    wallet_price = setting_int("ton_wallet_price", 328500)
    direct_price = setting_int("ton_direct_price", 329750)
    rows = [
        [btn(f"👛 کیف پول شخصی — هر تون {fmt(wallet_price)} تومان",
             callback_data="ton:method:wallet", style=STYLE_SUCCESS)],
        [btn(f"⚡ شارژ مستقیم تلگرام — هر تون {fmt(direct_price)} تومان",
             callback_data="ton:method:direct", style=STYLE_SUCCESS)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ]
    rows[-1:-1] = cat_rows("ton")
    return ikb(rows)


def kb_boost_durations():
    rows = [
        [btn("📅 بوست ۱ روزه", callback_data="boost:days:1",
             style=STYLE_PRIMARY),
         btn("📅 بوست ۱۴ روزه", callback_data="boost:days:14",
             style=STYLE_PRIMARY)],
        [btn("📅 بوست ۷ روزه", callback_data="boost:days:7",
             style=STYLE_PRIMARY),
         btn("📅 بوست ۳۰ روزه", callback_data="boost:days:30",
             style=STYLE_PRIMARY)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ]
    rows[-1:-1] = cat_rows("boost")
    return ikb(rows)


def kb_boost_plans(days: int):
    orderable = [p for p in BOOST_PLANS[days] if p["orderable"]]
    rows = []
    if days == 30:
        # سرعتی + ویژه green in one row, به‌صرفه - سرعتی green full width
        first = orderable[:2]
        rows.append([btn(
            plan['label'],
            callback_data=f"boost:plan:{days}:{plan['key']}",
            style=STYLE_SUCCESS) for plan in first])
        for plan in orderable[2:]:
            rows.append([btn(
                plan['label'],
                callback_data=f"boost:plan:{days}:{plan['key']}",
                style=STYLE_SUCCESS)])
    else:
        for plan in orderable:
            rows.append([btn(
                plan['label'],
                callback_data=f"boost:plan:{days}:{plan['key']}",
                style=STYLE_SUCCESS)])
    rows.append([btn("مقایسه پلنها", callback_data=f"boost:compare:{days}",
                     style=STYLE_PRIMARY)])
    rows.append([btn("بازگشت", callback_data="boost:home",
                     style=STYLE_DANGER)])
    return ikb(rows)


def boost_compare_text(days: int) -> str:
    lines = [f"📊 مقایسه پلنهای بوست {days} روزه\n"]
    for plan in BOOST_PLANS[days]:
        price = (fmt(boost_price(plan)) + " تومان"
                 if plan["price"] is not None else "—")
        lines.append(
            f"{plan['label']}\n"
            f"💰 قیمت هر عدد: {price}\n"
            f"🎙 حداقل: {fmt(plan['min'])} عدد | حداکثر: "
            f"{fmt(plan['max'])} عدد\n"
            f"⏱ میانگین زمان تحویل: {plan.get('avg', plan['time'])}\n"
            f"✨ کیفیت: {plan.get('quality', '')}\n")
    return "\n".join(lines)


def kb_gift_sender_gate():
    return ikb([
        [btn("ارسال پیام به فرستنده", callback_data="gift:gate:send",
             style=STYLE_PRIMARY)],
        [btn("پیام ارسال شد", callback_data="gift:gate:sent",
             style=STYLE_SUCCESS)],
        [btn("تغییر گیرنده", callback_data="gift:gate:change",
             style=STYLE_SUCCESS)],
        [btn("منوی اصلی", callback_data="nav:main",
             style=STYLE_DANGER)],
    ])


def kb_kyc_block():
    return ikb([
        [btn("ارتقای سطح و احراز هویت", callback_data="account:verify1",
             style=STYLE_PRIMARY)],
    ])


def kb_account(user: dict):
    return ikb([
        [btn("💰 افزایش موجودی", callback_data="wallet:topup",
             style=STYLE_SUCCESS)],
        [btn("🏅 سطح کاربری من", callback_data="account:levels",
             style=STYLE_PRIMARY),
         btn("💳 کارت‌های Starzone", callback_data="account:cards",
             style=STYLE_PRIMARY)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ])


def kb_topup_methods():
    return ikb([
        [btn("💳 شارژ ریالی (کارت بانکی)", callback_data="wallet:rial",
             style=STYLE_SUCCESS)],
        [btn("🪙 شارژ با ارز دیجیتال", callback_data="wallet:crypto",
             style=STYLE_PRIMARY)],
        [btn("🔙 بازگشت", callback_data="account:home", style=STYLE_SUCCESS)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ])


def kb_levels():
    return ikb([
        [btn("📱 احراز هویت سطح ۱ با شماره موبایل",
             callback_data="account:verify1", style=STYLE_SUCCESS)],
        [btn("🔙 بازگشت", callback_data="account:home", style=STYLE_SUCCESS)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ])


def kb_orders():
    return ikb([
        [btn("🔍 جستجو با کد سفارش", callback_data="orders:search",
             style=STYLE_PRIMARY)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ])


def kb_earn(user_id: int, bot_username: str = ""):
    link = f"https://t.me/{bot_username}?start=ref_{user_id}" if bot_username \
        else f"ref_{user_id}"
    return ikb([
        [btn("🔗 لینک دعوت من", callback_data="earn:link",
             style=STYLE_PRIMARY)],
        [btn("👥 زیرمجموعه‌های من", callback_data="earn:mine",
             style=STYLE_SUCCESS)],
        [btn("💸 برداشت کمیسیون", callback_data="earn:withdraw",
             style=STYLE_SUCCESS)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ]), link


def kb_support():
    return ikb([
        [btn("🤖 چت با نکسی (دستیار هوشمند)", callback_data="support:nexy",
             style=STYLE_SUCCESS)],
        [btn("✉️ ارسال پیام مستقیم به پشتیبانی",
             callback_data="support:direct", style=STYLE_PRIMARY)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ])


def kb_cancel_support():
    return ikb([[btn("❌ انصراف", callback_data="support:cancel",
                     style=STYLE_DANGER)]])


# ---------------------------------------------------------------------------
# FSM states
# ---------------------------------------------------------------------------

class StarsFlow(StatesGroup):
    custom_amount = State()
    recipient = State()
    discount = State()


class GiftFlow(StatesGroup):
    sender_message = State()
    recipient = State()


class PremiumFlow(StatesGroup):
    recipient = State()


class TonFlow(StatesGroup):
    wallet_address = State()
    wallet_amount = State()
    direct_amount = State()
    recipient = State()


class BoostFlow(StatesGroup):
    quantity = State()
    link = State()


class WalletFlow(StatesGroup):
    topup_amount = State()
    crypto_hash = State()


class AccountFlow(StatesGroup):
    phone = State()   # Level-1 verification stub (no real KYC collection)


class OrdersFlow(StatesGroup):
    search_code = State()


class SupportFlow(StatesGroup):
    nexy = State()
    direct = State()


class AdminFlow(StatesGroup):
    set_setting = State()
    broadcast_text = State()
    add_discount = State()
    user_lookup = State()
    balance_adjust = State()


router = Router()

BOT_USERNAME_CACHE = {"username": ""}


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


async def is_member(bot: Bot, user_id: int, channel: str) -> bool:
    """One channel membership check; any API error counts as NOT a member
    for normal users but never hard-crashes the gate (logged instead)."""
    try:
        member = await bot.get_chat_member(channel, user_id)
        if member.status == "restricted":
            return bool(getattr(member, "is_member", False))
        return member.status not in ("left", "kicked")
    except Exception as exc:
        log.warning("getChatMember failed for %s/%s: %s", channel, user_id, exc)
        return False


async def gate_passed(bot: Bot, user_id: int) -> bool:
    if is_admin(user_id):
        return True
    if get_setting("gate_enabled", "1") != "1":
        return True
    for channel in gate_channels():
        if not await is_member(bot, user_id, channel):
            return False
    return True


async def send_gate(message: Message) -> None:
    await message.answer(GATE_TEXT, reply_markup=kb_gate())


async def send_main(message: Message, text: str = WELCOME_TEXT) -> None:
    await message.answer(text, reply_markup=kb_main_reply())


async def group_guard(handler, event, data):
    """در گروه: سکوت کامل، مگر پیام ادمین که با نقطه شروع شود."""
    is_msg = isinstance(event, Message)
    message = event if is_msg else event.message
    if not message or message.chat.type not in ("group", "supergroup"):
        return await handler(event, data)
    # گروه‌هایی که ربات در آن‌هاست برای «هارد بن» ثبت می‌شوند
    run("INSERT OR IGNORE INTO bgroups VALUES(?)", message.chat.id)
    user = event.from_user
    if not user or not is_admin(user.id):
        if not is_msg:
            await event.answer()
        return None
    if not is_msg:
        return await handler(event, data)
    text = (event.text or "").strip()
    if not text.startswith("."):
        return None
    text = text[1:].strip()
    if text in ("admin", "پنل"):
        text = "/admin"
    if not text:
        return None
    return await handler(
        event.model_copy(update={"text": text}).as_(data["bot"]), data)


async def reset_guard(handler, event, data):
    """دکمه‌های منو و دستورها فرم نیمه‌کاره را لغو می‌کنند؛ مسدودها رد می‌شوند."""
    user = event.from_user
    if user and not is_admin(user.id):
        row = get_user(user.id)
        if row and row["banned"]:
            return None
    state = data.get("state")
    if state and isinstance(event, Message):
        text = event.text or ""
        current = data.get("raw_state") or ""
        receipt = (event.photo and "sticker" not in current
                   and "gate_add" not in current)
        if text.startswith("/") or text in MAIN_MENU_BUTTONS or receipt:
            await state.clear()
            data["raw_state"] = None
    return await handler(event, data)


async def on_error(event) -> bool:
    log.error("update failed: %s", event.exception, exc_info=event.exception)
    update = event.update
    try:
        if update.callback_query:
            await update.callback_query.answer(
                "⚠️ خطایی رخ داد، دوباره تلاش کنید.", show_alert=True)
        elif update.message and update.message.chat.type == "private":
            await update.message.answer("⚠️ خطایی رخ داد، دوباره تلاش کنید.")
    except Exception:
        pass
    return True


async def gate_guard(handler, event, data):
    """عضویت اجباری روی همه پیام‌ها و دکمه‌ها، نه فقط /start."""
    message = event if isinstance(event, Message) else event.message
    user = event.from_user
    skip = (not user or not message or message.chat.type != "private"
            or (isinstance(event, Message)
                and (event.text or "").startswith("/start"))
            or (isinstance(event, CallbackQuery)
                and event.data == "gate:check"))
    if skip or await gate_passed(data["bot"], user.id):
        return await handler(event, data)
    if isinstance(event, CallbackQuery):
        await event.answer()
    await send_gate(message)
    return None


# ---------------------------------------------------------------------------
# /start + gate
# ---------------------------------------------------------------------------

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    args = (message.text or "").split(maxsplit=1)
    referrer_id = None
    if len(args) > 1 and args[1].startswith("ref_"):
        try:
            referrer_id = int(args[1][4:])
            if referrer_id == message.from_user.id:
                referrer_id = None
        except ValueError:
            referrer_id = None
    is_new = get_user(message.from_user.id) is None
    if referrer_id and not get_user(referrer_id):
        referrer_id = None
    user = ensure_user(message.from_user.id, message.from_user.username or "",
                       message.from_user.full_name or "", referrer_id)
    if is_new and referrer_id:
        try:
            await bot.send_message(
                referrer_id, "🎉 یک نفر با لینک دعوت شما وارد ربات شد.")
        except Exception as exc:
            log.warning("referral notify failed: %s", exc)
    if user["banned"]:
        await message.answer("⛔ حساب شما مسدود شده است.")
        return
    if not await gate_passed(bot, message.from_user.id):
        await send_gate(message)
        return
    await send_main(message)


@router.callback_query(F.data == "gate:check")
async def gate_check(call: CallbackQuery, bot: Bot) -> None:
    if await gate_passed(bot, call.from_user.id):
        await call.message.delete()
        await call.message.answer(WELCOME_TEXT, reply_markup=kb_main_reply())
        await call.answer("✅ عضویت شما تأیید شد.")
    else:
        await call.answer("❌ هنوز در همه کانال‌ها عضو نشده‌اید.",
                          show_alert=True)


@router.message(Command("buy"))
async def cmd_buy(message: Message, bot: Bot) -> None:
    """Original lists only /start; /buy is a convenience shortcut that
    opens the Stars shop directly."""
    ensure_user(message.from_user.id, message.from_user.username or "",
                message.from_user.full_name or "")
    if not await gate_passed(bot, message.from_user.id):
        await send_gate(message)
        return
    if button_off(BTN_STARS):
        await message.answer("⛔ این بخش فعلاً غیرفعال است.")
        return
    await message.answer(STARS_INTRO, reply_markup=kb_stars())


@router.callback_query(F.data == "nav:main")
async def nav_main(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    try:
        await call.message.delete()
    except TelegramBadRequest:
        pass
    await call.message.answer(WELCOME_TEXT, reply_markup=kb_main_reply())
    await call.answer()


@router.callback_query(F.data == "nav:back")
async def nav_back(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.answer(STARS_INTRO, reply_markup=kb_stars())
    await call.answer()


@router.callback_query(F.data == "pay:nobalance")
async def pay_no_balance(call: CallbackQuery) -> None:
    await call.answer("❌ موجودی کیف پول شما کافی نیست. ابتدا کیف پول را "
                      "شارژ کنید.", show_alert=True)


# ---------------------------------------------------------------------------
# Invoice helpers shared by stars / premium / ton / gifts
# ---------------------------------------------------------------------------

async def show_invoice(message: Message, user_id: int, kind: str,
                       title: str, detail: str, amount: int, price: int,
                       recipient: str) -> str:
    user = get_user(user_id) or ensure_user(user_id)
    if recipient:
        detail = detail.replace(recipient, escape(recipient))
    code = create_order(user_id, kind, title, amount, price, recipient)
    await message.answer(
        invoice_text(title, detail, price, user["balance"], code),
        reply_markup=kb_invoice(code, user["balance"], price))
    return code


async def ask_recipient(message: Message, state: FSMContext, prefix: str,
                        prompt: str) -> None:
    await message.answer(prompt, reply_markup=kb_recipient(prefix))


# ---------------------------------------------------------------------------
# Stars shop
# ---------------------------------------------------------------------------

async def open_stars(message: Message) -> None:
    await message.answer(STARS_INTRO, reply_markup=kb_stars())


@router.callback_query(F.data.startswith("stars:pack:"))
async def stars_pack(call: CallbackQuery, state: FSMContext) -> None:
    amount = int(call.data.rsplit(":", 1)[1])
    await state.update_data(kind="stars", amount=amount,
                            price=stars_price(amount))
    await ask_recipient(
        call.message, state, "stars",
        f"⭐ خرید {amount} استارز\n\nگیرنده استارز چه کسی باشد؟\n"
        "می‌توانید دکمه «برای خودم» را بزنید یا آیدی عددی / یوزرنیم گیرنده "
        "را ارسال کنید:")
    await state.set_state(StarsFlow.recipient)
    await call.answer()


@router.callback_query(F.data == "stars:custom")
async def stars_custom(call: CallbackQuery, state: FSMContext) -> None:
    await call.message.answer(
        f"✏️ تعداد استارز موردنظرت رو وارد کن (بین {STARS_MIN} تا "
        f"{STARS_MAX}):")
    await state.set_state(StarsFlow.custom_amount)
    await call.answer()


@router.message(StarsFlow.custom_amount)
async def stars_custom_amount(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if not text.isdigit() or not (STARS_MIN <= int(text) <= STARS_MAX):
        await message.answer(
            f"⚠️ لطفاً یک عدد بین {STARS_MIN} تا {STARS_MAX} وارد کنید.")
        return
    amount = int(text)
    await state.update_data(kind="stars", amount=amount,
                            price=stars_price(amount))
    await ask_recipient(
        message, state, "stars",
        f"⭐ خرید {amount} استارز\n\nگیرنده استارز چه کسی باشد؟\n"
        "می‌توانید دکمه «برای خودم» را بزنید یا آیدی عددی / یوزرنیم گیرنده "
        "را ارسال کنید:")
    await state.set_state(StarsFlow.recipient)


@router.callback_query(F.data == "stars:self", StarsFlow.recipient)
async def stars_recipient_self(call: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    uname = call.from_user.username
    recipient = f"@{uname}" if uname else str(call.from_user.id)
    await show_invoice(call.message, call.from_user.id, "stars",
                       f"خرید {data['amount']} استارز تلگرام",
                       f"👤 گیرنده: {recipient}", data["amount"],
                       data["price"], recipient)
    await call.answer()


@router.message(StarsFlow.recipient)
async def stars_recipient_text(message: Message, state: FSMContext) -> None:
    recipient = (message.text or "").strip()
    if recipient in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    data = await state.get_data()
    await state.clear()
    await show_invoice(message, message.from_user.id, "stars",
                       f"خرید {data['amount']} استارز تلگرام",
                       f"👤 گیرنده: {recipient}", data["amount"],
                       data["price"], recipient)


# ---------------------------------------------------------------------------
# Payment callbacks (wallet = real against balance; online = TODO stub)
# ---------------------------------------------------------------------------

STATUS_FA = {
    "pending": "در انتظار پرداخت",
    "awaiting_receipt": "در انتظار ارسال فیش",
    "checking": "در دست بررسی صحت فیش",
    "approved": "تایید شد، در انتظار واریز",
    "delivered": "با موفقیت واریز شد",
    "rejected": "رد شد",
}


def move_order(code: str, old: tuple, new: str) -> bool:
    """تغییر اتمی وضعیت؛ از دوبار تایید/پرداخت جلوگیری می‌کند."""
    marks = ",".join("?" * len(old))
    with closing(db()) as conn:
        cur = conn.execute(
            f"UPDATE orders SET status=? WHERE code=? AND status IN ({marks})",
            (new, code, *old))
        conn.commit()
    return cur.rowcount == 1


def set_gift(code: str, text: str, hidden: bool) -> None:
    with closing(db()) as conn:
        conn.execute("UPDATE orders SET gift_text=?, gift_hidden=? "
                     "WHERE code=?",
                     (text, "فعال" if hidden else "غیرفعال", code))
        conn.commit()


def jalali(ts: float) -> str:
    t = time.gmtime(ts + 12600)  # تهران
    gy, gm, gd = t.tm_year, t.tm_mon, t.tm_mday
    days_before = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    gy2 = gy + 1 if gm > 2 else gy
    days = (355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100
            + (gy2 + 399) // 400 + gd + days_before[gm - 1])
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return (f"{jy}/{jm:02d}/{jd:02d} "
            f"{t.tm_hour}:{t.tm_min:02d}:{t.tm_sec:02d}")


async def post_report(bot: Bot, order: dict) -> None:
    channel = get_setting("report_channel", "").strip()
    if not channel or order["kind"] == "topup":
        return
    uid = str(order["user_id"])
    paid = (order["price"] if order["paid_by"] == "wallet"
            else order["pay_amount"] or order["price"])
    try:
        me = await bot.get_me()
        await bot.send_message(
            channel,
            "🛍 گزارش #خرید موفق\n━━━━━━━━━━━━━━\n"
            f"🔢 شماره سفارش: #{order['code']}\n"
            f"👤 خریدار: {uid[:2]}******{uid[-2:]}\n"
            f"🛒 سفارش: {escape(order['title'])}\n"
            f"💰 مبلغ پرداخت‌شده: {fmt(paid)} تومان\n\n"
            f"⏳ {jalali(time.time())}\n\n🎁 @{me.username}",
            reply_markup=ikb([[InlineKeyboardButton(
                text="🛒 بزن بریم خرید",
                url=f"https://t.me/{me.username}")]]))
    except Exception as exc:
        log.warning("report channel failed: %s", exc)


def daily_left(user_id: int) -> int:
    """مانده سقف افزایش موجودی امروز (به وقت تهران)."""
    user = get_user(user_id) or ensure_user(user_id)
    if user["level"] < 1:
        return 0
    cap = LEVELS.get(user["level"], LEVELS[max(LEVELS)])[0]
    midnight = (int(time.time()) + 12600) // 86400 * 86400 - 12600
    with closing(db()) as conn:
        used = conn.execute(
            "SELECT COALESCE(SUM(price),0) s FROM orders WHERE user_id=? "
            "AND kind='topup' AND created_at>=? AND status IN "
            "('checking','approved','delivered')",
            (user_id, midnight)).fetchone()["s"]
    return max(cap - used, 0)


async def over_limit(message: Message, user_id: int, amount: int) -> bool:
    user = get_user(user_id) or ensure_user(user_id)
    if user["level"] < 1:
        await message.answer(KYC_BLOCK_TEXT, reply_markup=kb_kyc_block())
        return True
    left = daily_left(user_id)
    if amount > left:
        await message.answer(
            f"⛔ این مبلغ از سقف روزانه سطح {user['level']} بیشتر است.\n"
            f"💰 مانده امروز: {fmt(left)} تومان")
        return True
    return False


def admin_text(order: dict) -> str:
    method = {"wallet": "کیف پول", "crypto": "TON"}.get(order["paid_by"],
                                                       "کارت به کارت")
    amount = order["pay_amount"] or order["price"]
    miu = (f"🪪 کارت میویی: {escape(order['miu_card'])}\n"
           if order["miu_card"] else "")
    gift = (f"💬 متن گیفت: {escape(order['gift_text'] or 'ندارد')}\n"
            f"🕶 هاید پروفایل: {order['gift_hidden']}\n"
            if order["gift_hidden"] else "")
    return (miu + f"🔔 سفارش {order['code']}\n\n"
            f"👤 کاربر: {order['user_id']}\n"
            f"📦 محصول: {escape(order['title'])}\n"
            f"{gift}"
            f"🎯 گیرنده: {escape(order['recipient'] or '—')}\n"
            f"💰 مبلغ: {fmt(amount)} تومان ({method})\n"
            f"📊 وضعیت: {STATUS_FA[order['status']]}")


def kb_admin_order(order: dict):
    code = order["code"]
    if order["status"] == "checking":
        first = btn("✅ تایید فیش", callback_data=f"ord:ok:{code}",
                    style=STYLE_SUCCESS)
    elif order["status"] == "approved":
        first = btn("🚀 محصول واریز شد", callback_data=f"ord:done:{code}",
                    style=STYLE_SUCCESS)
    else:
        return None
    return ikb([[first], [btn("❌ رد", callback_data=f"ord:no:{code}",
                              style=STYLE_DANGER)]])


async def notify_admins(bot: Bot, code: str, receipt: Message = None):
    order = get_order(code)
    for admin in ADMIN_IDS:
        try:
            if receipt:
                await receipt.copy_to(admin)
            await bot.send_message(admin, admin_text(order),
                                   reply_markup=kb_admin_order(order))
        except Exception as exc:
            log.warning("notify admin %s failed: %s", admin, exc)


@router.callback_query(F.data.startswith("pay:card:"))
async def pay_card(call: CallbackQuery, state: FSMContext) -> None:
    code = call.data.rsplit(":", 1)[1]
    order = get_order(code)
    if not order or order["user_id"] != call.from_user.id:
        await call.answer("❌ سفارش یافت نشد.", show_alert=True)
        return
    card = get_setting("card_number", "")
    holder = get_setting("card_holder", "")
    if not card or not holder:
        await call.answer("❌ پرداخت کارتی هنوز تنظیم نشده است.",
                          show_alert=True)
        return
    if time.time() - order["created_at"] > 900 or not move_order(
            code, ("pending", "awaiting_receipt"), "awaiting_receipt"):
        await call.answer("❌ این پیش‌فاکتور دیگر معتبر نیست.",
                          show_alert=True)
        return
    if order["miu"] and not order["miu_card"]:
        # فاکتور دوباره pending می‌شود تا شماره میویی گرفته شود
        move_order(code, ("awaiting_receipt",), "pending")
        await state.set_state(ShopFlow.miu_card)
        await state.update_data(miu_code=code)
        await call.message.answer("💳 شماره کارت میویی خود را ارسال کنید:")
        await call.answer()
        return
    if order["kind"] == "topup" and await over_limit(
            call.message, call.from_user.id, order["price"]):
        move_order(code, ("awaiting_receipt",), "pending")
        await call.answer()
        return
    exact = order["pay_amount"] or order["price"] + random.randint(1, 999)
    with closing(db()) as conn:
        # فقط آخرین فاکتور کاربر منتظر فیش می‌ماند
        conn.execute("UPDATE orders SET status='pending' WHERE user_id=? AND "
                     "status='awaiting_receipt' AND code<>?",
                     (call.from_user.id, code))
        conn.execute("UPDATE orders SET pay_amount=?, paid_by='card' "
                     "WHERE code=?", (exact, code))
        conn.commit()
    await state.clear()
    await call.message.answer(
        f"💰 مبلغ: {fmt(order['price'])} تومان\n"
        f"📦 نام محصول: {escape(order['title'])}\n"
        f"💳 شماره کارت: <code>{escape(card)}</code>\n"
        f"👤 اسم دارنده کارت: {escape(holder)}\n"
        f"🔢 مبلغ دقیق: <code>{fmt(exact)}</code> تومان\n\n"
        "دقیقاً «مبلغ دقیق» را واریز کنید و عکس فیش را همین‌جا بفرستید.",
        reply_markup=ikb([[InlineKeyboardButton(
            text="📋 کپی شماره کارت",
            copy_text=CopyTextButton(text=card))]]))
    await call.answer()


@router.message(StateFilter(None), F.photo | F.document)
async def receive_receipt(message: Message, bot: Bot) -> None:
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT code FROM orders WHERE user_id=? AND "
            "status='awaiting_receipt' ORDER BY id DESC LIMIT 1",
            (message.from_user.id,)).fetchone()
    if not row or not move_order(row["code"], ("awaiting_receipt",),
                                 "checking"):
        await message.answer("سفارشی در انتظار فیش ندارید.")
        return
    await message.answer(f"⏳ در دست بررسی صحت فیش\n🔖 کد سفارش: {row['code']}")
    await notify_admins(bot, row["code"], message)
    await after_order(bot, row["code"])


@router.callback_query(F.data.startswith("ord:"))
async def admin_order_action(call: CallbackQuery, bot: Bot) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    _, action, code = call.data.split(":")
    old, new = {"ok": (("checking",), "approved"),
                "done": (("approved",), "delivered"),
                "no": (("checking", "approved"), "rejected")}[action]
    if not get_order(code) or not move_order(code, old, new):
        await call.answer("این سفارش قبلاً بررسی شده است.", show_alert=True)
        return
    if action == "ok" and await deliver_design(bot, code):
        await call.message.edit_text(admin_text(get_order(code)))
        await call.answer("لینک تحویل داده شد")
        return
    order = get_order(code)
    user = get_user(order["user_id"])
    topup = order["kind"] == "topup"
    if action == "ok":
        text = ("✅ تایید شد، لطفاً تا پایان واریز "
                f"{'موجودی' if topup else 'محصول'} صبر کنید.")
    elif action == "done":
        if topup:
            change_balance(order["user_id"], order["pay_amount"])
            text = "🎉 موجودی با موفقیت به حساب شما واریز شد."
        else:
            text = "🎉 محصول با موفقیت واریز شد."
            if user and user.get("referrer_id"):
                commission = int(order["price"]
                                 * setting_int("referral_percent", 2) / 100)
                if commission > 0:
                    change_balance(user["referrer_id"], commission)
    else:
        text = "❌ سفارش شما رد شد. برای پیگیری به پشتیبانی پیام بدهید."
        if order["paid_by"] == "wallet":
            change_balance(order["user_id"], order["price"])
            text += "\n👛 مبلغ به کیف پول شما برگشت."
    wallet = order["paid_by"] == "wallet"
    if action == ("done" if wallet else "ok"):
        await post_report(bot, order)
    try:
        await bot.send_message(order["user_id"], f"{text}\n🔖 کد سفارش: {code}")
    except Exception as exc:
        log.warning("notify user failed: %s", exc)
    await call.message.edit_text(admin_text(order),
                                 reply_markup=kb_admin_order(order))
    await call.answer("انجام شد")


@router.callback_query(F.data.startswith("pay:wallet:"))
async def pay_wallet(call: CallbackQuery, bot: Bot) -> None:
    code = call.data.rsplit(":", 1)[1]
    order = get_order(code)
    if not order or order["user_id"] != call.from_user.id:
        await call.answer("❌ سفارش یافت نشد.", show_alert=True)
        return
    if time.time() - order["created_at"] > 900:
        await call.answer("❌ مهلت ۱۵ دقیقه‌ای این پیش‌فاکتور تمام شده است.",
                          show_alert=True)
        return
    if get_user(call.from_user.id)["balance"] < order["price"]:
        await call.answer("❌ موجودی کیف پول کافی نیست.", show_alert=True)
        return
    if not move_order(code, ("pending",), "approved"):
        await call.answer("این سفارش قبلاً ثبت شده است.", show_alert=True)
        return
    change_balance(call.from_user.id, -order["price"])
    with closing(db()) as conn:
        conn.execute("UPDATE orders SET paid_by='wallet' WHERE code=?", (code,))
        conn.commit()
    await call.message.answer(
        "✅ خرید شما ثبت شد، لطفاً تا پایان واریز محصول صبر کنید.\n"
        f"🔖 کد سفارش: {code}")
    if not await deliver_design(bot, code):
        await notify_admins(bot, code)
        await after_order(bot, code)
    await call.answer()


@router.callback_query(F.data.startswith("pay:discount:"))
async def pay_discount_start(call: CallbackQuery, state: FSMContext) -> None:
    code = call.data.rsplit(":", 1)[1]
    await state.update_data(invoice_code=code)
    await call.message.answer("🎟 کد تخفیف خود را ارسال کنید:")
    await state.set_state(StarsFlow.discount)
    await call.answer()


@router.message(StarsFlow.discount)
async def pay_discount_apply(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    order = get_order(data.get("invoice_code", ""))
    percent = discount_percent(message.text or "")
    if (not order or order["status"] != "pending"
            or order["user_id"] != message.from_user.id):
        await message.answer("❌ سفارش یافت نشد.")
        return
    if order["discounted"]:
        await message.answer("❌ روی این سفارش قبلاً کد تخفیف اعمال شده است.")
        return
    if percent is None:
        await message.answer("❌ کد تخفیف معتبر نیست.")
        return
    new_price = order["price"] - int(order["price"] * percent / 100)
    with closing(db()) as conn:
        conn.execute("UPDATE orders SET price=?, discounted=1 "
                     "WHERE code=?",
                     (new_price, order["code"]))
        conn.commit()
    user = get_user(message.from_user.id)
    await message.answer(
        f"✅ کد تخفیف {percent}٪ اعمال شد.\n\n" +
        invoice_text(order["title"], f"👤 گیرنده: {escape(order['recipient'] or '—')}",
                     new_price, user["balance"], order["code"]),
        reply_markup=kb_invoice(order["code"], user["balance"], new_price))


# ---------------------------------------------------------------------------
# Gifts shop
# ---------------------------------------------------------------------------

async def open_gifts(message: Message) -> None:
    await message.answer(GIFTS_INTRO, reply_markup=kb_gifts())


@router.callback_query(F.data == "gift:list")
async def gift_list(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.answer(GIFTS_INTRO, reply_markup=kb_gifts())
    await call.answer()


@router.callback_query(F.data.startswith("gift:open:"))
async def gift_open(call: CallbackQuery) -> None:
    key = call.data.rsplit(":", 1)[1]
    gift = GIFT_BY_KEY.get(key)
    if not gift:
        await call.answer("❌ گیفت یافت نشد.", show_alert=True)
        return
    _, label, stars, price = gift
    await call.message.answer(
        f"{label}\n\n"
        f"⭐ ارزش: {stars} استارز\n"
        f"💰 قیمت: {fmt(price)} تومان\n\n"
        "گیفت با نام شما ارسال شود یا ناشناس؟",
        reply_markup=kb_gift_detail(key))
    await call.answer()


@router.callback_query(F.data.startswith("gift:vis:"))
async def gift_visibility(call: CallbackQuery, state: FSMContext) -> None:
    # gift:vis:<key>:<named|anon> — the original gates the flow on a
    # sender pre-message: the verbatim gate text is shown first.
    parts = call.data.split(":")
    key, vis = parts[2], parts[3]
    gift = GIFT_BY_KEY.get(key)
    if not gift:
        await call.answer("❌ گیفت یافت نشد.", show_alert=True)
        return
    await state.update_data(gift_key=key, gift_vis=vis)
    await call.message.answer("✍️ حالا پیام همراه گیفت را بنویسید:")
    await state.set_state(GiftFlow.sender_message)
    await call.answer()


@router.callback_query(F.data == "gift:gate:send")
async def gift_gate_send(call: CallbackQuery) -> None:
    await call.answer(
        "لطفاً از گیرنده بخواهید ابتدا یک پیام به اکانت فرستنده ارسال کند.",
        show_alert=True)


@router.callback_query(F.data == "gift:gate:sent")
async def gift_gate_sent(call: CallbackQuery, state: FSMContext) -> None:
    await call.message.answer("✍️ حالا پیام همراه گیفت را بنویسید:")
    await state.set_state(GiftFlow.sender_message)
    await call.answer()


@router.callback_query(F.data == "gift:gate:change")
async def gift_gate_change(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.answer(GIFTS_INTRO, reply_markup=kb_gifts())
    await call.answer()


@router.message(GiftFlow.sender_message)
async def gift_sender_message(message: Message, state: FSMContext) -> None:
    if (message.text or "") in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    await state.update_data(sender_message=message.text or "")
    await message.answer(
        "👤 آیدی عددی یا یوزرنیم گیرنده گیفت را ارسال کنید:",
        reply_markup=kb_recipient("gift"))
    await state.set_state(GiftFlow.recipient)


@router.callback_query(F.data == "gift:self", GiftFlow.recipient)
async def gift_recipient_self(call: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    gift = GIFT_BY_KEY[data["gift_key"]]
    uname = call.from_user.username
    recipient = f"@{uname}" if uname else str(call.from_user.id)
    vis = "مشخص" if data.get("gift_vis") == "named" else "ناشناس"
    code = await show_invoice(call.message, call.from_user.id, "gift",
                       f"ارسال گیفت {gift[1]}",
                       f"👤 گیرنده: {recipient}\n🙂 حالت ارسال: {vis}",
                       gift[2], gift[3], recipient)
    set_gift(code, data.get("sender_message", ""),
             data.get("gift_vis") != "named")
    await call.answer()


@router.message(GiftFlow.recipient)
async def gift_recipient_text(message: Message, state: FSMContext) -> None:
    recipient = (message.text or "").strip()
    if recipient in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    data = await state.get_data()
    await state.clear()
    gift = GIFT_BY_KEY[data["gift_key"]]
    vis = "مشخص" if data.get("gift_vis") == "named" else "ناشناس"
    code = await show_invoice(message, message.from_user.id, "gift",
                       f"ارسال گیفت {gift[1]}",
                       f"👤 گیرنده: {recipient}\n🙂 حالت ارسال: {vis}",
                       gift[2], gift[3], recipient)
    set_gift(code, data.get("sender_message", ""),
             data.get("gift_vis") != "named")


# ---------------------------------------------------------------------------
# Premium shop
# ---------------------------------------------------------------------------

async def open_premium(message: Message) -> None:
    await message.answer(PREMIUM_INTRO, reply_markup=kb_premium())


@router.callback_query(F.data.startswith("premium:plan:"))
async def premium_plan(call: CallbackQuery, state: FSMContext) -> None:
    months = int(call.data.rsplit(":", 1)[1])
    price = setting_int(f"premium_{months}", PREMIUM_PLANS[months])
    await state.update_data(kind="premium", months=months, price=price)
    loading = await call.message.answer(PREMIUM_LOADING)
    await asyncio.sleep(0.5)
    try:
        await loading.delete()
    except TelegramBadRequest:
        pass
    await ask_recipient(
        call.message, state, "premium",
        f"💎 خرید پرمیوم {months} ماهه\n\nگیرنده پرمیوم چه کسی باشد؟\n"
        "می‌توانید دکمه «برای خودم» را بزنید یا آیدی عددی / یوزرنیم گیرنده "
        "را ارسال کنید:")
    await state.set_state(PremiumFlow.recipient)
    await call.answer()


@router.callback_query(F.data == "premium:self", PremiumFlow.recipient)
async def premium_recipient_self(call: CallbackQuery,
                                 state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    uname = call.from_user.username
    recipient = f"@{uname}" if uname else str(call.from_user.id)
    await show_invoice(call.message, call.from_user.id, "premium",
                       f"خرید پرمیوم {data['months']} ماهه تلگرام",
                       f"👤 گیرنده: {recipient}", data["months"],
                       data["price"], recipient)
    await call.answer()


@router.message(PremiumFlow.recipient)
async def premium_recipient_text(message: Message,
                                 state: FSMContext) -> None:
    recipient = (message.text or "").strip()
    if recipient in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    data = await state.get_data()
    await state.clear()
    await show_invoice(message, message.from_user.id, "premium",
                       f"خرید پرمیوم {data['months']} ماهه تلگرام",
                       f"👤 گیرنده: {recipient}", data["months"],
                       data["price"], recipient)


# ---------------------------------------------------------------------------
# TON / GRAM shop
# ---------------------------------------------------------------------------

async def open_ton(message: Message) -> None:
    await message.answer(TON_INTRO, reply_markup=kb_ton_methods())


@router.callback_query(F.data == "ton:method:wallet")
async def ton_method_wallet(call: CallbackQuery, state: FSMContext) -> None:
    await call.message.answer(TON_WALLET_ADDRESS_PROMPT)
    await state.set_state(TonFlow.wallet_address)
    await call.answer()


@router.message(TonFlow.wallet_address)
async def ton_wallet_address(message: Message, state: FSMContext) -> None:
    address = (message.text or "").strip()
    if address in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    if len(address) < 24:
        await message.answer("⚠️ آدرس واردشده معتبر به نظر نمی‌رسد؛ دوباره "
                             "ارسال کنید.")
        return
    await state.update_data(ton_address=address)
    price = setting_int("ton_wallet_price", 328500)
    await message.answer(
        f"💠 هر تون: {fmt(price)} تومان\n\nتعداد تون موردنظرت رو وارد کن "
        "(می‌تونه اعشاری باشه، مثلاً 2.5):")
    await state.set_state(TonFlow.wallet_amount)


@router.message(TonFlow.wallet_amount)
async def ton_wallet_amount(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip().replace(",", ".")
    try:
        amount = float(text)
        assert amount > 0
    except (ValueError, AssertionError):
        await message.answer("⚠️ لطفاً تعداد تون را به‌صورت عدد وارد کنید.")
        return
    data = await state.get_data()
    await state.clear()
    price = int(amount * setting_int("ton_wallet_price", 328500))
    await show_invoice(message, message.from_user.id, "ton",
                       f"خرید {amount} تون (کیف پول شخصی)",
                       f"👛 آدرس کیف پول: {data.get('ton_address', '')}",
                       int(amount * 1000), price,
                       data.get("ton_address", ""))


@router.callback_query(F.data == "ton:method:direct")
async def ton_method_direct(call: CallbackQuery, state: FSMContext) -> None:
    await call.message.answer(TON_DIRECT_INTRO)
    await state.set_state(TonFlow.direct_amount)
    await call.answer()


@router.message(TonFlow.direct_amount)
async def ton_direct_amount(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if not text.isdigit() or int(text) <= 0:
        await message.answer("⚠️ در روش شارژ مستقیم، تعداد تون باید یک عدد "
                             "صحیح باشد (مثلاً 5).")
        return
    await state.update_data(ton_amount=int(text))
    await ask_recipient(
        message, state, "ton",
        f"💠 شارژ مستقیم {text} تون\n\nگیرنده چه کسی باشد؟\n"
        "می‌توانید دکمه «برای خودم» را بزنید یا آیدی عددی / یوزرنیم گیرنده "
        "را ارسال کنید:")
    await state.set_state(TonFlow.recipient)


@router.callback_query(F.data == "ton:self", TonFlow.recipient)
async def ton_recipient_self(call: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    amount = data["ton_amount"]
    price = amount * setting_int("ton_direct_price", 329750)
    uname = call.from_user.username
    recipient = f"@{uname}" if uname else str(call.from_user.id)
    # NOTE: the TON invoice screen was not separately captured in the
    # exploration; it is presumed to reuse the shared invoice template.
    await show_invoice(call.message, call.from_user.id, "ton",
                       f"شارژ مستقیم {amount} تون تلگرام",
                       f"👤 گیرنده: {recipient}", amount * 1000, price,
                       recipient)
    await call.answer()


@router.message(TonFlow.recipient)
async def ton_recipient_text(message: Message, state: FSMContext) -> None:
    recipient = (message.text or "").strip()
    if recipient in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    data = await state.get_data()
    await state.clear()
    amount = data["ton_amount"]
    price = amount * setting_int("ton_direct_price", 329750)
    await show_invoice(message, message.from_user.id, "ton",
                       f"شارژ مستقیم {amount} تون تلگرام",
                       f"👤 گیرنده: {recipient}", amount * 1000, price,
                       recipient)


# ---------------------------------------------------------------------------
# Boost shop
# ---------------------------------------------------------------------------

async def open_boost(message: Message) -> None:
    await message.answer(BOOST_INTRO, reply_markup=kb_boost_durations())


@router.callback_query(F.data == "boost:home")
async def boost_home(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.answer(BOOST_INTRO, reply_markup=kb_boost_durations())
    await call.answer()


@router.callback_query(F.data.startswith("boost:days:"))
async def boost_days(call: CallbackQuery) -> None:
    days = int(call.data.rsplit(":", 1)[1])
    await call.message.answer(
        f"🚀 پلن‌های بوست {days} روزه\n\nیک پلن انتخاب کن یا جدول مقایسه "
        "رو ببین:",
        reply_markup=kb_boost_plans(days))
    await call.answer()


@router.callback_query(F.data.startswith("boost:compare:"))
async def boost_compare(call: CallbackQuery) -> None:
    days = int(call.data.rsplit(":", 1)[1])
    await call.message.answer(boost_compare_text(days),
                              reply_markup=kb_boost_plans(days))
    await call.answer()


@router.callback_query(F.data.startswith("boost:plan:"))
async def boost_plan(call: CallbackQuery, state: FSMContext) -> None:
    parts = call.data.split(":")
    days, key = int(parts[2]), parts[3]
    plan = next((p for p in BOOST_PLANS[days] if p["key"] == key), None)
    if not plan or not plan["orderable"]:
        await call.answer("❌ این پلن قابل سفارش نیست.", show_alert=True)
        return
    if plan and boost_price(plan) <= 0:
        await call.answer("قیمت این پلن هنوز تنظیم نشده است.",
                          show_alert=True)
        return
    await state.update_data(boost_days=days, boost_key=key)
    await call.message.answer(
        f"🚀 بوست {days} روزه — {plan['label']}\n"
        f"💰 قیمت هر عدد: {fmt(boost_price(plan))} تومان\n"
        f"🎙 حداقل: {fmt(plan['min'])} عدد | حداکثر: {fmt(plan['max'])} عدد\n"
        f"⏱ میانگین زمان تحویل: {plan.get('avg', plan['time'])}\n"
        f"✨ کیفیت: {plan.get('quality', '')}\n\n"
        "تعداد بوست موردنظرت رو وارد کن:")
    await state.set_state(BoostFlow.quantity)
    await call.answer()


@router.message(BoostFlow.quantity)
async def boost_quantity(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    data = await state.get_data()
    plan = next((p for p in BOOST_PLANS[data["boost_days"]]
                 if p["key"] == data["boost_key"]), None)
    if not text.isdigit():
        await message.answer("⚠️ لطفاً تعداد را به‌صورت عدد وارد کنید.")
        return
    qty = int(text)
    if qty < plan["min"] or qty > plan["max"]:
        await message.answer(
            f"⚠️ تعداد باید بین {plan['min']} تا {plan['max']} باشد.")
        return
    await state.update_data(boost_qty=qty)
    await message.answer("🔗 لینک چنلی که می‌خوای بوست بشه رو ارسال کن "
                         "(مثلاً https://t.me/channel):")
    await state.set_state(BoostFlow.link)


@router.message(BoostFlow.link)
async def boost_link(message: Message, state: FSMContext) -> None:
    link = (message.text or "").strip()
    if link in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    data = await state.get_data()
    await state.clear()
    plan = next((p for p in BOOST_PLANS[data["boost_days"]]
                 if p["key"] == data["boost_key"]), None)
    price = boost_price(plan) * data["boost_qty"]
    await show_invoice(
        message, message.from_user.id, "boost",
        f"بوست {data['boost_days']} روزه — پلن {plan['label']} × "
        f"{data['boost_qty']}",
        f"🔗 لینک چنل: {link}\n⏱ زمان تحویل: {plan['time']}",
        data["boost_qty"], price, link)


# ---------------------------------------------------------------------------
# Account / Wallet / Levels / Cards
# ---------------------------------------------------------------------------

def account_text(user: dict) -> str:
    level = user["level"] or 0
    limit = LEVELS.get(max(level, 1), LEVELS[1])[0]
    uname = f"@{user['username']}" if user.get("username") else "—"
    return (
        "👤 حساب کاربری شما\n\n"
        f"🆔 آیدی عددی: {user['user_id']}\n"
        f"👤 یوزرنیم: {uname}\n"
        f"👛 موجودی کیف پول: {fmt(user['balance'])} تومان\n"
        f"🏅 سطح کاربری: سطح {level if level else '— (بدون احراز هویت)'}\n"
        f"📈 سقف افزایش موجودی روزانه: {fmt(limit)} تومان"
    )


async def open_account(message: Message, user_id: int) -> None:
    user = get_user(user_id) or ensure_user(user_id)
    await message.answer(account_text(user), reply_markup=kb_account(user))


@router.callback_query(F.data == "account:home")
async def account_home(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    user = get_user(call.from_user.id) or ensure_user(call.from_user.id)
    await call.message.answer(account_text(user),
                              reply_markup=kb_account(user))
    await call.answer()


@router.callback_query(F.data == "wallet:topup")
async def wallet_topup(call: CallbackQuery, state: FSMContext) -> None:
    await call.message.answer("💰 مبلغ افزایش موجودی رو به تومان وارد کن:")
    await state.set_state(WalletFlow.topup_amount)
    await call.answer()


@router.message(WalletFlow.topup_amount)
async def wallet_topup_amount(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip().replace(",", "")
    if not text.isdigit() or int(text) <= 0:
        await message.answer("⚠️ لطفاً مبلغ را به‌صورت عدد (تومان) وارد "
                             "کنید.")
        return
    await state.set_state(None)
    await state.update_data(topup_amount=int(text))
    await message.answer(
        f"💰 افزایش موجودی به مبلغ {fmt(int(text))} تومان\n\n"
        "روش شارژ رو انتخاب کن:",
        reply_markup=kb_topup_methods())


@router.callback_query(F.data == "wallet:rial")
async def wallet_rial(call: CallbackQuery, state: FSMContext) -> None:
    amount = (await state.get_data()).get("topup_amount")
    if not amount:
        await call.answer("اول مبلغ افزایش موجودی را وارد کنید.",
                          show_alert=True)
        return
    if await over_limit(call.message, call.from_user.id, amount):
        await call.answer()
        return
    code = create_order(call.from_user.id, "topup", "افزایش موجودی کیف پول",
                        amount, amount)
    await state.clear()
    await call.message.answer(
        f"💰 شارژ {fmt(amount)} تومان\n🔖 کد سفارش: {code}",
        reply_markup=ikb([[btn("💳 کارت به کارت",
                               callback_data=f"pay:card:{code}",
                               style=STYLE_SUCCESS)]]))
    await call.answer()


@router.callback_query(F.data == "wallet:crypto")
async def wallet_crypto(call: CallbackQuery, state: FSMContext) -> None:
    address = get_setting("ton_wallet_address", "")
    amount = (await state.get_data()).get("topup_amount")
    if not address or not amount:
        await call.answer("شارژ با تون فعلاً در دسترس نیست." if not address
                          else "اول مبلغ افزایش موجودی را وارد کنید.",
                          show_alert=True)
        return
    if await over_limit(call.message, call.from_user.id, amount):
        await call.answer()
        return
    ton = amount / setting_int("ton_wallet_price", 328500)
    await call.message.answer(
        "🪙 شارژ با ارز دیجیتال\n\n"
        f"💎 مقدار: <code>{ton:.3f}</code> TON\n"
        f"👛 آدرس واریز: <code>{escape(address)}</code>\n\n"
        "بعد از واریز، هش تراکنش را همین‌جا ارسال کنید.")
    await state.set_state(WalletFlow.crypto_hash)
    await call.answer()


@router.message(WalletFlow.crypto_hash, F.text)
async def wallet_crypto_hash(message: Message, state: FSMContext,
                             bot: Bot) -> None:
    text = message.text.strip()
    amount = (await state.get_data()).get("topup_amount")
    await state.clear()
    if text in MAIN_MENU_BUTTONS:
        await route_main_menu(message, state, bot)
        return
    if await over_limit(message, message.from_user.id, amount or 0):
        return
    code = create_order(message.from_user.id, "topup",
                        "افزایش موجودی (TON)", amount, amount,
                        f"هش: {text[:100]}")
    with closing(db()) as conn:
        conn.execute("UPDATE orders SET status='checking', pay_amount=?, "
                     "paid_by='crypto' WHERE code=?", (amount, code))
        conn.commit()
    await message.answer(f"⏳ در دست بررسی تراکنش\n🔖 کد سفارش: {code}")
    await notify_admins(bot, code)


@router.callback_query(F.data == "account:levels")
async def account_levels(call: CallbackQuery) -> None:
    await call.message.answer(ACCOUNT_LEVELS_TEXT, reply_markup=kb_levels())
    await call.answer()


@router.callback_query(F.data == "account:verify1")
async def account_verify1(call: CallbackQuery, state: FSMContext) -> None:
    # Stub only: like the original, Level 1 asks the user to share their
    # phone number. The replica does NOT store or verify real KYC data.
    await call.message.answer(
        "📱 احراز هویت سطح ۱\n\n"
        "برای فعال‌سازی سطح ۱، شماره موبایل خودتون رو با دکمه زیر به "
        "اشتراک بگذارید:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[kbtn("📱 ارسال شماره موبایل", style=STYLE_SUCCESS,
                            request_contact=True)],
                      [kbtn("انصراف", style=STYLE_DANGER)]],
            resize_keyboard=True, one_time_keyboard=True))
    await state.set_state(AccountFlow.phone)
    await call.answer()


@router.message(AccountFlow.phone, F.contact)
async def account_phone_shared(message: Message, state: FSMContext) -> None:
    if message.contact.user_id != message.from_user.id:
        await message.answer("⚠️ فقط با دکمه زیر شماره خودتان را بفرستید.")
        return
    await state.clear()
    # Mark level 1 locally; the shared number itself is never stored.
    with closing(db()) as conn:
        conn.execute("UPDATE users SET level=1 WHERE user_id=? AND level<1",
                     (message.from_user.id,))
        conn.commit()
    await message.answer(
        "✅ شماره شما دریافت شد. سطح کاربری شما به سطح ۱ ارتقا یافت "
        "(سقف شارژ روزانه: ۵۰۰,۰۰۰ تومان).",
        reply_markup=kb_main_reply())


@router.message(AccountFlow.phone)
async def account_phone_other(message: Message, state: FSMContext) -> None:
    text = message.text or ""
    if text == "انصراف" or text in MAIN_MENU_BUTTONS:
        await state.clear()
        await message.answer("لغو شد.", reply_markup=kb_main_reply())
        return
    await message.answer("لطفاً دکمه «📱 ارسال شماره موبایل» را بزنید.")


@router.callback_query(F.data == "account:cards")
async def account_cards(call: CallbackQuery) -> None:
    await call.message.answer(CARDS_TEXT, reply_markup=kb_back_main())
    await call.answer()


# ---------------------------------------------------------------------------
# My Orders
# ---------------------------------------------------------------------------

async def open_orders(message: Message, user_id: int) -> None:
    orders = user_orders(user_id)
    if not orders:
        await message.answer(ORDERS_EMPTY_TEXT, reply_markup=kb_orders())
        return
    lines = ["🧾 سفارش‌های من\n"]
    for o in orders:
        lines.append(f"🔖 {o['code']} — {o['title']} — {STATUS_FA.get(o['status'], o['status'])}")
    await message.answer("\n".join(lines), reply_markup=kb_orders())


@router.callback_query(F.data == "orders:search")
async def orders_search(call: CallbackQuery, state: FSMContext) -> None:
    await call.message.answer("🔍 کد ۸ کاراکتری سفارش رو ارسال کن:")
    await state.set_state(OrdersFlow.search_code)
    await call.answer()


@router.message(OrdersFlow.search_code)
async def orders_search_code(message: Message, state: FSMContext) -> None:
    code = (message.text or "").strip()
    await state.clear()
    order = get_order(code)
    if not order or order["user_id"] != message.from_user.id:
        await message.answer("❌ سفارشی با این کد یافت نشد.")
        return
    await message.answer(
        f"🧾 جزئیات سفارش\n\n"
        f"🔖 کد: {order['code']}\n"
        f"📦 محصول: {order['title']}\n"
        f"💰 مبلغ: {fmt(order['price'])} تومان\n"
        f"📊 وضعیت: {STATUS_FA.get(order['status'], order['status'])}")


# ---------------------------------------------------------------------------
# Earn / Referral
# ---------------------------------------------------------------------------

async def open_earn(message: Message, user_id: int, bot: Bot) -> None:
    me = await bot.get_me()
    BOT_USERNAME_CACHE["username"] = me.username or ""
    markup, link = kb_earn(user_id, me.username or "")
    await message.answer(
        EARN_INTRO + f"\n\n🔗 لینک دعوت شما:\n{link}", reply_markup=markup)


@router.callback_query(F.data == "earn:link")
async def earn_link(call: CallbackQuery, bot: Bot) -> None:
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start=ref_{call.from_user.id}"
    await call.message.answer(f"🔗 لینک دعوت شما:\n{link}")
    await call.answer()


@router.callback_query(F.data == "earn:mine")
async def earn_mine(call: CallbackQuery) -> None:
    with closing(db()) as conn:
        n = conn.execute("SELECT COUNT(*) FROM users WHERE referrer_id=?",
                         (call.from_user.id,)).fetchone()[0]
    await call.message.answer(
        f"👥 تعداد زیرمجموعه‌های شما: {n} نفر\n"
        f"💰 کمیسیون: {setting_int('referral_percent', 2)}٪ از هر خرید "
        "تکمیل‌شده آن‌ها")
    await call.answer()


@router.callback_query(F.data == "earn:withdraw")
async def earn_withdraw(call: CallbackQuery) -> None:
    # Commission lands directly in the wallet balance in this replica,
    # so withdrawing is a no-op information screen.
    user = get_user(call.from_user.id)
    bal = user["balance"] if user else 0
    await call.message.answer(
        "💸 کمیسیون‌های شما به‌صورت خودکار به موجودی کیف پول‌تان اضافه "
        f"می‌شود.\n👛 موجودی فعلی: {fmt(bal)} تومان")
    await call.answer()


# ---------------------------------------------------------------------------
# Support (Nexy AI stub + direct message)
# ---------------------------------------------------------------------------

def nexy_reply(text: str) -> str:
    """STUB: the original «Nexy» is a real AI assistant. This replica
    ships a tiny FAQ responder; at minimum it answers the Stars price
    from live settings."""
    t = (text or "").lower()
    if any(w in t for w in ("استارز", "stars", "قیمت")):
        return (f"⭐ قیمت فعلی هر استارز {fmt(setting_int('price_per_star', 4512))} "
                f"تومان است و پک ۵۰ استارزی {fmt(setting_int('stars_price_50', 225500))} "
                "تومان. از دکمه «خرید استارز» در منوی اصلی می‌تونید سفارش بدید.")
    if any(w in t for w in ("پرمیوم", "premium")):
        return ("💎 پلن‌های پرمیوم: ۳ ماهه "
                f"{fmt(setting_int('premium_3', PREMIUM_PLANS[3]))}، ۶ ماهه "
                f"{fmt(setting_int('premium_6', PREMIUM_PLANS[6]))} و ۱۲ ماهه "
                f"{fmt(setting_int('premium_12', PREMIUM_PLANS[12]))} تومان.")
    if any(w in t for w in ("تون", "ton", "گرام", "gram")):
        return (f"💠 قیمت هر تون با روش کیف پول شخصی "
                f"{fmt(setting_int('ton_wallet_price', 328500))} تومان و با "
                f"شارژ مستقیم {fmt(setting_int('ton_direct_price', 329750))} تومان است.")
    if any(w in t for w in ("سفارش", "پیگیری", "order")):
        return "🧾 برای پیگیری سفارش از بخش «سفارش‌های من» و کد ۸ کاراکتری سفارش استفاده کنید."
    return ("🤖 من «نکسی» هستم، دستیار هوشمند Starzone. درباره قیمت "
            "استارز، پرمیوم، تون و پیگیری سفارش می‌تونم کمکتون کنم؛ برای "
            "موارد دیگه از «ارسال پیام مستقیم به پشتیبانی» استفاده کنید.")


async def open_support(message: Message) -> None:
    await message.answer(SUPPORT_INTRO, reply_markup=kb_support())


@router.callback_query(F.data == "support:nexy")
async def support_nexy(call: CallbackQuery, state: FSMContext) -> None:
    await call.message.answer(
        "🤖 سلام! من «نکسی» هستم. سوالت رو بپرس:",
        reply_markup=kb_cancel_support())
    await state.set_state(SupportFlow.nexy)
    await call.answer()


@router.message(SupportFlow.nexy)
async def support_nexy_msg(message: Message, state: FSMContext) -> None:
    if (message.text or "") in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    await message.answer(nexy_reply(message.text or ""),
                         reply_markup=kb_cancel_support())


@router.callback_query(F.data == "support:direct")
async def support_direct(call: CallbackQuery, state: FSMContext) -> None:
    await call.message.answer(
        "✉️ پیام‌ت رو بنویس تا مستقیم برای تیم پشتیبانی ارسال بشه:",
        reply_markup=kb_cancel_support())
    await state.set_state(SupportFlow.direct)
    await call.answer()


@router.message(SupportFlow.direct)
async def support_direct_msg(message: Message, state: FSMContext,
                             bot: Bot) -> None:
    if (message.text or "") in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state)
        return
    await state.clear()
    with closing(db()) as conn:
        conn.execute(
            "INSERT INTO tickets(user_id,text,created_at) VALUES(?,?,?)",
            (message.from_user.id, message.text or "", int(time.time())))
        conn.commit()
    # Forwarding stub: notify admins (original forwards to its support team).
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"✉️ پیام پشتیبانی جدید از {message.from_user.id} "
                f"(@{message.from_user.username or '—'}):\n\n{escape(message.text or '[پیام غیرمتنی]')}")
        except Exception:
            pass
    await message.answer("✅ پیام شما برای پشتیبانی ارسال شد. به‌زودی پاسخ "
                         "می‌گیرید.")


@router.callback_query(F.data == "support:cancel")
async def support_cancel(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.answer(SUPPORT_INTRO, reply_markup=kb_support())
    await call.answer("لغو شد.")


# ---------------------------------------------------------------------------
# Custom products
# ---------------------------------------------------------------------------

class ShopFlow(StatesGroup):
    recipient = State()
    miu_card = State()
    info = State()
    link = State()
    new_price = State()
    name = State()
    price = State()


COLORS = {"success": "🟢 سبز", "primary": "🔵 آبی", "danger": "🔴 قرمز"}


def get_product(pid: int):
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM products WHERE id=?",
                           (pid,)).fetchone()
    return dict(row) if row else None


def all_products(only_active: bool = False) -> list:
    where = "WHERE active=1" if only_active else ""
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM products {where} ORDER BY id")]


async def open_shop(message: Message) -> None:
    rows = [[btn(f"{p['name']} — {fmt(p['price'])} تومان",
                 callback_data=f"shop:{p['id']}", style=p["color"])]
            for p in all_products(True) if p["cat"] == "shop"]
    off = off_buttons()
    sections = [btn(TOGGLES[k], callback_data=f"sec:{k}", style=st)
                for k, st in (("stars", STYLE_SUCCESS),
                              ("gift", STYLE_SUCCESS),
                              ("premium", STYLE_PRIMARY),
                              ("ton", STYLE_PRIMARY),
                              ("boost", STYLE_SUCCESS)) if k not in off]
    rows = ([sections[i:i + 2] for i in range(0, len(sections), 2)]
            + cat_buttons() + rows)
    if not rows:
        await message.answer("فعلاً محصولی موجود نیست.")
        return
    await message.answer("🛍 محصول موردنظر را انتخاب کنید:",
                         reply_markup=ikb(rows))


@router.callback_query(F.data.startswith("sec:"))
async def shop_section(call: CallbackQuery, state: FSMContext) -> None:
    key = call.data.split(":")[1]
    openers = {"stars": open_stars, "gift": open_gifts,
               "premium": open_premium, "ton": open_ton, "boost": open_boost}
    if key not in openers or key in off_buttons() or button_off(BTN_SHOP):
        await call.answer("این بخش فعلاً غیرفعال است.", show_alert=True)
        return
    await state.clear()
    await send_section_sticker(call.message, key)
    await openers[key](call.message)
    await call.answer()


@router.callback_query(F.data.startswith("shop:"))
async def shop_pick(call: CallbackQuery, state: FSMContext) -> None:
    p = get_product(int(call.data.split(":")[1]))
    if not p or not p["active"] or button_off(TOGGLES.get(p["cat"], BTN_SHOP)):
        await call.answer("این محصول فعلاً موجود نیست.", show_alert=True)
        return
    if p["cat"].startswith("c") and p["cat"][1:].isdigit():
        c = pcat(p["cat"][1:])
        if not c or c["locked"]:
            await call.answer("این بخش قفل است.", show_alert=True)
            return
        if c["flow"] == "design":
            await call.message.answer(
                f"{escape(p['info'] or p['name'])}\n\n"
                f"💰 قیمت: {fmt(p['price'])} تومان",
                reply_markup=ikb([[btn("🛒 خرید",
                                       callback_data=f"px:buy:{p['id']}",
                                       style=STYLE_SUCCESS)]]))
        else:
            await begin(call.message, state, c, p["name"], p["price"])
        await call.answer()
        return
    await state.set_state(ShopFlow.recipient)
    await state.update_data(pid=p["id"])
    await call.message.answer("آیدی عددی یا یوزرنیم گیرنده را ارسال کنید:")
    await call.answer()


@router.message(ShopFlow.recipient, F.text)
async def shop_recipient(message: Message, state: FSMContext,
                         bot: Bot) -> None:
    text = message.text.strip()
    data = await state.get_data()
    await state.clear()
    if text in MAIN_MENU_BUTTONS:
        await route_main_menu(message, state, bot)
        return
    p = get_product(data["pid"])
    if not p or not p["active"]:
        await message.answer("این محصول فعلاً موجود نیست.")
        return
    code = await show_invoice(message, message.from_user.id, "custom",
                              p["name"], f"👤 گیرنده: {escape(text)}", 1,
                              p["price"], text)
    with closing(db()) as conn:
        conn.execute("UPDATE orders SET miu=? WHERE code=?", (p["miu"], code))
        conn.commit()


@router.message(ShopFlow.miu_card, F.text)
async def shop_miu_card(message: Message, state: FSMContext,
                        bot: Bot) -> None:
    text = message.text.strip()
    data = await state.get_data()
    if text in MAIN_MENU_BUTTONS:
        await state.clear()
        await route_main_menu(message, state, bot)
        return
    if len(text) > 40 or not any(c.isdigit() for c in text):
        await message.answer("⚠️ شماره کارت میویی معتبر نیست، دوباره بفرستید.")
        return
    await state.clear()
    code = data["miu_code"]
    with closing(db()) as conn:
        conn.execute("UPDATE orders SET miu_card=? WHERE code=? AND user_id=?",
                     (text, code, message.from_user.id))
        conn.commit()
    await message.answer(
        "✅ ثبت شد. برای دیدن شماره کارت ادامه دهید:",
        reply_markup=ikb([[btn("💳 کارت به کارت",
                               callback_data=f"pay:card:{code}",
                               style=STYLE_SUCCESS)]]))


def price_items() -> list:
    """(key, label, current price) for every editable price."""
    items = [(f"s{a}", f"⭐ {a} استارز", stars_price(a)) for a in STARS_PACKS]
    items.append(("per", "⭐ هر استارز (مقدار دلخواه)",
                  setting_int("price_per_star", 4512)))
    items += [(f"g{k}", label, price) for k, label, _, price in GIFTS]
    items += [(f"m{m}", f"💎 پرمیوم {m} ماهه",
               setting_int(f"premium_{m}", PREMIUM_PLANS[m]))
              for m in PREMIUM_PLANS]
    items += [("tw", "🪙 تون کیف پول", setting_int("ton_wallet_price", 328500)),
              ("td", "🪙 تون مستقیم", setting_int("ton_direct_price", 329750))]
    items += [(f"b{p['key']}", f"🚀 {d} روزه {p['label']}", boost_price(p))
              for d in sorted(BOOST_PLANS) for p in BOOST_PLANS[d]
              if p["orderable"]]
    items.append(("miu", "🐱 نرخ هر ۱ میلیون میو",
                  setting_int("miu_rate", 10000)))
    items += [(f"p{p['id']}", p["name"], p["price"]) for p in all_products()]
    return items


def apply_gift_prices() -> None:
    for i, (key, label, stars, price) in enumerate(GIFTS):
        new = setting_int(f"price_gift_{key}", 0)
        if new:
            GIFTS[i] = GIFT_BY_KEY[key] = (key, label, stars, new)


def save_price(key: str, value: int) -> None:
    kind, rest = key[0], key[1:]
    if key == "miu":
        set_setting("miu_rate", str(value))
    elif key == "per":
        set_setting("price_per_star", str(value))
    elif key in ("tw", "td"):
        set_setting("ton_wallet_price" if key == "tw"
                    else "ton_direct_price", str(value))
    elif kind == "s":
        set_setting(f"price_stars_{rest}", str(value))
    elif kind == "g":
        set_setting(f"price_gift_{rest}", str(value))
        apply_gift_prices()
    elif kind == "m":
        set_setting(f"premium_{rest}", str(value))
    elif kind == "b":
        data = json.loads(get_setting("boost_prices", "{}") or "{}")
        data[rest] = value
        set_setting("boost_prices", json.dumps(data))
    elif kind == "p":
        with closing(db()) as conn:
            conn.execute("UPDATE products SET active=CASE WHEN price<=0 THEN 1 "
                         "ELSE active END, price=? WHERE id=?",
                         (value, int(rest)))
            conn.commit()


@router.callback_query(F.data.startswith("price:"))
async def admin_price(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    key = call.data.split(":", 1)[1]
    if key == "list":
        await state.clear()
        await call.message.answer(
            "💰 روی هر مورد بزنید و قیمت جدید را بفرستید:",
            reply_markup=ikb([[btn(f"{label} — {fmt(v)}",
                                   callback_data=f"price:{k}",
                                   style=STYLE_PRIMARY)]
                              for k, label, v in price_items()]))
    else:
        await state.set_state(ShopFlow.new_price)
        await state.update_data(price_key=key)
        await call.message.answer("قیمت جدید به تومان (فقط عدد):")
    await call.answer()


def kb_admin_items():
    off = off_items()
    active = {f"p{p['id']}": p["active"] for p in all_products()}
    rows = []
    for key, label, _ in price_items():
        on = active[key] if key in active else key not in off
        if key == "miu":
            continue
        if key[0] == "b":  # کلید پلن‌ها در چند مدت تکرار نمی‌شود
            label = label.strip()
        rows.append([btn(f"{'✅' if on else '⛔'} {label}",
                         callback_data=f"itm:{key}",
                         style=STYLE_SUCCESS if on else STYLE_DANGER)])
    rows.append([btn("🔙 بازگشت", callback_data="admin:home",
                     style=STYLE_DANGER)])
    return ikb(rows)


@router.callback_query(F.data.startswith("itm:"))
async def admin_item_toggle(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    key = call.data.split(":", 1)[1]
    if key == "menu":
        await call.message.answer("🔌 روشن / خاموش کردن محصولات:",
                                  reply_markup=kb_admin_items())
    else:
        if key[0] == "p" and key[1:].isdigit():
            p = get_product(int(key[1:]))
            if not p or p["price"] <= 0:
                await call.answer("اول برای این محصول قیمت بگذارید.",
                                  show_alert=True)
                return
            with closing(db()) as conn:
                conn.execute("UPDATE products SET active=1-active WHERE id=?",
                             (p["id"],))
                conn.commit()
        else:
            set_setting("off_items", ",".join(off_items() ^ {key}))
        await call.message.edit_reply_markup(reply_markup=kb_admin_items())
    await call.answer()


def is_design(cat: str) -> bool:
    if not (cat.startswith("c") and cat[1:].isdigit()):
        return False
    c = pcat(cat[1:])
    return bool(c) and c["flow"] == "design"


@router.message(ShopFlow.info, F.text)
async def product_info(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.update_data(info=message.text)
    await state.set_state(ShopFlow.link)
    await message.answer(
        "لینک ورود به کانال را بفرستید (فقط بعد از تایید پرداخت "
        "به خریدار داده می‌شود):")


@router.message(ShopFlow.link, F.text)
async def product_link(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    link = message.text.strip()
    if not link.startswith(("https://t.me/", "http://t.me/", "@")):
        await message.answer("⚠️ لینک باید با https://t.me/ یا @ شروع شود.")
        return
    d = await state.get_data()
    await state.clear()
    with closing(db()) as conn:
        if d.get("edit_id"):
            conn.execute("UPDATE products SET info=?, link=? WHERE id=?",
                         (d["info"], link, d["edit_id"]))
        else:
            conn.execute(
                "INSERT INTO products(name,price,color,cat,info,link) "
                "VALUES(?,?,?,?,?,?)",
                (d["name"], d["price"], d["color"], d["cat"], d["info"],
                 link))
        conn.commit()
    await message.answer("✅ ذخیره شد.", reply_markup=kb_admin_home())


async def deliver_design(bot: Bot, code: str) -> bool:
    """اگر سفارش چنل دیزاینی باشد لینک را تحویل می‌دهد."""
    with closing(db()) as conn:
        row = conn.execute("SELECT link FROM order_link WHERE code=?",
                           (code,)).fetchone()
    if not row or not move_order(code, ("approved",), "delivered"):
        return False
    order = get_order(code)
    user = get_user(order["user_id"])
    if user and user.get("referrer_id"):
        commission = int(order["price"]
                         * setting_int("referral_percent", 2) / 100)
        if commission > 0:
            change_balance(user["referrer_id"], commission)
    try:
        await bot.send_message(
            order["user_id"],
            f"✅ پرداخت تایید شد.\n🔗 لینک ورود به کانال:\n"
            f"{escape(row['link'])}\n🔖 کد سفارش: {code}")
    except Exception as exc:
        log.warning("send link failed: %s", exc)
        await admins_send(bot, f"⚠️ لینک سفارش {code} به خریدار نرسید.")
    await post_report(bot, order)
    return True


def kb_admin_products():
    rows = []
    for p in all_products():
        flow = "میویی" if p["miu"] else "قدیمی"
        rows.append([btn(
            f"{'✅' if p['active'] else '⛔'} {p['name']} ({flow})",
            callback_data=f"prod:toggle:{p['id']}", style=p["color"]),
            btn("🗑", callback_data=f"prod:del:{p['id']}",
                style=STYLE_DANGER)])
    rows.append([btn("➕ افزودن محصول", callback_data="prod:add:0",
                     style=STYLE_SUCCESS)])
    rows.append([btn("🔙 بازگشت", callback_data="admin:home",
                     style=STYLE_DANGER)])
    return ikb(rows)


def kb_admin_toggles():
    off = off_buttons()
    rows = [[btn(f"{'⛔ خاموش' if k in off else '✅ روشن'} | {label}",
                 callback_data=f"tog:{k}",
                 style=STYLE_DANGER if k in off else STYLE_SUCCESS)]
            for k, label in TOGGLES.items()]
    rows.append([btn("➕ افزودن محصول / دکمه", callback_data="prod:add:0",
                     style=STYLE_PRIMARY)])
    rows.append([btn("🔙 بازگشت", callback_data="admin:home",
                     style=STYLE_DANGER)])
    return ikb(rows)


@router.callback_query(F.data.startswith("tog:"))
async def admin_toggle(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    key = call.data.split(":")[1]
    if key in TOGGLES:
        set_setting("off_buttons", ",".join(off_buttons() ^ {key}))
    if key == "menu":
        await call.message.answer("🔘 روشن / خاموش کردن دکمه‌ها:",
                                  reply_markup=kb_admin_toggles())
    else:
        await call.message.edit_reply_markup(reply_markup=kb_admin_toggles())
    await call.answer()


@router.callback_query(F.data.startswith("prod:"))
async def admin_product(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    _, action, arg = call.data.split(":")
    if action in ("add", "addin"):
        await state.clear()
        await state.set_state(ShopFlow.name)
        if action == "addin":
            await state.update_data(preset=arg)
        await call.message.answer("نام محصول را ارسال کنید:")
    elif action == "cat":
        await state.update_data(cat=arg)
        await call.message.answer(
            "رنگ دکمه را انتخاب کنید:",
            reply_markup=ikb([[btn(label, callback_data=f"prod:color:{k}",
                                   style=k)]
                              for k, label in COLORS.items()]))
    elif action in ("toggle", "del"):
        p = get_product(int(arg))
        if action == "toggle" and p and p["price"] <= 0:
            await call.answer("اول از «قیمت‌ها» برایش قیمت بگذارید.",
                              show_alert=True)
            return
        sql = ("UPDATE products SET active=1-active WHERE id=?"
               if action == "toggle" else "DELETE FROM products WHERE id=?")
        with closing(db()) as conn:
            conn.execute(sql, (int(arg),))
            conn.commit()
        await call.message.edit_reply_markup(reply_markup=kb_admin_products())
    elif action == "list":
        await state.clear()
        await call.message.answer(
            "📦 محصولات (روی نام بزنید تا روشن/خاموش شود):",
            reply_markup=kb_admin_products())
    elif action == "color":
        await state.update_data(color=arg)
        if is_design((await state.get_data()).get("cat", "")):
            await state.set_state(ShopFlow.info)
            await call.message.answer(
                "متنی که با زدن این دکمه نمایش داده شود را بفرستید:")
            await call.answer()
            return
        await call.message.answer(
            "فلوی پرداخت این محصول؟",
            reply_markup=ikb([
                [btn("فلوی قدیمی", callback_data="prod:flow:0",
                     style=STYLE_PRIMARY)],
                [btn("فلوی میویی (گرفتن شماره کارت میویی)",
                     callback_data="prod:flow:1", style=STYLE_SUCCESS)]]))
    elif action == "flow":
        d = await state.get_data()
        if not {"name", "price", "color", "cat"} <= d.keys():
            await call.answer("دوباره «افزودن محصول» را بزنید.",
                              show_alert=True)
            return
        await state.clear()
        with closing(db()) as conn:
            conn.execute(
                "INSERT INTO products(name,price,color,miu,cat) "
                "VALUES(?,?,?,?,?)",
                (d["name"], d["price"], d["color"], int(arg), d["cat"]))
            conn.commit()
        await call.message.answer("✅ محصول اضافه شد.",
                                  reply_markup=kb_admin_products())
    await call.answer()


@router.message(ShopFlow.new_price, F.text)
async def admin_new_price(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    text = message.text.strip().replace(",", "").replace("٬", "")
    if not text.isdigit() or int(text) <= 0:
        await state.clear()
        await message.answer("⚠️ لغو شد. قیمت باید عدد باشد.")
        return
    save_price((await state.get_data())["price_key"], int(text))
    await state.clear()
    await message.answer("✅ قیمت ذخیره شد.", reply_markup=ikb(
        [[btn("💰 قیمت‌ها", callback_data="price:list",
              style=STYLE_PRIMARY)]]))


@router.message(ShopFlow.name, F.text)
async def product_name(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.update_data(name=message.text.strip()[:40])
    await state.set_state(ShopFlow.price)
    await message.answer("قیمت به تومان (فقط عدد):")


@router.message(ShopFlow.price, F.text)
async def product_price(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    text = message.text.strip().replace(",", "")
    if not text.isdigit() or int(text) <= 0:
        await message.answer("⚠️ فقط عدد وارد کنید.")
        return
    await state.update_data(price=int(text))
    await state.set_state(None)
    preset = (await state.get_data()).get("preset")
    if preset:
        await state.update_data(cat=preset)
        await message.answer("رنگ دکمه را انتخاب کنید:", reply_markup=ikb(
            [[btn(label, callback_data=f"prod:color:{k}", style=k)]
             for k, label in COLORS.items()]))
        return
    await message.answer("در کدام دسته نمایش داده شود؟", reply_markup=ikb(
        [[btn(label, callback_data=f"prod:cat:{k}", style=STYLE_PRIMARY)]
         for k, label in CATS.items()]))


# ---------------------------------------------------------------------------
# Main reply-keyboard routing
# ---------------------------------------------------------------------------

async def route_main_menu(message: Message, state: FSMContext,
                          bot: Bot = None) -> None:
    text = message.text or ""
    user_id = message.from_user.id
    ensure_user(user_id, message.from_user.username or "",
                message.from_user.full_name or "")
    user = get_user(user_id)
    if user and user["banned"]:
        await message.answer("⛔ حساب شما مسدود شده است.")
        return
    if bot is not None and not await gate_passed(bot, user_id):
        await send_gate(message)
        return
    if button_off(text):
        await message.answer("⛔ این بخش فعلاً غیرفعال است.",
                             reply_markup=kb_main_reply())
        return
    for key, label in TOGGLES.items():
        if label == text:
            await send_section_sticker(message, key)
    if text == BTN_STARS:
        await open_stars(message)
    elif text == BTN_GIFT:
        await open_gifts(message)
    elif text == BTN_PREMIUM:
        await open_premium(message)
    elif text == BTN_TON:
        await open_ton(message)
    elif text == BTN_BOOST:
        await open_boost(message)
    elif text == BTN_ACCOUNT:
        await open_account(message, user_id)
    elif text == BTN_ORDERS:
        await open_orders(message, user_id)
    elif text == BTN_EARN:
        if bot is not None:
            await open_earn(message, user_id, bot)
    elif text == BTN_SUPPORT:
        await open_support(message)
    elif text == BTN_SHOP:
        await open_shop(message)


@router.message(F.text.in_(MAIN_MENU_BUTTONS), StateFilter(None))
async def main_menu_buttons(message: Message, state: FSMContext,
                            bot: Bot) -> None:
    await route_main_menu(message, state, bot)


# ---------------------------------------------------------------------------
# Admin panel
# ---------------------------------------------------------------------------

SETTING_LABELS = {
    "gate_enabled": "گیت عضویت اجباری (1/0)",
    "gate_channels": "کانال‌های گیت (با کاما)",
    "price_per_star": "قیمت هر استارز (تومان)",
    "stars_price_50": "قیمت پک ۵۰ استارزی (تومان)",
    "premium_3": "پرمیوم ۳ ماهه (تومان)",
    "premium_6": "پرمیوم ۶ ماهه (تومان)",
    "premium_12": "پرمیوم ۱۲ ماهه (تومان)",
    "ton_wallet_price": "قیمت تون — روش کیف پول (تومان)",
    "ton_direct_price": "قیمت تون — شارژ مستقیم (تومان)",
    "ton_wallet_address": "آدرس کیف پول تون",
    "boost_prices": "قیمت‌های بوست (JSON)",
    "card_number": "شماره کارت",
    "report_channel": "کانال گزارش خرید (@ یا -100...)",
    "card_holder": "اسم دارنده کارت",
    "referral_percent": "درصد کمیسیون رفرال",
    "support_username": "یوزرنیم پشتیبانی",
    "referrals_webapp_url": "آدرس وب‌اپ زیرمجموعه‌ها",
}


def kb_admin_home():
    return ikb([
        [btn("📊 آمار", callback_data="admin:stats", style=STYLE_PRIMARY)],
        [btn("⚙️ تنظیمات", callback_data="admin:settings",
             style=STYLE_PRIMARY)],
        [btn("👥 کاربران", callback_data="admin:users:0",
             style=STYLE_SUCCESS),
         btn("🎟 کدهای تخفیف", callback_data="admin:discounts",
             style=STYLE_SUCCESS)],
        [btn("📦 محصولات", callback_data="prod:list:0",
             style=STYLE_SUCCESS),
         btn("🔘 دکمه‌ها", callback_data="tog:menu",
             style=STYLE_PRIMARY)],
        [btn("💰 قیمت‌ها", callback_data="price:list",
             style=STYLE_SUCCESS)],
        [btn("🔌 روشن/خاموش محصولات", callback_data="itm:menu",
             style=STYLE_PRIMARY)],
        [btn("🔒 عضویت اجباری", callback_data="pxa:gate",
             style=STYLE_SUCCESS)],
        [btn("🎟 استیکر بخش‌ها", callback_data="pxa:stickers",
             style=STYLE_PRIMARY)],
        [btn("📂 دسته‌ها", callback_data="pxa:cats", style=STYLE_SUCCESS),
         btn("📥 صندوق سفارش", callback_data="pxa:box",
             style=STYLE_PRIMARY)],
        [btn("👛 کیف پول کاربر", callback_data="pxa:wallet",
             style=STYLE_SUCCESS),
         btn("✉️ پیام به مشتری", callback_data="px:msg:0",
             style=STYLE_PRIMARY)],
        [btn("👥 رفرال‌ها", callback_data="pxa:refs", style=STYLE_PRIMARY),
         btn("🎰 قرعه‌کشی", callback_data="pxa:raffle",
             style=STYLE_SUCCESS)],
        [btn("📜 متن قوانین", callback_data="pxa:rules",
             style=STYLE_PRIMARY)],
        [btn("📣 ارسال همگانی", callback_data="admin:broadcast",
             style=STYLE_SUCCESS)],
        [btn("🏠 منوی اصلی", callback_data="nav:main", style=STYLE_DANGER)],
    ])


def kb_admin_settings():
    rows = []
    for key, label in SETTING_LABELS.items():
        rows.append([btn(f"{label}: {get_setting(key, '')[:28]}",
                         callback_data=f"admin:set:{key}",
                         style=STYLE_PRIMARY)])
    rows.append([btn("🔙 بازگشت", callback_data="admin:home",
                     style=STYLE_DANGER)])
    return ikb(rows)


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    await message.answer("🛠 پنل مدیریت Starzone",
                         reply_markup=kb_admin_home())


@router.callback_query(F.data == "admin:home")
async def admin_home(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    await state.clear()
    await call.message.answer("🛠 پنل مدیریت Starzone",
                              reply_markup=kb_admin_home())
    await call.answer()


@router.callback_query(F.data == "admin:stats")
async def admin_stats(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    with closing(db()) as conn:
        users = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
        orders = conn.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"]
        delivered = conn.execute(
            "SELECT COUNT(*) c FROM orders WHERE status='delivered'"
        ).fetchone()["c"]
        revenue = conn.execute(
            "SELECT COALESCE(SUM(price),0) s FROM orders "
            "WHERE status='delivered' AND kind<>'topup'").fetchone()["s"]
        tickets = conn.execute("SELECT COUNT(*) c FROM tickets").fetchone()["c"]
    await call.message.answer(
        f"📊 آمار ربات\n\n👥 کاربران: {users}\n🧾 سفارش‌ها: {orders}\n"
        f"✅ تحویل‌شده: {delivered}\n💰 درآمد (تحویل‌شده): {fmt(revenue)} "
        f"تومان\n✉️ تیکت‌ها: {tickets}",
        reply_markup=kb_admin_home())
    await call.answer()


@router.callback_query(F.data == "admin:settings")
async def admin_settings(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    await call.message.answer("⚙️ تنظیمات — برای ویرایش روی هر مورد بزنید:",
                              reply_markup=kb_admin_settings())
    await call.answer()


@router.callback_query(F.data.startswith("admin:set:"))
async def admin_set_start(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    key = call.data.split(":", 2)[2]
    await state.update_data(setting_key=key)
    await call.message.answer(
        f"⚙️ {SETTING_LABELS.get(key, key)}\nمقدار فعلی: "
        f"{get_setting(key, '')}\n\nمقدار جدید را ارسال کنید:")
    await state.set_state(AdminFlow.set_setting)
    await call.answer()


@router.message(AdminFlow.set_setting)
async def admin_set_value(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    await state.clear()
    key = data["setting_key"]
    if key == "boost_prices":
        try:
            json.loads(message.text or "{}")
        except json.JSONDecodeError:
            await message.answer("❌ JSON معتبر نیست؛ دوباره تلاش کنید.")
            return
    set_setting(key, (message.text or "").strip())
    await message.answer(f"✅ تنظیم «{SETTING_LABELS.get(key, key)}» ذخیره شد.",
                         reply_markup=kb_admin_settings())


@router.callback_query(F.data.startswith("admin:users:"))
async def admin_users(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    page = int(call.data.rsplit(":", 1)[1])
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT * FROM users ORDER BY joined_at DESC LIMIT 10 OFFSET ?",
            (page * 10,)).fetchall()
    if not rows:
        await call.message.answer("کاربر دیگری نیست.",
                                  reply_markup=kb_admin_home())
        await call.answer()
        return
    kb_rows = []
    for r in rows:
        kb_rows.append([btn(
            f"{r['user_id']} — @{r['username'] or '—'} — "
            f"{fmt(r['balance'])} تومان" + (" ⛔" if r["banned"] else ""),
            callback_data=f"admin:user:{r['user_id']}", style=STYLE_PRIMARY)])
    nav = []
    if page > 0:
        nav.append(btn("⬅️ قبلی", callback_data=f"admin:users:{page-1}",
                       style=STYLE_SUCCESS))
    nav.append(btn("➡️ بعدی", callback_data=f"admin:users:{page+1}",
                   style=STYLE_SUCCESS))
    kb_rows.append(nav)
    kb_rows.append([btn("🔙 بازگشت", callback_data="admin:home",
                        style=STYLE_DANGER)])
    await call.message.answer("👥 کاربران (جدیدترین‌ها):",
                              reply_markup=ikb(kb_rows))
    await call.answer()


@router.callback_query(F.data.startswith("admin:user:"))
async def admin_user_detail(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    uid = int(call.data.rsplit(":", 1)[1])
    user = get_user(uid)
    if not user:
        await call.answer("یافت نشد.", show_alert=True)
        return
    await state.update_data(target_user=uid)
    kb = ikb([
        [btn("💰 تغییر موجودی", callback_data="admin:adjbal",
             style=STYLE_SUCCESS),
         btn("⛔ بن / آنبن" if not user["banned"] else "✅ آنبن",
             callback_data="admin:ban", style=STYLE_DANGER)],
        [btn(f"سطح {n}", callback_data=f"lvl:{uid}:{n}",
             style=STYLE_PRIMARY) for n in (0, 1, 2, 3)],
        [btn("🔙 بازگشت", callback_data="admin:users:0",
             style=STYLE_DANGER)],
    ])
    await call.message.answer(
        f"👤 کاربر {uid}\nیوزرنیم: @{user['username'] or '—'}\n"
        f"موجودی: {fmt(user['balance'])} تومان\nسطح: {user['level']}\n"
        f"وضعیت: {'مسدود ⛔' if user['banned'] else 'فعال ✅'}",
        reply_markup=kb)
    await call.answer()


@router.callback_query(F.data.startswith("lvl:"))
async def admin_level(call: CallbackQuery, bot: Bot) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    _, uid, level = call.data.split(":")
    with closing(db()) as conn:
        conn.execute("UPDATE users SET level=? WHERE user_id=?",
                     (int(level), int(uid)))
        conn.commit()
    try:
        await bot.send_message(int(uid), f"🏅 سطح کاربری شما: {level}")
    except Exception:
        pass
    await call.answer(f"سطح کاربر {level} شد.", show_alert=True)


@router.callback_query(F.data == "admin:ban")
async def admin_ban(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    data = await state.get_data()
    uid = data.get("target_user")
    if uid:
        with closing(db()) as conn:
            conn.execute(
                "UPDATE users SET banned=1-banned WHERE user_id=?", (uid,))
            conn.commit()
        await call.message.answer(f"✅ وضعیت بن کاربر {uid} تغییر کرد.",
                                  reply_markup=kb_admin_home())
    await call.answer()


@router.callback_query(F.data == "admin:adjbal")
async def admin_adjbal_start(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    await call.message.answer("💰 مبلغ تغییر موجودی را ارسال کنید (عدد "
                              "منفی برای کسر):")
    await state.set_state(AdminFlow.balance_adjust)
    await call.answer()


@router.message(AdminFlow.balance_adjust)
async def admin_adjbal_value(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    await state.clear()
    try:
        delta = int((message.text or "").strip().replace(",", ""))
    except ValueError:
        await message.answer("❌ مبلغ معتبر نیست.")
        return
    target = get_user(data["target_user"])
    if not target or target["balance"] + delta < 0:
        await message.answer("❌ موجودی کاربر کافی نیست.",
                             reply_markup=kb_admin_home())
        return
    new_bal = change_balance(data["target_user"], delta)
    await message.answer(f"✅ موجودی جدید کاربر: {fmt(new_bal)} تومان",
                         reply_markup=kb_admin_home())


@router.callback_query(F.data == "admin:discounts")
async def admin_discounts(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM discount_codes").fetchall()
    lines = ["🎟 کدهای تخفیف\n"]
    kb_rows = []
    for r in rows:
        lines.append(f"• {r['code']} — {r['percent']}٪ "
                     f"({'فعال' if r['active'] else 'غیرفعال'})")
        kb_rows.append([btn(f"🗑 حذف {r['code']}",
                            callback_data=f"admin:discdel:{r['code']}",
                            style=STYLE_DANGER)])
    kb_rows.append([btn("➕ افزودن کد", callback_data="admin:discadd",
                        style=STYLE_SUCCESS)])
    kb_rows.append([btn("🔙 بازگشت", callback_data="admin:home",
                        style=STYLE_DANGER)])
    await call.message.answer("\n".join(lines), reply_markup=ikb(kb_rows))
    await call.answer()


@router.callback_query(F.data == "admin:discadd")
async def admin_discadd_start(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    await call.message.answer("🎟 کد و درصد را با فرمت «CODE:10» ارسال "
                              "کنید:")
    await state.set_state(AdminFlow.add_discount)
    await call.answer()


@router.message(AdminFlow.add_discount)
async def admin_discadd_value(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    await state.clear()
    try:
        code, percent = (message.text or "").rsplit(":", 1)
        percent = int(percent)
        assert code.strip() and 1 <= percent <= 90
    except (ValueError, AssertionError):
        await message.answer("❌ فرمت اشتباه است. مثال: WELCOME:10")
        return
    with closing(db()) as conn:
        conn.execute(
            "INSERT INTO discount_codes(code,percent,active) VALUES(?,?,1) "
            "ON CONFLICT(code) DO UPDATE SET percent=excluded.percent, "
            "active=1", (code.strip(), percent))
        conn.commit()
    await message.answer("✅ کد تخفیف ذخیره شد.",
                         reply_markup=kb_admin_home())


@router.callback_query(F.data.startswith("admin:discdel:"))
async def admin_discdel(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    code = call.data.split(":", 2)[2]
    with closing(db()) as conn:
        conn.execute("DELETE FROM discount_codes WHERE code=?", (code,))
        conn.commit()
    await call.message.answer("🗑 کد حذف شد.", reply_markup=kb_admin_home())
    await call.answer()


@router.callback_query(F.data == "admin:broadcast")
async def admin_broadcast_start(call: CallbackQuery,
                                state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("⛔", show_alert=True)
        return
    await call.message.answer("📣 متن پیام همگانی را ارسال کنید:")
    await state.set_state(AdminFlow.broadcast_text)
    await call.answer()


@router.message(AdminFlow.broadcast_text)
async def admin_broadcast_send(message: Message, state: FSMContext,
                               bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    await state.clear()
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT user_id FROM users WHERE banned=0").fetchall()
    ok = fail = 0
    for r in rows:
        try:
            await message.copy_to(r["user_id"])
            ok += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
    await message.answer(f"📣 ارسال همگانی تمام شد.\n✅ موفق: {ok}\n"
                         f"❌ ناموفق: {fail}", reply_markup=kb_admin_home())


# ---------------------------------------------------------------------------
# Fallback: unknown text while idle -> gentle hint
# ---------------------------------------------------------------------------

@router.message(StateFilter(None))
async def fallback_text(message: Message) -> None:
    await message.answer("از منوی پایین یکی از گزینه‌ها رو انتخاب کن 👇",
                         reply_markup=kb_main_reply())


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# امکانات اضافه‌شده از Paradox
# ---------------------------------------------------------------------------
px = Router()

BTN_PRICES = "💰 قیمت محصـولات"
BTN_OFFERS = "🎁 تخفیـف‌ها"
BTN_NFT_REQ = "🖼 گیفت NFT"
BTN_RULES = "📜 قوانیـن"
TOGGLES.update({"prices": BTN_PRICES, "offers": BTN_OFFERS,
                "nftreq": BTN_NFT_REQ, "rules": BTN_RULES})
MAIN_MENU_BUTTONS = type(MAIN_MENU_BUTTONS)(
    list(MAIN_MENU_BUTTONS) + [BTN_PRICES, BTN_OFFERS, BTN_NFT_REQ, BTN_RULES])

FLOWS = {"simple": "📝 فرم ساده", "simple_id": "🆔 ساده + آیدی گیرنده",
         "gift": "🎁 گیفت", "miu": "🐱 میو پوینت",
         "design": "🎨 چنل دیزاینی"}
MIU_MIN = 3_000_000
DEFAULT_RULES = """📜 قوانین سفارش

1. قبل از ثبت سفارش، محصول و قیمت آن را دقیق بررسی کنید.
2. پس از پرداخت، اطلاعات سفارش را طبق درخواست ربات ارسال کنید.
3. زمان تحویل بسته به نوع محصول و شرایط سفارش متفاوت است.
4. پس از تایید و انجام سفارش، امکان لغو یا تغییر آن وجود ندارد.
5. در صورت بروز مشکل، با پشتیبانی در ارتباط باشید.
6. سوءاستفاده یا ارسال اطلاعات نادرست می‌تواند باعث لغو سفارش شود."""


class PX(StatesGroup):
    cat_name = State()
    cat_text = State()
    cat_channel = State()
    cat_sticker = State()
    miu_qty = State()
    recipient = State()
    gift_text = State()
    full_name = State()
    buyer_card = State()
    nft_link = State()
    nft_reply = State()
    msg_text = State()
    reply_admin = State()
    wallet = State()
    rules = State()
    section_sticker = State()
    gate_add = State()


def init_px() -> None:
    with closing(db()) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS pcats(
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                flow TEXT NOT NULL, text TEXT DEFAULT '',
                channel TEXT DEFAULT '', sticker TEXT DEFAULT '',
                locked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS order_link(
                code TEXT PRIMARY KEY, link TEXT);
            CREATE TABLE IF NOT EXISTS bgroups(chat_id INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS raffle_winners(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
                at INTEGER);
            CREATE TABLE IF NOT EXISTS order_cat(
                code TEXT PRIMARY KEY, cat INTEGER);
        """)
        conn.commit()
    with closing(db()) as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(products)")}
        for col in ("info", "link"):
            if col not in cols:
                conn.execute(f"ALTER TABLE products ADD COLUMN {col} TEXT "
                             "NOT NULL DEFAULT ''")
        conn.commit()
    if not get_setting("miu_seeded", ""):
        if not any(c["flow"] == "miu" for c in pcats()):
            run("INSERT INTO pcats(name,flow) VALUES(?,?)",
                "🐱 میو پوینت", "miu")
        set_setting("miu_seeded", "1")
    for c in pcats():
        CATS[f"c{c['id']}"] = c["name"]


def q(sql: str, *args) -> list:
    with closing(db()) as conn:
        rows = [dict(r) for r in conn.execute(sql, args)]
        conn.commit()
    return rows


def run(sql: str, *args) -> int:
    with closing(db()) as conn:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.lastrowid


def pcats() -> list:
    return q("SELECT * FROM pcats ORDER BY id")


def pcat(cid) -> dict:
    rows = q("SELECT * FROM pcats WHERE id=?", int(cid))
    return rows[0] if rows else None


def order_category(code: str) -> dict:
    rows = q("SELECT cat FROM order_cat WHERE code=?", code)
    return pcat(rows[0]["cat"]) if rows else None


def cat_buttons() -> list:
    return [[btn(c["name"], callback_data=f"px:open:{c['id']}",
                 style=STYLE_SUCCESS)] for c in pcats() if not c["locked"]]


async def admins_send(bot: Bot, text: str, markup=None) -> None:
    for admin in ADMIN_IDS:
        try:
            await bot.send_message(admin, text, reply_markup=markup)
        except Exception as exc:
            log.warning("send to admin failed: %s", exc)


async def after_order(bot: Bot, code: str) -> None:
    """چنل اختصاصی دسته + استیکر و منوی اصلی برای خریدار."""
    order, cat = get_order(code), order_category(code)
    if not cat:
        return
    try:
        if cat["channel"]:
            await bot.send_message(cat["channel"], admin_text(order),
                                   reply_markup=kb_admin_order(order))
    except Exception as exc:
        log.warning("channel/sticker failed: %s", exc)


# ---------- خرید از دسته‌ها ----------
@px.callback_query(F.data.startswith("px:open:"))
async def px_open(call: CallbackQuery, state: FSMContext) -> None:
    c = pcat(call.data.split(":")[2])
    if not c or c["locked"] or button_off(BTN_SHOP):
        await call.answer("این بخش فعلاً غیرفعال است.", show_alert=True)
        return
    await state.clear()
    rows = cat_rows(f"c{c['id']}")
    if c["sticker"]:
        try:
            await call.message.answer_sticker(c["sticker"])
        except Exception as exc:
            log.warning("category sticker failed: %s", exc)
    await call.message.answer(
        escape(c["text"] or c["name"]),
        reply_markup=ikb(rows) if rows else None)
    if c["flow"] == "miu":
        await state.set_state(PX.miu_qty)
        await state.update_data(cid=c["id"])
        await call.message.answer(
            f"🐱 مقدار مورد نظر را وارد کنید (حداقل {fmt(MIU_MIN)}).\n"
            f"هر ۱٬۰۰۰٬۰۰۰ میو پوینت: "
            f"{fmt(setting_int('miu_rate', 10000))} تومان")
    await call.answer()


async def begin(message: Message, state: FSMContext, c: dict, name: str,
                price: int) -> None:
    await state.clear()
    await state.update_data(cid=c["id"], name=name, price=price, info=[])
    if c["flow"] in ("gift", "simple_id"):
        await state.set_state(PX.recipient)
        await message.answer("🎯 آیدی گیرنده را ارسال کنید:")
    else:
        await state.set_state(PX.full_name)
        await message.answer("👤 نام و نام خانوادگی خود را ارسال کنید:")


async def typed(message: Message, state: FSMContext, bot: Bot):
    """متن ورودی فرم؛ اگر دکمه منو بود فرم لغو می‌شود."""
    text = (message.text or "").strip()
    if text in MAIN_MENU_BUTTONS or text.startswith("/"):
        await state.clear()
        await message.answer("فرم لغو شد. دوباره دکمه را بزنید.",
                             reply_markup=kb_main_reply())
        return None
    return text


@px.message(PX.miu_qty, F.text)
async def px_miu_qty(message: Message, state: FSMContext, bot: Bot) -> None:
    text = await typed(message, state, bot)
    if text is None:
        return
    raw = text.replace(",", "").replace("٬", "")
    if not raw.isdigit() or int(raw) < MIU_MIN:
        await message.answer(f"⚠️ یک عدد حداقل {fmt(MIU_MIN)} وارد کنید.")
        return
    c = pcat((await state.get_data())["cid"])
    price = round(int(raw) / 1_000_000 * setting_int("miu_rate", 10000))
    await begin(message, state, c, f"{fmt(int(raw))} میو پوینت", price)


@px.message(PX.recipient, F.text)
async def px_recipient(message: Message, state: FSMContext, bot: Bot) -> None:
    text = await typed(message, state, bot)
    if text is None:
        return
    data = await state.get_data()
    await state.update_data(info=data["info"] + [f"گیرنده: {text[:60]}"])
    if pcat(data["cid"])["flow"] == "gift":
        await message.answer("گیفت ناشناس باشد؟", reply_markup=ikb([[
            btn("✅ بله", callback_data="px:anon:بله", style=STYLE_SUCCESS),
            btn("❌ خیر", callback_data="px:anon:خیر", style=STYLE_DANGER)]]))
        await state.set_state(PX.gift_text)
    else:
        await state.set_state(PX.full_name)
        await message.answer("👤 نام و نام خانوادگی خود را ارسال کنید:")


@px.callback_query(F.data.startswith("px:anon:"))
async def px_anon(call: CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != PX.gift_text.state:
        await call.answer()
        return
    data = await state.get_data()
    await state.update_data(
        info=data["info"] + [f"ناشناس: {call.data.split(':')[2]}"])
    await call.message.answer("💬 متن گیفت را بنویسید:")
    await call.answer()


@px.message(PX.gift_text, F.text)
async def px_gift_text(message: Message, state: FSMContext, bot: Bot) -> None:
    text = await typed(message, state, bot)
    if text is None:
        return
    data = await state.get_data()
    await state.update_data(info=data["info"] + [f"متن: {text[:200]}"])
    await state.set_state(PX.full_name)
    await message.answer("👤 نام و نام خانوادگی خود را ارسال کنید:")


@px.message(PX.full_name, F.text)
async def px_full_name(message: Message, state: FSMContext, bot: Bot) -> None:
    text = await typed(message, state, bot)
    if text is None:
        return
    data = await state.get_data()
    await state.update_data(info=data["info"] + [f"نام: {text[:60]}"])
    await state.set_state(PX.buyer_card)
    miu = pcat(data["cid"])["flow"] == "miu"
    await message.answer("💳 شماره کارت میویی تون رو ارسال کنید:" if miu
                         else "💳 شماره کارت خودتان را ارسال کنید:")


@px.message(PX.buyer_card, F.text)
async def px_buyer_card(message: Message, state: FSMContext, bot: Bot) -> None:
    text = await typed(message, state, bot)
    if text is None:
        return
    data = await state.get_data()
    await state.clear()
    c = pcat(data["cid"])
    miu = c["flow"] == "miu"
    info = " | ".join(data["info"]
                      + ([] if miu else [f"کارت مشتری: {text[:30]}"]))
    code = await show_invoice(message, message.from_user.id, "custom",
                              data["name"], escape(info), 1, data["price"],
                              info)
    run("INSERT OR REPLACE INTO order_cat VALUES(?,?)", code, c["id"])
    if c["flow"] == "gift":
        parts = dict(x.split(": ", 1) for x in data["info"] if ": " in x)
        set_gift(code, parts.get("متن", ""), parts.get("ناشناس") == "بله")
        run("UPDATE orders SET recipient=? WHERE code=?",
            f"{parts.get('گیرنده', '')} | {parts.get('نام', '')} | "
            f"کارت: {text[:30]}", code)
    if c["flow"] == "miu":
        run("UPDATE orders SET miu=1, miu_card=? WHERE code=?",
            text[:40], code)


@px.callback_query(F.data.startswith("px:buy:"))
async def px_buy(call: CallbackQuery, state: FSMContext) -> None:
    p = get_product(int(call.data.split(":")[2]))
    if (not p or not p["active"] or not p["link"] or button_off(BTN_SHOP)
            or pcat(p["cat"][1:])["locked"]):
        await call.answer("این محصول فعلاً موجود نیست.", show_alert=True)
        return
    await state.clear()
    code = await show_invoice(call.message, call.from_user.id, "custom",
                              p["name"], "🎨 چنل دیزاینی", 1, p["price"], "")
    run("INSERT OR REPLACE INTO order_link VALUES(?,?)", code, p["link"])
    run("INSERT OR REPLACE INTO order_cat VALUES(?,?)", code, int(p["cat"][1:]))
    await call.answer()


# ---------- گروه‌ها و هارد بن ----------
@px.my_chat_member(F.chat.type.in_({"group", "supergroup"}))
async def track_group(event: ChatMemberUpdated) -> None:
    if event.new_chat_member.status in ("left", "kicked"):
        run("DELETE FROM bgroups WHERE chat_id=?", event.chat.id)
    else:
        run("INSERT OR IGNORE INTO bgroups VALUES(?)", event.chat.id)


@px.message(F.chat.type.in_({"group", "supergroup"}),
            F.text.in_({"هارد بن", "هاردبن", "هارد آنبن", "هارد انبن"}))
async def hard_ban(message: Message, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return
    reply = message.reply_to_message
    target = reply.from_user if reply else None
    if not target or reply.sender_chat:
        return await message.reply("روی پیام کاربر موردنظر ریپلای کنید.")
    if target.id == bot.id or is_admin(target.id):
        return await message.reply("⛔ ادمین‌ها و خود ربات بن نمی‌شوند.")
    unban = "بن" != message.text.split()[-1] and message.text != "هاردبن"
    done, errors = 0, []
    for row in q("SELECT chat_id FROM bgroups"):
        cid = row["chat_id"]
        try:
            for _ in range(2):
                try:
                    if unban:
                        await bot.unban_chat_member(cid, target.id,
                                                    only_if_banned=True)
                    else:
                        await bot.ban_chat_member(cid, target.id)
                    break
                except TelegramMigrateToChat as exc:
                    # گروه به سوپرگروه تبدیل شده و آیدی‌اش عوض شده
                    run("DELETE FROM bgroups WHERE chat_id=?", cid)
                    cid = exc.migrate_to_chat_id
                    run("INSERT OR IGNORE INTO bgroups VALUES(?)", cid)
            done += 1
        except Exception as exc:
            log.warning("hard ban %s failed: %s", cid, exc)
            try:
                name = (await bot.get_chat(cid)).title
            except Exception:
                name = str(cid)
            reason = getattr(exc, "message", str(exc))
            errors.append(f"• {escape(str(name))}: {escape(reason[:120])}")
        await asyncio.sleep(0.05)
    word = "رفع مسدودیت" if unban else "مسدود"
    await message.reply(
        f"🔨 کاربر {target.id} در {done} گروه {word} شد."
        + (f"\n⚠️ {len(errors)} گروه ناموفق:\n" + "\n".join(errors[:15])
           if errors else ""))


# ---------- دکمه‌های منو ----------
@px.message(F.text.in_({BTN_PRICES, BTN_OFFERS, BTN_NFT_REQ, BTN_RULES}))
async def px_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    text = message.text
    if button_off(text):
        await message.answer("⛔ این بخش فعلاً غیرفعال است.",
                             reply_markup=kb_main_reply())
    elif text == BTN_PRICES:
        lines = [f"• {escape(label)}: {fmt(v)} تومان"
                 for k, label, v in price_items()
                 if v > 0 and k not in off_items()]
        for i in range(0, len(lines), 40):
            await message.answer("\n".join(lines[i:i + 40]))
    elif text == BTN_OFFERS:
        rows = q("SELECT code, percent FROM discount_codes WHERE active=1")
        await message.answer("\n".join(
            f"🏷 {escape(r['code'])} — {r['percent']}%" for r in rows)
            or "در حال حاضر کد تخفیف فعالی نیست.")
    elif text == BTN_RULES:
        await message.answer(escape(get_setting("rules_text", "")
                                    or DEFAULT_RULES))
    else:
        await state.set_state(PX.nft_link)
        await message.answer("🖼 لینک گیفت NFT موردنظر را ارسال کنید:")


@px.message(PX.nft_link, F.text)
async def px_nft_link(message: Message, state: FSMContext, bot: Bot) -> None:
    text = await typed(message, state, bot)
    if text is None:
        return
    await state.clear()
    uid = message.from_user.id
    await admins_send(bot, f"🖼 درخواست NFT از {uid}:\n{escape(text[:300])}",
                      ikb([[btn("✍️ اعلام قیمت",
                                callback_data=f"px:nft:{uid}",
                                style=STYLE_PRIMARY)]]))
    await message.answer("✅ ارسال شد. قیمت به‌زودی اعلام می‌شود.")


@px.callback_query(F.data.startswith("px:nft:"))
async def px_nft_price(call: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(call.from_user.id):
        return await call.answer("⛔")
    await state.set_state(PX.nft_reply)
    await state.update_data(target=int(call.data.split(":")[2]))
    await call.message.answer("در خط اول قیمت (عدد) و بعد توضیح را بنویسید:")
    await call.answer()


@px.message(PX.nft_reply, F.text)
async def px_nft_send(message: Message, state: FSMContext, bot: Bot) -> None:
    first, _, desc = message.text.strip().partition("\n")
    first = first.replace(",", "")
    if not first.isdigit() or int(first) <= 0:
        return await message.answer("⚠️ خط اول باید فقط قیمت باشد.")
    target = (await state.get_data())["target"]
    await state.clear()
    code = create_order(target, "custom", "گیفت NFT", 1, int(first), desc[:300])
    await bot.send_message(
        target, f"🖼 {escape(desc)}\n💰 قیمت: {fmt(int(first))} تومان",
        reply_markup=kb_invoice(code, get_user(target)["balance"], int(first)))
    await message.answer("✅ قیمت برای مشتری ارسال شد.")


# ---------- پیام ادمین و مشتری ----------
@px.callback_query(F.data.startswith("px:msg:"))
async def px_msg(call: CallbackQuery, state: FSMContext) -> None:
    target = call.data.split(":")[2]
    admin = is_admin(call.from_user.id)
    await state.set_state(PX.msg_text if admin else PX.reply_admin)
    await state.update_data(target=int(target))
    await call.message.answer(
        "متن پیام را بنویسید:" if target != "0"
        else "آیدی عددی مشتری و در خط بعد متن پیام را بنویسید:")
    await call.answer()


@px.message(PX.msg_text, F.text)
async def px_msg_send(message: Message, state: FSMContext, bot: Bot) -> None:
    target, text = (await state.get_data())["target"], message.text
    await state.clear()
    if not target:
        first, _, text = text.partition("\n")
        target = int(first) if first.strip().isdigit() else 0
    try:
        await bot.send_message(
            target, f"✉️ پیام پشتیبانی:\n{escape(text)}", reply_markup=ikb(
                [[btn("✍️ پاسخ", callback_data="px:msg:0",
                      style=STYLE_PRIMARY)]]))
        await message.answer("✅ ارسال شد.")
    except Exception:
        await message.answer("⚠️ ارسال نشد. آیدی و متن را بررسی کنید.")


@px.message(PX.reply_admin, F.text)
async def px_reply(message: Message, state: FSMContext, bot: Bot) -> None:
    text = await typed(message, state, bot)
    if text is None:
        return
    await state.clear()
    uid = message.from_user.id
    await admins_send(bot, f"✉️ پاسخ مشتری {uid}:\n{escape(text)}", ikb(
        [[btn("✍️ پاسخ", callback_data=f"px:msg:{uid}",
              style=STYLE_PRIMARY)]]))
    await message.answer("✅ ارسال شد.")


# ---------- پنل ادمین ----------
def back_row() -> list:
    return [btn("🔙 بازگشت", callback_data="admin:home", style=STYLE_DANGER)]


@px.callback_query(F.data.startswith("pxa:"))
async def px_admin(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not is_admin(call.from_user.id):
        return await call.answer("⛔", show_alert=True)
    parts = call.data.split(":")
    act, arg = parts[1], parts[2] if len(parts) > 2 else ""
    msg = call.message
    if act == "cats":
        rows = [[btn(f"{'🔒' if c['locked'] else '🔓'} {c['name']}",
                     callback_data=f"pxa:cat:{c['id']}",
                     style=STYLE_PRIMARY)] for c in pcats()]
        rows.append([btn("➕ دسته جدید", callback_data="pxa:new",
                         style=STYLE_SUCCESS)])
        await msg.answer("📂 دسته‌ها (محصول را از «محصولات» اضافه کنید):",
                         reply_markup=ikb(rows + [back_row()]))
    elif act == "new":
        await state.set_state(PX.cat_name)
        await state.update_data(cid=0)
        await msg.answer("نام دسته را بفرستید:")
    elif act == "cat":
        items = [("📝 متن", "text"), ("📢 چنل", "channel"),
                 ("🎟 استیکر", "sticker"), ("✏️ نام", "name"),
                 ("🔒 قفل/باز", "lock"), ("🗑 حذف", "del")]
        await msg.answer("تنظیمات دسته:", reply_markup=ikb(
            [[btn("➕ افزودن محصول به این دسته",
                  callback_data=f"prod:addin:c{arg}", style=STYLE_SUCCESS)]]
            + [[btn("🎨 متن و لینک دکمه‌ها (دیزاینی)",
                    callback_data=f"pxa:dlist:{arg}", style=STYLE_PRIMARY)]]
            + [[btn(t, callback_data=f"pxa:{a}:{arg}", style=STYLE_PRIMARY)]
             for t, a in items] + [back_row()]))
    elif act in ("text", "channel", "sticker", "name"):
        await state.set_state(getattr(PX, f"cat_{act}"))
        await state.update_data(cid=int(arg), new=False)
        await msg.answer("مقدار جدید را بفرستید (برای خالی‌کردن: ندارم):")
    elif act == "flow":
        name = (await state.get_data()).get("name")
        if not name or arg not in FLOWS:
            return await call.answer("دوباره «دسته جدید» را بزنید.")
        cid = run("INSERT INTO pcats(name,flow) VALUES(?,?)", name, arg)
        CATS[f"c{cid}"] = name
        await state.set_state(PX.cat_text)
        await state.update_data(cid=cid, new=True)
        await msg.answer("متن دسته را بفرستید (یا: ندارم):")
    elif act == "lock":
        run("UPDATE pcats SET locked=1-locked WHERE id=?", int(arg))
        await msg.answer("✅ انجام شد.")
    elif act == "del":
        run("DELETE FROM pcats WHERE id=?", int(arg))
        run("DELETE FROM products WHERE cat=?", f"c{arg}")
        CATS.pop(f"c{arg}", None)
        await msg.answer("🗑 دسته و محصولاتش حذف شد.")
    elif act == "dlist":
        rows = [[btn(p["name"], callback_data=f"pxa:dedit:{p['id']}",
                     style=STYLE_PRIMARY)]
                for p in all_products() if p["cat"] == f"c{arg}"]
        await msg.answer("کدام دکمه؟" if rows else "محصولی نیست.",
                         reply_markup=ikb(rows + [back_row()]))
    elif act == "dedit":
        await state.set_state(ShopFlow.info)
        await state.update_data(edit_id=int(arg))
        await msg.answer("متن جدید این دکمه را بفرستید:")
    elif act == "stickers":
        rows = [[btn(("✅ " if get_setting(f"sticker_{k}", "") else "") + label,
                     callback_data=f"pxa:stk:{k}", style=STYLE_PRIMARY)]
                for k, label in TOGGLES.items()]
        rows += [[btn(("✅ " if c["sticker"] else "") + c["name"],
                      callback_data=f"pxa:sticker:{c['id']}",
                      style=STYLE_SUCCESS)] for c in pcats()]
        await msg.answer("🎟 استیکر کدام بخش؟",
                         reply_markup=ikb(rows + [back_row()]))
    elif act == "stk":
        await state.set_state(PX.section_sticker)
        await state.update_data(section=arg)
        await msg.answer("خود استیکر را بفرستید (برای حذف: ندارم):")
    elif act in ("gate", "gatetoggle", "gatedel"):
        entries = gate_entries()
        if act == "gatetoggle":
            on = get_setting("gate_enabled", "0") == "1"
            set_setting("gate_enabled", "0" if on else "1")
        elif act == "gatedel" and int(arg) < len(entries):
            entries.pop(int(arg))
            set_setting("gate_channels",
                        ",".join(f"{t}|{u}" for t, u in entries))
        on = get_setting("gate_enabled", "0") == "1"
        rows = [[btn("✅ روشن" if on else "⛔ خاموش",
                     callback_data="pxa:gatetoggle",
                     style=STYLE_SUCCESS if on else STYLE_DANGER)]]
        rows += [[btn(f"🗑 {t}", callback_data=f"pxa:gatedel:{i}",
                      style=STYLE_DANGER)]
                 for i, (t, _) in enumerate(entries)]
        rows.append([btn("➕ افزودن کانال", callback_data="pxa:gateadd",
                         style=STYLE_PRIMARY)])
        await msg.answer("🔒 عضویت اجباری (ادمین‌ها معاف‌اند):",
                         reply_markup=ikb(rows + [back_row()]))
    elif act == "gateadd":
        await state.set_state(PX.gate_add)
        await msg.answer(
            "اول ربات را ادمین کانال کنید، بعد بفرستید:\n"
            "کانال عمومی: @channel\n"
            "کانال خصوصی: یک پست آن را فوروارد کنید\n"
            "گروه: داخل خود گروه بنویسید .عضویت اجباری")
    elif act == "box":
        rows = q("SELECT code,title FROM orders WHERE status IN "
                 "('checking','approved') ORDER BY id DESC LIMIT 30")
        await msg.answer("📥 سفارش‌های باز:" if rows else "سفارش بازی نیست.",
                         reply_markup=ikb(
                             [[btn(f"{r['code']} | {r['title']}",
                                   callback_data=f"pxa:order:{r['code']}",
                                   style=STYLE_PRIMARY)] for r in rows]
                             + [back_row()]))
    elif act == "order":
        order = get_order(arg)
        kb = kb_admin_order(order)
        rows = (kb.inline_keyboard if kb else []) + [[btn(
            "✉️ پیام به مشتری", callback_data=f"px:msg:{order['user_id']}",
            style=STYLE_PRIMARY)]]
        await msg.answer(admin_text(order), reply_markup=ikb(rows))
    elif act == "wallet":
        await state.set_state(PX.wallet)
        await msg.answer("یوزرنیم یا آیدی و مبلغ را بفرستید.\n"
                         "مثال: @ali 50000 (برای کسر: @ali -50000)")
    elif act == "rules":
        await state.set_state(PX.rules)
        await msg.answer("متن جدید قوانین را بفرستید:")
    elif act == "refs":
        rows = q("SELECT referrer_id r, COUNT(*) n FROM users WHERE "
                 "referrer_id IS NOT NULL GROUP BY referrer_id "
                 "ORDER BY n DESC LIMIT 30")
        await msg.answer("\n".join(f"{x['r']}: {x['n']} نفر" for x in rows)
                         or "رفرالی ثبت نشده.")
    elif act in ("raffle", "draw"):
        # شرکت‌کنندگان: خریداران تحویل‌شده بعد از آخرین قرعه‌کشی
        since = q("SELECT COALESCE(MAX(at),0) t FROM raffle_winners")[0]["t"]
        users = [r["user_id"] for r in q(
            "SELECT DISTINCT user_id FROM orders WHERE status='delivered' "
            "AND kind<>'topup' AND created_at>?", since)]
        if act == "draw" and users:
            winner = random.choice(users)
            run("INSERT INTO raffle_winners(user_id,at) VALUES(?,?)",
                winner, int(time.time()))
            await msg.answer(f"🏆 برنده: {winner}")
            try:
                await bot.send_message(winner,
                                       "🎉 شما برنده قرعه‌کشی شدید!")
            except Exception:
                pass
        else:
            old = q("SELECT user_id FROM raffle_winners "
                    "ORDER BY id DESC LIMIT 10")
            await msg.answer(
                f"🎰 شرکت‌کنندگان: {len(users)}\nبرندگان قبلی: "
                + ("، ".join(str(x["user_id"]) for x in old) or "—"),
                reply_markup=ikb([[btn(
                    "🎲 قرعه‌کشی کن", callback_data="pxa:draw",
                    style=STYLE_SUCCESS)], back_row()]))
    await call.answer()


@px.message(PX.cat_name, F.text)
@px.message(PX.cat_text, F.text)
@px.message(PX.cat_channel, F.text)
@px.message(PX.cat_sticker, F.text | F.sticker)
async def px_cat_value(message: Message, state: FSMContext, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return
    current = (await state.get_state()).split(":")[1]
    field = current[4:]
    data = await state.get_data()
    cid, new = data.get("cid"), data.get("new")
    value = (message.text or "").strip()
    if message.sticker:
        value = message.sticker.file_id
    elif value == "ندارم":
        value = ""
    elif field == "sticker":
        return await message.answer("خود استیکر را بفرستید (یا: ندارم).")
    if field == "name":
        if not value:
            return await message.answer("نام نمی‌تواند خالی باشد.")
        if not cid:
            await state.update_data(name=value[:40])
            return await message.answer("نوع فلو:", reply_markup=ikb(
                [[btn(t, callback_data=f"pxa:flow:{k}", style=STYLE_PRIMARY)]
                 for k, t in FLOWS.items()]))
        CATS[f"c{cid}"] = value[:40]
    if field == "channel" and value:
        try:
            await bot.get_chat(value)
        except Exception:
            return await message.answer(
                "⚠️ چنل پیدا نشد. ربات را ادمین کنید (یا: ندارم).")
    run(f"UPDATE pcats SET {field}=? WHERE id=?", value, cid)
    step = {"text": PX.cat_channel, "channel": PX.cat_sticker}.get(field)
    if new and step:
        await state.set_state(step)
        return await message.answer(
            "آیدی چنل سفارش‌ها (مثل -100...) یا: ندارم" if field == "text"
            else "استیکر بعد از سفارش را بفرستید یا: ندارم")
    await state.clear()
    await message.answer(
        "✅ ذخیره شد. محصول و قیمت را از «محصولات» اضافه کنید."
        if new else "✅ ذخیره شد.", reply_markup=kb_admin_home())


@px.message(PX.section_sticker, F.text | F.sticker)
async def px_section_sticker(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    if not message.sticker and (message.text or "").strip() != "ندارم":
        await state.clear()
        await message.answer("لغو شد.", reply_markup=kb_admin_home())
        return
    key = (await state.get_data())["section"]
    set_setting(f"sticker_{key}",
                message.sticker.file_id if message.sticker else "")
    await state.clear()
    await message.answer("✅ ذخیره شد.", reply_markup=kb_admin_home())


def gate_error(exc: Exception) -> str:
    reason = getattr(exc, "message", str(exc))
    return ("⚠️ اضافه نشد.\nدلیل تلگرام: " + escape(reason[:200])
            + "\n\nربات باید ادمین باشد (با دسترسی دعوت با لینک).")


async def add_gate(bot: Bot, target: str, url: str = "") -> str:
    chat = await bot.get_chat(target)
    me = await bot.get_me()
    member = await bot.get_chat_member(chat.id, me.id)
    if member.status not in ("administrator", "creator"):
        raise ValueError(f"وضعیت ربات در این چت: {member.status}")
    target = f"@{chat.username}" if chat.username else str(chat.id)
    if chat.username:
        url = f"https://t.me/{chat.username}"
    elif not url.startswith("https://"):
        url = chat.invite_link or (
            await bot.create_chat_invite_link(chat.id)).invite_link
    entries = [e for e in gate_entries() if e[0] != target] + [(target, url)]
    set_setting("gate_channels", ",".join(f"{t}|{u}" for t, u in entries))
    set_setting("gate_enabled", "1")
    return chat.title or target


@px.message(F.chat.type.in_({"group", "supergroup"}),
            F.text == "عضویت اجباری")
async def gate_from_group(message: Message, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return
    try:
        title = await add_gate(bot, str(message.chat.id))
    except Exception as exc:
        log.warning("gate from group failed: %s", exc)
        return await message.reply(gate_error(exc))
    await message.reply(f"✅ عضویت اجباری برای «{escape(title)}» روشن شد.")


@px.message(PX.gate_add)
async def px_gate_add(message: Message, state: FSMContext, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    again = ikb([[btn("🔒 عضویت اجباری", callback_data="pxa:gate",
                      style=STYLE_PRIMARY)]])
    origin = getattr(message, "forward_origin", None)
    chat = getattr(origin, "chat", None)
    if chat:  # پست فوروارد‌شده از کانال
        target, url = str(chat.id), ""
    else:
        text = (message.text or "").strip()
        target, url = parse_channel(text)
        if not text or "," in text or target.startswith("http"):
            return await message.answer(
                "⚠️ لینک دعوت خصوصی به تنهایی کافی نیست. آیدی @ یا -100... "
                "بفرستید، یا یک پست کانال را فوروارد کنید. برای گروه، داخل "
                "خود گروه بنویسید: .عضویت اجباری", reply_markup=again)
    try:
        await add_gate(bot, target, url)
    except Exception as exc:
        log.warning("gate add failed: %s", exc)
        return await message.answer(gate_error(exc), reply_markup=again)
    await message.answer("✅ اضافه و عضویت اجباری روشن شد.",
                         reply_markup=again)


@px.message(PX.wallet, F.text)
async def px_wallet(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    try:
        who, amount = message.text.split()
        amount = int(amount.replace(",", ""))
    except ValueError:
        return await message.answer("⚠️ فرمت: @ali 50000")
    rows = q("SELECT * FROM users WHERE username=? COLLATE NOCASE "
             "OR CAST(user_id AS TEXT)=?", who.lstrip("@"), who)
    if len(rows) != 1 or rows[0]["balance"] + amount < 0:
        return await message.answer("⚠️ کاربر پیدا نشد یا موجودی کافی نیست.")
    uid = rows[0]["user_id"]
    change_balance(uid, amount)
    await message.answer("✅ انجام شد.")
    try:
        await bot.send_message(
            uid, f"👛 کیف پول شما {'شارژ' if amount > 0 else 'کسر'} شد: "
                 f"{fmt(abs(amount))} تومان")
    except Exception:
        pass


@px.message(PX.rules, F.text)
async def px_rules(message: Message, state: FSMContext) -> None:
    await state.clear()
    set_setting("rules_text", message.text)
    await message.answer("✅ قوانین ذخیره شد.", reply_markup=kb_admin_home())


async def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is not set (see .env.example)")
    init_db()
    init_px()
    apply_gift_prices()
    bot = Bot(BOT_TOKEN, default=None)
    # aiogram 3.7+: set parse mode via DefaultBotProperties when available.
    try:
        from aiogram.client.default import DefaultBotProperties
        bot = Bot(BOT_TOKEN,
                  default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    except Exception:
        bot = Bot(BOT_TOKEN)
    dp = Dispatcher()
    async def block_off(handler, event, data):
        if item_key(event.data) in off_items():
            await event.answer("این محصول فعلاً غیرفعال است.",
                               show_alert=True)
            return None
        return await handler(event, data)

    dp.message.outer_middleware(group_guard)
    dp.callback_query.outer_middleware(group_guard)
    dp.message.outer_middleware(reset_guard)
    dp.callback_query.outer_middleware(reset_guard)
    dp.errors.register(on_error)
    dp.message.outer_middleware(gate_guard)
    dp.callback_query.outer_middleware(gate_guard)
    dp.callback_query.outer_middleware(block_off)
    dp.include_router(px)
    dp.include_router(router)
    # The original bot lists only /start as its command.
    try:
        from aiogram.types import BotCommand
        await bot.set_my_commands([BotCommand(command="start",
                                              description="شروع")])
    except Exception as exc:
        log.warning("set_my_commands failed: %s", exc)
    if not ADMIN_IDS:
        log.warning("ADMIN_IDS is empty: no admin and no notifications!")
    log.info("Starzone replica polling started (admins: %s)", ADMIN_IDS)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
