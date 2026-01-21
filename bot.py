import os
import sqlite3
from datetime import datetime, timezone

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ConversationHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# Google Sheets (optional but recommended)
try:
    import gspread
    from google.oauth2.service_account import Credentials
except ModuleNotFoundError:
    gspread = None
    Credentials = None

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = int(os.getenv("ADMIN_CHAT_ID", "0").strip() or "0")

# Google Sheets settings
GSHEET_NAME = os.getenv("GSHEET_NAME", "").strip()
GOOGLE_CREDS_PATH = os.getenv("GOOGLE_CREDS_PATH", "service_account.json").strip()

DB_PATH = "leads.db"

# Estados de la conversación
ASK_NAME, ASK_PHONE, ASK_MSG = range(3)

# Cache de worksheet (evita re-autenticar en cada lead)
_GSHEET_WS = None


def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                tg_user_id INTEGER,
                tg_username TEXT,
                name TEXT,
                phone TEXT,
                message TEXT,
                category TEXT
            )
            """
        )
        conn.commit()

        try:
            conn.execute("ALTER TABLE leads ADD COLUMN category TEXT")
            conn.commit()
        except sqlite3.OperationalError:
            # ya existe
            pass

def main_menu() -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("📌 Ver servicios", callback_data="SERVICIOS")],
        [InlineKeyboardButton("🛒 Ventas", callback_data="CAT_VENTAS")],
        [InlineKeyboardButton("🛠 Soporte", callback_data="CAT_SOPORTE")],
        [InlineKeyboardButton("📅 Reservas", callback_data="CAT_RESERVAS")],
    ]
    return InlineKeyboardMarkup(keyboard)

def _get_gsheet_ws():
    """
    Devuelve la primera pestaña del Google Sheet configurado, o None si no está configurado.
    Requiere:
      - pip install gspread google-auth
      - Google Sheets API + Google Drive API habilitadas
      - Hoja compartida con el email del service account (Editor)
    """
    global _GSHEET_WS

    if not GSHEET_NAME:
        return None
    if gspread is None or Credentials is None:
        print("Google Sheets deshabilitado: faltan dependencias (gspread/google-auth).")
        return None

    if _GSHEET_WS is not None:
        return _GSHEET_WS

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(GOOGLE_CREDS_PATH, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open(GSHEET_NAME)
    _GSHEET_WS = sh.sheet1
    return _GSHEET_WS


def append_lead_to_gsheet(row: list) -> bool:
    """
    row = [created_at, tg_user_id, tg_username, name, phone, message]
    """
    ws = _get_gsheet_ws()
    if ws is None:
        return False
    ws.append_row(row, value_input_option="USER_ENTERED")
    return True


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = "Hola 👋\nSoy un bot de atención.\n\nElige una opción:"
    await update.message.reply_text(text, reply_markup=main_menu())


async def on_menu_click(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "SERVICIOS":
        await query.edit_message_text(
            "Servicios:\n"
            "1) Automatización Excel/CSV\n"
            "2) Landing page\n"
            "3) Scripts Python a medida\n\n"
            "Si quieres que te contacten, usa: 📝 Dejar contacto"
        )
        await query.message.reply_text("¿Algo más?", reply_markup=main_menu())

    elif query.data.startswith("CAT_"):
        cat = query.data.replace("CAT_", "")
        context.user_data["lead_category"] = cat
        await query.edit_message_text(f"Perfecto ({cat}). Dime tu nombre:")
        return ASK_NAME


    return ConversationHandler.END


async def ask_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["lead_name"] = (update.message.text or "").strip()
    await update.message.reply_text("Ahora tu teléfono (o escribe 'no tengo'):")
    return ASK_PHONE


async def ask_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["lead_phone"] = (update.message.text or "").strip()
    await update.message.reply_text("Cuéntame brevemente qué necesitas:")
    return ASK_MSG


async def ask_msg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lead_msg = (update.message.text or "").strip()

    user = update.effective_user
    lead_name = context.user_data.get("lead_name", "")
    lead_phone = context.user_data.get("lead_phone", "")
    lead_category = context.user_data.get("lead_category", "SIN_CATEGORIA")

    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Guardar en SQLite (siempre)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO leads (created_at, tg_user_id, tg_username, name, phone, message, category) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (created_at, user.id, user.username or "", lead_name, lead_phone, lead_msg, lead_category),
        )
        conn.commit()

    # Guardar en Google Sheets (si está configurado)
    try:
        ok = append_lead_to_gsheet([created_at, user.id, user.username or "", lead_name, lead_phone, lead_msg, lead_category])

        if ok:
            print("OK Sheets: lead guardado")
        else:
            # No configurado o dependencias faltantes
            if GSHEET_NAME:
                print("Sheets no disponible (ws=None). Revisa credenciales/permisos.")
    except Exception as e:
        print("Error Google Sheets:", repr(e))

    await update.message.reply_text(
        "Listo ✅ Gracias. Te contactaremos pronto.", reply_markup=main_menu()
    )

    # Notificar admin si está configurado
    if ADMIN_CHAT_ID != 0:
        lines = [
            "📩 Nuevo lead",
            f"- Fecha (UTC): {created_at}",
        ]
        if user.username:
            lines.append(f"- TG: @{user.username}")
        else:
            lines.append(f"- TG ID: {user.id}")

        lines += [
            f"- Nombre: {lead_name}",
            f"- Teléfono: {lead_phone}",
            f"- Mensaje: {lead_msg}",
            f"- Categoría: {lead_category}",
        ]
        await context.bot.send_message(chat_id=ADMIN_CHAT_ID, text="\n".join(lines))

    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Cancelado.", reply_markup=main_menu())
    return ConversationHandler.END


async def leads(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Solo admin
    if ADMIN_CHAT_ID == 0 or update.effective_user.id != ADMIN_CHAT_ID:
        await update.message.reply_text("No autorizado.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT created_at, name, phone, message FROM leads ORDER BY id DESC LIMIT 10"
        ).fetchall()

    if not rows:
        await update.message.reply_text("No hay leads todavía.")
        return

    out = ["Últimos 10 leads:"]
    for created_at, name, phone, msg in rows:
        out.append(f"\n🕒 {created_at}\n👤 {name}\n📞 {phone}\n💬 {msg}")

    await update.message.reply_text("\n".join(out))


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Tu chat id es: {update.effective_user.id}")


def build_app() -> Application:
    if not BOT_TOKEN:
        raise RuntimeError("Falta BOT_TOKEN en .env")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("myid", myid))

    conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(on_menu_click)],
        states={
            ASK_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_name)],
            ASK_PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_phone)],
            ASK_MSG: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_msg)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("leads", leads))
    app.add_handler(conv)

    return app


if __name__ == "__main__":
    init_db()
    app = build_app()
    app.run_polling()
