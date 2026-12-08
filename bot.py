
import logging
import sqlite3
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

TOKEN = "9290334894:AAEz8jznJYO8Z9JxlIOeXAsn7Y5lxdHtGxE"
ADMIN_ID = 8808334623

logging.basicConfig(level=logging.INFO)

db = sqlite3.connect("shop.db", check_same_thread=False)

db.execute("""
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT,
    price TEXT,
    description TEXT
)
""")

columns = [row[1] for row in db.execute(
    "PRAGMA table_info(products)"
).fetchall()]

if "category" not in columns:
    db.execute("ALTER TABLE products ADD COLUMN category TEXT")

db.commit()

CATEGORIES = {
    "powerbank": "🔋 پاوربانک",
    "handsfree": "🎧 هندزفری",
    "charger": "🔌 شارژر",
    "cable": "🔗 کابل",
    "case": "📱 قاب گوشی",
    "glass": "🛡 گلس",
    "speaker": "🔊 اسپیکر",
    "other": "📦 سایر محصولات"
}


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton("🛍 مشاهده دسته‌بندی محصولات",
                              callback_data="categories")],
        [InlineKeyboardButton("☎️ پشتیبانی",
                              callback_data="support")]
    ]

    await update.message.reply_text(
        "به فروشگاه دیجیتال مارکت خوش آمدید ❤️\n\n"
        "برای مشاهده محصولات، دسته موردنظر را انتخاب کنید.",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def categories(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    keyboard = [
        [InlineKeyboardButton(title, callback_data=f"cat_{key}")]
        for key, title in CATEGORIES.items()
    ]

    await query.message.reply_text(
        "📂 دسته‌بندی محصولات:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def show_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    key = query.data.replace("cat_", "", 1)

    if key not in CATEGORIES:
        return

    items = db.execute(
        "SELECT id, name, price, description FROM products WHERE category=?",
        (CATEGORIES[key],)
    ).fetchall()

    await query.message.reply_text(f"📂 {CATEGORIES[key]}")

    if not items:
        await query.message.reply_text(
            "فعلاً محصولی در این دسته ثبت نشده است."
        )
        return

    for pid, name, price, description in items:
        keyboard = [[
            InlineKeyboardButton(
                "🛒 ثبت سفارش",
                callback_data=f"buy_{pid}"
            )
        ]]

        await query.message.reply_text(
            f"📱 {name}\n"
            f"💰 قیمت: {price} تومان\n"
            f"📝 توضیحات: {description or 'ندارد'}",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )


async def buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    pid = int(query.data.split("_")[1])

    product = db.execute(
        "SELECT name, price FROM products WHERE id=?",
        (pid,)
    ).fetchone()

    if not product:
        await query.message.reply_text("محصول پیدا نشد.")
        return

    context.user_data["product"] = product[0]
    context.user_data["price"] = product[1]
    context.user_data["step"] = "name"

    await query.message.reply_text(
        "👤 نام و نام خانوادگی خود را وارد کنید:"
    )


async def messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    step = context.user_data.get("step")

    if step == "name":
        context.user_data["name"] = update.message.text
        context.user_data["step"] = "phone"
        await update.message.reply_text("📞 شماره موبایل خود را وارد کنید:")

    elif step == "phone":
        context.user_data["phone"] = update.message.text
        context.user_data["step"] = "address"
        await update.message.reply_text("📍 آدرس خود را وارد کنید:")

    elif step == "address":
        context.user_data["address"] = update.message.text

        order = (
            "🛍 سفارش جدید دیجیتال مارکت\n\n"
            f"📦 محصول: {context.user_data['product']}\n"
            f"💰 قیمت: {context.user_data['price']} تومان\n"
            f"👤 نام: {context.user_data['name']}\n"
            f"📞 تلفن: {context.user_data['phone']}\n"
            f"📍 آدرس: {context.user_data['address']}\n"
            f"🆔 شناسه مشتری: {update.effective_user.id}"
        )

        await context.bot.send_message(ADMIN_ID, order)

        context.user_data.clear()

        await update.message.reply_text(
            "✅ سفارش شما ثبت شد!\n"
            "از خرید شما سپاسگزاریم ❤️"
        )

    else:
        await update.message.reply_text(
            "برای شروع دستور /start را بزنید."
        )


async def addproduct(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    data = " ".join(context.args).split("|")

    if len(data) != 4:
        await update.message.reply_text(
            "فرمت ثبت محصول:\n"
            "/addproduct پاوربانک | نام محصول | قیمت | توضیحات"
        )
        return

    category, name, price, description = [
        x.strip() for x in data
    ]

    if category not in CATEGORIES.values():
        await update.message.reply_text(
            "دسته‌بندی معتبر نیست. از دسته‌های تعریف‌شده استفاده کنید."
        )
        return

    db.execute(
        """INSERT INTO products
        (category, name, price, description)
        VALUES (?, ?, ?, ?)""",
        (category, name, price, description)
    )
    db.commit()

    await update.message.reply_text("✅ محصول با موفقیت ثبت شد.")


async def support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.message.reply_text(
        "☎️ برای پشتیبانی با مدیر فروشگاه تماس بگیرید."
    )


def main():
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("addproduct", addproduct))

    app.add_handler(CallbackQueryHandler(categories, pattern="^categories$"))
    app.add_handler(CallbackQueryHandler(show_category, pattern="^cat_"))
    app.add_handler(CallbackQueryHandler(buy, pattern="^buy_"))
    app.add_handler(CallbackQueryHandler(support, pattern="^support$"))

    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        messages
    ))

    print("Digital Market Started!")
    app.run_polling()


if __name__ == "__main__":
    main()
