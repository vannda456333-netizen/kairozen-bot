"""
╔══════════════════════════════════════════════════════════════╗
║     Kairozen Shop Bot v31 - Digital Products               ║
║     Wallet · KHQR · Auto-deliver · Bulk Upload            ║
╚══════════════════════════════════════════════════════════════╝
"""

import json, time, threading, logging, io, os
import requests as http
from telegram import *
from telegram.ext import *
from flask import Flask, jsonify

# ═══ CONFIG ═══
TOKEN          = "8490186374:AAFi6BKMOHfNy_GiywspQeTtHRXpHO9P5HI"
ADMIN_ID       = 8266854899
KHPAY_API_KEY  = "ak_57750b7b3d15192a50273287a96323c276f66c7c1d0cf315"
KHPAY_API      = "https://khpay.site/api/v1"
FLASK_PORT     = 5056
POLL_INTERVAL  = 5
QR_EXPIRE_SEC  = 180
CHANNEL_ID     = -1003992699983   # Telegram channel សម្រាប់ notify restock

# ═══ FILES ═══
PRODUCTS_FILE = "shop_products.json"
ORDERS_FILE   = "shop_orders.json"
STOCK_FILE    = "shop_stock.json"
WALLETS_FILE  = "shop_wallets.json"
DEPOSITS_FILE = "shop_deposits.json"
USERS_FILE    = "shop_users.json"   # track all users for broadcast
BG_FILE       = "shop_khqr_bg.jpg"  # custom KHQR background

logging.basicConfig(format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

# ═══ HELPERS ═══
def load(f, d):
    try: return json.load(open(f))
    except: return d

def save(f, data):
    json.dump(data, open(f, "w"), ensure_ascii=False, indent=2)

# ═══ STATE ═══
products  = load(PRODUCTS_FILE, [])
orders    = load(ORDERS_FILE, {})
stock     = load(STOCK_FILE, {})
wallets   = load(WALLETS_FILE, {})
deposits  = load(DEPOSITS_FILE, {})
seen_txn  = set()
waiting   = {}
users_db  = load(USERS_FILE, {})
bot_ref   = None

def track_user(update):
    """Track every user who interacts with bot."""
    u   = update.message.from_user
    uid = str(update.message.chat_id)
    users_db[uid] = {
        "name":      u.first_name or "",
        "username":  u.username or "",
        "last_seen": int(time.time()),
    }
    save(USERS_FILE, users_db)

# ═══ WALLET ═══
def bal(uid): return float(wallets.get(str(uid), 0))
def add_bal(uid, amt):
    wallets[str(uid)] = round(bal(uid) + amt, 2)
    save(WALLETS_FILE, wallets)
def ded_bal(uid, amt):
    if bal(uid) < amt: return False
    wallets[str(uid)] = round(bal(uid) - amt, 2)
    save(WALLETS_FILE, wallets)
    return True

# ═══ KEYBOARDS ═══
def main_kb():
    return ReplyKeyboardMarkup([
        ["🛍 Products", "📦 My Orders"],
        ["💰 Wallet", "💬 Contact"],
        ["ℹ️ About"]
    ], resize_keyboard=True)

def admin_kb():
    return ReplyKeyboardMarkup([
        ["🛍 Products", "📦 All Orders"],
        ["💰 Wallet", "📊 Stats"],
        ["🗃 Stock", "💳 Deposits"],
        ["➕ Add Product", "🗑 Del Product"],
        ["✏️ Edit Price", "💸 Add Balance"],
        ["➕ Add Stock", "📤 Bulk Upload"],
        ["🖼 QR Background", "🔄 Refresh"],
    ], resize_keyboard=True)

def cancel_kb():
    return ReplyKeyboardMarkup([["❌ Cancel"]], resize_keyboard=True)

def wallet_kb():
    return ReplyKeyboardMarkup([
        ["📥 Deposit KHQR", "📊 Balance"],
        ["◀️ ត្រឡប់"]
    ], resize_keyboard=True)

# ═══ INLINE KEYBOARDS ═══
def products_kb():
    btns = []
    for p in products:
        cnt   = len(stock.get(p["id"], []))
        price = p["plans"][0]["price"] if p.get("plans") else 0
        if cnt > 0:
            label = f"{p['icon']} {p['name']} — ${price:.2f}"
        else:
            label = f"{p['icon']} {p['name']} ( SOLD OUT)"
        btns.append([InlineKeyboardButton(label, callback_data=f"prod:{p['id']}")])
    return InlineKeyboardMarkup(btns) if btns else None

def plans_kb(pid, plans):
    btns = [[InlineKeyboardButton(f"💰 {p['label']} - ${p['price']:.2f}", callback_data=f"plan:{pid}:{i}")] for i, p in enumerate(plans)]
    btns.append([InlineKeyboardButton("◀️ ត្រឡប់", callback_data="back:products")])
    return InlineKeyboardMarkup(btns)

def confirm_kb(oid, has_wal, amt, balance):
    btns = []
    if has_wal and balance >= amt:
        btns.append([InlineKeyboardButton(f"💰 បង់ Wallet (${balance:.2f})", callback_data=f"payw:{oid}")])
    btns.append([InlineKeyboardButton("💳 បង់ KHQR", callback_data=f"pay:{oid}")])
    btns.append([InlineKeyboardButton("❌ Cancel", callback_data=f"cancel:{oid}")])
    return InlineKeyboardMarkup(btns)

def qty_kb(pid, plan_idx, qty):
    prod = next((p for p in products if p["id"] == pid), None)
    plan = prod["plans"][plan_idx]
    stock_cnt = len(stock.get(pid, []))
    total = plan["price"] * qty
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➖", callback_data=f"qty:{pid}:{plan_idx}:{max(1,qty-1)}"),
            InlineKeyboardButton(f"🛒 ចំនួន: {qty}", callback_data="noop"),
            InlineKeyboardButton("➕", callback_data=f"qty:{pid}:{plan_idx}:{min(stock_cnt,qty+1)}"),
        ],
        [InlineKeyboardButton(f"🛍️ BUY NOW!  💵 ${total:.2f}", callback_data=f"buy:{pid}:{plan_idx}:{qty}")],
        [InlineKeyboardButton("◀️ ត្រឡប់", callback_data=f"prod:{pid}")],
    ])

# ═══ FIND PRODUCT ═══
def find_prod(text):
    for p in products:
        if text.startswith(f"{p['icon']} {p['name']}"): return p
    return None

# ═══ KHPAY ═══
def gen_qr(amt, note):
    try:
        r = http.post(f"{KHPAY_API}/qr/generate",
            json={"amount": f"{amt:.2f}", "currency": "USD", "note": note},
            headers={"Authorization": f"Bearer {KHPAY_API_KEY}"}, timeout=30)
        if r.ok:
            d = r.json().get("data", r.json())
            return {"txn_id": str(d.get("txn_id") or d.get("id") or note),
                    "qr_string": str(d.get("qr_string") or ""),
                    "pay_url": str(d.get("pay_url") or d.get("payment_url") or "")}
        else:
            logger.error(f"QR Error: {r.status_code} - {r.text}")
            return None
    except Exception as e:
        logger.error(f"QR Error: {e}")
        return None

def check_paid(txn_id, amt):
    try:
        r = http.get(f"{KHPAY_API}/transactions/{txn_id}",
            headers={"Authorization": f"Bearer {KHPAY_API_KEY}"}, timeout=10)
        if r.ok:
            d = r.json().get("data", r.json())
            s = str(d.get("status") or d.get("payment_status") or "").lower()
            if s in {"paid","success","completed","1","true"}: return True
    except: pass
    # Fallback: scan recent transactions list
    try:
        r2 = http.get(f"{KHPAY_API}/transactions?limit=20",
            headers={"Authorization": f"Bearer {KHPAY_API_KEY}"}, timeout=10)
        if r2.ok:
            txns = r2.json()
            txns = txns if isinstance(txns, list) else txns.get("data", [])
            for t in txns:
                d   = t.get("data", t)
                tid = str(d.get("txn_id") or d.get("id") or "")
                s   = str(d.get("status") or d.get("payment_status") or "").lower()
                a   = float(d.get("amount") or 0)
                if s in {"paid","success","completed","1","true"}:
                    if tid == txn_id or abs(a - amt) < 0.01: return True
    except: pass
    return False

# ═══ DELIVER ═══
def deliver(bot, uid, oid):
    order = orders.get(oid)
    if not order: return
    prod  = next((p for p in products if p["id"] == order["product_id"]), None)
    plan  = prod["plans"][order["plan_idx"]]
    qty   = order.get("qty", 1)
    slist = stock.get(order["product_id"], [])

    if len(slist) < qty:
        order["status"] = "pending_stock"
        save(ORDERS_FILE, orders)
        bot.send_message(uid, f"⚠️ Stock អស់!\n📦 Order: <code>{oid}</code>", parse_mode="HTML")
        bot.send_message(ADMIN_ID, f"🚨 Stock Empty! {prod['name']}\nOrder: {oid} | User: {uid} | Qty: {qty}", parse_mode="HTML")
        return

    accs = [slist.pop(0) for _ in range(qty)]
    stock[order["product_id"]] = slist
    save(STOCK_FILE, stock)
    order["status"]   = "delivered"
    order["accounts"] = accs
    save(ORDERS_FILE, orders)

    # Low stock alert
    remaining = len(stock.get(order["product_id"], []))
    if 0 < remaining <= 3 and bot_ref:
        try:
            bot_ref.send_message(ADMIN_ID,
                f"⚠️ <b>Low Stock Alert!</b>\n{prod['icon']} {prod['name']}\n📦 Remaining: <b>{remaining}</b>\nប្រើ ➕ Add Stock ឬ 📤 Bulk Upload",
                parse_mode="HTML")
        except: pass

    # Build accounts text
    accs_text = ""
    for i, acc in enumerate(accs, 1):
        acc_line = "\n".join(f"  <b>{k}:</b> <code>{v}</code>" for k, v in acc.items())
        accs_text += f"\n🔑 <b>#{i}</b>\n{acc_line}\n"

    bot.send_message(uid,
        f"✅ <b>បង់ប្រាក់បានសម្រេច!</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{prod['icon']} <b>{prod['name']}</b>\n"
        f"📋 {plan['label']} × <b>{qty}</b>  💵 <b>${order['amount']:.2f}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{accs_text}"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📦 Order: <code>{oid}</code>",
        parse_mode="HTML")

def delete_msg(bot, uid, msg_id):
    """លុប QR message — silent fail ប្រសិនបើផុតកំណត់ហើយ"""
    try:
        bot.delete_message(chat_id=uid, message_id=msg_id)
    except Exception as e:
        logger.warning(f"[DeleteMsg] uid={uid} msg={msg_id}: {e}")

def watch_payment(bot, uid, oid, amt, txn_id, qr_msg_id=None):
    deadline = time.time() + QR_EXPIRE_SEC + 30
    while time.time() < deadline:
        time.sleep(POLL_INTERVAL)
        if check_paid(txn_id, amt):
            if txn_id not in seen_txn:
                seen_txn.add(txn_id)
                # ── លុប QR ភ្លាមបន្ទាប់ paid ────────────────────────
                if qr_msg_id:
                    delete_msg(bot, uid, qr_msg_id)
                deliver(bot, uid, oid)
            return
    order = orders.get(oid)
    if order and order["status"] == "awaiting_payment":
        order["status"] = "expired"
        save(ORDERS_FILE, orders)
        # ── លុប QR ពេល expired ──────────────────────────────────────
        if qr_msg_id:
            delete_msg(bot, uid, qr_msg_id)
        bot.send_message(uid, "⏰ <b>QR ផុតកំណត់ហើយ!</b>\n🔒 QR ត្រូវបានលុបដើម្បីសុវត្ថិភាព\nចុច /start ម្តងទៀត", parse_mode="HTML")

def send_qr(bot, uid, oid):
    order = orders.get(oid)
    prod = next((p for p in products if p["id"] == order["product_id"]), None)
    plan = prod["plans"][order["plan_idx"]]
    amt = plan["price"]
    result = gen_qr(amt, f"Order-{oid}")

    if not result:
        bot.send_message(uid, "❌ Error generating QR"); return

    txn_id  = result["txn_id"]
    pay_url = result["pay_url"]
    order.update({"txn_id": txn_id, "pay_url": pay_url, "status": "awaiting_payment"})
    save(ORDERS_FILE, orders)

    caption = (
        f"💳 <b>ស្កែន KHQR ដើម្បីបង់</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{prod['icon']} <b>{prod['name']}</b>\n"
        f"📅 {plan['label']} — <b>${amt:.2f}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"⏰ ផុតកំណត់ 3 នាទី!\n"
        f"⚠️ ស្កែន <b>តែម្តង</b> — QR នឹងលុបខ្លួនឯងបន្ទាប់ពីបង់"
    )
    if pay_url: caption += f"\n\n📱 <a href='{pay_url}'>ចុចបើក Payment Page</a>"

    qr_msg_id = None
    try:
        buf = make_khqr_image(result["qr_string"] or pay_url, amt)
        sent = bot.send_photo(uid, photo=buf, caption=caption, parse_mode="HTML")
        qr_msg_id = sent.message_id
    except Exception as e:
        logger.warning(f"[OrderQR PIL] {e}")
        try:
            import qrcode
            qr2 = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
            qr2.add_data(result["qr_string"] or pay_url)
            qr2.make(fit=True)
            img2 = qr2.make_image(); buf2 = io.BytesIO(); img2.save(buf2,"PNG"); buf2.seek(0); buf2.name="qr.png"
            sent = bot.send_photo(uid, photo=buf2, caption=caption, parse_mode="HTML")
            qr_msg_id = sent.message_id
        except:
            sent = bot.send_message(uid, caption, parse_mode="HTML")
            qr_msg_id = sent.message_id

    threading.Thread(target=watch_payment, args=(bot, uid, oid, amt, txn_id, qr_msg_id), daemon=True).start()

# ═══ KHQR CARD IMAGE ═══
def make_khqr_image(qr_data: str, amount: float, store_name: str = "Kairozen Store") -> io.BytesIO:
    import qrcode as qrc
    qr = qrc.QRCode(error_correction=qrc.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(qr_data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0); buf.name = "khqr.png"
    return buf

# ═══ DEPOSIT QR SEND + POLL ═══
def send_deposit_qr(bot, uid, dep_id, amt):
    result = gen_qr(amt, f"TopUp-{uid}-{dep_id}")
    if not result:
        bot.send_message(uid, "❌ Error generating QR. ទាក់ទង Admin."); return

    txn_id  = result["txn_id"]
    pay_url = result["pay_url"]
    deposits[dep_id].update({"txn_id": txn_id, "pay_url": pay_url})
    save(DEPOSITS_FILE, deposits)

    caption = (
        f"💰 <b>ដាក់លុយចូល Wallet</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💵 Amount: <b>${amt:.2f}</b>\n"
        f"⏰ ផុតកំណត់ 3 នាទី!\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ ស្កែន <b>តែម្តង</b> — QR នឹងលុបខ្លួនឯងបន្ទាប់ពីបង់\n"
        f"✅ Balance ចូល Wallet ភ្លាម!"
    )
    if pay_url: caption += f"\n\n📱 <a href=\'{pay_url}\'>ចុចបើក Payment Page</a>"

    qr_msg_id = None
    try:
        buf = make_khqr_image(result["qr_string"] or pay_url, amt)
        sent = bot.send_photo(uid, photo=buf, caption=caption, parse_mode="HTML")
        qr_msg_id = sent.message_id
    except Exception as e:
        logger.warning(f"[DepQR PIL] {e}")
        try:
            import qrcode
            qr2 = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
            qr2.add_data(result["qr_string"] or pay_url)
            qr2.make(fit=True)
            img2 = qr2.make_image(); buf2 = io.BytesIO(); img2.save(buf2,"PNG"); buf2.seek(0); buf2.name="qr.png"
            sent = bot.send_photo(uid, photo=buf2, caption=caption, parse_mode="HTML")
            qr_msg_id = sent.message_id
        except:
            sent = bot.send_message(uid, caption, parse_mode="HTML")
            qr_msg_id = sent.message_id

    threading.Thread(target=watch_deposit, args=(bot, uid, dep_id, amt, txn_id, qr_msg_id), daemon=True).start()

def watch_deposit(bot, uid, dep_id, amt, txn_id, qr_msg_id=None):
    deadline = time.time() + QR_EXPIRE_SEC + 30
    while time.time() < deadline:
        time.sleep(POLL_INTERVAL)
        dep = deposits.get(dep_id)
        if not dep or dep.get("status") != "pending": return
        if check_paid(txn_id, amt):
            if txn_id not in seen_txn:
                seen_txn.add(txn_id)
                dep["status"] = "confirmed"
                save(DEPOSITS_FILE, deposits)
                add_bal(uid, amt)
                # ── លុប QR ភ្លាមបន្ទាប់ paid ────────────────────────
                if qr_msg_id:
                    delete_msg(bot, uid, qr_msg_id)
                bot.send_message(uid,
                    f"✅ <b>ដាក់លុយបានសម្រេច!</b>\n"
                    f"🔒 QR ត្រូវបានលុបដើម្បីសុវត្ថិភាព\n"
                    f"💵 +${amt:.2f} | Balance: <b>${bal(uid):.2f}</b>",
                    parse_mode="HTML")
                logger.info(f"[Deposit] uid={uid} +${amt:.2f}")
            return
    dep = deposits.get(dep_id)
    if dep and dep.get("status") == "pending":
        dep["status"] = "expired"
        save(DEPOSITS_FILE, deposits)
        # ── លុប QR ពេល expired ──────────────────────────────────────
        if qr_msg_id:
            delete_msg(bot, uid, qr_msg_id)
        try: bot.send_message(uid, "⏰ <b>QR ផុតកំណត់ហើយ!</b>\n🔒 QR ត្រូវបានលុបដើម្បីសុវត្ថិភាព\nចុច 💰 Wallet ម្តងទៀត.", parse_mode="HTML")
        except: pass

# ═══ REFRESH ═══
def do_refresh():
    global products, orders, stock, wallets, deposits
    products = load(PRODUCTS_FILE, [])
    orders   = load(ORDERS_FILE,   {})
    stock    = load(STOCK_FILE,    {})
    wallets  = load(WALLETS_FILE,  {})
    deposits = load(DEPOSITS_FILE, {})

# ═══ BG UPLOAD HANDLER ═══
def handle_bg_photo(update, context) -> bool:
    uid = update.message.chat_id
    if uid != ADMIN_ID: return False
    w = waiting.get(uid, {})
    if w.get("step") != "bg_upload": return False
    photo = update.message.photo[-1] if update.message.photo else None
    doc   = update.message.document  if update.message.document else None
    if text_is_cancel(update): 
        waiting.pop(uid, None)
        update.message.reply_text("❌ បោះបង់", reply_markup=admin_kb()); return True
    try:
        if photo:   fid = photo.file_id
        elif doc and doc.mime_type and "image" in doc.mime_type: fid = doc.file_id
        else: update.message.reply_text("❌ ផ្ញើ រូបភាព!"); return True
        context.bot.get_file(fid).download(BG_FILE)
        waiting.pop(uid, None)
        update.message.reply_text("✅ <b>Background update ហើយ!</b>", parse_mode="HTML", reply_markup=admin_kb())
    except Exception as e:
        update.message.reply_text(f"❌ Error: {e}")
    return True

def text_is_cancel(update): return (update.message.text or "").strip() == "❌ Cancel"

# ═══ START ═══
def cmd_start(update: Update, context: CallbackContext):
    uid = update.message.chat_id
    name = update.message.from_user.first_name or "អ្នក"
    kb = admin_kb() if uid == ADMIN_ID else main_kb()
    waiting.pop(uid, None)
    track_user(update)
    balance = bal(uid)
    
    cnt_products = len(products)
    cnt_stock    = sum(len(stock.get(p["id"],[])) for p in products)
    update.message.reply_text(
        f"✨ <b>សួស្ដី {name}!</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🛍 <b>Kairozen Shop</b>\n"
        f"Digital Accounts · KHQR · Auto-deliver\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📦 Products: <b>{cnt_products}</b> | Stock: <b>{cnt_stock}</b>\n"
        f"💰 Wallet: <b>${balance:.2f}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👇 ចុច <b>🛍 Products</b> ដើម្បីចាប់ផ្ដើម!",
        parse_mode="HTML", reply_markup=kb)

# ═══ WALLET FLOW ═══
def show_wallet(update, uid):
    my_deps = sorted([d for d in deposits.values() if d.get("uid")==str(uid)], key=lambda x: x.get("created_at",0), reverse=True)[:3]
    dep_lines = ""
    if my_deps:
        ico = {"confirmed":"✅","pending":"⏳","expired":"⏰"}
        dep_lines = "\n".join(f"  {ico.get(d['status'],'❓')} ${d['amount']:.2f}" for d in my_deps)
        dep_lines = f"\n━━━━━━━━━━━━━━━━━━\n📋 Deposits ថ្មីៗ:\n{dep_lines}"
    update.message.reply_text(
        f"💰 <b>Wallet</b>\n━━━━━━━━━━━━━━━━━━\n💵 Balance: <b>${bal(uid):.2f}</b>{dep_lines}\n━━━━━━━━━━━━━━━━━━\nចុច 📥 Deposit ដើម្បីបញ្ចូលលុយ",
        parse_mode="HTML", reply_markup=wallet_kb())
    waiting[uid] = {"step": "wallet_menu"}

def deposit_preset_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("$1",  callback_data="depamt:1"),
         InlineKeyboardButton("$2",  callback_data="depamt:2"),
         InlineKeyboardButton("$5",  callback_data="depamt:5")],
        [InlineKeyboardButton("$10", callback_data="depamt:10"),
         InlineKeyboardButton("$20", callback_data="depamt:20"),
         InlineKeyboardButton("$50", callback_data="depamt:50")],
        [InlineKeyboardButton("✏️ Custom", callback_data="depamt:custom")],
    ])

def start_deposit(update, uid):
    update.message.reply_text(
        "📥 <b>Deposit លុយចូល Wallet</b>\n━━━━━━━━━━━━━━━━━━\nជ្រើស Amount:",
        parse_mode="HTML", reply_markup=deposit_preset_kb())
    waiting[uid] = {"step": "dep_preset"}

def handle_wallet(update, context) -> bool:
    uid = update.message.chat_id
    text = update.message.text.strip() if update.message.text else ""
    w = waiting.get(uid, {})
    step = w.get("step", "")
    
    if step == "wallet_menu":
        if text == "◀️ ត្រឡប់":
            waiting.pop(uid, None)
            kb = admin_kb() if uid == ADMIN_ID else main_kb()
            update.message.reply_text("🏠 Menu", reply_markup=kb); return True
        if text == "📊 Balance":
            update.message.reply_text(f"💰 Balance: <b>${bal(uid):.2f}</b>", parse_mode="HTML"); return True
        if text == "📥 Deposit KHQR":
            start_deposit(update, uid); return True
        return False
    
    if step == "dep_preset":
        if text == "❌ Cancel":
            waiting.pop(uid, None); show_wallet(update, uid); return True
        # custom amount typed as text
        try:
            amt = float(text.replace("$","").strip())
            if amt < 0.10:
                update.message.reply_text("⚠️ តិចបំផុត $0.10"); return True
            _do_deposit(context.bot, update, uid, amt)
        except:
            update.message.reply_text("❌ វាយ amount:\nឧ: <code>2.00</code>", parse_mode="HTML")
        return True

    if step == "dep_custom":
        if text == "❌ Cancel":
            waiting.pop(uid, None); show_wallet(update, uid); return True
        try:
            amt = float(text.replace("$","").strip())
            if amt < 0.10:
                update.message.reply_text("⚠️ តិចបំផុត $0.10"); return True
            _do_deposit(context.bot, update, uid, amt)
        except:
            update.message.reply_text("❌ វាយ amount:\nឧ: <code>2.00</code>", parse_mode="HTML")
        return True
    return False

def _do_deposit(bot, update, uid, amt):
    # Rate limit: max 3 pending deposits per user
    pending_count = sum(1 for d in deposits.values() if d.get("uid")==str(uid) and d.get("status")=="pending")
    if pending_count >= 3:
        update.message.reply_text("⚠️ មាន QR ដែលនៅ pending ហើយ! ធ្វើការ scan ជាមុន ឬ រង់ 3 នាទី."); return
    dep_id = f"DEP{int(time.time())}{uid%1000:03d}"
    deposits[dep_id] = {"dep_id": dep_id, "uid": str(uid), "amount": amt, "status": "pending", "created_at": int(time.time())}
    save(DEPOSITS_FILE, deposits)
    waiting.pop(uid, None)
    update.message.reply_text("⏳ កំពុង Generate QR...", reply_markup=admin_kb() if uid == ADMIN_ID else main_kb())
    threading.Thread(target=send_deposit_qr, args=(bot, uid, dep_id, amt), daemon=True).start()

# ═══ CALLBACKS ═══
def handle_callback(update: Update, context: CallbackContext):
    q = update.callback_query
    q.answer()
    uid = q.message.chat_id
    data = q.data
    
    if data == "back:products":
        q.message.reply_text("🛍 <b>ជ្រើស Product:</b>", parse_mode="HTML", reply_markup=products_kb()); return
    
    if data.startswith("prod:"):
        prod = next((p for p in products if p["id"] == data[5:]), None)
        if not prod: q.message.reply_text("❌ Not found"); return
        cnt = len(stock.get(prod["id"], []))
        q.message.reply_text(
            f"{prod['icon']} <b>{prod['name']}</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"📝 {prod['desc']}\n📦 Stock: <b>{cnt}</b>\n━━━━━━━━━━━━━━━━━━\nជ្រើស Plan:",
            parse_mode="HTML", reply_markup=plans_kb(prod["id"], prod["plans"])); return
    
    if data.startswith("plan:"):
        _, pid, idx = data.split(":")
        idx = int(idx)
        prod = next((p for p in products if p["id"] == pid), None)
        if not prod or idx >= len(prod["plans"]): return
        plan = prod["plans"][idx]
        stock_cnt = len(stock.get(pid, []))
        if not stock_cnt:
            q.message.reply_text("❌ Stock អស់!"); return
        total = plan["price"]
        txt = (
            f"{prod['icon']} <b>{prod['name']}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📦 Stock: <b>{stock_cnt}</b>\n"
            f"💰 តម្លៃ: <b>${plan['price']:.2f}</b> / ១\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🔢 ចំនួន: <b>1</b>\n"
            f"💵 សរុប: <b>${total:.2f}</b>"
        )
        try:
            q.message.edit_text(txt, parse_mode="HTML", reply_markup=qty_kb(pid, idx, 1))
        except:
            q.message.reply_text(txt, parse_mode="HTML", reply_markup=qty_kb(pid, idx, 1))
        return

    if data == "noop": return

    if data.startswith("qty:"):
        _, pid, idx, qty = data.split(":")
        idx, qty = int(idx), int(qty)
        prod = next((p for p in products if p["id"] == pid), None)
        if not prod: return
        plan = prod["plans"][idx]
        stock_cnt = len(stock.get(pid, []))
        qty = max(1, min(qty, stock_cnt))
        total = plan["price"] * qty
        txt = (
            f"{prod['icon']} <b>{prod['name']}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📦 Stock: <b>{stock_cnt}</b>\n"
            f"💰 តម្លៃ: <b>${plan['price']:.2f}</b> / ១\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🔢 ចំនួន: <b>{qty}</b>\n"
            f"💵 សរុប: <b>${total:.2f}</b>"
        )
        try:
            q.message.edit_text(txt, parse_mode="HTML", reply_markup=qty_kb(pid, idx, qty))
        except:
            pass
        return

    if data.startswith("buy:"):
        _, pid, idx, qty = data.split(":")
        idx, qty = int(idx), int(qty)
        prod = next((p for p in products if p["id"] == pid), None)
        if not prod or idx >= len(prod["plans"]): return
        plan = prod["plans"][idx]
        stock_cnt = len(stock.get(pid, []))
        if stock_cnt < qty:
            q.answer(f"⚠️ Stock មាន {stock_cnt} តែប៉ុណ្ណោះ!", show_alert=True); return
        total_amt = round(plan["price"] * qty, 2)
        oid = f"ORD{int(time.time())}{uid%1000:03d}"
        orders[oid] = {
            "order_id": oid, "uid": str(uid),
            "product_id": pid, "plan_idx": idx,
            "qty": qty, "amount": total_amt,
            "status": "created", "created_at": int(time.time())
        }
        save(ORDERS_FILE, orders)
        balance = bal(uid)
        has_wal = balance >= total_amt
        txt = (
            f"🧾 <b>Order Summary</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"{prod['icon']} <b>{prod['name']}</b>\n"
            f"📋 Plan: {plan['label']}\n"
            f"🔢 ចំនួន: <b>{qty}</b> × ${plan['price']:.2f}\n"
            f"💵 សរុប: <b>${total_amt:.2f}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💰 Wallet: <b>${balance:.2f}</b>\n"
            f"📦 Order: <code>{oid}</code>\n\n"
            f"👇 ជ្រើសវិធីបង់:"
        )
        try:
            q.message.edit_text(txt, parse_mode="HTML", reply_markup=confirm_kb(oid, has_wal, total_amt, balance))
        except:
            q.message.reply_text(txt, parse_mode="HTML", reply_markup=confirm_kb(oid, has_wal, total_amt, balance))
        return
    
    if data.startswith("payw:"):
        oid = data[5:]
        order = orders.get(oid)
        if not order: return
        if not ded_bal(uid, order["amount"]):
            q.message.reply_text(f"❌ Wallet មិនគ្រប់! Balance: ${bal(uid):.2f}", parse_mode="HTML"); return
        order["status"] = "paid_wallet"
        save(ORDERS_FILE, orders)
        q.message.reply_text(f"✅ កាត់ ${order['amount']:.2f}!\n⏳ Delivering...", parse_mode="HTML")
        threading.Thread(target=deliver, args=(context.bot, uid, oid), daemon=True).start(); return
    
    if data.startswith("pay:"):
        q.message.reply_text("⏳ Generating KHQR...")
        threading.Thread(target=send_qr, args=(context.bot, uid, data[4:]), daemon=True).start(); return
    
    if data.startswith("depamt:"):
        val = data[7:]
        if val == "custom":
            waiting[uid] = {"step": "dep_custom"}
            q.message.reply_text("✏️ វាយ amount USD:\nឧ: <code>7.50</code>", parse_mode="HTML",
                reply_markup=cancel_kb()); return
        amt = float(val)
        update_obj = type("U", (), {"message": q.message})()
        _do_deposit(context.bot, update_obj, uid, amt); return

    if data.startswith("cancel:"):
        oid = data[7:]
        if oid in orders: orders[oid]["status"] = "cancelled"; save(ORDERS_FILE, orders)
        q.message.reply_text("❌ Order cancelled"); return

    if data.startswith("ep:"):
        if uid != ADMIN_ID: return
        _, prod_id, plan_idx = data.split(":")
        plan_idx = int(plan_idx)
        prod = next((p for p in products if p["id"] == prod_id), None)
        if not prod: return
        waiting[uid] = {"step": "ep_price", "prod_id": prod_id, "plan_idx": plan_idx}
        try:
            q.message.edit_text(
                f"{prod['icon']} <b>{prod['name']}</b>\n"
                f"📋 Plan: {prod['plans'][plan_idx]['label']}\n"
                f"💰 តម្លៃបច្ចុប្បន្ន: <b>${prod['plans'][plan_idx]['price']:.2f}</b>\n\n"
                f"វាយតម្លៃថ្មី USD:\nឧ: <code>3.50</code>",
                parse_mode="HTML")
        except:
            q.message.reply_text(
                f"💰 តម្លៃបច្ចុប្បន្ន: <b>${prod['plans'][plan_idx]['price']:.2f}</b>\n"
                f"វាយតម្លៃថ្មី:",
                parse_mode="HTML")
        return

    if data.startswith("custom_bcast:"):
        action = data.split(":")[1]
        w = waiting.pop(uid, {})
        if action == "no":
            q.message.reply_text("❌ Cancelled"); return
        msg = w.get("msg","")
        if not msg: return
        q.message.reply_text("📢 Broadcasting...")
        threading.Thread(target=do_broadcast, args=(context.bot, msg), daemon=True).start(); return

    if data.startswith("bcast:"):
        parts = data.split(":")
        action = parts[1]
        waiting.pop(uid, None)
        if action == "no":
            q.message.reply_text("⏭ Skip broadcast.", reply_markup=admin_kb()); return
        pid  = parts[2] if len(parts) > 2 else ""
        prod = next((p for p in products if p["id"] == pid), None)
        if not prod:
            q.message.reply_text("❌ Product not found", reply_markup=admin_kb()); return
        cnt   = len(stock.get(pid, []))
        price = prod.get("plans",[{"price":0}])[0]["price"]
        plans_text = "\n".join(f"  💰 {pl['label']} — ${pl['price']:.2f}" for pl in prod.get("plans",[]))
        broadcast_msg = (
            f"🛒 <b>SHOP JUST RESTOCKED</b>\n"
            f"{prod['icon']} <b>{prod['name']}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📦 Current stock: <b>{cnt}</b>\n"
            f"💰 Price: <b>${price:.2f}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"{plans_text}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"👇 ចុចទិញឥឡូវ!"
        )
        buy_kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("🛒 Tap to buy now", callback_data=f"prod:{pid}")
        ]])
        q.message.reply_text("📢 Broadcasting...", reply_markup=admin_kb())
        # ── ផ្ញើទៅ channel ────────────────────────────────────────────
        threading.Thread(target=notify_channel, args=(context.bot, prod, cnt, cnt), daemon=True).start()
        threading.Thread(
            target=do_broadcast,
            args=(context.bot, broadcast_msg, buy_kb),
            daemon=True
        ).start()
        return

    if data.startswith("icon:"):
        if uid != ADMIN_ID: return
        w = waiting.get(uid, {})
        if w.get("step") != "ap_icon": return
        choice = data[5:]
        if choice == "custom":
            waiting[uid] = {**w, "step": "ap_icon_custom"}
            try:
                q.message.edit_text("✏️ <b>វាយ Emoji ផ្ទាល់:</b>\nឧ: <code>🎬</code>", parse_mode="HTML")
            except:
                q.message.reply_text("✏️ <b>វាយ Emoji ផ្ទាល់:</b>\nឧ: <code>🎬</code>", parse_mode="HTML")
            return
        # Emoji selected from list
        icon = choice
        waiting[uid] = {**w, "step": "ap_desc", "icon": icon}
        try:
            q.message.edit_text(
                f"✅ Icon: <b>{icon}</b>\n\n"
                f"📝 វាយ <b>Description</b> ខ្លីៗ:\n"
                f"ឧ: <code>Netflix HD Shared Account</code>\n"
                f"(ឬ វាយ <code>-</code> ដើម្បីរំលង)",
                parse_mode="HTML")
        except:
            q.message.reply_text(
                f"✅ Icon: <b>{icon}</b>\n\n"
                f"📝 វាយ <b>Description</b> ខ្លីៗ:\n"
                f"ឧ: <code>Netflix HD Shared Account</code>\n"
                f"(ឬ វាយ <code>-</code> ដើម្បីរំលង)",
                parse_mode="HTML")
        return

# ═══ ADMIN VIEWS ═══
def show_orders(update, uid):
    if uid == ADMIN_ID:
        items = sorted(orders.values(), key=lambda x: x.get("created_at",0), reverse=True)[:10]
    else:
        items = sorted([o for o in orders.values() if o.get("uid")==str(uid)], key=lambda x: x.get("created_at",0), reverse=True)[:5]
    if not items: update.message.reply_text("📦 គ្មាន orders ទេ"); return
    icons = {"delivered":"✅","awaiting_payment":"⏳","expired":"⏰","cancelled":"❌","pending_stock":"🚨","created":"🆕","paid_wallet":"💰","paid_qr":"💳"}
    lines = []
    for o in items:
        prod = next((p for p in products if p["id"]==o.get("product_id","")), {"icon":"?","name":"?"})
        lines.append(f"{icons.get(o['status'],'❓')} {prod['icon']} {prod['name']} — <b>${o.get('amount',0):.2f}</b>")
    update.message.reply_text("📦 <b>Orders:</b>\n" + "\n".join(lines), parse_mode="HTML")

def show_stats(update):
    delivered = [o for o in orders.values() if o.get("status") in ("delivered","paid_wallet","paid_qr")]
    revenue   = sum(o.get("amount",0) for o in delivered)
    pending   = [o for o in orders.values() if o.get("status")=="awaiting_payment"]
    dep_total = sum(d.get("amount",0) for d in deposits.values() if d.get("status")=="confirmed")
    wal_total = sum(wallets.values())
    update.message.reply_text(
        f"📊 <b>Stats</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"📦 Orders: <b>{len(orders)}</b>\n"
        f"✅ Delivered: <b>{len(delivered)}</b>\n"
        f"⏳ Pending: <b>{len(pending)}</b>\n"
        f"💰 Revenue: <b>${revenue:.2f}</b>\n"
        f"💵 Deposits: <b>${dep_total:.2f}</b>\n"
        f"👛 Wallet Total: <b>${wal_total:.2f}</b>\n"
        f"🗃 Stock: <b>{sum(len(v) for v in stock.values())}</b>\n"
        f"👥 Users: <b>{len(users_db)}</b>",
        parse_mode="HTML")

def show_stock(update):
    if not products: update.message.reply_text("❌ គ្មាន products ទេ"); return
    lines = []; total = 0
    for p in products:
        cnt = len(stock.get(p["id"],[])); total += cnt
        lines.append(f"{'✅' if cnt else '❌'} {p['icon']} {p['name']}: <b>{cnt}</b>")
    lines.append(f"\n━━━━━━━━━━━━━━━━━━\n📦 សរុប: <b>{total}</b>")
    update.message.reply_text("🗃 <b>Stock:</b>\n" + "\n".join(lines), parse_mode="HTML")

# ═══ ADD PRODUCT ═══
# ═══ EMOJI LIST FOR PRODUCT ICON ═══
EMOJI_LIST = [
    ["🎬","📺","🎵","🎮","🎯"],
    ["🤖","🧠","💡","🔥","⚡"],
    ["🛡","🔑","💎","🌟","👑"],
    ["📱","💻","🖥","🗂","📦"],
    ["🎁","🛒","💳","💰","🏆"],
]

def emoji_kb():
    btns = [[InlineKeyboardButton(e, callback_data=f"icon:{e}") for e in row] for row in EMOJI_LIST]
    btns.append([InlineKeyboardButton("✏️ វាយផ្ទាល់", callback_data="icon:custom")])
    return InlineKeyboardMarkup(btns)

def start_addprod(update):
    waiting[update.message.chat_id] = {"step": "ap_name"}
    update.message.reply_text(
        "➕ <b>Add Product</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "វាយឈ្មោះ Product:\n"
        "ឧ: <code>Netflix Premium</code>",
        parse_mode="HTML", reply_markup=cancel_kb())

def handle_addprod(update, context) -> bool:
    uid = update.message.chat_id
    text = update.message.text.strip() if update.message.text else ""
    w = waiting.get(uid, {})
    if not w.get("step","").startswith("ap_"): return False
    if text == "❌ Cancel": waiting.pop(uid, None); update.message.reply_text("❌ បោះបង់", reply_markup=admin_kb()); return True

    if w["step"] == "ap_name":
        waiting[uid] = {"step": "ap_icon", "name": text}
        # ផ្ញើ 2 messages: ១-text confirmation, ២-inline emoji keyboard
        update.message.reply_text(
            f"✅ ឈ្មោះ: <b>{text}</b>",
            parse_mode="HTML")
        update.message.reply_text(
            f"📌 ជ្រើស <b>Emoji Icon</b>:",
            parse_mode="HTML", reply_markup=emoji_kb()); return True

    if w["step"] == "ap_icon_custom":
        # 1. Telegram Premium custom_emoji
        entities = update.message.entities or []
        custom_id = None
        icon_text = None
        for ent in entities:
            if ent.type == "custom_emoji":
                custom_id = ent.custom_emoji_id
                icon_text = text[ent.offset: ent.offset + ent.length]
                break

        if custom_id:
            waiting[uid] = {**w, "step": "ap_desc", "icon": icon_text, "custom_emoji_id": custom_id}
            update.message.reply_text(
                f"\u2705 Icon: {icon_text}\n\n"
                f"\U0001f4dd \u179c\u17b6\u1799 <b>Description</b> \u1781\u17d2\u179b\u17b8\u17c6:\n"
                f"\u17a7: <code>Netflix HD Shared Account</code>\n"
                f"(\u17a2\u17bc\u179a \u179c\u17b6\u1799 <code>-</code> \u178a\u17be\u1798\u17d2\u1794\u17b8\u179a\u17c6\u179b\u1784)",
                parse_mode="HTML"); return True

        # 2. Normal emoji from phone keyboard
        cleaned = text.strip()
        icon = None
        for ch in cleaned:
            cp = ord(ch)
            if cp in (0x200D, 0xFE0F, 0x20E3) or (0x1F3FB <= cp <= 0x1F3FF):
                continue
            if (0x1F000 <= cp <= 0x1FAFF) or (0x2600 <= cp <= 0x27BF) or (0x2300 <= cp <= 0x27FF):
                icon = ch; break

        if not icon:
            update.message.reply_text(
                "\u274c \u179f\u17bc\u1798\u178a\u17b6\u1780 <b>Emoji</b> \u1798\u17c2\u1793\u17c2!\n"
                "\u2022 Emoji \u17b7\u179b\u17be\u178f\u17d2\u179a\u1798\u178f\u17b6: <code>\U0001f3ac</code> <code>\U0001f916</code> <code>\U0001f4fa</code>\n"
                "\u2022 \u17a2\u17bc\u179a Telegram Premium emoji",
                parse_mode="HTML"); return True

        waiting[uid] = {**w, "step": "ap_desc", "icon": icon}
        update.message.reply_text(
            f"\u2705 Icon: {icon}\n\n"
            f"\U0001f4dd \u179c\u17b6\u1799 <b>Description</b> \u1781\u17d2\u179b\u17b8\u17c6:\n"
            f"\u17a7: <code>Netflix HD Shared Account</code>\n"
            f"(\u17a2\u17bc\u179a \u179c\u17b6\u1799 <code>-</code> \u178a\u17be\u1798\u17d2\u1794\u17b8\u179a\u17c6\u179b\u1784)",
            parse_mode="HTML"); return True

    if w["step"] == "ap_icon":
        # Fallback if somehow text arrives at ap_icon step
        return True

    if w["step"] == "ap_desc":
        desc = "" if text == "-" else text
        waiting[uid] = {**w, "step": "ap_price", "desc": desc}
        update.message.reply_text(
            f"✅ Description: <b>{desc or '(គ្មាន)'}</b>\n\n"
            f"💰 វាយ<b>តម្លៃ</b> USD:\n"
            f"ឧ: <code>3.50</code>",
            parse_mode="HTML"); return True

    if w["step"] == "ap_price":
        try:
            price = float(text.replace("$","").strip())
            pid = "p" + str(int(time.time()))[-6:]
            products.append({
                "id": pid,
                "name": w["name"],
                "icon": w.get("icon", "🛍"),
                "desc": w.get("desc", ""),
                "plans": [{"label": "Standard", "price": price}]
            })
            save(PRODUCTS_FILE, products)
            waiting.pop(uid, None)
            update.message.reply_text(
                f"✅ <b>បានបន្ថែម Product!</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"{w.get('icon','🛍')} <b>{w['name']}</b>\n"
                f"💰 ${price:.2f}",
                parse_mode="HTML", reply_markup=admin_kb())
        except:
            update.message.reply_text("❌ តម្លៃខុស! វាយជា USD\nឧ: <code>3.50</code>", parse_mode="HTML")
        return True
    return False

# ═══ ADD STOCK ═══
def start_addstock(update, pid=None):
    uid = update.message.chat_id
    if not pid:
        rows = [[KeyboardButton(f"{p['icon']} {p['name']}")] for p in products]
        rows.append([KeyboardButton("❌ Cancel")])
        waiting[uid] = {"step": "as_pick"}
        update.message.reply_text("➕ <b>Add Stock</b>\nជ្រើស Product:", parse_mode="HTML", reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True))
    else:
        prod = next((p for p in products if p["id"] == pid), None)
        if prod:
            waiting[uid] = {"step": "as_input", "prod_id": pid}
            update.message.reply_text(f"➕ Stock: {prod['icon']} {prod['name']}\nផ្ញើ JSON:\n<code>{{\"email\":\"x@gmail.com\",\"password\":\"pass\"}}</code>\nវាយ <code>done</code> ពេលចប់", parse_mode="HTML", reply_markup=cancel_kb())

def handle_addstock(update, context) -> bool:
    uid = update.message.chat_id
    text = update.message.text.strip()
    w = waiting.get(uid, {})
    if not w.get("step","").startswith("as_"): return False
    if text == "❌ Cancel": waiting.pop(uid, None); update.message.reply_text("❌ បោះបង់", reply_markup=admin_kb()); return True
    
    if w["step"] == "as_pick":
        prod = find_prod(text)
        if not prod: update.message.reply_text("❌ Not found"); return True
        waiting[uid] = {"step": "as_input", "prod_id": prod["id"]}
        update.message.reply_text(f"➕ Stock: {prod['icon']} {prod['name']}\nផ្ញើ JSON:\n<code>{{\"email\":\"x@gmail.com\",\"password\":\"pass\"}}</code>\nវាយ <code>done</code> ពេលចប់", parse_mode="HTML", reply_markup=cancel_kb()); return True
    
    if w["step"] == "as_input":
        if text.lower() == "done":
            pid   = w["prod_id"]
            total = len(stock.get(pid, []))
            prod  = next((p for p in products if p["id"] == pid), {"name":"?","icon":"📦"})
            waiting[uid] = {"step": "broadcast_confirm", "prod_id": pid, "added": 0, "total": total}
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ ផ្ញើ Broadcast", callback_data=f"bcast:yes:{pid}"),
                InlineKeyboardButton("❌ Skip",            callback_data="bcast:no"),
            ]])
            update.message.reply_text(
                f"✅ Done! Stock: <b>{total}</b>\n\n📢 Broadcast restock ទៅ users?",
                parse_mode="HTML", reply_markup=kb)
            return True
        try:
            acc = json.loads(text)
            stock.setdefault(w["prod_id"], []).append(acc)
            save(STOCK_FILE, stock)
            update.message.reply_text(f"✅ Added! Stock: <b>{len(stock[w['prod_id']])}</b>", parse_mode="HTML")
        except: update.message.reply_text("❌ JSON ខុស!", parse_mode="HTML")
        return True
    return False

# ═══ BULK UPLOAD ═══
def start_bulk(update):
    uid = update.message.chat_id
    rows = [[KeyboardButton(f"{p['icon']} {p['name']}")] for p in products]
    rows.append([KeyboardButton("❌ Cancel")])
    waiting[uid] = {"step": "bulk_pick"}
    update.message.reply_text("📤 <b>Bulk Upload</b>\nជ្រើស Product បន្ទាប់មក Upload File:", parse_mode="HTML", reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True))

def handle_bulk_doc(update, context):
    uid = update.message.chat_id
    if uid != ADMIN_ID: return
    w = waiting.get(uid, {})
    # ── BG upload ──
    if w.get("step") == "bg_upload":
        photo = update.message.photo[-1] if update.message.photo else None
        doc2  = update.message.document if update.message.document else None
        try:
            if photo:   fid = photo.file_id
            elif doc2 and doc2.mime_type and "image" in doc2.mime_type: fid = doc2.file_id
            else: update.message.reply_text("❌ ផ្ញើ រូបភាព!"); return
            context.bot.get_file(fid).download(BG_FILE)
            waiting.pop(uid, None)
            update.message.reply_text("✅ <b>Background update ហើយ!</b>", parse_mode="HTML", reply_markup=admin_kb())
        except Exception as e:
            update.message.reply_text(f"❌ Error: {e}")
        return
    if w.get("step") != "bulk_wait_file": return
    doc = update.message.document
    fname = doc.file_name.lower()
    if not (fname.endswith('.json') or fname.endswith('.txt')):
        update.message.reply_text("❌ សូម Upload .json ឬ .txt")
        return
    try:
        content = context.bot.get_file(doc.file_id).download_as_bytearray().decode('utf-8')
        accounts = []
        if fname.endswith('.json'):
            try:
                data = json.loads(content)
                accounts = data if isinstance(data, list) else [data]
            except:
                # Fallback: JSONL format (one JSON per line)
                for line in content.strip().split('\n'):
                    line = line.strip()
                    if not line: continue
                    try:
                        obj = json.loads(line)
                        accounts.append(obj)
                    except:
                        for sep in ['|', ':']:
                            if sep in line:
                                parts = line.split(sep, 1)
                                if len(parts) == 2:
                                    accounts.append({"email": parts[0].strip(), "password": parts[1].strip()})
                                    break
        else:
            lines = content.strip().split('\n')
            for line in lines:
                line = line.strip()
                if not line: continue
                try:
                    accounts.append(json.loads(line))
                except:
                    # Support: email|password  or  email:password
                    for sep in ['|', ':']:
                        if sep in line:
                            parts = line.split(sep, 1)
                            if len(parts) == 2:
                                accounts.append({"email": parts[0].strip(), "password": parts[1].strip()})
                                break
        if not accounts:
            update.message.reply_text("❌ រកមិនឃើញ account")
            return
        pid = w["prod_id"]
        if pid not in stock:
            stock[pid] = []
        stock[pid].extend(accounts)
        save(STOCK_FILE, stock)
        waiting.pop(uid, None)
        prod = next((p for p in products if p["id"] == pid), {"name":"?","icon":"📦"})
        price = prod.get("plans",[{"price":0}])[0]["price"]
        msg = (
            f"✅ បន្ថែម <b>{len(accounts)}</b> accounts\n"
            f"📦 Stock សរុប: <b>{len(stock[pid])}</b>\n\n"
            f"📢 Broadcast restock ទៅ users ទាំងអស់?"
        )
        waiting[uid] = {
            "step": "broadcast_confirm",
            "prod_id": pid,
            "added": len(accounts),
            "total": len(stock[pid]),
        }
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ ផ្ញើ Broadcast", callback_data=f"bcast:yes:{pid}"),
            InlineKeyboardButton("❌ Skip",            callback_data="bcast:no"),
        ]])
        update.message.reply_text(msg, parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        update.message.reply_text(f"❌ Error: {e}")

def handle_bulk_pick(update, context) -> bool:
    uid = update.message.chat_id
    text = update.message.text.strip()
    w = waiting.get(uid, {})
    if w.get("step") != "bulk_pick": return False
    if text == "❌ Cancel": waiting.pop(uid, None); update.message.reply_text("❌ បោះបង់", reply_markup=admin_kb()); return True
    prod = find_prod(text)
    if not prod: update.message.reply_text("❌ Not found"); return True
    waiting[uid] = {"step": "bulk_wait_file", "prod_id": prod["id"]}
    update.message.reply_text(f"📤 Upload File សម្រាប់: {prod['icon']} {prod['name']}\nFormat: .json (array) ឬ .txt (json lines ឬ email|password)", parse_mode="HTML", reply_markup=cancel_kb())
    return True

# ═══ DEL PRODUCT ═══
def start_delprod(update):
    rows = [[KeyboardButton(f"🗑 {p['icon']} {p['name']}")] for p in products]
    rows.append([KeyboardButton("❌ Cancel")])
    waiting[update.message.chat_id] = {"step": "dp_pick"}
    update.message.reply_text("🗑 ជ្រើស Product ដើម្បីលុប:", reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True))

def handle_delprod(update, context) -> bool:
    uid = update.message.chat_id
    text = update.message.text.strip()
    if waiting.get(uid, {}).get("step") != "dp_pick": return False
    if text == "❌ Cancel": waiting.pop(uid, None); update.message.reply_text("❌ បោះបង់", reply_markup=admin_kb()); return True
    clean = text[2:].strip() if text.startswith("🗑") else text
    prod = find_prod(clean)
    if prod:
        pid        = prod["id"]
        prod_stock = stock.pop(pid, [])
        products.remove(prod)
        save(PRODUCTS_FILE, products)
        save(STOCK_FILE, stock)
        waiting.pop(uid, None)
        # Export remaining stock as JSON file
        if prod_stock:
            fname   = f"deleted_{pid}_stock.json"
            content = json.dumps(prod_stock, ensure_ascii=False, indent=2).encode("utf-8")
            buf     = io.BytesIO(content); buf.name = fname
            update.message.reply_document(
                document=buf,
                filename=fname,
                caption=f"✅ លុប <b>{prod['name']}</b> ហើយ!\n📦 Stock នៅសល់: <b>{len(prod_stock)}</b> accounts",
                parse_mode="HTML",
                reply_markup=admin_kb())
        else:
            update.message.reply_text(f"✅ លុប <b>{prod['name']}</b> ហើយ! (Stock ទទេ)", parse_mode="HTML", reply_markup=admin_kb())
    return True


# ═══ ADD BALANCE (Admin → User) ═══
def start_addbal(update):
    uid = update.message.chat_id
    rows = []
    for uid_str, info in list(users_db.items())[-20:]:
        name = info.get("name","?")
        uname = f"@{info['username']}" if info.get("username") else f"#{uid_str}"
        rows.append([KeyboardButton(f"👤 {name} {uname}")])
    rows.append([KeyboardButton("❌ Cancel")])
    waiting[uid] = {"step": "ab_pick_user"}
    update.message.reply_text(
        "💸 <b>បញ្ចូលលុយឱ្យ User</b>\nជ្រើស User:",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True))

def handle_addbal(update, context) -> bool:
    uid = update.message.chat_id
    text = update.message.text.strip()
    w = waiting.get(uid, {})
    if not w.get("step","").startswith("ab_"): return False
    if text == "❌ Cancel":
        waiting.pop(uid, None)
        update.message.reply_text("❌ បោះបង់", reply_markup=admin_kb()); return True

    if w["step"] == "ab_pick_user":
        target_uid = None
        for uid_str, info in users_db.items():
            name = info.get("name","?")
            uname = f"@{info['username']}" if info.get("username") else f"#{uid_str}"
            if text == f"👤 {name} {uname}":
                target_uid = uid_str; break
        if not target_uid:
            update.message.reply_text("❌ រកមិនឃើញ User"); return True
        waiting[uid] = {"step": "ab_amount", "target_uid": target_uid}
        info = users_db[target_uid]
        cur_bal = bal(int(target_uid))
        update.message.reply_text(
            f"👤 <b>{info.get('name','?')}</b>\n"
            f"💰 Balance បច្ចុប្បន្ន: <b>${cur_bal:.2f}</b>\n\n"
            f"វាយចំនួន USD ដើម្បីបញ្ចូល:\nឧ: <code>5.00</code>",
            parse_mode="HTML", reply_markup=cancel_kb()); return True

    if w["step"] == "ab_amount":
        try:
            amt = float(text.replace("$","").strip())
            if amt <= 0: raise ValueError
            target_uid = w["target_uid"]
            add_bal(int(target_uid), amt)
            info = users_db.get(target_uid, {})
            new_balance = bal(int(target_uid))
            waiting.pop(uid, None)
            update.message.reply_text(
                f"✅ <b>បញ្ចូលលុយបានសម្រេច!</b>\n"
                f"👤 {info.get('name','?')}\n"
                f"💸 +${amt:.2f}\n"
                f"💰 Balance ថ្មី: <b>${new_balance:.2f}</b>",
                parse_mode="HTML", reply_markup=admin_kb())
            try:
                context.bot.send_message(
                    int(target_uid),
                    f"🎉 <b>Admin បានបញ្ចូលលុយ!</b>\n"
                    f"💸 +${amt:.2f}\n"
                    f"💰 Balance: <b>${new_balance:.2f}</b>",
                    parse_mode="HTML")
            except: pass
        except:
            update.message.reply_text("❌ ចំនួនខុស!\nឧ: <code>5.00</code>", parse_mode="HTML")
        return True
    return False

# ═══ EDIT PRICE ═══
def start_editprice(update):
    uid = update.message.chat_id
    rows = [[KeyboardButton(f"{p['icon']} {p['name']}")] for p in products]
    rows.append([KeyboardButton("❌ Cancel")])
    waiting[uid] = {"step": "ep_pick"}
    update.message.reply_text(
        "✏️ <b>កែតម្លៃ Product</b>\nជ្រើស Product:",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True))

def handle_editprice(update, context) -> bool:
    uid = update.message.chat_id
    text = update.message.text.strip()
    w = waiting.get(uid, {})
    if not w.get("step","").startswith("ep_"): return False
    if text == "❌ Cancel":
        waiting.pop(uid, None)
        update.message.reply_text("❌ បោះបង់", reply_markup=admin_kb()); return True

    if w["step"] == "ep_pick":
        prod = find_prod(text)
        if not prod: update.message.reply_text("❌ រកមិនឃើញ"); return True
        waiting[uid] = {"step": "ep_plan", "prod_id": prod["id"]}
        if len(prod["plans"]) == 1:
            waiting[uid] = {"step": "ep_price", "prod_id": prod["id"], "plan_idx": 0}
            update.message.reply_text(
                f"{prod['icon']} <b>{prod['name']}</b>\n"
                f"💰 តម្លៃបច្ចុប្បន្ន: <b>${prod['plans'][0]['price']:.2f}</b>\n\n"
                f"វាយតម្លៃថ្មី USD:\nឧ: <code>3.50</code>",
                parse_mode="HTML", reply_markup=cancel_kb())
        else:
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(f"{p['label']} — ${p['price']:.2f}", callback_data=f"ep:{prod['id']}:{i}")]
                for i, p in enumerate(prod["plans"])
            ])
            update.message.reply_text(
                f"{prod['icon']} <b>{prod['name']}</b>\nជ្រើស Plan ដើម្បីកែ:",
                parse_mode="HTML", reply_markup=kb)
        return True

    if w["step"] == "ep_price":
        try:
            new_price = float(text.replace("$","").strip())
            if new_price <= 0: raise ValueError
            prod = next((p for p in products if p["id"] == w["prod_id"]), None)
            old_price = prod["plans"][w["plan_idx"]]["price"]
            prod["plans"][w["plan_idx"]]["price"] = new_price
            save(PRODUCTS_FILE, products)
            waiting.pop(uid, None)
            update.message.reply_text(
                f"✅ <b>កែតម្លៃបានសម្រេច!</b>\n"
                f"{prod['icon']} <b>{prod['name']}</b>\n"
                f"💰 ${old_price:.2f} → <b>${new_price:.2f}</b>",
                parse_mode="HTML", reply_markup=admin_kb())
        except:
            update.message.reply_text("❌ តម្លៃខុស!\nឧ: <code>3.50</code>", parse_mode="HTML")
        return True
    return False

# ═══ MAIN HANDLER ═══
def handle_message(update: Update, context: CallbackContext):
    uid = update.message.chat_id
    text = update.message.text.strip() if update.message.text else ""
    if uid != ADMIN_ID: track_user(update)
    
    if uid == ADMIN_ID and update.message.text:
        if handle_bulk_pick(update, context): return
        if handle_addprod(update, context): return
        if handle_addstock(update, context): return
        if handle_delprod(update, context): return
        if handle_addbal(update, context): return
        if handle_editprice(update, context): return
    
    if handle_wallet(update, context): return
    
    if text == "🛍 Products":
        update.message.reply_text("🛍 <b>ជ្រើស Product:</b>", parse_mode="HTML", reply_markup=products_kb()); return
    if text in ("📦 My Orders", "📦 All Orders"): show_orders(update, uid); return
    if text == "💰 Wallet": show_wallet(update, uid); return
    if text == "💬 Contact": update.message.reply_text("📩 @smos_sne1"); return
    if text == "ℹ️ About":
        update.message.reply_text("🛍 <b>Kairozen Shop v34</b>\n━━━━━━━━━━━━━━━━━━\nDigital Accounts · KHQR Payment\nWallet · Auto-deliver · Bulk Upload\n━━━━━━━━━━━━━━━━━━\n📩 Support: @smos_sne1", parse_mode="HTML"); return
    
    if uid == ADMIN_ID:
        if text == "➕ Add Product": start_addprod(update); return
        if text == "🗑 Del Product": start_delprod(update); return
        if text == "✏️ Edit Price": start_editprice(update); return
        if text == "💸 Add Balance": start_addbal(update); return
        if text == "➕ Add Stock": start_addstock(update); return
        if text == "📤 Bulk Upload": start_bulk(update); return
        if text == "🖼 QR Background":
            waiting[uid] = {"step": "bg_upload"}
            has_bg = "✅ មាន background" if os.path.exists(BG_FILE) else "❌ គ្មាន"
            update.message.reply_text(
                f"🖼 <b>KHQR Background</b>\n{has_bg}\nផ្ញើ <b>រូបភាព</b> ដើម្បី update:",
                parse_mode="HTML", reply_markup=cancel_kb())
            return
        if text == "📊 Stats": show_stats(update); return
        if text == "🗃 Stock": show_stock(update); return
        if text == "🔄 Refresh":
            do_refresh()
            update.message.reply_text("✅ Refreshed!", reply_markup=admin_kb()); return

def cmd_addstock(update, context):
    if update.message.chat_id == ADMIN_ID:
        start_addstock(update, context.args[0] if context.args else None)

def cmd_myorders(update: Update, context: CallbackContext):
    uid = update.message.chat_id
    track_user(update)
    show_orders(update, uid)

def cmd_balance(update: Update, context: CallbackContext):
    uid = update.message.chat_id
    track_user(update)
    update.message.reply_text(f"💰 Balance: <b>${bal(uid):.2f}</b>", parse_mode="HTML")

def cmd_broadcast(update: Update, context: CallbackContext):
    if update.message.chat_id != ADMIN_ID: return
    if not context.args:
        update.message.reply_text("Usage: /broadcast Your message here"); return
    msg = " ".join(context.args)
    update.message.reply_text(f"📢 Broadcasting:\n{msg}\n\nConfirm?",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Send", callback_data=f"custom_bcast:yes"),
            InlineKeyboardButton("❌ Cancel", callback_data="custom_bcast:no"),
        ]]))
    waiting[ADMIN_ID] = {"step": "custom_bcast_confirm", "msg": msg}

# ═══ CHANNEL NOTIFY ═══
def notify_channel(bot, prod, added: int, total: int):
    """ផ្ញើ restock notification ទៅ Telegram channel"""
    price     = prod.get("plans", [{"price": 0}])[0]["price"]
    plans_txt = "\n".join(
        f"   💰 {pl['label']} — <b>${pl['price']:.2f}</b>"
        for pl in prod.get("plans", [])
    )
    msg = (
        f"🔔 <b>RESTOCK ALERT!</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{prod['icon']} <b>{prod['name']}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📦 Stock ថ្មី: <b>+{added}</b>\n"
        f"📊 Stock សរុប: <b>{total}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{plans_txt}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🛒 ចុចទិញឥឡូវ 👇"
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(f"🛍️ ទិញ {prod['name']}", url=f"https://t.me/{bot.get_me().username}?start=buy_{prod['id']}")
    ]])
    try:
        bot.send_message(CHANNEL_ID, msg, parse_mode="HTML", reply_markup=kb)
        logger.info(f"[Channel] Restock notify sent for {prod['name']}")
    except Exception as e:
        logger.warning(f"[Channel] Failed to notify: {e}")


def do_broadcast(bot, msg: str, reply_markup=None):
    sent = 0
    failed = 0
    for uid_str in list(users_db.keys()):
        try:
            bot.send_message(
                int(uid_str), msg,
                parse_mode="HTML",
                reply_markup=reply_markup
            )
            sent += 1
            time.sleep(0.05)  # avoid flood
        except Exception as e:
            logger.warning(f"[Broadcast] uid={uid_str} failed: {e}")
            failed += 1
    logger.info(f"[Broadcast] sent={sent} failed={failed}")
    try:
        bot.send_message(ADMIN_ID,
            f"📢 Broadcast Done!\n✅ Sent: {sent}\n❌ Failed: {failed}")
    except: pass

# ═══ FLASK ═══
flask_app = Flask(__name__)
@flask_app.route("/health")
def health(): return jsonify({"status": "ok"}), 200

# ═══ MAIN ═══
def main():
    global bot_ref
    updater = Updater(TOKEN, use_context=True)
    dp      = updater.dispatcher
    bot_ref = updater.bot
    
    dp.add_handler(CommandHandler("start",     cmd_start))
    dp.add_handler(CommandHandler("addstock",  cmd_addstock))
    dp.add_handler(CommandHandler("myorders",  cmd_myorders))
    dp.add_handler(CommandHandler("balance",   cmd_balance))
    dp.add_handler(CommandHandler("broadcast", cmd_broadcast))
    dp.add_handler(CallbackQueryHandler(handle_callback))
    dp.add_handler(MessageHandler(Filters.document | Filters.photo, handle_bulk_doc))
    dp.add_handler(MessageHandler(Filters.text & ~Filters.command, handle_message))
    
    threading.Thread(target=lambda: flask_app.run(host="0.0.0.0", port=FLASK_PORT, debug=False, use_reloader=False), daemon=True).start()
    logger.info("🚀 Kairozen Shop v34 started! Bulk Upload ready!")
    updater.start_polling(drop_pending_updates=True)
    updater.idle()

if __name__ == "__main__":
    main()
