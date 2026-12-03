#!/usr/bin/env python3
"""
وصل کردن اکانت دوم تلگرام در یک اجرا (از صفحه Actions گیت‌هاب):
1. شماره اکانت دوم رو وارد می‌کنی و Run رو می‌زنی
2. تلگرام کد ورود رو به اکانت دوم می‌فرسته
3. ربات رادار ازت کد رو می‌خواد؛ کد رو با فاصله بین عددها (مثل 1 2 3 4 5) برای ربات بفرست
4. ربات «کلید اکانت» رو برات می‌فرسته؛ اون رو در GitHub به اسم TG_SESSION ذخیره کن و پیامش رو پاک کن
هیچ چیزی در مخزن ذخیره نمی‌شود.
"""
import os
import re
import sys
import time

import requests
from telethon.sync import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError, PhoneCodeInvalidError, PhoneCodeExpiredError

API_ID, API_HASH = int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"]
TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
if not CHAT:
    try:
        import json
        from pathlib import Path
        CHAT = json.loads((Path(__file__).resolve().parent / "state" / "seen.json").read_text()).get("chat_id") or ""
    except Exception:
        CHAT = ""
PHONE = os.environ["PHONE"].replace(" ", "")


def bot(method, **data):
    return requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}", json=data, timeout=40).json()


def latest_offset():
    res = bot("getUpdates", offset=-1, timeout=0).get("result", [])
    return res[-1]["update_id"] + 1 if res else 0


def wait_reply(offset, seconds=600):
    """منتظر پیام بعدی تو از چت خصوصی می‌ماند."""
    global CHAT
    end = time.time() + seconds
    while time.time() < end:
        for u in bot("getUpdates", offset=offset, timeout=25).get("result", []):
            offset = u["update_id"] + 1
            m = u.get("message") or {}
            if m.get("chat", {}).get("type") == "private" and m.get("text"):
                if not CHAT or str(m["chat"]["id"]) == str(CHAT):
                    CHAT = m["chat"]["id"]
                    bot("deleteMessage", chat_id=CHAT, message_id=m["message_id"])
                    return m["text"], offset
    return None, offset


def say(text):
    if CHAT:
        bot("sendMessage", chat_id=CHAT, text=text)


offset = latest_offset()
if not CHAT:
    # chat id از آخرین پیام‌های ربات
    print("TELEGRAM_CHAT_ID not set; will use the first private message received.")

client = TelegramClient(StringSession(), API_ID, API_HASH)
client.connect()
sent = client.send_code_request(PHONE)
print("Code delivery type:", type(sent.type).__name__, "next:", type(sent.next_type).__name__ if sent.next_type else None, "timeout:", sent.timeout)
say("🔐 تلگرام همین الان یه کد ورود «جدید» فرستاد.\nفقط همین کد جدید رو با فاصله بین عددها همینجا بفرست، مثلاً: 1 2 3 4 5\n(کدهای قبلی دیگه کار نمی‌کنن — ۱۰ دقیقه وقت داری)")
FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
deadline = time.time() + 600
signed = False
tries = 0
while not signed and time.time() < deadline and tries < 4:
    text, offset = wait_reply(offset, int(deadline - time.time()))
    if not text:
        break
    code = re.sub(r"[^0-9]", "", text.translate(FA))
    if len(code) < 5:
        say("این کد نبود 🙂 فقط عددهای کد ورود رو با فاصله بفرست، مثلاً: 1 2 3 4 5")
        continue
    tries += 1
    try:
        client.sign_in(PHONE, code, phone_code_hash=sent.phone_code_hash)
        signed = True
    except PhoneCodeInvalidError:
        say("❌ این کد درست نبود. آخرین کدی که تلگرام فرستاده رو دوباره با فاصله بفرست.")
    except PhoneCodeExpiredError:
        say("⏱ کد منقضی شد. چند دقیقه بعد دوباره از GitHub اجرا کن."); sys.exit(1)
    except SessionPasswordNeededError:
        say("این اکانت رمز دومرحله‌ای داره. رمز رو همینجا بفرست (پیامت بلافاصله پاک میشه).")
        pw, offset = wait_reply(offset, 300)
        if not pw:
            say("⏱ رمز نرسید. دوباره اجرا کن."); sys.exit(1)
        client.sign_in(password=pw)
        signed = True
if not signed:
    say("⏱ وصل نشد. چند دقیقه بعد دوباره امتحان می‌کنیم."); sys.exit(1)
me = client.get_me()
session_string = client.session.save()
client.disconnect()
say(f"✅ اکانت «{me.first_name}» وصل شد.\n\nپیام بعدی «کلید اکانت» است. کپیش کن، در GitHub به اسم TG_SESSION ذخیره کن و بعد اون پیام رو پاک کن. این کلید رو به هیچ‌کس نده.")
say(session_string)
print("Connected as", me.first_name)
