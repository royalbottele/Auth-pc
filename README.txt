diyzu KeyBot — Updated Version
================================

SETUP
-----
1. Install dependencies:
   pip install -r requirements.txt

2. Set environment variables:
   BOT_TOKEN  — your Telegram bot token (from @BotFather)
   OWNER_IDS  — your Telegram user ID, e.g. 8503115617
   DB_PATH    — path to SQLite database, e.g. keybot.db (default)

3. Run the bot:
   python main.py

NEW IN THIS VERSION
-------------------
+ Ban All Keys — admin panel button, bans every active key at once
  with a confirmation step before executing.
+ Clear All Keys — admin panel button, permanently deletes ALL keys
  from the database (with confirmation).

FILES
-----
  main.py       — bot + FastAPI auth server
  database.py   — SQLite database layer
  requirements.txt
  README.txt    — this file

NOTE: keybot.db is created automatically on first run.