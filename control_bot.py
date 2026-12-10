import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests
from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_REPO = "mhmdrdayyfrydh55-hash/Robat" 
WORKFLOW_ID = "main.yml" 

# ==========================================
# وب‌سرور فیک برای راضی کردن رندر
# ==========================================
class DummyServer(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Control Panel is alive!")
    def log_message(self, format, *args):
        pass # برای جلوگیری از شلوغی لاگ‌ها

def run_dummy_server():
    port = int(os.environ.get("PORT", 8080))
    server = HTTPServer(('0.0.0.0', port), DummyServer)
    server.serve_forever()
# ==========================================

def main_kb():
    return ReplyKeyboardMarkup([["🚀 اجرای تحلیل"]], resize_keyboard=True)

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🐋 <b>کنترل پنل ربات</b>\n\nبرای دریافت تحلیل جدید از CoinGecko، دکمه زیر را بزنید:", 
        reply_markup=main_kb(), 
        parse_mode="HTML"
    )

async def trigger_github(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    if text != "🚀 اجرای تحلیل":
        return

    msg = await update.message.reply_text("⏳ در حال ارسال دستور به گیت‌هاب...")
    
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{WORKFLOW_ID}/dispatches"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }
    data = {"ref": "main"}
    
    try:
        r = requests.post(url, headers=headers, json=data, timeout=10)
        if r.status_code == 204:
            await msg.edit_text("✅ دستور با موفقیت به گیت‌هاب ارسال شد!\n\n(چند لحظه صبر کنید تا گزارش بیاید).")
        else:
            await msg.edit_text(f"❌ خطا در گیت‌هاب: {r.status_code}\nمطمئن شوید توکن دسترسی (workflow) دارد.")
    except Exception as e:
        await msg.edit_text(f"❌ خطا در ارتباط با گیت‌هاب:\n{e}")

def main():
    if not BOT_TOKEN:
        return
    
    # روشن کردن وب‌سرور فیک در پس‌زمینه
    threading.Thread(target=run_dummy_server, daemon=True).start()
    
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, trigger_github))
    print("🚀 کنترل پنل روشن شد...")
    app.run_polling()

if __name__ == "__main__":
    main()
