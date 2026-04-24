# PDF Processor Telegram Bot

## Features
- Accepts 40-50+ PDFs in one session
- Removes first page from every PDF
- Merges all processed PDFs into one file
- Sends result back; files >50 MB are uploaded via Telethon to @FileContent
- Corrupt / single-page PDFs are skipped with a clear report

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Run
```bash
python bot.py
```

## Admin Panel – Telethon Session Setup

1. Open Telegram → message the bot `/admin`
2. Tap **Setup / Update Telethon Session**
3. Enter:
   - **API ID** – from https://my.telegram.org
   - **API Hash** – from https://my.telegram.org
   - **Phone number** – e.g. +919876543210
4. Enter the OTP sent to your Telegram app
5. If 2FA is enabled, enter your password
6. Session is saved to `telethon_session.txt`

## Usage (Users)

1. Send the bot any number of PDF files
2. Tap **⚙️ Process N PDF(s)** button (or `/process`)
3. Bot processes, merges, and returns the file

## Notes
- Session is stored in `telethon_session.txt` – keep this file secure
- Large files (>50 MB) are sent to https://t.me/FileContent
- Corrupt files are reported and skipped automatically
