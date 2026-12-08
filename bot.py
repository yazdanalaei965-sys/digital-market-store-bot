"""
Digital Market Telegram Shop Bot
Requires: python-telegram-bot>=20,<23
Run:
    pip install "python-telegram-bot>=20,<23"
    export BOT_TOKEN="9290334894:AAEz8jznJYO8Z9JxlIOeXAsn7Y5lxdHtGxE "
    export ADMIN_ID="8808334623"
    python bot_advanced.py

Optional:
    DB_PATH=shop.db
    SUPPORT_USERNAME=your_support_username
    CURRENCY_LABEL=تومان
"""

import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from html import escape

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@")
DB_PATH = os.getenv("DB_PATH", "shop.db")
CURRENCY_LABEL = os.getenv("CURRENCY_LABEL", "تومان")

if not ADMIN_ID_RAW.isdigit():
    raise RuntimeError("ADMIN_ID must be set to your numeric Telegram user ID.")
ADMIN_ID = int(ADMIN_ID_RAW)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

CATEGORIES = {
    "powerbank": "🔋 پاوربانک",
    "handsfree": "🎧 هندزفری",
    "charger": "🔌 شارژر",
    "cable": "🔗 کابل",
    "case": "📱 قاب گوشی",
    "glass": "🛡 گلس",
    "speaker": "🔊 اسپیکر",
    "other": "📦 سایر محصولات",
}

ORDER_STATUSES = {
    "pending": "در انتظار بررسی",
    "confirmed": "تأیید شده",
    "processing": "در حال آماده‌سازی",
    "shipped": "ارسال شده",
    "delivered": "تحویل شده",
    "cancelled": "لغو شده",
}
STATUS_TRANSITIONS = {
    "pending": {"confirmed", "cancelled"},
    "confirmed": {"processing", "cancelled"},
    "processing": {"shipped", "cancelled"},
    "shipped": {"delivered"},
    "delivered": set(),
    "cancelled": set(),
}


@contextmanager
def db_session():
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db():
    with db_session() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                price TEXT NOT NULL,
                description TEXT DEFAULT '',
                category TEXT,
                stock INTEGER NOT NULL DEFAULT 0 CHECK(stock >= 0),
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS cart_items (
                user_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL CHECK(quantity > 0),
                PRIMARY KEY(user_id, product_id),
                FOREIGN KEY(product_id) REFERENCES products(id)
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                address TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                total INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                product_id INTEGER,
                product_name TEXT NOT NULL,
                unit_price INTEGER NOT NULL,
                quantity INTEGER NOT NULL,
                FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS checkout_drafts (
                user_id INTEGER PRIMARY KEY,
                step TEXT NOT NULL,
                customer_name TEXT,
                phone TEXT,
                address TEXT
            );
            """
        )

        # Migrate databases created by the earlier bot version.
        product_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(products)")
        }
        if "stock" not in product_columns:
            db.execute(
                "ALTER TABLE products ADD COLUMN stock INTEGER NOT NULL DEFAULT 0"
            )
        if "active" not in product_columns:
            db.execute(
                "ALTER TABLE products ADD COLUMN active INTEGER NOT NULL DEFAULT 1"
            )


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == ADMIN_ID)


def main_keyboard():
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🛍 مشاهده محصولات", callback_data="categories")],
            [InlineKeyboardButton("🛒 سبد خرید", callback_data="cart")],
            [InlineKeyboardButton("📦 سفارش‌های من", callback_data="myorders")],
            [InlineKeyboardButton("☎️ پشتیبانی", callback_data="support")],
        ]
    )


def admin_keyboard():
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📦 سفارش‌های اخیر", callback_data="adm_orders")],
            [InlineKeyboardButton("➕ راهنمای افزودن محصول", callback_data="adm_addhelp")],
            [InlineKeyboardButton("📊 موجودی محصولات", callback_data="adm_stock")],
            [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="home")],
        ]
    )


def normalize_digits(value: str) -> str:
    translation = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return value.translate(translation)


def parse_price(value: str):
    normalized = normalize_digits(value).replace(",", "").replace("٬", "").strip()
    if not normalized.isdigit():
        return None
    amount = int(normalized)
    return amount if amount > 0 else None


def normalize_category(value: str):
    value = value.strip()
    if value in CATEGORIES:
        return CATEGORIES[value]
    for label in CATEGORIES.values():
        if value == label:
            return label
    return None


def money(value: int) -> str:
    return f"{value:,} {CURRENCY_LABEL}"


def safe_text(value, limit=3500):
    return escape(str(value or ""))[:limit]


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("legacy_order", None)
    await update.message.reply_text(
        "به فروشگاه دیجیتال مارکت خوش آمدید ❤️\n\n"
        "برای مشاهده محصولات یا پیگیری سفارش از منوی زیر استفاده کنید.",
        reply_markup=main_keyboard(),
    )


async def categories(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    keyboard = [
        [InlineKeyboardButton(title, callback_data=f"cat_{key}")]
        for key, title in CATEGORIES.items()
    ]
    keyboard.append([InlineKeyboardButton("⬅️ منوی اصلی", callback_data="home")])
    await query.message.reply_text(
        "📂 دسته‌بندی محصولات:", reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def show_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    key = query.data.removeprefix("cat_")
    if key not in CATEGORIES:
        await query.message.reply_text("دسته‌بندی معتبر نیست.")
        return

    with db_session() as db:
        items = db.execute(
            """
            SELECT id, name, price, description, stock
            FROM products
            WHERE category=? AND active=1
            ORDER BY id DESC
            """,
            (CATEGORIES[key],),
        ).fetchall()

    await query.message.reply_text(f"📂 {CATEGORIES[key]}")
    if not items:
        await query.message.reply_text("فعلاً محصولی در این دسته ثبت نشده است.")
        return

    for item in items:
        price = parse_price(str(item["price"]))
        price_text = money(price) if price is not None else safe_text(item["price"])
        description = safe_text(item["description"] or "ندارد", 700)
        stock = item["stock"]
        if stock <= 0:
            text = (
                f"📱 <b>{safe_text(item['name'], 150)}</b>\n"
                f"💰 قیمت: {price_text}\n"
                f"📝 توضیحات: {description}\n"
                "⛔️ ناموجود"
            )
            markup = None
        else:
            text = (
                f"📱 <b>{safe_text(item['name'], 150)}</b>\n"
                f"💰 قیمت: {price_text}\n"
                f"📝 توضیحات: {description}\n"
                f"📦 موجودی: {stock}"
            )
            markup = InlineKeyboardMarkup(
                [[InlineKeyboardButton("➕ افزودن به سبد خرید", callback_data=f"add_{item['id']}")]]
            )
        await query.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=markup
        )


async def add_to_cart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try:
        product_id = int(query.data.split("_", 1)[1])
    except (ValueError, IndexError):
        await query.message.reply_text("شناسه محصول نامعتبر است.")
        return

    user_id = update.effective_user.id
    with db_session() as db:
        product = db.execute(
            "SELECT id, name, stock, active FROM products WHERE id=?",
            (product_id,),
        ).fetchone()
        if not product or not product["active"]:
            await query.message.reply_text("این محصول در دسترس نیست.")
            return
        if product["stock"] < 1:
            await query.message.reply_text("موجودی این محصول تمام شده است.")
            return
        current = db.execute(
            "SELECT quantity FROM cart_items WHERE user_id=? AND product_id=?",
            (user_id, product_id),
        ).fetchone()
        quantity = current["quantity"] + 1 if current else 1
        if quantity > product["stock"]:
            await query.message.reply_text("تعداد درخواستی بیشتر از موجودی انبار است.")
            return
        db.execute(
            """
            INSERT INTO cart_items(user_id, product_id, quantity)
            VALUES(?, ?, ?)
            ON CONFLICT(user_id, product_id)
            DO UPDATE SET quantity=excluded.quantity
            """,
            (user_id, product_id, quantity),
        )

    await query.message.reply_text(
        f"✅ «{product['name']}» به سبد خرید اضافه شد.",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🛒 مشاهده سبد خرید", callback_data="cart")],
                [InlineKeyboardButton("ادامه خرید", callback_data="categories")],
            ]
        ),
    )


def get_cart(db, user_id):
    return db.execute(
        """
        SELECT c.product_id, c.quantity, p.name, p.price, p.stock, p.active
        FROM cart_items c
        JOIN products p ON p.id=c.product_id
        WHERE c.user_id=?
        ORDER BY p.name
        """,
        (user_id,),
    ).fetchall()


async def show_cart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query:
        await query.answer()
        user_id = update.effective_user.id
        message = query.message
    else:
        user_id = update.effective_user.id
        message = update.message

    with db_session() as db:
        items = get_cart(db, user_id)

    if not items:
        await message.reply_text(
            "🛒 سبد خرید شما خالی است.",
            reply_markup=main_keyboard(),
        )
        return

    lines = ["🛒 <b>سبد خرید شما</b>\n"]
    keyboard = []
    total = 0
    for item in items:
        price = parse_price(str(item["price"]))
        if price is None:
            continue
        subtotal = price * item["quantity"]
        total += subtotal
        lines.append(
            f"• {safe_text(item['name'], 100)} × {item['quantity']} — {money(subtotal)}"
        )
        keyboard.append(
            [
                InlineKeyboardButton("➖", callback_data=f"qty_{item['product_id']}_-"),
                InlineKeyboardButton(
                    f"{item['quantity']} عدد", callback_data="noop"
                ),
                InlineKeyboardButton("➕", callback_data=f"qty_{item['product_id']}_+"),
                InlineKeyboardButton("🗑", callback_data=f"remove_{item['product_id']}"),
            ]
        )

    lines.append(f"\n💰 <b>جمع کل: {money(total)}</b>")
    keyboard.extend(
        [
            [InlineKeyboardButton("✅ ادامه و ثبت سفارش", callback_data="checkout")],
            [InlineKeyboardButton("🧹 خالی کردن سبد", callback_data="clearcart")],
            [InlineKeyboardButton("🛍 ادامه خرید", callback_data="categories")],
        ]
    )
    await message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def change_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try:
        _, product_id_raw, operation = query.data.split("_")
        product_id = int(product_id_raw)
    except ValueError:
        return

    user_id = update.effective_user.id
    with db_session() as db:
        row = db.execute(
            """
            SELECT c.quantity, p.stock, p.active
            FROM cart_items c JOIN products p ON p.id=c.product_id
            WHERE c.user_id=? AND c.product_id=?
            """,
            (user_id, product_id),
        ).fetchone()
        if row:
            new_quantity = row["quantity"] + (1 if operation == "+" else -1)
            if new_quantity <= 0:
                db.execute(
                    "DELETE FROM cart_items WHERE user_id=? AND product_id=?",
                    (user_id, product_id),
                )
            elif new_quantity <= row["stock"] and row["active"]:
                db.execute(
                    "UPDATE cart_items SET quantity=? WHERE user_id=? AND product_id=?",
                    (new_quantity, user_id, product_id),
                )
            else:
                await query.message.reply_text("تعداد درخواستی بیشتر از موجودی است.")
    await show_cart(update, context)


async def remove_from_cart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    product_id = int(query.data.split("_", 1)[1])
    with db_session() as db:
        db.execute(
            "DELETE FROM cart_items WHERE user_id=? AND product_id=?",
            (update.effective_user.id, product_id),
        )
    await show_cart(update, context)


async def clear_cart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("سبد خرید خالی شد.")
    with db_session() as db:
        db.execute("DELETE FROM cart_items WHERE user_id=?", (update.effective_user.id,))
    await query.message.reply_text("🧹 سبد خرید شما خالی شد.")


async def begin_checkout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = update.effective_user.id
    with db_session() as db:
        items = get_cart(db, user_id)
        if not items:
            await query.message.reply_text("سبد خرید شما خالی است.")
            return
        invalid = [item for item in items if not item["active"] or item["stock"] < item["quantity"]]
        if invalid:
            await query.message.reply_text(
                "موجودی یکی از محصولات سبد تغییر کرده است. لطفاً سبد خرید را بررسی کنید."
            )
            return
        db.execute(
            """
            INSERT INTO checkout_drafts(user_id, step)
            VALUES(?, 'name')
            ON CONFLICT(user_id) DO UPDATE SET
                step='name', customer_name=NULL, phone=NULL, address=NULL
            """,
            (user_id,),
        )
    await query.message.reply_text(
        "👤 لطفاً نام و نام خانوادگی خود را وارد کنید.\nبرای لغو از /cancel استفاده کنید."
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with db_session() as db:
        db.execute("DELETE FROM checkout_drafts WHERE user_id=?", (user_id,))
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text("فرایند ثبت سفارش لغو شد.")
    else:
        await update.message.reply_text("فرایند ثبت سفارش لغو شد.")


async def process_customer_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return
    user_id = update.effective_user.id
    value = update.message.text.strip()

    with db_session() as db:
        draft = db.execute(
            "SELECT * FROM checkout_drafts WHERE user_id=?", (user_id,)
        ).fetchone()

    if not draft:
        await update.message.reply_text(
            "برای مشاهده محصولات از /start استفاده کنید."
        )
        return

    if not value:
        await update.message.reply_text("لطفاً مقدار معتبر وارد کنید.")
        return

    step = draft["step"]
    if step == "name":
        if len(value) < 3 or len(value) > 100:
            await update.message.reply_text("نام باید بین ۳ تا ۱۰۰ نویسه باشد.")
            return
        with db_session() as db:
            db.execute(
                "UPDATE checkout_drafts SET customer_name=?, step='phone' WHERE user_id=?",
                (value, user_id),
            )
        await update.message.reply_text("📞 شماره موبایل خود را وارد کنید:")
        return

    if step == "phone":
        phone = normalize_digits(value)
        phone = re.sub(r"[^\d+]", "", phone)
        digits = re.sub(r"\D", "", phone)
        if not 7 <= len(digits) <= 15:
            await update.message.reply_text("شماره معتبر نیست؛ دوباره وارد کنید:")
            return
        with db_session() as db:
            db.execute(
                "UPDATE checkout_drafts SET phone=?, step='address' WHERE user_id=?",
                (phone, user_id),
            )
        await update.message.reply_text("📍 آدرس کامل محل تحویل را وارد کنید:")
        return

    if step == "address":
        if len(value) < 5 or len(value) > 500:
            await update.message.reply_text("لطفاً آدرس کامل‌تری وارد کنید.")
            return

        created_at = now_iso()
        order_id = None
        try:
            with db_session() as db:
                # Re-read cart and stock inside the same transaction as reservation.
                items = get_cart(db, user_id)
                if not items:
                    await update.message.reply_text("سبد خرید خالی است؛ سفارش ثبت نشد.")
                    return

                total = 0
                order_lines = []
                for item in items:
                    price = parse_price(str(item["price"]))
                    if (
                        price is None
                        or not item["active"]
                        or item["quantity"] > item["stock"]
                    ):
                        await update.message.reply_text(
                            "موجودی یا قیمت یکی از محصولات تغییر کرده است؛ سبد را بررسی کنید."
                        )
                        return
                    total += price * item["quantity"]
                    order_lines.append((item, price))

                cursor = db.execute(
                    """
                    INSERT INTO orders(
                        user_id, customer_name, phone, address,
                        status, total, created_at, updated_at
                    ) VALUES(?, ?, ?, ?, 'pending', ?, ?, ?)
                    """,
                    (
                        user_id,
                        draft["customer_name"],
                        draft["phone"],
                        value,
                        total,
                        created_at,
                        created_at,
                    ),
                )
                order_id = cursor.lastrowid

                for item, price in order_lines:
                    # Atomic stock decrement protects against overselling.
                    changed = db.execute(
                        """
                        UPDATE products SET stock=stock-?
                        WHERE id=? AND active=1 AND stock>=?
                        """,
                        (item["quantity"], item["product_id"], item["quantity"]),
                    ).rowcount
                    if changed != 1:
                        raise RuntimeError("Insufficient stock during order creation")
                    db.execute(
                        """
                        INSERT INTO order_items(
                            order_id, product_id, product_name, unit_price, quantity
                        ) VALUES(?, ?, ?, ?, ?)
                        """,
                        (
                            order_id,
                            item["product_id"],
                            item["name"],
                            price,
                            item["quantity"],
                        ),
                    )

                db.execute("DELETE FROM cart_items WHERE user_id=?", (user_id,))
                db.execute("DELETE FROM checkout_drafts WHERE user_id=?", (user_id,))

        except Exception:
            logger.exception("Could not create order for user %s", user_id)
            await update.message.reply_text(
                "ثبت سفارش با خطا روبه‌رو شد. لطفاً دوباره تلاش کنید یا با پشتیبانی تماس بگیرید."
            )
            return

        customer = update.effective_user
        admin_text = (
            f"🛍 <b>سفارش جدید #{order_id}</b>\n\n"
            f"👤 نام: {safe_text(draft['customer_name'])}\n"
            f"📞 تلفن: {safe_text(draft['phone'])}\n"
            f"📍 آدرس: {safe_text(value)}\n"
            f"🆔 شناسه تلگرام: <code>{customer.id}</code>\n"
            f"💰 جمع کل: <b>{money(total)}</b>\n"
            f"📌 وضعیت: {ORDER_STATUSES['pending']}\n\n"
        )
        with db_session() as db:
            saved_items = db.execute(
                "SELECT product_name, unit_price, quantity FROM order_items WHERE order_id=?",
                (order_id,),
            ).fetchall()
        admin_text += "\n".join(
            f"• {safe_text(row['product_name'])} × {row['quantity']} — {money(row['unit_price'] * row['quantity'])}"
            for row in saved_items
        )
        try:
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=admin_text,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("مدیریت سفارش", callback_data=f"adm_order_{order_id}")]]
                ),
            )
        except TelegramError:
            logger.exception("Order #%s saved but admin notification failed", order_id)
            await update.message.reply_text(
                f"سفارش شما با شماره {order_id} ثبت شد، اما اطلاع‌رسانی به مدیر انجام نشد. "
                "لطفاً با پشتیبانی تماس بگیرید."
            )
            return

        await update.message.reply_text(
            f"✅ سفارش شما با شماره <b>#{order_id}</b> ثبت شد.\n"
            "برای پیگیری وضعیت، از بخش «سفارش‌های من» استفاده کنید. ❤️",
            parse_mode=ParseMode.HTML,
            reply_markup=main_keyboard(),
        )
        return

    with db_session() as db:
        db.execute("DELETE FROM checkout_drafts WHERE user_id=?", (user_id,))
    await update.message.reply_text("فرایند سفارش نامعتبر بود. دوباره /start را بزنید.")


async def my_orders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query:
        await query.answer()
        message = query.message
    else:
        message = update.message

    with db_session() as db:
        orders = db.execute(
            """
            SELECT id, status, total, created_at
            FROM orders WHERE user_id=?
            ORDER BY id DESC LIMIT 10
            """,
            (update.effective_user.id,),
        ).fetchall()

    if not orders:
        await message.reply_text("هنوز سفارشی ثبت نکرده‌اید.")
        return

    keyboard = []
    lines = ["📦 <b>آخرین سفارش‌های شما</b>\n"]
    for order in orders:
        status = ORDER_STATUSES.get(order["status"], order["status"])
        lines.append(
            f"• سفارش <b>#{order['id']}</b> — {status} — {money(order['total'])}"
        )
        keyboard.append(
            [InlineKeyboardButton(f"جزئیات سفارش #{order['id']}", callback_data=f"track_{order['id']}")]
        )
    await message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def track_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try:
        order_id = int(query.data.split("_", 1)[1])
    except ValueError:
        await query.message.reply_text("شماره سفارش نامعتبر است.")
        return

    with db_session() as db:
        order = db.execute(
            "SELECT * FROM orders WHERE id=? AND user_id=?",
            (order_id, update.effective_user.id),
        ).fetchone()
        items = db.execute(
            "SELECT product_name, unit_price, quantity FROM order_items WHERE order_id=?",
            (order_id,),
        ).fetchall() if order else []

    if not order:
        await query.message.reply_text("سفارش پیدا نشد.")
        return

    lines = [
        f"📦 <b>جزئیات سفارش #{order_id}</b>",
        f"وضعیت: <b>{ORDER_STATUSES.get(order['status'], order['status'])}</b>",
        f"مبلغ کل: <b>{money(order['total'])}</b>",
        f"تاریخ ثبت: {safe_text(order['created_at'], 40)}",
        "",
    ]
    lines.extend(
        f"• {safe_text(item['product_name'])} × {item['quantity']} — {money(item['unit_price'] * item['quantity'])}"
        for item in items
    )
    await query.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("⛔️ دسترسی غیرمجاز.")
        return
    await update.message.reply_text("⚙️ پنل مدیریت فروشگاه:", reply_markup=admin_keyboard())


async def admin_orders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(update):
        return
    with db_session() as db:
        orders = db.execute(
            "SELECT id, customer_name, total, status FROM orders ORDER BY id DESC LIMIT 20"
        ).fetchall()
    if not orders:
        await query.message.reply_text("هنوز سفارشی ثبت نشده است.")
        return
    keyboard = []
    for order in orders:
        keyboard.append(
            [
                InlineKeyboardButton(
                    f"#{order['id']} | {order['customer_name'][:18]} | {ORDER_STATUSES[order['status']]}",
                    callback_data=f"adm_order_{order['id']}",
                )
            ]
        )
    await query.message.reply_text(
        "📦 سفارش‌های اخیر:", reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def admin_order_detail(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(update):
        return
    try:
        order_id = int(query.data.rsplit("_", 1)[1])
    except ValueError:
        return
    with db_session() as db:
        order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        items = db.execute(
            "SELECT product_name, unit_price, quantity FROM order_items WHERE order_id=?",
            (order_id,),
        ).fetchall() if order else []
    if not order:
        await query.message.reply_text("سفارش پیدا نشد.")
        return

    lines = [
        f"📦 <b>سفارش #{order_id}</b>",
        f"👤 {safe_text(order['customer_name'])}",
        f"📞 {safe_text(order['phone'])}",
        f"📍 {safe_text(order['address'])}",
        f"🆔 <code>{order['user_id']}</code>",
        f"💰 {money(order['total'])}",
        f"وضعیت: <b>{ORDER_STATUSES[order['status']]}</b>",
        "",
    ]
    lines.extend(
        f"• {safe_text(item['product_name'])} × {item['quantity']}"
        for item in items
    )
    buttons = []
    for status in STATUS_TRANSITIONS[order["status"]]:
        buttons.append(
            InlineKeyboardButton(
                f"تغییر به: {ORDER_STATUSES[status]}",
                callback_data=f"setstatus_{order_id}_{status}",
            )
        )
    keyboard = [buttons[i:i + 1] for i in range(len(buttons))]
    keyboard.append([InlineKeyboardButton("⬅️ فهرست سفارش‌ها", callback_data="adm_orders")])
    await query.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def set_order_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(update):
        return
    try:
        _, order_id_raw, new_status = query.data.split("_", 2)
        order_id = int(order_id_raw)
    except ValueError:
        return
    if new_status not in ORDER_STATUSES:
        return

    user_id_to_notify = None
    old_status = None
    with db_session() as db:
        order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            await query.message.reply_text("سفارش پیدا نشد.")
            return
        old_status = order["status"]
        if new_status not in STATUS_TRANSITIONS[old_status]:
            await query.message.reply_text("تغییر وضعیت مجاز نیست.")
            return

        if new_status == "cancelled":
            items = db.execute(
                "SELECT product_id, quantity FROM order_items WHERE order_id=?",
                (order_id,),
            ).fetchall()
            for item in items:
                if item["product_id"] is not None:
                    db.execute(
                        "UPDATE products SET stock=stock+? WHERE id=?",
                        (item["quantity"], item["product_id"]),
                    )

        db.execute(
            "UPDATE orders SET status=?, updated_at=? WHERE id=?",
            (new_status, now_iso(), order_id),
        )
        user_id_to_notify = order["user_id"]

    try:
        await context.bot.send_message(
            chat_id=user_id_to_notify,
            text=(
                f"🔔 وضعیت سفارش #{order_id} تغییر کرد.\n"
                f"وضعیت جدید: {ORDER_STATUSES[new_status]}"
            ),
        )
    except TelegramError:
        logger.exception("Could not notify customer for order #%s", order_id)

    await query.message.reply_text(
        f"✅ وضعیت سفارش #{order_id} به «{ORDER_STATUSES[new_status]}» تغییر کرد."
    )


async def admin_add_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(update):
        return
    await query.message.reply_text(
        "برای افزودن محصول از دستور زیر استفاده کنید:\n\n"
        "/addproduct category | نام محصول | قیمت عددی | توضیحات | موجودی\n\n"
        "نمونه:\n"
        "/addproduct powerbank | پاوربانک ۲۰۰۰۰ | 1250000 | ظرفیت ۲۰۰۰۰ میلی‌آمپر | 12\n\n"
        "دسته‌ها: " + ", ".join(CATEGORIES.keys())
    )


async def add_product(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("⛔️ شما اجازه انجام این کار را ندارید.")
        return
    raw = " ".join(context.args)
    parts = [part.strip() for part in raw.split("|")]
    if len(parts) != 5 or any(not part for part in parts):
        await update.message.reply_text(
            "فرمت صحیح:\n"
            "/addproduct category | نام | قیمت عددی | توضیحات | موجودی\n"
            "نمونه:\n"
            "/addproduct charger | شارژر سریع | 450000 | ۲۵ وات | 20"
        )
        return

    category_input, name, price_raw, description, stock_raw = parts
    category = normalize_category(category_input)
    price = parse_price(price_raw)
    stock_text = normalize_digits(stock_raw).strip()
    if not category:
        await update.message.reply_text("دسته‌بندی معتبر نیست.")
        return
    if not price:
        await update.message.reply_text("قیمت باید عدد صحیح مثبت باشد.")
        return
    if not stock_text.isdigit() or int(stock_text) < 0:
        await update.message.reply_text("موجودی باید عدد صحیح و صفر یا بیشتر باشد.")
        return
    if len(name) > 150 or len(description) > 1000:
        await update.message.reply_text("نام یا توضیحات بیش از حد طولانی است.")
        return

    with db_session() as db:
        db.execute(
            """
            INSERT INTO products(category, name, price, description, stock, active)
            VALUES(?, ?, ?, ?, ?, 1)
            """,
            (category, name, str(price), description, int(stock_text)),
        )
    await update.message.reply_text("✅ محصول با موفقیت ثبت شد.")


async def admin_stock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(update):
        return
    with db_session() as db:
        products = db.execute(
            "SELECT id, name, stock, active FROM products ORDER BY name"
        ).fetchall()
    if not products:
        await query.message.reply_text("محصولی ثبت نشده است.")
        return
    lines = ["📊 <b>وضعیت موجودی</b>\n"]
    for product in products:
        state = "فعال" if product["active"] else "غیرفعال"
        lines.append(
            f"#{product['id']} — {safe_text(product['name'], 100)}: "
            f"{product['stock']} عدد ({state})"
        )
    await query.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
    await query.message.reply_text(
        "برای تغییر موجودی یا فعال/غیرفعال کردن محصول:\n"
        "/setstock product_id | quantity\n"
        "/toggleproduct product_id"
    )


async def set_stock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("⛔️ دسترسی غیرمجاز.")
        return
    parts = " ".join(context.args).split("|")
    if len(parts) != 2:
        await update.message.reply_text("فرمت: /setstock product_id | quantity")
        return
    try:
        product_id = int(parts[0].strip())
        quantity_text = normalize_digits(parts[1].strip())
        quantity = int(quantity_text)
        if product_id <= 0 or quantity < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("شناسه و موجودی باید عدد معتبر باشند.")
        return
    with db_session() as db:
        changed = db.execute(
            "UPDATE products SET stock=? WHERE id=?",
            (quantity, product_id),
        ).rowcount
    await update.message.reply_text(
        "✅ موجودی به‌روزرسانی شد." if changed else "محصول پیدا نشد."
    )


async def toggle_product(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("⛔️ دسترسی غیرمجاز.")
        return
    try:
        product_id = int(context.args[0])
    except (ValueError, IndexError):
        await update.message.reply_text("فرمت: /toggleproduct product_id")
        return
    with db_session() as db:
        product = db.execute(
            "SELECT active FROM products WHERE id=?", (product_id,)
        ).fetchone()
        if not product:
            await update.message.reply_text("محصول پیدا نشد.")
            return
        new_value = 0 if product["active"] else 1
        db.execute(
            "UPDATE products SET active=? WHERE id=?",
            (new_value, product_id),
        )
    await update.message.reply_text(
        "✅ محصول فعال شد." if new_value else "✅ محصول غیرفعال شد."
    )


async def support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if SUPPORT_USERNAME:
        text = f"☎️ پشتیبانی:\n@{SUPPORT_USERNAME}"
    else:
        text = (
            "☎️ برای پشتیبانی با مدیر فروشگاه تماس بگیرید.\n"
            "آیدی پشتیبانی هنوز تنظیم نشده است."
        )
    await query.message.reply_text(text)


async def home(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.message.reply_text("منوی اصلی فروشگاه:", reply_markup=main_keyboard())


async def noop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error(
        "Unhandled exception while processing update",
        exc_info=context.error,
    )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is not set.")

    init_db()
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("addproduct", add_product))
    app.add_handler(CommandHandler("setstock", set_stock))
    app.add_handler(CommandHandler("toggleproduct", toggle_product))

    app.add_handler(CallbackQueryHandler(categories, pattern=r"^categories$"))
    app.add_handler(CallbackQueryHandler(show_category, pattern=r"^cat_"))
    app.add_handler(CallbackQueryHandler(add_to_cart, pattern=r"^add_"))
    app.add_handler(CallbackQueryHandler(show_cart, pattern=r"^cart$"))
    app.add_handler(CallbackQueryHandler(change_quantity, pattern=r"^qty_"))
    app.add_handler(CallbackQueryHandler(remove_from_cart, pattern=r"^remove_"))
    app.add_handler(CallbackQueryHandler(clear_cart, pattern=r"^clearcart$"))
    app.add_handler(CallbackQueryHandler(begin_checkout, pattern=r"^checkout$"))
    app.add_handler(CallbackQueryHandler(my_orders, pattern=r"^myorders$"))
    app.add_handler(CallbackQueryHandler(track_order, pattern=r"^track_"))
    app.add_handler(CallbackQueryHandler(admin_orders, pattern=r"^adm_orders$"))
    app.add_handler(CallbackQueryHandler(admin_order_detail, pattern=r"^adm_order_"))
    app.add_handler(CallbackQueryHandler(set_order_status, pattern=r"^setstatus_"))
    app.add_handler(CallbackQueryHandler(admin_add_help, pattern=r"^adm_addhelp$"))
    app.add_handler(CallbackQueryHandler(admin_stock, pattern=r"^adm_stock$"))
    app.add_handler(CallbackQueryHandler(support, pattern=r"^support$"))
    app.add_handler(CallbackQueryHandler(home, pattern=r"^home$"))
    app.add_handler(CallbackQueryHandler(cancel, pattern=r"^cancel_order$"))
    app.add_handler(CallbackQueryHandler(noop, pattern=r"^noop$"))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, process_customer_message))
    app.add_error_handler(error_handler)

    logger.info("Digital Market advanced bot started.")
    app.run_polling()


if __name__ == "__main__":
    main()
