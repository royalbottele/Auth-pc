import os
import random
import string
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional, List

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes
)
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import uvicorn
from database import db

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER_IDS_RAW = os.environ.get("OWNER_IDS", "")
OWNER_IDS = [int(x.strip()) for x in OWNER_IDS_RAW.split(",") if x.strip()]

KEY_COSTS = {1: 2, 7: 5, 31: 8, 0: 20}

# ── Custom Emoji helpers ────────────────────────────────────────────────────
def ce(emoji_id: str, fallback: str) -> str:
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'

CE_ADMIN    = ce("5904630315946611415", "👤")
CE_RESELLER = ce("6032594876506312598", "👥")
CE_KEYS     = ce("6005570495603282482", "🔑")
CE_ACTIVE   = ce("5774022692642492953", "✅")
CE_BANNED   = ce("5774077015388852135", "🚫")
CE_EXPIRED  = ce("5775896410780079073", "⏰")
CE_STATS    = ce("6032924188828767321", "📊")
CE_ADD      = ce("5397976749436842796", "➕")
CE_LABEL    = ce("5886285355279193209", "🏷")
CE_KEYVAL   = ce("5843918217323484232", "🔑")
CE_ORDER    = ce("5956561916573782596", "🧾")
CE_PRODUCT  = ce("6037373985400819577", "📦")
CE_PLAN     = ce("5775896410780079073", "⏰")
CE_QTY      = ce("5884479287171485878", "1️⃣")
CE_PRICE    = ce("5904462880941545555", "💵")
CE_KEYLINE  = ce("6005570495603282482", "🔑")
CE_RESET    = ce("5850346984501680054", "🔄")
CE_BANKEY   = ce("5938215362473496448", "🚫")
CE_GEN      = ce("6005570495603282482", "🔑")
CE_CHECK    = ce("6037622221625626773", "🔍")
CE_BAL_ADD  = ce("5904462880941545555", "💰")
CE_BAN_ST   = ce("5776227595708273495", "🚫")
CE_SETTINGS = ce("5974226257912999538", "⚙️")

PLAN_PRICES = {1: "$2 USD", 7: "$5 USD", 31: "$8 USD", 0: "$20 USD"}

# Products
PRODUCTS = {
    "union":    "Union Regedit",
    "cb12":     "CB12",
    "internal": "INTERNAL +",
}

# ── Conversation states ─────────────────────────────────────────────────────
ADMIN_ADD_RESELLER       = 10
ADMIN_SELECT_ADD_BAL     = 11
ADMIN_ENTER_ADD_BAL      = 12
ADMIN_SELECT_REM_BAL     = 13
ADMIN_ENTER_REM_BAL      = 14
ADMIN_REMOVE_RESELLER    = 15
ADMIN_ADD_ADMIN          = 16
ADMIN_REMOVE_ADMIN       = 17
ADMIN_CREATE_KEY_DUR     = 18
ADMIN_CREATE_KEY_LABEL   = 19

RESELLER_GEN_DURATION    = 20
RESELLER_BAN_KEY         = 21
RESELLER_RESET_KEY       = 22
RESELLER_CHECK_KEY       = 23
ADMIN_RESET_HWID         = 24
ADMIN_BAN_KEY            = 25

# New states
ADMIN_CREATE_KEY_CQTY    = 26   # custom qty input (admin)
RESELLER_GEN_CQTY        = 27   # custom qty input (reseller)
ADMIN_SET_PREFIX         = 28   # key prefix text input
ADMIN_SETTINGS_MENU      = 29   # settings panel state (keeps buttons active)
ADMIN_ADD_FILE_LINK      = 30   # file link text input

# ── FastAPI auth endpoint ───────────────────────────────────────────────────
api = FastAPI(title="KeyBot Auth API")
api.add_middleware(CORSMiddleware, allow_origins=["<b>"], allow_methods=["</b>"], allow_headers=["*"])


class AuthRequest(BaseModel):
    key: str
    hwid: str


class AuthResponse(BaseModel):
    success: bool
    message: str
    username: Optional[str] = None
    expires_at: Optional[str] = None


@api.post("/auth", response_model=AuthResponse)
async def authenticate(req: AuthRequest):
    key = db.get_key(req.key)
    if not key:
        return AuthResponse(success=False, message="Invalid key.")
    if key.banned:
        return AuthResponse(success=False, message="This key has been banned.")
    if key.expires_at and datetime.utcnow() > key.expires_at:
        return AuthResponse(success=False, message="Key has expired.")
    if key.hwid and key.hwid != req.hwid:
        return AuthResponse(success=False, message="Key is already linked to another device.")
    if not key.hwid:
        db.bind_hwid(req.key, req.hwid)
    expires_str = key.expires_at.strftime("%Y-%m-%d %H:%M:%S UTC") if key.expires_at else "Never"
    return AuthResponse(
        success=True,
        message="Authenticated successfully.",
        username=key.label or key.key_value[:8],
        expires_at=expires_str,
    )


@api.get("/healthz")
async def health():
    return {"status": "ok"}


# ── Helpers ─────────────────────────────────────────────────────────────────
def is_admin(user_id: int) -> bool:
    return user_id in OWNER_IDS or db.is_db_admin(user_id)


def generate_key() -> str:
    """Generate a key using the custom prefix (if set) + random suffix."""
    prefix = (db.get_setting("key_prefix") or "").upper().strip()
    suffix_len = max(6, 16 - len(prefix))
    suffix = "".join(random.choices(string.ascii_uppercase + string.digits, k=suffix_len))
    return prefix + suffix


def key_status_emoji(key) -> str:
    if key.banned:
        return "🚫"
    if key.expires_at and datetime.utcnow() > key.expires_at:
        return "⏰"
    return "✅"


def back_btn(cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Back", callback_data=cb)]])


async def safe_edit(query, text: str, reply_markup=None, parse_mode="HTML"):
    """Edit a message; fall back to reply_text if the message is a document or can't be edited."""
    try:
        await query.edit_message_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
    except Exception:
        try:
            await query.message.reply_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
        except Exception:
            pass


def get_creator_name(telegram_id: Optional[int]) -> str:
    if not telegram_id:
        return "admin"
    r = db.get_reseller(telegram_id)
    if r and r.username:
        return f"@{r.username}"
    a = db.get_admin(telegram_id)
    if a and a.username:
        return f"@{a.username}"
    return str(telegram_id)


async def notify_admins(bot, message: str):
    all_admins = list(OWNER_IDS) + [a.telegram_id for a in db.list_admins() if a.telegram_id not in OWNER_IDS]
    for admin_id in all_admins:
        try:
            await bot.send_message(chat_id=admin_id, text=message, parse_mode="HTML")
        except Exception:
            pass


async def notify_admins_key(bot, message: str, reply_markup=None):
    all_admins = list(OWNER_IDS) + [a.telegram_id for a in db.list_admins() if a.telegram_id not in OWNER_IDS]
    for admin_id in all_admins:
        try:
            await bot.send_message(chat_id=admin_id, text=message, parse_mode="HTML", reply_markup=reply_markup)
        except Exception:
            pass


def product_keyboard(prefix: str, back_cb: str) -> InlineKeyboardMarkup:
    """Product selection keyboard for create key flows."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("INTERNAL +",      callback_data=f"{prefix}_prod_internal"),
         InlineKeyboardButton("Union Regedit",   callback_data=f"{prefix}_prod_union")],
        [InlineKeyboardButton("CB12",            callback_data=f"{prefix}_prod_cb12")],
        [InlineKeyboardButton("Back",            callback_data=back_cb)],
    ])


def duration_keyboard(prefix: str, back_cb: str) -> InlineKeyboardMarkup:
    """Duration selection keyboard."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("1 Day",      callback_data=f"{prefix}_dur_1"),
         InlineKeyboardButton("7 Days",     callback_data=f"{prefix}_dur_7")],
        [InlineKeyboardButton("31 Days",    callback_data=f"{prefix}_dur_31"),
         InlineKeyboardButton("Lifetime",   callback_data=f"{prefix}_dur_0")],
        [InlineKeyboardButton("Back",       callback_data=back_cb)],
    ])


def qty_keyboard(prefix: str, back_cb: str) -> InlineKeyboardMarkup:
    """Quantity selection keyboard."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("5 Keys",    callback_data=f"{prefix}_qty_5"),
         InlineKeyboardButton("10 Keys",   callback_data=f"{prefix}_qty_10")],
        [InlineKeyboardButton("20 Keys",   callback_data=f"{prefix}_qty_20"),
         InlineKeyboardButton("Custom",    callback_data=f"{prefix}_qty_custom")],
        [InlineKeyboardButton("Back",      callback_data=back_cb)],
    ])


# ── Settings helper ─────────────────────────────────────────────────────────
async def _show_settings(query, note: str = ""):
    current = db.get_setting("key_prefix") or "(none)"
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("Set Key Prefix", callback_data="admin_set_prefix")],
        [InlineKeyboardButton("Clear Prefix",   callback_data="admin_clear_prefix")],
        [InlineKeyboardButton("Back",           callback_data="admin_panel")],
    ])
    text = (
        "⚙️ <b>Settings</b>\n\n"
        f"<b>Key Prefix:</b> <code>{current}</code>\n\n"
        "The prefix is added at the start of every generated key.\n"
        "Example: prefix <code>BLYAT</code> → key <code>BLYATH67KLO4</code>"
        + (f"\n\n<i>{note}</i>" if note else "")
    )
    await safe_edit(query, text, reply_markup=keyboard, parse_mode="HTML")
    return


# ── Panels ──────────────────────────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    username = user.username or user.first_name or str(user_id)

    if is_admin(user_id):
        db.update_admin_username(user_id, username)
        await show_admin_panel(update, context)
        context.user_data.pop("state", None); return

    reseller = db.get_reseller(user_id)
    if reseller:
        db.update_reseller_username(user_id, username)
        await show_reseller_panel(update, context, reseller)
        context.user_data.pop("state", None); return

    await update.message.reply_text(
        "❌ <b>Access Denied</b>\n\nYou are not registered.\nContact the admin to get access.",
        parse_mode="HTML"
    )
    context.user_data.pop("state", None); return


async def show_admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE, note: str = None):
    stats = db.get_stats()
    prefix = db.get_setting("key_prefix") or ""
    prefix_line = f"\n{CE_SETTINGS} Key Prefix: <code>{prefix}</code>" if prefix else ""
    msg = (
        f"{CE_ADMIN} <b>Admin Panel</b>\n\n"
        f"{CE_ADMIN} Admins: <code>{stats['admins']}</code>\n"
        f"{CE_RESELLER} Resellers: <code>{stats['resellers']}</code>\n"
        f"{CE_KEYS} Total Keys: <code>{stats['total']}</code>\n"
        f"{CE_ACTIVE} Active: <code>{stats['active']}</code>  "
        f"{CE_BANNED} Banned: <code>{stats['banned']}</code>  "
        f"{CE_EXPIRED} Expired: <code>{stats['expired']}</code>"
        f"{prefix_line}"
        + (f"\n<i>{note}</i>\n" if note else "")
        + "\n\nChoose an action:"
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("Create Key",       callback_data="admin_create_key"),
         InlineKeyboardButton("All Keys",         callback_data="admin_all_keys")],
        [InlineKeyboardButton("Reset HWID",       callback_data="admin_reset_hwid"),
         InlineKeyboardButton("Ban Key",          callback_data="admin_ban_key")],
        [InlineKeyboardButton("Add Reseller",     callback_data="admin_add_reseller"),
         InlineKeyboardButton("Remove Reseller",  callback_data="admin_remove_reseller")],
        [InlineKeyboardButton("Add Balance",      callback_data="admin_add_bal"),
         InlineKeyboardButton("Remove Balance",   callback_data="admin_rem_bal")],
        [InlineKeyboardButton("View Resellers",   callback_data="admin_view_resellers"),
         InlineKeyboardButton("Stats",            callback_data="admin_stats")],
        [InlineKeyboardButton("Add Admin",        callback_data="admin_add_admin"),
         InlineKeyboardButton("Remove Admin",     callback_data="admin_remove_admin")],
        [InlineKeyboardButton("View Admins",  callback_data="admin_view_admins"),
         InlineKeyboardButton("Settings",     callback_data="admin_settings")],
        [InlineKeyboardButton("Add Files",    callback_data="admin_add_files")],
        [InlineKeyboardButton("🚫 Ban All Keys",   callback_data="admin_ban_all"),
         InlineKeyboardButton("🗑 Clear All Keys",  callback_data="admin_clear_all_keys")],
    ])
    if update.callback_query:
        await safe_edit(update.callback_query, msg, reply_markup=keyboard, parse_mode="HTML")
    else:
        await update.message.reply_text(msg, reply_markup=keyboard, parse_mode="HTML")


async def show_reseller_panel(update: Update, context: ContextTypes.DEFAULT_TYPE, reseller=None):
    user_id = update.effective_user.id
    if reseller is None:
        reseller = db.get_reseller(user_id)
    msg = (
        f"{CE_RESELLER} <b>Reseller Panel</b>\n\n"
        f"{CE_KEYS} Balance: <code>{reseller.balance:.0f} credits</code>\n\n"
        f"{CE_STATS} <b>Key Prices (per key):</b>\n"
        f"{CE_PLAN} 1 day → <code>2 cr</code>  |  7 days → <code>5 cr</code>\n"
        f"{CE_PLAN} 31 days → <code>8 cr</code>  |  Lifetime → <code>20 cr</code>\n\n"
        f"{CE_GEN} Generate Key  |  {CE_CHECK} Check Key\n"
        f"{CE_BANKEY} Ban Key  |  {CE_RESET} Reset HWID\n\n"
        f"{CE_ADD} Choose an action:"
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("Generate Key",  callback_data="res_gen"),
         InlineKeyboardButton("Ban Key",       callback_data="res_ban")],
        [InlineKeyboardButton("Reset HWID",    callback_data="res_reset"),
         InlineKeyboardButton("Check Key",     callback_data="res_check")],
        [InlineKeyboardButton("View My Keys",  callback_data="res_view")],
        [InlineKeyboardButton("Download",  callback_data="download_menu"),
         InlineKeyboardButton("Settings", callback_data="res_settings")],
    ])
    if update.callback_query:
        await safe_edit(update.callback_query, msg, reply_markup=keyboard, parse_mode="HTML")
    else:
        await update.message.reply_text(msg, reply_markup=keyboard, parse_mode="HTML")


# ── Main button handler ──────────────────────────────────────────────────────
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data

    # ── Panel navigation ──────────────────────────────────────────────────
    if data == "admin_panel":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await show_admin_panel(update, context)
        context.user_data.pop("state", None); return

    if data == "reseller_panel":
        reseller = db.get_reseller(user_id)
        if is_admin(user_id):
            await show_admin_panel(update, context)
        elif reseller:
            await show_reseller_panel(update, context, reseller)
        else:
            await safe_edit(query, "❌ Not authorized.")
        context.user_data.pop("state", None); return

    # ── Settings ──────────────────────────────────────────────────────────
    if data == "admin_settings":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        return await _show_settings(query)

    if data == "admin_set_prefix":
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f"{CE_SETTINGS} <b>Set Key Prefix</b>\n\n"
            f"Send the prefix you want to use.\n"
            f"Example: <code>BLYAT</code> → keys like <code>BLYATH67KLO4</code>\n\n"
            f"Send <code>-</code> to clear the prefix.",
            parse_mode="HTML"
        )
        context.user_data["state"] = "set_prefix"; return

    if data == "admin_clear_prefix":
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        db.set_setting("key_prefix", "")
        return await _show_settings(query, note="✅ Prefix cleared.")

    # ── Admin: Add Files ──────────────────────────────────────────────────
    if data == "admin_add_files":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("Union Regedit", callback_data="addfile_union"),
             InlineKeyboardButton("CB12",          callback_data="addfile_cb12")],
            [InlineKeyboardButton("Back",             callback_data="admin_panel")],
        ])
        await safe_edit(query, 
            "📁 <b>Add Files — Select Product</b>\n\nWhich product do you want to add a file for?",
            reply_markup=keyboard, parse_mode="HTML"
        )
        context.user_data["state"] = "add_file_link"; return

    if data in ("addfile_union", "addfile_cb12"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        prod_key = data.replace("addfile_", "")
        context.user_data["addfile_product"] = prod_key
        prod_name = PRODUCTS[prod_key]
        exe_url  = db.get_setting(f"file_{prod_key}_exe") or "—"
        apk_url  = db.get_setting(f"file_{prod_key}_apk") or "—"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("EXE File",  callback_data=f"addfile_{prod_key}_exe"),
             InlineKeyboardButton("APK File",  callback_data=f"addfile_{prod_key}_apk")],
            [InlineKeyboardButton("Back",         callback_data="admin_add_files")],
        ])
        await safe_edit(query, 
            f"📁 <b>Add Files — {prod_name}</b>\n\n"
            f"Current EXE: <code>{exe_url}</code>\n"
            f"Current APK: <code>{apk_url}</code>\n\n"
            f"Select which file type to update:",
            reply_markup=keyboard, parse_mode="HTML"
        )
        context.user_data["state"] = "add_file_link"; return

    if data in ("addfile_union_exe", "addfile_union_apk", "addfile_cb12_exe", "addfile_cb12_apk"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        parts = data.replace("addfile_", "").split("_")
        prod_key, platform = parts[0], parts[1]
        context.user_data["addfile_product"] = prod_key
        context.user_data["addfile_platform"] = platform
        prod_name = PRODUCTS[prod_key]
        await safe_edit(query, 
            f"📁 <b>{prod_name} — {platform.upper()} File</b>\n\n"
            f"Send the <b>direct download link</b> for the {platform.upper()} file:\n"
            f"<i>(Must start with http:// or https://)</i>",
            parse_mode="HTML"
        )
        context.user_data["state"] = "add_file_link"; return

    # ── Download menu (resellers + admins) ────────────────────────────────
    if data == "download_menu":
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("INTERNAL +",    callback_data="dl_internal"),
             InlineKeyboardButton("Union Regedit", callback_data="dl_union")],
            [InlineKeyboardButton("CB12",          callback_data="dl_cb12")],
            [InlineKeyboardButton("Back",             callback_data="reseller_panel" if not is_admin(user_id) else "admin_panel")],
        ])
        await safe_edit(query, 
            "📥 <b>Download</b>\n\nSelect a product to download:",
            reply_markup=keyboard, parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data == "dl_internal":
        await safe_edit(query, 
            "⚠️ <b>INTERNAL + — Patched</b>\n\n"
            "This product is currently <b>patched</b>.\n"
            "Please wait for a new update.",
            reply_markup=back_btn("download_menu"), parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data in ("dl_union", "dl_cb12"):
        prod_key  = data.replace("dl_", "")
        prod_name = PRODUCTS[prod_key]
        exe_url   = db.get_setting(f"file_{prod_key}_exe")
        apk_url   = db.get_setting(f"file_{prod_key}_apk")
        if not exe_url and not apk_url:
            await safe_edit(query, 
                f"📦 <b>{prod_name}</b>\n\n❌ No files uploaded yet. Contact admin.",
                reply_markup=back_btn("download_menu"), parse_mode="HTML"
            )
            context.user_data.pop("state", None); return
        buttons = []
        if exe_url:
            buttons.append([InlineKeyboardButton("Download EXE", callback_data=f"dl_{prod_key}_exe")])
        if apk_url:
            buttons.append([InlineKeyboardButton("Download APK", callback_data=f"dl_{prod_key}_apk")])
        buttons.append([InlineKeyboardButton("Back", callback_data="download_menu")])
        await safe_edit(query, 
            f"📦 <b>{prod_name}</b>\n\nChoose your platform:",
            reply_markup=InlineKeyboardMarkup(buttons), parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data in ("dl_union_exe", "dl_union_apk", "dl_cb12_exe", "dl_cb12_apk"):
        parts     = data.replace("dl_", "").split("_")
        prod_key  = parts[0]
        platform  = parts[1]
        prod_name = PRODUCTS[prod_key]
        url = db.get_setting(f"file_{prod_key}_{platform}")
        if not url:
            await safe_edit(query, 
                f"❌ No {platform.upper()} file available for {prod_name}.",
                reply_markup=back_btn("download_menu"), parse_mode="HTML"
            )
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f"📥 <b>{prod_name} — {platform.upper()}</b>\n\n"
            f"🔗 <a href=\"{url}\">Click here to download</a>\n\n"
            f"<code>{url}</code>",
            reply_markup=back_btn("download_menu"),
            parse_mode="HTML",
            disable_web_page_preview=False
        )
        context.user_data.pop("state", None); return

    # ── Admin: Create Key ─────────────────────────────────────────────────
    if data == "admin_create_key":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f'{CE_PRODUCT} <b>Create Key — Select Product</b>\n\n'
            f'Choose which product this key is for:',
            reply_markup=product_keyboard("akey", "admin_panel"),
            parse_mode="HTML"
        )
        return

    if data == "akey_prod_internal":
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f'⚠️ <b>INTERNAL + — Patched</b>\n\n'
            f'This product is currently <b>patched</b>.\n'
            f'Please wait for a new update.',
            reply_markup=back_btn("admin_panel"),
            parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data in ("akey_prod_union", "akey_prod_cb12"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        prod_key = data.replace("akey_prod_", "")
        context.user_data["akey_product"] = prod_key
        prod_name = PRODUCTS[prod_key]
        await safe_edit(query, 
            f'{CE_PLAN} <b>Create Key — {prod_name}</b>\n\nSelect duration (no credit cost for admin):',
            reply_markup=duration_keyboard("akey", "admin_create_key"),
            parse_mode="HTML"
        )
        return

    if data.startswith("akey_dur_"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        days = int(data.replace("akey_dur_", ""))
        context.user_data["akey_days"] = days
        dur_text = f"{days} day(s)" if days > 0 else "Lifetime"
        prod_key = context.user_data.get("akey_product", "union")
        prod_name = PRODUCTS.get(prod_key, "Union Regedit")
        await safe_edit(query, 
            f'{CE_QTY} <b>Create Key — {prod_name} ({dur_text})</b>\n\nHow many keys?',
            reply_markup=qty_keyboard("akey", "admin_create_key"),
            parse_mode="HTML"
        )
        return

    if data.startswith("akey_qty_"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        qty_str = data.replace("akey_qty_", "")
        if qty_str == "custom":
            await safe_edit(query, 
                f'{CE_QTY} <b>Custom Quantity</b>\n\nEnter how many keys to generate (1–100):',
                parse_mode="HTML"
            )
            context.user_data["state"] = "create_key_cqty"; return
        qty = int(qty_str)
        context.user_data["akey_qty"] = qty
        days = context.user_data.get("akey_days", 0)
        dur_text = f"{days} day(s)" if days > 0 else "Lifetime"
        prod_name = PRODUCTS.get(context.user_data.get("akey_product", "union"), "Union Regedit")
        await safe_edit(query, 
            f'{CE_LABEL} <b>Key Label (optional)</b>\n\n'
            f'Product: {prod_name} | Duration: {dur_text} | Qty: {qty}\n\n'
            f'Send a label for these keys, or <code>-</code> to skip:',
            parse_mode="HTML"
        )
        context.user_data["state"] = "create_key_label"; return

    # ── Admin: Reseller management ────────────────────────────────────────
    if data == "admin_add_reseller":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            "➕ <b>Add Reseller</b>\n\nSend the Telegram user ID of the new reseller:\n_(They can get it from @userinfobot)_",
            parse_mode="HTML"
        )
        context.user_data["state"] = "add_reseller"; return

    if data == "admin_remove_reseller":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        resellers = db.list_resellers()
        if not resellers:
            await safe_edit(query, "❌ No resellers found.", reply_markup=back_btn("admin_panel"))
            context.user_data.pop("state", None); return
        buttons = [[InlineKeyboardButton(
            f"🗑 {r.username or r.telegram_id} ({r.balance:.0f} cr)",
            callback_data=f"do_rem_reseller_{r.telegram_id}"
        )] for r in resellers]
        buttons.append([InlineKeyboardButton("Back", callback_data="admin_panel")])
        await safe_edit(query, 
            "🗑 <b>Remove Reseller</b> — select one:",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="HTML"
        )
        return

    if data.startswith("do_rem_reseller_"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        tid = int(data.replace("do_rem_reseller_", ""))
        r = db.get_reseller(tid)
        db.remove_reseller(tid)
        label = r.username or str(tid) if r else str(tid)
        await safe_edit(query, 
            f"✅ Reseller <code>{label}</code> removed.",
            reply_markup=back_btn("admin_panel"),
            parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data == "admin_add_bal":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        resellers = db.list_resellers()
        if not resellers:
            await safe_edit(query, "❌ No resellers found.", reply_markup=back_btn("admin_panel"))
            context.user_data.pop("state", None); return
        buttons = [[InlineKeyboardButton(
            f"{r.username or r.telegram_id} — {r.balance:.0f} cr",
            callback_data=f"sel_add_bal_{r.telegram_id}"
        )] for r in resellers]
        buttons.append([InlineKeyboardButton("Back", callback_data="admin_panel")])
        await safe_edit(query, 
            "💰 <b>Add Balance</b> — select reseller:",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="HTML"
        )
        return

    if data.startswith("sel_add_bal_"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        tid = int(data.replace("sel_add_bal_", ""))
        context.user_data["bal_target"] = tid
        r = db.get_reseller(tid)
        await safe_edit(query, 
            f"💰 <b>Add Balance to {r.username or tid}</b>\n"
            f"Current: <code>{r.balance:.0f} credits</code>\n\nSend amount to add:",
            parse_mode="HTML"
        )
        context.user_data["state"] = "enter_add_bal"; return

    if data == "admin_rem_bal":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        resellers = db.list_resellers()
        if not resellers:
            await safe_edit(query, "❌ No resellers found.", reply_markup=back_btn("admin_panel"))
            context.user_data.pop("state", None); return
        buttons = [[InlineKeyboardButton(
            f"{r.username or r.telegram_id} — {r.balance:.0f} cr",
            callback_data=f"sel_rem_bal_{r.telegram_id}"
        )] for r in resellers]
        buttons.append([InlineKeyboardButton("Back", callback_data="admin_panel")])
        await safe_edit(query, 
            "💸 <b>Remove Balance</b> — select reseller:",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="HTML"
        )
        return

    if data.startswith("sel_rem_bal_"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        tid = int(data.replace("sel_rem_bal_", ""))
        context.user_data["bal_target"] = tid
        r = db.get_reseller(tid)
        await safe_edit(query, 
            f"💸 <b>Remove Balance from {r.username or tid}</b>\n"
            f"Current: <code>{r.balance:.0f} credits</code>\n\nSend amount to remove:",
            parse_mode="HTML"
        )
        context.user_data["state"] = "enter_rem_bal"; return

    if data == "admin_view_resellers":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        resellers = db.list_resellers()
        if not resellers:
            text = f"{CE_RESELLER} No resellers yet."
        else:
            lines = [f"{CE_RESELLER} <b>Resellers</b>\n"]
            for r in resellers:
                label = f"@{r.username}" if r.username else str(r.telegram_id)
                lines.append(f"• {label}\n  ID: <code>{r.telegram_id}</code> | Balance: <code>{r.balance:.0f} cr</code>")
            text = "\n".join(lines)
        await safe_edit(query, text, reply_markup=back_btn("admin_panel"), parse_mode="HTML")
        context.user_data.pop("state", None); return

    if data == "admin_all_keys":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        keys = db.list_all_keys(limit=20)
        if not keys:
            text = f"{CE_KEYS} No keys found."
        else:
            lines = [f"{CE_STATS} <b>All Keys (last 20)</b>\n"]
            for k in keys:
                if k.banned:
                    icon = CE_BAN_ST
                    ban_label = " — <b>BANNED</b>"
                elif k.expires_at and datetime.utcnow() > k.expires_at:
                    icon = CE_EXPIRED
                    ban_label = ""
                else:
                    icon = CE_ACTIVE
                    ban_label = ""
                exp = k.expires_at.strftime("%Y-%m-%d") if k.expires_at else "∞"
                creator = get_creator_name(k.created_by)
                lines.append(f"{icon} {CE_KEYVAL} <code>{k.key_value}</code> {CE_EXPIRED} Exp:{exp} by {creator}{ban_label}")
            text = "\n".join(lines)
        await safe_edit(query, text, reply_markup=back_btn("admin_panel"), parse_mode="HTML")
        context.user_data.pop("state", None); return

    if data == "admin_stats":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        stats = db.get_stats()
        text = (
            f"{CE_STATS} <b>Statistics</b>\n\n"
            f"{CE_ADMIN} Admins: <code>{stats['admins']}</code>\n"
            f"{CE_RESELLER} Resellers: <code>{stats['resellers']}</code>\n"
            f"{CE_KEYS} Total Keys: <code>{stats['total']}</code>\n"
            f"{CE_ACTIVE} Active: <code>{stats['active']}</code>\n"
            f"{CE_BANNED} Banned: <code>{stats['banned']}</code>\n"
            f"{CE_EXPIRED} Expired: <code>{stats['expired']}</code>\n"
        )
        await safe_edit(query, text, reply_markup=back_btn("admin_panel"), parse_mode="HTML")
        context.user_data.pop("state", None); return

    if data == "admin_add_admin":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            "👤 <b>Add Admin</b>\n\nSend the Telegram user ID of the new admin:\n_(They can get it from @userinfobot)_",
            parse_mode="HTML"
        )
        context.user_data["state"] = "add_admin"; return

    if data == "admin_remove_admin":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        admins = db.list_admins()
        removable = [a for a in admins if a.telegram_id not in OWNER_IDS]
        if not removable:
            await safe_edit(query, 
                "❌ No removable admins.\n_(Owner IDs from env cannot be removed here)_",
                reply_markup=back_btn("admin_panel"),
                parse_mode="HTML"
            )
            context.user_data.pop("state", None); return
        buttons = [[InlineKeyboardButton(
            f"❌ {a.username or a.telegram_id}",
            callback_data=f"do_rem_admin_{a.telegram_id}"
        )] for a in removable]
        buttons.append([InlineKeyboardButton("Back", callback_data="admin_panel")])
        await safe_edit(query, 
            "❌ <b>Remove Admin</b> — select one:",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="HTML"
        )
        return

    if data.startswith("do_rem_admin_"):
        if not is_admin(user_id):
            context.user_data.pop("state", None); return
        tid = int(data.replace("do_rem_admin_", ""))
        if tid in OWNER_IDS:
            await safe_edit(query, "❌ Cannot remove owner admins.", reply_markup=back_btn("admin_panel"))
            context.user_data.pop("state", None); return
        a = db.get_admin(tid)
        db.remove_admin(tid)
        label = a.username or str(tid) if a else str(tid)
        await safe_edit(query, 
            f"✅ Admin <code>{label}</code> removed.",
            reply_markup=back_btn("admin_panel"),
            parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data == "admin_view_admins":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        admins = db.list_admins()
        owner_lines = [f"• <code>{oid}</code> (owner)" for oid in OWNER_IDS]
        db_lines = []
        for a in admins:
            if a.telegram_id not in OWNER_IDS:
                label = f"@{a.username}" if a.username else str(a.telegram_id)
                db_lines.append(f"• {label} | <code>{a.telegram_id}</code>")
        all_lines = owner_lines + db_lines
        text = "👤 <b>Admins</b>\n\n" + ("\n".join(all_lines) if all_lines else "None")
        await safe_edit(query, text, reply_markup=back_btn("admin_panel"), parse_mode="HTML")
        context.user_data.pop("state", None); return

    if data == "admin_reset_hwid":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f'{CE_RESET} <b>Admin — Reset HWID</b>\n\n'
            f'Send the key to unlink from its device:\n'
            f'<i>(Works on any key)</i>',
            parse_mode="HTML"
        )
        context.user_data["state"] = "admin_reset_hwid"; return

    if data == "admin_ban_key":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f'{CE_BANKEY} <b>Admin — Ban Key</b>\n\n'
            f'Send the key to ban:\n'
            f'<i>(Works on any key)</i>',
            parse_mode="HTML"
        )
        context.user_data["state"] = "admin_ban_key"; return

    # ── Admin: Ban All Keys ───────────────────────────────────────────────
    if data == "admin_ban_all":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        stats = db.get_stats()
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Yes, Ban ALL", callback_data="admin_ban_all_confirm"),
             InlineKeyboardButton("❌ Cancel",        callback_data="admin_panel")],
        ])
        await safe_edit(query,
            f"🚫 <b>Ban All Keys — Confirm?</b>\n\n"
            f"This will ban <b>all {stats['active']} active keys</b> instantly.\n"
            f"Banned keys cannot authenticate until unbanned.\n\n"
            f"Are you sure?",
            reply_markup=keyboard, parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data == "admin_ban_all_confirm":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        count = db.ban_all_keys()
        await safe_edit(query,
            f"🚫 <b>All Keys Banned</b>\n\n"
            f"<code>{count}</code> key(s) have been banned.",
            reply_markup=back_btn("admin_panel"), parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    # ── Admin: Clear All Keys ─────────────────────────────────────────────
    if data == "admin_clear_all_keys":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        stats = db.get_stats()
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Yes, Delete ALL", callback_data="admin_clear_all_keys_confirm"),
             InlineKeyboardButton("❌ Cancel",           callback_data="admin_panel")],
        ])
        await safe_edit(query,
            f"🗑 <b>Clear All Keys — Confirm?</b>\n\n"
            f"This will <b>permanently delete all {stats['total']} keys</b> from the database.\n"
            f"⚠️ This cannot be undone!\n\n"
            f"Are you sure?",
            reply_markup=keyboard, parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data == "admin_clear_all_keys_confirm":
        if not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        count = db.delete_all_keys()
        await safe_edit(query,
            f"🗑 <b>All Keys Deleted</b>\n\n"
            f"<code>{count}</code> key(s) permanently removed from the database.",
            reply_markup=back_btn("admin_panel"), parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data.startswith("quick_reset_"):
        if not is_admin(user_id):
            await query.answer("❌ Not authorized.", show_alert=True)
            context.user_data.pop("state", None); return
        key_val = data[len("quick_reset_"):]
        key = db.get_key(key_val)
        if not key:
            await query.answer("❌ Key not found.", show_alert=True)
            context.user_data.pop("state", None); return
        db.reset_hwid(key_val)
        await query.answer("✅ HWID reset successfully.", show_alert=True)
        context.user_data.pop("state", None); return

    if data.startswith("quick_ban_"):
        if not is_admin(user_id):
            await query.answer("❌ Not authorized.", show_alert=True)
            context.user_data.pop("state", None); return
        key_val = data[len("quick_ban_"):]
        key = db.get_key(key_val)
        if not key:
            await query.answer("❌ Key not found.", show_alert=True)
            context.user_data.pop("state", None); return
        db.ban_key(key_val)
        await query.answer("🚫 Key banned successfully.", show_alert=True)
        context.user_data.pop("state", None); return

    # ── Reseller: Generate Key ────────────────────────────────────────────
    if data == "res_gen":
        reseller = db.get_reseller(user_id)
        if not reseller:
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f'{CE_PRODUCT} <b>Generate Key — Select Product</b>\n\n'
            f'Balance: <code>{reseller.balance:.0f} credits</code>\n\n'
            f'Choose which product:',
            reply_markup=product_keyboard("gen", "reseller_panel"),
            parse_mode="HTML"
        )
        return

    if data == "gen_prod_internal":
        if not db.is_reseller(user_id):
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f'⚠️ <b>INTERNAL + — Patched</b>\n\n'
            f'This product is currently <b>patched</b>.\n'
            f'Please wait for a new update.',
            reply_markup=back_btn("reseller_panel"),
            parse_mode="HTML"
        )
        context.user_data.pop("state", None); return

    if data in ("gen_prod_union", "gen_prod_cb12"):
        reseller = db.get_reseller(user_id)
        if not reseller:
            context.user_data.pop("state", None); return
        prod_key = data.replace("gen_prod_", "")
        context.user_data["gen_product"] = prod_key
        prod_name = PRODUCTS[prod_key]
        await safe_edit(query, 
            f'{CE_PLAN} <b>Generate Key — {prod_name}</b>\n\n'
            f'Balance: <code>{reseller.balance:.0f} credits</code>\n\n'
            f'Select duration:',
            reply_markup=duration_keyboard("gen", "res_gen"),
            parse_mode="HTML"
        )
        return

    if data.startswith("gen_dur_"):
        reseller = db.get_reseller(user_id)
        if not reseller:
            context.user_data.pop("state", None); return
        days = int(data.replace("gen_dur_", ""))
        cost_each = KEY_COSTS.get(days, 0)
        context.user_data["gen_days"] = days
        context.user_data["gen_cost_each"] = cost_each
        prod_key = context.user_data.get("gen_product", "union")
        prod_name = PRODUCTS.get(prod_key, "Union Regedit")
        dur_text = f"{days} day(s)" if days > 0 else "Lifetime"
        await safe_edit(query, 
            f'{CE_QTY} <b>Generate Key — {prod_name} ({dur_text})</b>\n\n'
            f'Balance: <code>{reseller.balance:.0f} cr</code> | Cost per key: <code>{cost_each} cr</code>\n\n'
            f'How many keys?',
            reply_markup=qty_keyboard("gen", "res_gen"),
            parse_mode="HTML"
        )
        return

    if data.startswith("gen_qty_"):
        reseller = db.get_reseller(user_id)
        if not reseller:
            context.user_data.pop("state", None); return
        qty_str = data.replace("gen_qty_", "")
        if qty_str == "custom":
            await safe_edit(query, 
                f'{CE_QTY} <b>Custom Quantity</b>\n\nEnter how many keys to generate (1–100):',
                parse_mode="HTML"
            )
            context.user_data["state"] = "reseller_gen_cqty"; return
        qty = int(qty_str)
        return await _reseller_generate_keys(query, context, user_id, qty)

    if data == "res_ban":
        if not db.is_reseller(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f'{CE_BANKEY} <b>Ban Key</b>\n\nSend the key to ban:',
            parse_mode="HTML"
        )
        context.user_data["state"] = "reseller_ban_key"; return

    if data == "res_reset":
        if not db.is_reseller(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, 
            f'{CE_RESET} <b>Reset HWID</b>\n\nSend the key to unlink from its device:',
            parse_mode="HTML"
        )
        context.user_data["state"] = "reseller_reset_key"; return

    if data == "res_check":
        if not db.is_reseller(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        await safe_edit(query, "🔍 <b>Check Key</b>\n\nSend the key to check:", parse_mode="HTML")
        context.user_data["state"] = "reseller_check_key"; return

    if data == "res_view":
        if not db.is_reseller(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        keys = db.list_keys_by_reseller(user_id, limit=20)
        if not keys:
            text = f"{CE_KEYS} You have not generated any keys yet."
        else:
            lines = [f"{CE_KEYS} <b>Your Keys ({len(keys)})</b>\n"]
            for k in keys:
                if k.banned:
                    icon = CE_BAN_ST
                    status = "BANNED"
                elif k.expires_at and datetime.utcnow() > k.expires_at:
                    icon = CE_EXPIRED
                    status = "Expired"
                else:
                    icon = CE_ACTIVE
                    status = None
                exp = k.expires_at.strftime("%Y-%m-%d") if k.expires_at else "∞"
                ban_label = f" — <b>{status}</b>" if status and status != "Expired" else ""
                lines.append(f"{icon} {CE_KEYVAL} <code>{k.key_value}</code> {CE_EXPIRED} Exp:{exp}{ban_label}")
            text = "\n".join(lines)
        await safe_edit(query, text, reply_markup=back_btn("reseller_panel"), parse_mode="HTML")
        context.user_data.pop("state", None); return

    if data == "res_settings":
        if not db.is_reseller(user_id) and not is_admin(user_id):
            await safe_edit(query, "❌ Not authorized.")
            context.user_data.pop("state", None); return
        prefix = db.get_setting("key_prefix") or "(none)"
        text = (
            "⚙️ <b>Settings</b>\n\n"
            f"Key Prefix: <code>{prefix}</code>\n\n"
            "The prefix is added at the start of every generated key.\n"
            "Example: prefix <code>BLYAT</code> → key <code>BLYATH67KLO4</code>"
        )
        await safe_edit(query, text, reply_markup=back_btn("reseller_panel"), parse_mode="HTML")
        context.user_data.pop("state", None); return

    context.user_data.pop("state", None); return


# ── Shared reseller key generation logic ────────────────────────────────────
async def _reseller_generate_keys(query_or_msg, context: ContextTypes.DEFAULT_TYPE,
                                   user_id: int, qty: int, is_message: bool = False):
    reseller = db.get_reseller(user_id)
    if not reseller:
        context.user_data.pop("state", None); return

    days = context.user_data.get("gen_days", 1)
    cost_each = context.user_data.get("gen_cost_each", KEY_COSTS.get(days, 2))
    prod_key = context.user_data.get("gen_product", "union")
    prod_name = PRODUCTS.get(prod_key, "Union Regedit")
    total_cost = qty * cost_each

    if reseller.balance < total_cost:
        msg_text = (
            f"❌ <b>Insufficient Credits</b>\n\n"
            f"Need <code>{total_cost} cr</code> ({qty} × {cost_each} cr), "
            f"have <code>{reseller.balance:.0f} cr</code>.\n\n"
            f"Contact admin to top up."
        )
        if is_message:
            await query_or_msg.reply_text(msg_text, reply_markup=back_btn("reseller_panel"), parse_mode="HTML")
        else:
            await safe_edit(query_or_msg, msg_text, reply_markup=back_btn("reseller_panel"), parse_mode="HTML")
        context.user_data.pop("state", None); return

    if not db.deduct_reseller_balance(user_id, total_cost):
        txt = "❌ Failed to deduct credits. Try again."
        if is_message:
            await query_or_msg.reply_text(txt)
        else:
            await safe_edit(query_or_msg, txt)
        context.user_data.pop("state", None); return

    username = context.user_data.get("gen_username", str(user_id))
    expires_at = datetime.utcnow() + timedelta(days=days) if days > 0 else None
    dur_text = f"{days} Day" if days == 1 else (f"{days} Days" if days > 0 else "Lifetime")
    price_text = PLAN_PRICES.get(days, f"${cost_each} USD")

    generated_keys = []
    for _ in range(qty):
        kv = generate_key()
        db.create_key(kv, expires_at=expires_at, label=username, created_by=user_id, product=prod_name)
        generated_keys.append(kv)

    reseller_after = db.get_reseller(user_id)
    keys_display = "\n".join([f"  {CE_KEYLINE} <code>{k}</code>" for k in generated_keys])

    order_msg = (
        f'{CE_ORDER} <b>ORDER SUMMARY</b>\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'— {CE_PRODUCT} Product: {prod_name}\n'
        f'— {CE_PLAN} Plan: {dur_text}\n'
        f'— {CE_QTY} Quantity: {qty}\n'
        f'— {CE_PRICE} Unit price: {price_text} | Total: {total_cost} cr\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'{keys_display}\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'Remaining balance: <code>{reseller_after.balance:.0f} cr</code>\n\n'
        f'<i>NOTE : After completing the setup, open the game, enter your key, and send us a screenshot along with your feedback.</i>'
    )

    if is_message:
        await query_or_msg.reply_text(order_msg, reply_markup=back_btn("reseller_panel"), parse_mode="HTML")
    else:
        await safe_edit(query_or_msg, order_msg, reply_markup=back_btn("reseller_panel"), parse_mode="HTML")

    keys_list = "\n".join([f"{CE_KEYLINE} <code>{k}</code>" for k in generated_keys])
    admin_notice = (
        f'{CE_ORDER} <b>Keys Generated by Reseller</b>\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'{CE_RESELLER} Reseller: @{username} (<code>{user_id}</code>)\n'
        f'{CE_PRODUCT} Product: {prod_name}\n'
        f'{CE_PLAN} Plan: {dur_text} | Qty: {qty}\n'
        f'{CE_PRICE} Cost: {total_cost} cr\n'
        f'{CE_KEYS} Balance left: <code>{reseller_after.balance:.0f} cr</code>\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'{keys_list}\n'
        f'━━━━━━━━━━━━━━━━━━━━'
    )
    bot = context.bot
    await notify_admins_key(bot, admin_notice)
    context.user_data.pop("state", None); return


# ── Text message handlers ────────────────────────────────────────────────────
async def handle_admin_add_reseller(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    try:
        tid = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Invalid ID. Send a numeric Telegram user ID:")
        context.user_data["state"] = "add_reseller"; return
    if db.get_reseller(tid):
        await update.message.reply_text(
            f"⚠️ <code>{tid}</code> is already a reseller.",
            reply_markup=back_btn("admin_panel"), parse_mode="HTML"
        )
        context.user_data.pop("state", None); return
    db.add_reseller(tid)
    await update.message.reply_text(
        f"✅ <b>Reseller Added</b>\n\nID: <code>{tid}</code>\nStarting balance: 0 credits",
        reply_markup=back_btn("admin_panel"), parse_mode="HTML"
    )
    try:
        await context.bot.send_message(
            chat_id=tid,
            text="✅ You have been added as a reseller!\n\nSend /start to open your panel."
        )
    except Exception:
        pass
    context.user_data.pop("state", None); return


async def handle_admin_enter_add_bal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    try:
        amount = float(update.message.text.strip())
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Enter a positive number:")
        context.user_data["state"] = "enter_add_bal"; return
    tid = context.user_data.get("bal_target")
    new_bal = db.add_reseller_balance(tid, amount)
    r = db.get_reseller(tid)
    label = r.username or str(tid) if r else str(tid)
    await update.message.reply_text(
        f"✅ <b>Balance Added</b>\n\nReseller: <code>{label}</code>\nAdded: <code>{amount:.0f} cr</code>\nNew balance: <code>{new_bal:.0f} cr</code>",
        reply_markup=back_btn("admin_panel"), parse_mode="HTML"
    )
    try:
        await context.bot.send_message(
            chat_id=tid,
            text=f"{CE_BAL_ADD} <b>Balance Added!</b>\n\n+{amount:.0f} credits added.\nNew balance: <code>{new_bal:.0f} credits</code>",
            parse_mode="HTML"
        )
    except Exception:
        pass
    context.user_data.pop("state", None); return


async def handle_admin_enter_rem_bal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    try:
        amount = float(update.message.text.strip())
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Enter a positive number:")
        context.user_data["state"] = "enter_rem_bal"; return
    tid = context.user_data.get("bal_target")
    new_bal = db.remove_reseller_balance(tid, amount)
    r = db.get_reseller(tid)
    label = r.username or str(tid) if r else str(tid)
    await update.message.reply_text(
        f"✅ <b>Balance Removed</b>\n\nReseller: <code>{label}</code>\nRemoved: <code>{amount:.0f} cr</code>\nNew balance: <code>{new_bal:.0f} cr</code>",
        reply_markup=back_btn("admin_panel"), parse_mode="HTML"
    )
    try:
        await context.bot.send_message(
            chat_id=tid,
            text=f"💸 Balance adjusted.\nNew balance: <code>{new_bal:.0f} credits</code>",
            parse_mode="HTML"
        )
    except Exception:
        pass
    context.user_data.pop("state", None); return


async def handle_admin_create_key_cqty(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: handle custom quantity text input."""
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    try:
        qty = int(update.message.text.strip())
        if qty < 1 or qty > 100:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Enter a number between 1 and 100:")
        context.user_data["state"] = "create_key_cqty"; return
    context.user_data["akey_qty"] = qty
    days = context.user_data.get("akey_days", 0)
    dur_text = f"{days} day(s)" if days > 0 else "Lifetime"
    prod_name = PRODUCTS.get(context.user_data.get("akey_product", "union"), "Union Regedit")
    await update.message.reply_text(
        f'{CE_LABEL} <b>Key Label (optional)</b>\n\n'
        f'Product: {prod_name} | Duration: {dur_text} | Qty: {qty}\n\n'
        f'Send a label for these keys, or <code>-</code> to skip:',
        parse_mode="HTML"
    )
    context.user_data["state"] = "create_key_label"; return


async def handle_admin_create_key_label(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: handle label text and generate keys."""
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    user = update.effective_user
    user_id = user.id
    username = user.username or user.first_name or str(user_id)
    label = update.message.text.strip()
    if label == "-":
        label = ""
    days = context.user_data.get("akey_days", 0)
    qty = context.user_data.get("akey_qty", 1)
    prod_key = context.user_data.get("akey_product", "union")
    prod_name = PRODUCTS.get(prod_key, "Union Regedit")
    expires_at = datetime.utcnow() + timedelta(days=days) if days > 0 else None
    dur_text = f"{days} Day" if days == 1 else (f"{days} Days" if days > 0 else "Lifetime")
    price_text = PLAN_PRICES.get(days, "Free")

    generated_keys = []
    for _ in range(qty):
        kv = generate_key()
        db.create_key(kv, expires_at=expires_at, label=label or username, created_by=user_id, product=prod_name)
        generated_keys.append(kv)

    keys_display = "\n".join([f"  {CE_KEYLINE} <code>{k}</code>" for k in generated_keys])

    order_msg = (
        f'{CE_ORDER} <b>ORDER SUMMARY</b>\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'— {CE_PRODUCT} Product: {prod_name}\n'
        f'— {CE_PLAN} Plan: {dur_text}\n'
        f'— {CE_QTY} Quantity: {qty}\n'
        f'— {CE_PRICE} Unit price: {price_text}\n'
        f'— {CE_LABEL} Label: {label or "—"}\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'{keys_display}\n'
        f'━━━━━━━━━━━━━━━━━━━━\n\n'
        f'<i>NOTE : After completing the setup, open the game, enter your key, and send us a screenshot along with your feedback.</i>'
    )
    await update.message.reply_text(order_msg, reply_markup=back_btn("admin_panel"), parse_mode="HTML")

    keys_list = "\n".join([f"{CE_KEYLINE} <code>{k}</code>" for k in generated_keys])
    admin_notice = (
        f'{CE_ORDER} <b>Keys Created (Admin)</b>\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'{CE_ADMIN} By: @{username} (<code>{user_id}</code>)\n'
        f'{CE_PRODUCT} Product: {prod_name}\n'
        f'{CE_PLAN} Plan: {dur_text} | Qty: {qty}\n'
        f'{CE_LABEL} Label: {label or "—"}\n'
        f'━━━━━━━━━━━━━━━━━━━━\n'
        f'{keys_list}\n'
        f'━━━━━━━━━━━━━━━━━━━━'
    )
    admin_buttons = None
    if len(generated_keys) == 1:
        admin_buttons = InlineKeyboardMarkup([[
            InlineKeyboardButton("Reset HWID", callback_data=f"quick_reset_{generated_keys[0]}"),
            InlineKeyboardButton("Ban Key",    callback_data=f"quick_ban_{generated_keys[0]}"),
        ]])
    await notify_admins_key(context.bot, admin_notice, admin_buttons)
    context.user_data.pop("state", None); return


async def handle_admin_add_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    try:
        tid = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Invalid ID. Send a numeric Telegram user ID:")
        context.user_data["state"] = "add_admin"; return
    if db.is_db_admin(tid) or tid in OWNER_IDS:
        await update.message.reply_text(
            f"⚠️ <code>{tid}</code> is already an admin.",
            reply_markup=back_btn("admin_panel"), parse_mode="HTML"
        )
        context.user_data.pop("state", None); return
    db.add_admin(tid)
    await update.message.reply_text(
        f"✅ <b>Admin Added</b>\n\nID: <code>{tid}</code>\nThey can now use the admin panel.",
        reply_markup=back_btn("admin_panel"), parse_mode="HTML"
    )
    try:
        await context.bot.send_message(
            chat_id=tid,
            text="✅ You have been added as an admin!\n\nSend /start to open the admin panel."
        )
    except Exception:
        pass
    context.user_data.pop("state", None); return


async def handle_admin_set_prefix(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: save custom key prefix."""
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    raw = update.message.text.strip()
    if raw == "-":
        db.set_setting("key_prefix", "")
        await update.message.reply_text(
            f"✅ <b>Prefix cleared.</b> Keys will use no prefix.",
            reply_markup=back_btn("admin_settings"), parse_mode="HTML"
        )
        context.user_data.pop("state", None); return
    # Sanitise: uppercase letters and digits only
    prefix = "".join(c for c in raw.upper() if c in string.ascii_uppercase + string.digits)
    if not prefix:
        await update.message.reply_text("❌ Invalid prefix. Use letters and digits only:")
        context.user_data["state"] = "set_prefix"; return
    if len(prefix) > 10:
        await update.message.reply_text("❌ Prefix too long (max 10 chars):")
        context.user_data["state"] = "set_prefix"; return
    db.set_setting("key_prefix", prefix)
    example = generate_key()
    await update.message.reply_text(
        f"✅ <b>Prefix set to <code>{prefix}</code></b>\n\n"
        f"Example key: <code>{example}</code>",
        reply_markup=back_btn("admin_settings"), parse_mode="HTML"
    )
    context.user_data.pop("state", None); return


async def handle_reseller_ban_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not db.is_reseller(user_id):
        context.user_data.pop("state", None); return
    key_val = update.message.text.strip()
    key = db.get_key(key_val)
    if not key:
        await update.message.reply_text("❌ Key not found.", reply_markup=back_btn("reseller_panel"))
        context.user_data.pop("state", None); return
    if key.created_by != user_id:
        await update.message.reply_text("❌ You can only manage keys you generated.", reply_markup=back_btn("reseller_panel"))
        context.user_data.pop("state", None); return
    db.ban_key(key_val)
    await update.message.reply_text(
        f'{CE_BANKEY} <b>Key Banned</b>\n\n<code>{key_val}</code>',
        reply_markup=back_btn("reseller_panel"), parse_mode="HTML"
    )
    context.user_data.pop("state", None); return


async def handle_reseller_reset_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not db.is_reseller(user_id):
        context.user_data.pop("state", None); return
    key_val = update.message.text.strip()
    key = db.get_key(key_val)
    if not key:
        await update.message.reply_text("❌ Key not found.", reply_markup=back_btn("reseller_panel"))
        context.user_data.pop("state", None); return
    if key.created_by != user_id:
        await update.message.reply_text("❌ You can only manage keys you generated.", reply_markup=back_btn("reseller_panel"))
        context.user_data.pop("state", None); return
    db.reset_hwid(key_val)
    await update.message.reply_text(
        f'{CE_RESET} <b>HWID Reset</b>\n\n<code>{key_val}</code>\nDevice unlinked.',
        reply_markup=back_btn("reseller_panel"), parse_mode="HTML"
    )
    context.user_data.pop("state", None); return


async def handle_reseller_check_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not db.is_reseller(user_id):
        context.user_data.pop("state", None); return
    key_val = update.message.text.strip()
    key = db.get_key(key_val)
    if not key:
        await update.message.reply_text("❌ Key not found.", reply_markup=back_btn("reseller_panel"))
        context.user_data.pop("state", None); return
    if key.created_by != user_id:
        await update.message.reply_text("❌ You can only check keys you generated.", reply_markup=back_btn("reseller_panel"))
        context.user_data.pop("state", None); return
    icon = key_status_emoji(key)
    status = "Banned" if key.banned else ("Expired" if key.expires_at and datetime.utcnow() > key.expires_at else "Active")
    exp = key.expires_at.strftime("%Y-%m-%d %H:%M UTC") if key.expires_at else "Never (Lifetime)"
    hwid_info = f"<code>{key.hwid[:24]}...</code>" if key.hwid else "Not bound"
    created = key.created_at.strftime("%Y-%m-%d %H:%M UTC")
    await update.message.reply_text(
        f"🔍 <b>Key Info</b>\n\n"
        f"Key: <code>{key.key_value}</code>\n"
        f"Product: {key.product}\n"
        f"Status: {icon} {status}\n"
        f"HWID: {hwid_info}\n"
        f"Expires: <code>{exp}</code>\n"
        f"Created: <code>{created}</code>",
        reply_markup=back_btn("reseller_panel"), parse_mode="HTML"
    )
    context.user_data.pop("state", None); return


async def handle_reseller_gen_cqty(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reseller: handle custom quantity text input."""
    user_id = update.effective_user.id
    if not db.is_reseller(user_id):
        context.user_data.pop("state", None); return
    try:
        qty = int(update.message.text.strip())
        if qty < 1 or qty > 100:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Enter a number between 1 and 100:")
        context.user_data["state"] = "reseller_gen_cqty"; return
    context.user_data["gen_username"] = update.effective_user.username or update.effective_user.first_name or str(user_id)
    return await _reseller_generate_keys(update.message, context, user_id, qty, is_message=True)


async def handle_admin_reset_hwid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    key_val = update.message.text.strip()
    key = db.get_key(key_val)
    if not key:
        await update.message.reply_text("❌ Key not found.", reply_markup=back_btn("admin_panel"))
        context.user_data.pop("state", None); return
    db.reset_hwid(key_val)
    await update.message.reply_text(
        f'{CE_RESET} <b>HWID Reset</b>\n\n'
        f'Key: <code>{key_val}</code>\n'
        f'Device unlinked successfully.',
        reply_markup=back_btn("admin_panel"),
        parse_mode="HTML"
    )
    context.user_data.pop("state", None); return


async def handle_admin_ban_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    key_val = update.message.text.strip()
    key = db.get_key(key_val)
    if not key:
        await update.message.reply_text("❌ Key not found.", reply_markup=back_btn("admin_panel"))
        context.user_data.pop("state", None); return
    db.ban_key(key_val)
    await update.message.reply_text(
        f'{CE_BANKEY} <b>Key Banned</b>\n\n'
        f'Key: <code>{key_val}</code>\n'
        f'Banned successfully.',
        reply_markup=back_btn("admin_panel"),
        parse_mode="HTML"
    )
    context.user_data.pop("state", None); return


async def handle_admin_add_file_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: receive and save a file download link."""
    if not is_admin(update.effective_user.id):
        context.user_data.pop("state", None); return
    prod_key = context.user_data.get("addfile_product")
    platform = context.user_data.get("addfile_platform")
    if not prod_key or not platform:
        await update.message.reply_text("❌ Session expired. Start again.", reply_markup=back_btn("admin_panel"))
        context.user_data.pop("state", None); return
    url = update.message.text.strip()
    if not url.startswith("http"):
        await update.message.reply_text(
            "❌ Invalid link. Must start with <code>http://</code> or <code>https://</code>.\n\nSend again:",
            parse_mode="HTML"
        )
        context.user_data["state"] = "add_file_link"; return
    db.set_setting(f"file_{prod_key}_{platform}", url)
    prod_name = PRODUCTS.get(prod_key, prod_key)
    await update.message.reply_text(
        f"✅ <b>{prod_name} — {platform.upper()} file saved!</b>\n\n"
        f"🔗 <code>{url}</code>",
        reply_markup=back_btn("admin_add_files"),
        parse_mode="HTML"
    )
    context.user_data.pop("state", None); return


async def cmd_setprefix(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_admin(user_id):
        await update.message.reply_text("❌ Not authorized.")
        return
    args = context.args
    if not args:
        current = db.get_setting("key_prefix") or "(none)"
        await update.message.reply_text(
            f"<b>Key Prefix</b>\n\nCurrent: <code>{current}</code>\n\n"
            f"Usage: <code>/setprefix BLYAT</code>\n"
            f"To clear: <code>/setprefix -</code>",
            parse_mode="HTML"
        )
        return
    raw = args[0]
    if raw == "-":
        db.set_setting("key_prefix", "")
        await update.message.reply_text("✅ Prefix cleared.", reply_markup=back_btn("admin_settings"), parse_mode="HTML")
        return
    prefix = "".join(c for c in raw.upper() if c in string.ascii_uppercase + string.digits)
    if not prefix:
        await update.message.reply_text("❌ Invalid. Letters and digits only.")
        return
    if len(prefix) > 10:
        await update.message.reply_text("❌ Max 10 characters.")
        return
    db.set_setting("key_prefix", prefix)
    example = generate_key()
    await update.message.reply_text(
        f"✅ <b>Prefix set to <code>{prefix}</code></b>\n\nExample key: <code>{example}</code>",
        reply_markup=back_btn("admin_settings"), parse_mode="HTML"
    )


async def cmd_reset_hwid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if is_admin(user_id):
        await update.message.reply_text(
            f'{CE_RESET} <b>Reset HWID</b>\n\n'
            f'Send the key to unlink from its device:\n'
            f'<i>(Works on any key)</i>',
            parse_mode="HTML"
        )
        context.user_data["state"] = "admin_reset_hwid"; return
    elif db.is_reseller(user_id):
        await update.message.reply_text(
            f'{CE_RESET} <b>Reset HWID</b>\n\n'
            f'Send the key to unlink from its device:\n'
            f'<i>(Only your own keys)</i>',
            parse_mode="HTML"
        )
        context.user_data["state"] = "reseller_reset_key"; return
    else:
        await update.message.reply_text("❌ Not authorized.")
        context.user_data.pop("state", None); return


async def cmd_ban_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if is_admin(user_id):
        await update.message.reply_text(
            f'{CE_BANKEY} <b>Ban Key</b>\n\n'
            f'Send the key to ban:\n'
            f'<i>(Works on any key)</i>',
            parse_mode="HTML"
        )
        context.user_data["state"] = "admin_ban_key"; return
    elif db.is_reseller(user_id):
        await update.message.reply_text(
            f'{CE_BANKEY} <b>Ban Key</b>\n\n'
            f'Send the key to ban:\n'
            f'<i>(Only your own keys)</i>',
            parse_mode="HTML"
        )
        context.user_data["state"] = "reseller_ban_key"; return
    else:
        await update.message.reply_text("❌ Not authorized.")
        context.user_data.pop("state", None); return


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    uid = update.effective_user.id
    cb = "admin_panel" if is_admin(uid) else "reseller_panel"
    await update.message.reply_text("❌ Cancelled.", reply_markup=back_btn(cb))


# ── Universal text input dispatcher ─────────────────────────────────────────
_STATE_HANDLERS = {
    "add_reseller":      handle_admin_add_reseller,
    "enter_add_bal":     handle_admin_enter_add_bal,
    "enter_rem_bal":     handle_admin_enter_rem_bal,
    "add_admin":         handle_admin_add_admin,
    "create_key_cqty":   handle_admin_create_key_cqty,
    "create_key_label":  handle_admin_create_key_label,
    "reseller_gen_cqty": handle_reseller_gen_cqty,
    "reseller_ban_key":  handle_reseller_ban_key,
    "reseller_reset_key":handle_reseller_reset_key,
    "reseller_check_key":handle_reseller_check_key,
    "admin_reset_hwid":  handle_admin_reset_hwid,
    "admin_ban_key":     handle_admin_ban_key,
    "set_prefix":        handle_admin_set_prefix,
    "add_file_link":     handle_admin_add_file_link,
}

async def universal_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = context.user_data.get("state")
    handler = _STATE_HANDLERS.get(state)
    if handler:
        await handler(update, context)


# ── Build application ────────────────────────────────────────────────────────
def build_app():
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("hwid", cmd_reset_hwid))
    application.add_handler(CommandHandler("bankey", cmd_ban_key))
    application.add_handler(CommandHandler("cancel", cancel))
    application.add_handler(CommandHandler("setprefix", cmd_setprefix))
    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, universal_text_handler))
    return application


async def main():
    db.init(seed_admin_ids=OWNER_IDS)

    bot_app = build_app()

    config = uvicorn.Config(api, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), log_level="warning")
    server = uvicorn.Server(config)

    async with bot_app:
        await bot_app.start()
        await bot_app.updater.start_polling(drop_pending_updates=True)
        logger.info("Bot and API server running.")
        await server.serve()
        await bot_app.updater.stop()
        await bot_app.stop()


if __name__ == "__main__":
    asyncio.run(main())
