#!/usr/bin/env python3
"""
ایجنت عضویت: گروه‌های عمومی تلگرام مرتبط با دبی / املاک / مهاجرت را پیدا می‌کند و
با احتیاط عضو می‌شود تا رادار بتواند پیام‌هایشان را بخواند.
- فقط «گروه» (نه کانال)، با حداقل تعداد عضو
- حداکثر چند عضویت در روز و یک سقف کلی
- با هر هشدار تلگرام، ۴۸ ساعت متوقف می‌شود و فقط در آن صورت خبر می‌دهد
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
STATE_FILE = ROOT / "state" / "join_state.json"
RADAR_STATE = ROOT / "state" / "seen.json"
DUBAI = timezone(timedelta(hours=4))
NOW = time.time()

SEARCH_TERMS = [
    "ایرانیان دبی", "ایرانیان امارات", "دبی", "مهاجرت دبی", "مهاجرت امارات", "اقامت دبی",
    "خرید ملک دبی", "املاک دبی", "سرمایه گذاری دبی", "کار در دبی", "زندگی در دبی",
    "ایرانیان مقیم دبی", "ایرانیان شارجه", "ایرانیان ابوظبی", "گلدن ویزا",
    "Dubai real estate", "Dubai property", "Dubai expats", "Dubai investors", "UAE expats",
]
RELEVANT = ["دبی", "امارات", "ابوظبی", "شارجه", "مهاجرت", "اقامت", "ملک", "املاک", "سرمایه",
            "dubai", "uae", "emirates", "abu dhabi", "sharjah", "property", "real estate", "expat", "invest"]
MIN_MEMBERS = 300
MAX_PER_DAY = 8
MAX_TOTAL = 60
HOURS = (9, 22)          # ساعات دبی
CHANCE_PER_RUN = 0.6    # عضویت‌ها پخش شوند، نه پشت سر هم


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
    return {"joined": {}, "skipped": {}, "day": "", "today": 0, "paused_until": 0, "term_i": 0, "log": []}


def save(st):
    st["log"] = st["log"][-200:]
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def relevant(title):
    t = (title or "").lower()
    return any(w in t for w in RELEVANT)


def main():
    creds = tg_creds()
    if not creds:
        print("joiner: Telegram not connected"); return
    st = load()
    now_d = datetime.now(DUBAI)
    today = now_d.strftime("%Y-%m-%d")
    if st["day"] != today:
        st["day"], st["today"] = today, 0
    if len(st["joined"]) >= MAX_TOTAL:
        print("joiner: total cap reached"); save(st); return
    if not (HOURS[0] <= now_d.hour < HOURS[1]):
        print("joiner: outside hours"); save(st); return
    if NOW < st.get("paused_until", 0):
        print("joiner: paused"); save(st); return
    if st["today"] >= MAX_PER_DAY:
        print("joiner: daily cap"); save(st); return
    if random.random() > CHANCE_PER_RUN:
        print("joiner: skip this run (natural spacing)"); save(st); return

    from telethon.sync import TelegramClient
    from telethon.sessions import StringSession
    from telethon import errors
    from telethon.tl.functions.contacts import SearchRequest
    from telethon.tl.functions.channels import JoinChannelRequest

    api_id, api_hash, sess = creds
    try:
        with TelegramClient(StringSession(sess), api_id, api_hash) as client:
            # گروه‌هایی که از قبل عضو هستیم
            mine = {d.entity.id for d in client.iter_dialogs(limit=500) if d.is_group or d.is_channel}
            candidate = None
            for _ in range(4):  # چند جستجو در هر اجرا، نه بیشتر
                term = SEARCH_TERMS[st["term_i"] % len(SEARCH_TERMS)]
                st["term_i"] += 1
                res = client(SearchRequest(q=term, limit=50))
                for c in res.chats:
                    cid = str(c.id)
                    if (getattr(c, "megagroup", False) and getattr(c, "username", None)
                            and (getattr(c, "participants_count", 0) or 0) >= MIN_MEMBERS
                            and c.id not in mine and cid not in st["joined"] and cid not in st["skipped"]
                            and relevant(c.title)):
                        candidate = c
                        break
                time.sleep(3)
                if candidate:
                    break
            if not candidate:
                print("joiner: no new group found"); save(st); return
            try:
                client(JoinChannelRequest(candidate))
                # بی‌صدا + آرشیو، تا تو لیست چت‌های اصلی دیده نشه
                try:
                    from telethon.tl.functions.account import UpdateNotifySettingsRequest
                    from telethon.tl.types import InputNotifyPeer, InputPeerNotifySettings
                    client(UpdateNotifySettingsRequest(peer=InputNotifyPeer(client.get_input_entity(candidate)),
                                                       settings=InputPeerNotifySettings(mute_until=2**31 - 1)))
                    client.edit_folder(candidate, 1)
                except Exception as e:
                    st["log"].append(f"{now_d:%Y-%m-%d %H:%M} ARCHIVE-ERR {str(e)[:60]}")
                st["joined"][str(candidate.id)] = {"title": candidate.title, "username": candidate.username,
                                                   "members": candidate.participants_count, "at": today}
                st["today"] += 1
                st["log"].append(f"{now_d:%Y-%m-%d %H:%M} JOINED @{candidate.username} {candidate.title}")
                print("joiner: joined", candidate.username)
            except errors.InviteRequestSentError:
                st["skipped"][str(candidate.id)] = "join request sent"
                st["log"].append(f"{now_d:%Y-%m-%d %H:%M} REQUESTED @{candidate.username}")
            except (errors.ChannelPrivateError, errors.UserBannedInChannelError, errors.ChannelInvalidError) as e:
                st["skipped"][str(candidate.id)] = type(e).__name__
    except (errors.FloodWaitError, errors.ChannelsTooMuchError) as e:
        st["paused_until"] = NOW + 48 * 3600
        st["log"].append(f"{now_d:%Y-%m-%d %H:%M} PAUSE {type(e).__name__}")
        notify("⚠️ تلگرام محدودیت عضویت در گروه گذاشت. ایجنت عضویت ۴۸ ساعت متوقف شد تا اکانتت سالم بمونه.")
    except Exception as e:
        st["log"].append(f"{now_d:%Y-%m-%d %H:%M} ERR {str(e)[:100]}")
        print("joiner error:", e)
    save(st)


if __name__ == "__main__":
    main()
