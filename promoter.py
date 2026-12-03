#!/usr/bin/env python3
"""
تبلیغ محتاطانه در گروه‌های تلگرام با اکانت دوم.
- فقط در گروه‌های ad_groups (که خودت تأیید کردی)
- هر گروه حداکثر هر چند روز یک بار، سقف روزانه، فقط در ساعات روز دبی
- متن‌ها چرخشی و کمی متفاوت
- با هر هشدار تلگرام (Flood / محدودیت) خودکار ۴۸ ساعت متوقف می‌شود و به تو خبر می‌دهد
"""
import json
import os
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from tgcommon import tg_creds

ROOT = Path(__file__).resolve().parent
ADS = json.loads((ROOT / "ads.json").read_text(encoding="utf-8"))
STATE_FILE = ROOT / "state" / "ads_state.json"
RADAR_STATE = ROOT / "state" / "seen.json"
DUBAI = timezone(timedelta(hours=4))
NOW = time.time()


def notify(text):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    try:
        chat = os.getenv("TELEGRAM_CHAT_ID") or json.loads(RADAR_STATE.read_text()).get("chat_id")
        if token and chat:
            requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text}, timeout=20)
    except Exception:
        pass


def load():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"last_post": {}, "last_text": {}, "day": "", "today": 0, "paused_until": 0, "disabled": {}, "log": []}


def save(st):
    st["log"] = st["log"][-200:]
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def vary(text):
    # تغییرات کوچک تا پیام‌ها کپی عین هم نباشند
    greet = random.choice(["", "", "🌹 ", "🙏 ", "✨ "])
    return greet + text.replace("\n\n", "\n")


def main():
    if not ADS.get("enabled") or not ADS.get("ad_groups"):
        print("ads: disabled or no groups"); return
    creds = tg_creds()
    if not creds:
        print("ads: second Telegram account not connected yet"); return
    st = load()
    now_d = datetime.now(DUBAI)
    today = now_d.strftime("%Y-%m-%d")
    if st["day"] != today:
        st["day"], st["today"] = today, 0
    h0, h1 = ADS.get("hours_dubai", [10, 21])
    if not (h0 <= now_d.hour < h1):
        print("ads: outside hours"); save(st); return
    if NOW < st.get("paused_until", 0):
        print("ads: paused"); save(st); return
    if st["today"] >= ADS.get("max_posts_per_day", 5):
        print("ads: daily cap"); save(st); return
    if random.random() > ADS.get("chance_per_run", 0.35):
        print("ads: skip this run (natural spacing)"); save(st); return

    gap = ADS.get("days_between_posts_per_group", 4) * 86400
    due = [g for g in ADS["ad_groups"]
           if g not in st["disabled"] and NOW - st["last_post"].get(g, 0) > gap]
    if not due:
        print("ads: nothing due"); save(st); return
    group = random.choice(due)
    texts = ADS["texts"]
    choices = [i for i in range(len(texts)) if i != st["last_text"].get(group)] or list(range(len(texts)))
    ti = random.choice(choices)

    from telethon.sync import TelegramClient
    from telethon.sessions import StringSession
    from telethon import errors
    api_id, api_hash, sess = creds
    try:
        with TelegramClient(StringSession(sess), api_id, api_hash) as client:
            client.send_message(group, vary(texts[ti]))
        st["last_post"][group] = NOW
        st["last_text"][group] = ti
        st["today"] += 1
        st["log"].append(f"{now_d:%Y-%m-%d %H:%M} OK {group} text#{ti + 1}")
        print("ads: posted to", group)
    except (errors.FloodWaitError, errors.PeerFloodError) as e:
        st["paused_until"] = NOW + 48 * 3600
        st["log"].append(f"{now_d:%Y-%m-%d %H:%M} FLOOD {group} {e}")
        notify("⚠️ تلگرام به اکانت دوم هشدار محدودیت داد. تبلیغ خودکار ۴۸ ساعت متوقف شد تا اکانت سالم بمونه.")
    except (errors.ChatWriteForbiddenError, errors.UserBannedInChannelError,
            errors.ChatAdminRequiredError, errors.ChannelPrivateError) as e:
        st["disabled"][group] = f"{type(e).__name__}"
        st["log"].append(f"{now_d:%Y-%m-%d %H:%M} BLOCKED {group} {type(e).__name__}")
        notify(f"ℹ️ گروه {group} اجازه پیام نمی‌ده، از لیست تبلیغ کنار گذاشته شد.")
    except errors.SlowModeWaitError:
        st["last_post"][group] = NOW - gap + 86400  # فردا دوباره
    except Exception as e:
        st["log"].append(f"{now_d:%Y-%m-%d %H:%M} ERR {group} {str(e)[:80]}")
    save(st)


if __name__ == "__main__":
    main()
