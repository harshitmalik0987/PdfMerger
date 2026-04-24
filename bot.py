"""
PDF Processor Telegram Bot
- Accepts multiple PDFs (40-50+)
- Removes first page from each PDF
- Merges all processed PDFs
- Sends result back; if >50MB uses Telethon to upload to public channel
- Handles corrupt files gracefully
- Admin panel at /admin for Telethon session setup
"""

import os
import asyncio
import logging
import tempfile
import shutil
from pathlib import Path
from io import BytesIO

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
    ConversationHandler,
)
from telegram.constants import ParseMode
from pypdf import PdfReader, PdfWriter

# ─────────────────────────── CONFIG ────────────────────────────
BOT_TOKEN = "8631465086:AAENnnwjNnvozS6y3xolgJhPjIWerY98FOc"
ADMIN_ID = 5479881365
PUBLIC_CHANNEL = "https://t.me/FileContent"          # Telethon will send here
PUBLIC_CHANNEL_USERNAME = "FileContent"               # without @
SIZE_LIMIT = 50 * 1024 * 1024                         # 50 MB

# Persistent session storage path
SESSION_FILE = Path("telethon_session.txt")           # stores "api_id|api_hash|session_string"
TELETHON_SESSION_NAME = "pdf_bot_session"

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ─────────────── CONVERSATION STATES ────────────────────────────
(
    ADMIN_MENU,
    WAIT_API_ID,
    WAIT_API_HASH,
    WAIT_PHONE,
    WAIT_OTP,
    WAIT_2FA,
) = range(6)

# ─────────────────────── HELPERS ────────────────────────────────

def load_telethon_creds():
    """Return (api_id, api_hash, session_string) or None."""
    if SESSION_FILE.exists():
        try:
            parts = SESSION_FILE.read_text().strip().split("|")
            if len(parts) == 3:
                return int(parts[0]), parts[1], parts[2]
        except Exception:
            pass
    return None


def save_telethon_creds(api_id: int, api_hash: str, session_string: str):
    SESSION_FILE.write_text(f"{api_id}|{api_hash}|{session_string}")


def process_pdf(file_bytes: bytes) -> bytes | None:
    """
    Remove the first page of a PDF.
    Returns processed bytes, or None if the file is corrupt / has only 1 page.
    """
    try:
        reader = PdfReader(BytesIO(file_bytes))
        if len(reader.pages) < 2:
            # Only 1 page → after removal nothing remains; treat as skip
            return None
        writer = PdfWriter()
        for page in reader.pages[1:]:          # skip index 0 = page 1
            writer.add_page(page)
        buf = BytesIO()
        writer.write(buf)
        return buf.getvalue()
    except Exception as e:
        logger.warning("PDF processing error: %s", e)
        return None


def merge_pdfs(pdf_list: list[bytes]) -> bytes:
    """Merge a list of PDF byte-strings into one."""
    writer = PdfWriter()
    for pdf_bytes in pdf_list:
        try:
            reader = PdfReader(BytesIO(pdf_bytes))
            for page in reader.pages:
                writer.add_page(page)
        except Exception as e:
            logger.warning("Skipping corrupt chunk during merge: %s", e)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


# ─────────────────── TELETHON SENDER ────────────────────────────

async def send_via_telethon(file_bytes: bytes, filename: str) -> bool:
    """Send file to PUBLIC_CHANNEL using Telethon. Returns True on success."""
    creds = load_telethon_creds()
    if not creds:
        logger.error("Telethon creds not set – cannot send large file.")
        return False

    api_id, api_hash, session_string = creds

    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession

        client = TelegramClient(StringSession(session_string), api_id, api_hash)
        await client.connect()

        if not await client.is_user_authorized():
            logger.error("Telethon session is not authorised.")
            await client.disconnect()
            return False

        # Write to a temp file because Telethon prefers file paths for large uploads
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name

        try:
            await client.send_file(
                f"@{PUBLIC_CHANNEL_USERNAME}",
                tmp_path,
                caption=f"📄 Processed PDF: `{filename}`",
                parse_mode="md",
            )
        finally:
            os.unlink(tmp_path)

        await client.disconnect()
        return True

    except Exception as e:
        logger.error("Telethon send error: %s", e)
        return False


# ────────────────────── USER HANDLERS ────────────────────────────

# Per-user PDF accumulation store: {user_id: {"files": [(name, bytes)], "msg_id": int}}
user_data_store: dict[int, dict] = {}


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = (
        "👋 *PDF Processor Bot*\n\n"
        "Send me *multiple PDF files* and I will:\n"
        "  1️⃣  Remove the *first page* from each PDF\n"
        "  2️⃣  *Merge* all processed PDFs into one\n"
        "  3️⃣  Send the result back to you\n\n"
        "📌 After uploading all your PDFs, tap *Process PDFs* button or send /process\n\n"
        "✅ Supports 40-50+ files\n"
        "⚠️ Corrupt files are skipped automatically"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await cmd_start(update, ctx)


async def receive_pdf(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Accumulate incoming PDF documents."""
    user_id = update.effective_user.id
    doc = update.message.document

    if not doc.file_name.lower().endswith(".pdf"):
        await update.message.reply_text("⚠️ Please send only PDF files.")
        return

    # Initialise store for user
    if user_id not in user_data_store:
        user_data_store[user_id] = {"files": []}

    # Download the file
    status_msg = await update.message.reply_text(
        f"⏬ Downloading `{doc.file_name}`…", parse_mode=ParseMode.MARKDOWN
    )
    try:
        tg_file = await doc.get_file()
        buf = BytesIO()
        await tg_file.download_to_memory(buf)
        file_bytes = buf.getvalue()
    except Exception as e:
        await status_msg.edit_text(f"❌ Failed to download `{doc.file_name}`: {e}")
        return

    user_data_store[user_id]["files"].append((doc.file_name, file_bytes))
    count = len(user_data_store[user_id]["files"])

    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton(f"⚙️ Process {count} PDF(s)", callback_data="process")],
         [InlineKeyboardButton("🗑 Clear Queue", callback_data="clear")]]
    )
    await status_msg.edit_text(
        f"✅ `{doc.file_name}` added. Queue: *{count}* file(s)\n\n"
        "Send more PDFs or tap *Process* when ready.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=keyboard,
    )


async def cmd_process(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Trigger processing via /process command."""
    user_id = update.effective_user.id
    await _run_processing(update, ctx, user_id)


async def button_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id

    if query.data == "process":
        await _run_processing(update, ctx, user_id, via_callback=True)
    elif query.data == "clear":
        user_data_store.pop(user_id, None)
        await query.edit_message_text("🗑 Queue cleared. Send PDFs whenever you're ready.")


async def _run_processing(
    update: Update,
    ctx: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    via_callback: bool = False,
):
    store = user_data_store.get(user_id)
    if not store or not store["files"]:
        msg = "📭 No PDFs in queue. Please send some PDF files first."
        if via_callback:
            await update.callback_query.edit_message_text(msg)
        else:
            await update.message.reply_text(msg)
        return

    files = store["files"]
    total = len(files)

    # Send a progress message
    if via_callback:
        progress_msg = await update.callback_query.edit_message_text(
            f"⚙️ Processing *{total}* PDF(s)…\n0/{total} done",
            parse_mode=ParseMode.MARKDOWN,
        )
    else:
        progress_msg = await update.message.reply_text(
            f"⚙️ Processing *{total}* PDF(s)…\n0/{total} done",
            parse_mode=ParseMode.MARKDOWN,
        )

    processed_pdfs: list[bytes] = []
    corrupt_files: list[str] = []

    for idx, (name, raw_bytes) in enumerate(files, start=1):
        result = process_pdf(raw_bytes)
        if result is None:
            corrupt_files.append(name)
        else:
            processed_pdfs.append(result)

        # Update progress every 5 files (to avoid flood)
        if idx % 5 == 0 or idx == total:
            try:
                await progress_msg.edit_text(
                    f"⚙️ Processing *{total}* PDF(s)…\n{idx}/{total} done",
                    parse_mode=ParseMode.MARKDOWN,
                )
            except Exception:
                pass

    # Clear queue
    user_data_store.pop(user_id, None)

    if not processed_pdfs:
        await progress_msg.edit_text(
            "❌ All files were corrupt or had only one page. Nothing to send.\n"
            + (f"🚫 Corrupt: {', '.join(corrupt_files)}" if corrupt_files else "")
        )
        return

    # Build report
    report_lines = [f"✅ *{len(processed_pdfs)}/{total}* files processed successfully."]
    if corrupt_files:
        report_lines.append(f"⚠️ *Skipped (corrupt/single-page):* {', '.join(f'`{f}`' for f in corrupt_files)}")
    report_lines.append("🔀 Merging…")

    await progress_msg.edit_text("\n".join(report_lines), parse_mode=ParseMode.MARKDOWN)

    # Merge
    try:
        merged_bytes = merge_pdfs(processed_pdfs)
    except Exception as e:
        await progress_msg.edit_text(f"❌ Merge failed: {e}")
        return

    size_mb = len(merged_bytes) / (1024 * 1024)
    output_name = "processed_merged.pdf"

    report_lines[-1] = f"📦 Merged size: *{size_mb:.2f} MB*"
    await progress_msg.edit_text("\n".join(report_lines), parse_mode=ParseMode.MARKDOWN)

    if len(merged_bytes) <= SIZE_LIMIT:
        # Send directly via Bot API
        try:
            buf = BytesIO(merged_bytes)
            buf.name = output_name
            chat_id = update.effective_chat.id
            await ctx.bot.send_document(
                chat_id=chat_id,
                document=buf,
                filename=output_name,
                caption=(
                    "✅ *Done!* First page removed from each PDF & merged.\n"
                    + (f"⚠️ Skipped: {', '.join(corrupt_files)}" if corrupt_files else "")
                ),
                parse_mode=ParseMode.MARKDOWN,
            )
            await progress_msg.delete()
        except Exception as e:
            await progress_msg.edit_text(f"❌ Failed to send file: {e}")
    else:
        # File > 50 MB – use Telethon
        await progress_msg.edit_text(
            "\n".join(report_lines)
            + f"\n\n📡 File is *{size_mb:.2f} MB* (>50 MB). Uploading via Telethon to channel…",
            parse_mode=ParseMode.MARKDOWN,
        )
        success = await send_via_telethon(merged_bytes, output_name)
        if success:
            chat_id = update.effective_chat.id
            await ctx.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"✅ *Done!* File (*{size_mb:.2f} MB*) uploaded to {PUBLIC_CHANNEL}\n"
                    + (f"⚠️ Skipped corrupt: {', '.join(corrupt_files)}" if corrupt_files else "")
                ),
                parse_mode=ParseMode.MARKDOWN,
            )
            await progress_msg.delete()
        else:
            await progress_msg.edit_text(
                "❌ Telethon upload failed. Make sure the Telethon session is set up in /admin."
            )


# ────────────────────── ADMIN PANEL ──────────────────────────────

def admin_only(func):
    """Decorator to restrict handler to admin."""
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if user_id != ADMIN_ID:
            await update.message.reply_text("🚫 Unauthorised.")
            return ConversationHandler.END
        return await func(update, ctx)
    return wrapper


@admin_only
async def cmd_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    creds = load_telethon_creds()
    status = "✅ Session is set." if creds else "❌ No session configured."
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 Setup / Update Telethon Session", callback_data="admin_setup")],
        [InlineKeyboardButton("🗑 Delete Session", callback_data="admin_delete")],
        [InlineKeyboardButton("❌ Close", callback_data="admin_close")],
    ])
    await update.message.reply_text(
        f"🛠 *Admin Panel*\n\nTelethon Session: {status}",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=keyboard,
    )
    return ADMIN_MENU


async def admin_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        await query.edit_message_text("🚫 Unauthorised.")
        return ConversationHandler.END

    if query.data == "admin_setup":
        await query.edit_message_text(
            "Enter your Telegram *API ID* (numbers only).\nGet it from https://my.telegram.org",
            parse_mode=ParseMode.MARKDOWN,
        )
        return WAIT_API_ID

    elif query.data == "admin_delete":
        if SESSION_FILE.exists():
            SESSION_FILE.unlink()
        await query.edit_message_text("🗑 Session deleted.")
        return ConversationHandler.END

    elif query.data == "admin_close":
        await query.edit_message_text("Admin panel closed.")
        return ConversationHandler.END

    return ADMIN_MENU


async def recv_api_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if not text.isdigit():
        await update.message.reply_text("❌ API ID must be numeric. Try again:")
        return WAIT_API_ID
    ctx.user_data["api_id"] = int(text)
    await update.message.reply_text("✅ API ID saved.\n\nNow enter your *API Hash*:", parse_mode=ParseMode.MARKDOWN)
    return WAIT_API_HASH


async def recv_api_hash(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["api_hash"] = update.message.text.strip()
    await update.message.reply_text(
        "✅ API Hash saved.\n\nEnter the *phone number* linked to your Telegram account (e.g. +919876543210):",
        parse_mode=ParseMode.MARKDOWN,
    )
    return WAIT_PHONE


async def recv_phone(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    phone = update.message.text.strip()
    api_id = ctx.user_data["api_id"]
    api_hash = ctx.user_data["api_hash"]

    ctx.user_data["phone"] = phone

    try:
        client = TelegramClient(StringSession(), api_id, api_hash)
        await client.connect()
        sent = await client.send_code_request(phone)
        ctx.user_data["phone_code_hash"] = sent.phone_code_hash
        ctx.user_data["client_session"] = client.session.save()
        ctx.user_data["tl_client"] = client          # keep reference
        await update.message.reply_text(
            "📲 OTP sent to your Telegram. Enter the code (format: `1 2 3 4 5` or `12345`):",
            parse_mode=ParseMode.MARKDOWN,
        )
        return WAIT_OTP
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}\n\nTry /admin again.")
        return ConversationHandler.END


async def recv_otp(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    from telethon.errors import SessionPasswordNeededError

    code = update.message.text.strip().replace(" ", "")
    client = ctx.user_data.get("tl_client")
    if client is None:
        await update.message.reply_text("❌ Session expired. Please /admin again.")
        return ConversationHandler.END

    try:
        await client.sign_in(
            phone=ctx.user_data["phone"],
            code=code,
            phone_code_hash=ctx.user_data["phone_code_hash"],
        )
        session_string = client.session.save()
        save_telethon_creds(ctx.user_data["api_id"], ctx.user_data["api_hash"], session_string)
        await client.disconnect()
        await update.message.reply_text(
            "✅ *Telethon session saved successfully!*\n\nLarge PDFs (>50 MB) will now be sent via Telethon.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return ConversationHandler.END

    except SessionPasswordNeededError:
        await update.message.reply_text(
            "🔐 Two-step verification is enabled. Enter your *2FA password*:",
            parse_mode=ParseMode.MARKDOWN,
        )
        return WAIT_2FA

    except Exception as e:
        await update.message.reply_text(f"❌ Sign-in failed: {e}\n\nTry /admin again.")
        return ConversationHandler.END


async def recv_2fa(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    password = update.message.text.strip()
    client = ctx.user_data.get("tl_client")
    if client is None:
        await update.message.reply_text("❌ Session expired. Please /admin again.")
        return ConversationHandler.END

    try:
        await client.sign_in(password=password)
        session_string = client.session.save()
        save_telethon_creds(ctx.user_data["api_id"], ctx.user_data["api_hash"], session_string)
        await client.disconnect()
        await update.message.reply_text(
            "✅ *Telethon session saved successfully!*",
            parse_mode=ParseMode.MARKDOWN,
        )
        return ConversationHandler.END

    except Exception as e:
        await update.message.reply_text(f"❌ 2FA failed: {e}\n\nTry /admin again.")
        return ConversationHandler.END


async def cancel_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Admin setup cancelled.")
    return ConversationHandler.END


# ─────────────────────────── MAIN ────────────────────────────────

def main():
    app = Application.builder().token(BOT_TOKEN).build()

    # Admin conversation
    admin_conv = ConversationHandler(
        entry_points=[CommandHandler("admin", cmd_admin)],
        states={
            ADMIN_MENU: [CallbackQueryHandler(admin_callback, pattern="^admin_")],
            WAIT_API_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_api_id)],
            WAIT_API_HASH: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_api_hash)],
            WAIT_PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_phone)],
            WAIT_OTP: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_otp)],
            WAIT_2FA: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_2fa)],
        },
        fallbacks=[CommandHandler("cancel", cancel_admin)],
        allow_reentry=True,
    )

    app.add_handler(admin_conv)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("process", cmd_process))
    app.add_handler(CallbackQueryHandler(button_callback, pattern="^(process|clear)$"))
    app.add_handler(MessageHandler(filters.Document.PDF, receive_pdf))

    logger.info("Bot started. Polling…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
