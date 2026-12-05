#!/usr/bin/env python3
"""
رادار مشتری املاک دبی — Majeed Seraji
هر بار اجرا: منابع عمومی را می‌گردد، پست‌هایی که کسی دنبال خرید/سرمایه‌گذاری ملک در دبی است
را پیدا می‌کند، نمره می‌دهد و پست‌های داغ را با یک متن جواب آماده به تلگرام می‌فرستد.

متغیرهای محیطی (در GitHub Secrets):
  TELEGRAM_BOT_TOKEN   الزامی — توکن ربات از BotFather
  TELEGRAM_CHAT_ID     اختیاری — اگر نباشد، از اولین پیامی که به ربات بدهید خودش پیدا می‌کند
  ANTHROPIC_API_KEY    اختیاری — اگر باشد، هوش مصنوعی نمره و جواب آماده می‌نویسد
  REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET   اختیاری — دسترسی مطمئن‌تر به Reddit
  TG_API_ID / TG_API_HASH / TG_SESSION      اختیاری — خواندن گروه‌های تلگرام (فاز ۲)
"""
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
STATE_FILE = ROOT / "state" / "seen.json"
UA = "Mozilla/5.0 (compatible; LeadRadar/1.0; +https://amlakdubai.me)"
NOW = time.time()
MAX_AGE = CONFIG.get("max_age_hours", 72) * 3600
DUBAI_SUBS = {"dubai", "uae", "dubairealestate", "abudhabi", "dubaiexpats", "sharjah"}

session = requests.Session()
session.headers["User-Agent"] = UA
problems = []  # منابعی که این دفعه جواب ندادند


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- state
def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"seen": {}, "chat_id": None, "tg_offset": 0, "welcomed": False, "total_alerts": 0}


def save_state(st):
    cutoff = NOW - 10 * 86400
    st["seen"] = {k: v for k, v in st["seen"].items() if v > cutoff}
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- sources
def strip_html(s):
    s = re.sub(r"<br\s*/?>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"[ \t]+", " ", html.unescape(s)).strip()


def reddit_token():
    cid, sec = os.getenv("REDDIT_CLIENT_ID"), os.getenv("REDDIT_CLIENT_SECRET")
    if not (cid and sec):
        return None
    try:
        r = session.post("https://www.reddit.com/api/v1/access_token",
                         auth=(cid, sec), data={"grant_type": "client_credentials"}, timeout=20)
        r.raise_for_status()
        return r.json()["access_token"]
    except Exception as e:
        problems.append(f"Reddit login: {e}")
        return None


def reddit_items_json(path, params, token):
    r = session.get("https://oauth.reddit.com" + path, params=params,
                    headers={"Authorization": f"bearer {token}"}, timeout=25)
    r.raise_for_status()
    out = []
    for ch in r.json().get("data", {}).get("children", []):
        d = ch.get("data", {})
        out.append({
            "id": "rd_" + d.get("id", ""),
            "source": "Reddit",
            "where": "r/" + d.get("subreddit", ""),
            "title": d.get("title", ""),
            "text": d.get("selftext", "")[:3000],
            "url": "https://www.reddit.com" + d.get("permalink", ""),
            "created": float(d.get("created_utc", NOW)),
            "author": d.get("author", ""),
        })
    return out


def reddit_items_rss(url):
    import feedparser
    r = session.get(url, timeout=25)
    r.raise_for_status()
    feed = feedparser.parse(r.content)
    out = []
    for e in feed.entries:
        created = time.mktime(e.updated_parsed) if getattr(e, "updated_parsed", None) else NOW
        content = e.content[0].value if getattr(e, "content", None) else e.get("summary", "")
        sub = e.tags[0].term if getattr(e, "tags", None) else ""
        out.append({
            "id": "rd_" + e.get("id", e.get("link", "")).split("_")[-1],
            "source": "Reddit",
            "where": ("r/" + sub) if sub else "Reddit",
            "title": e.get("title", ""),
            "text": strip_html(content)[:3000],
            "url": e.get("link", ""),
            "created": created,
            "author": e.get("author", ""),
        })
    return out


def fetch_reddit():
    token = reddit_token()
    items = []
    for q in CONFIG.get("reddit_searches", []):
        try:
            if token:
                items += reddit_items_json("/search", {"q": q, "sort": "new", "t": "week", "limit": 50}, token)
            else:
                url = "https://www.reddit.com/search.rss?" + urllib.parse.urlencode({"q": q, "sort": "new", "t": "week"})
                items += reddit_items_rss(url)
        except Exception as e:
            problems.append(f"Reddit search: {str(e)[:80]}")
            break  # اگر یکی بلاک شد، بقیه هم بلاک می‌شوند
        time.sleep(2)
    for sub in CONFIG.get("reddit_subreddits", []):
        try:
            if token:
                items += reddit_items_json(f"/r/{sub}/new", {"limit": 50}, token)
            else:
                items += reddit_items_rss(f"https://www.reddit.com/r/{sub}/new.rss?limit=50")
        except Exception as e:
            problems.append(f"r/{sub}: {str(e)[:60]}")
        time.sleep(2)
    return items


def fetch_telegram_public():
    from bs4 import BeautifulSoup
    items = []
    for ch in CONFIG.get("telegram_public_channels", []):
        ch = ch.lstrip("@").replace("https://t.me/", "")
        try:
            r = session.get(f"https://t.me/s/{ch}", timeout=25)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for m in soup.select(".tgme_widget_message"):
                post = m.get("data-post", "")
                t = m.select_one(".tgme_widget_message_text")
                tm = m.select_one("time")
                if not post or not t:
                    continue
                created = NOW
                if tm and tm.get("datetime"):
                    from datetime import datetime
                    created = datetime.fromisoformat(tm["datetime"]).timestamp()
                items.append({
                    "id": "tg_" + post,
                    "source": "Telegram",
                    "where": "@" + ch,
                    "title": "",
                    "text": t.get_text("\n").strip()[:3000],
                    "url": "https://t.me/" + post,
                    "created": created,
                    "author": "",
                    "dubai_context": True,
                })
        except Exception as e:
            problems.append(f"@{ch}: {str(e)[:60]}")
    return items


def fetch_telegram_groups():
    """فاز ۲: خواندن گروه‌های تلگرام با یک اکانت جدا (Telethon)."""
    from tgcommon import tg_creds
    creds = tg_creds()
    log("telegram creds:", {k: bool(os.getenv(k)) for k in ("TG_API_ID", "TG_API_HASH", "TG_SESSION")})
    if not creds:
        return []
    api_id, api_hash, sess = creds
    try:
        from telethon.sync import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        problems.append("telethon not installed")
        return []
    items = []
    try:
        with TelegramClient(StringSession(sess), int(api_id), api_hash) as client:
            targets = list(CONFIG.get("telegram_groups", []))
            # همه گروه‌هایی که اکانت عضوشان است
            for d in client.iter_dialogs(limit=200):
                if d.is_group:
                    targets.append(d.entity)
            log("telegram groups found:", len(targets))
            done = set()
            for tgt in targets:
                try:
                    ent = client.get_entity(tgt) if isinstance(tgt, str) else tgt
                    if ent.id in done:
                        continue
                    done.add(ent.id)
                    uname = getattr(ent, "username", None)
                    title = getattr(ent, "title", "") or str(uname)
                    for msg in client.iter_messages(ent, limit=100):
                        if msg.out or not msg.message or msg.date.timestamp() < NOW - MAX_AGE:
                            continue
                        sender = msg.sender
                        s_user = getattr(sender, "username", None) if sender else None
                        url = f"https://t.me/{uname}/{msg.id}" if uname else (f"https://t.me/{s_user}" if s_user else "")
                        items.append({
                            "id": f"tgg_{ent.id}_{msg.id}",
                            "source": "Telegram group",
                            "where": title,
                            "title": "",
                            "text": msg.message[:3000],
                            "url": url,
                            "created": msg.date.timestamp(),
                            "author": ("@" + s_user) if s_user else "",
                            "dubai_context": True,
                        })
                except Exception as e:
                    problems.append(f"group {tgt}: {str(e)[:60]}")
    except Exception as e:
        problems.append(f"Telegram login: {str(e)[:80]}")
    log("telegram messages read:", len(items))
    return items


# ---------------------------------------------------------------- scoring
STRONG = ["looking to buy", "want to buy", "planning to buy", "thinking of buying", "should i buy",
          "thinking about buying", "plan to buy", "buy my first", "worth buying", "advice on buying",
          "بخرم", "بخریم", "قصد خرید", "میخوام بخرم", "می‌خوام بخرم", "دنبال خرید", "می‌خواهم بخرم"]


def norm(s):
    return (s or "").lower().replace("‌", " ")


PHONE_RE = re.compile(r"(\+?\d[\d\s\-]{8,}\d)|([\u06F0-\u06F9\u0660-\u0669][\u06F0-\u06F9\u0660-\u0669\s\-]{8,})")
LINK_RE = re.compile(r"(https?://|www\.|t\.me/|wa\.me|@[A-Za-z0-9_]{4,})", re.I)
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
AGENT_WORDS = ["تماس بگیرید", "جهت مشاوره", "جهت اطلاعات", "مشاوره رایگان", "فروش فوری", "فروش ویژه", "پیش فروش", "پیش‌فروش",
               "آفر", "تخفیف", "رزرو", "واگذاری", "به فروش میرسد", "به فروش می‌رسد", "قیمت استثنایی", "پرداخت اقساطی",
               "پلن پرداخت", "تحویل", "سازنده", "پروژه", "لوکیشن", "استخدام", "تبلیغ", "کانال ما", "دایرکت", "پیوی",
               "پی وی", "واتساپ", "مشاور املاک", "املاک ما", "شرکت", "بلیط", "تور ", "کاریابی", "نیازمندیم",
               "dm me", "contact us", "call now", "for sale", "payment plan", "handover", "launch", "exclusive", "our agency",
               "whatsapp", "book now", "limited units", "starting from", "roi of", "brokerage", "hiring"]
SEEK_WORDS = ["دنبال", "میخوام", "می‌خوام", "می خوام", "میخواهم", "می‌خواهم", "قصد دارم", "قصد خرید", "کسی ", "سراغ دار",
              "معرفی کنید", "معرفی کنین", "پیشنهاد می", "پیشنهادتون", "راهنمایی", "بخرم", "بخریم", "اجاره کنم", "بگیرم",
              "نیاز دارم", "لازم دارم", "کجا ", "چطوره", "چه منطقه", "کدوم منطقه", "تجربه", "ارزش داره", "بهتره",
              "looking for", "looking to", "want to buy", "planning to", "thinking of", "need a", "any recommendation",
              "recommend", "advice", "should i", "where to", "which area", "is it worth", "anyone"]
PROPERTY_WORDS = ["ملک", "خانه", "خونه", "آپارتمان", "اپارتمان", "ویلا", "واحد", "استودیو", "یک خواب", "یه خواب", "دو خواب",
                  "سه خواب", "اجاره", "خرید", "سرمایه", "گلدن", "اقامت از طریق", "رهن", "مسکن", "property", "apartment",
                  "villa", "flat", "studio", "1br", "2br", "1 bed", "2 bed", "rent", "buy", "invest", "off plan", "off-plan",
                  "golden visa", "real estate", "home", "house"]
BUY_WORDS = ["خرید", "بخرم", "بخریم", "سرمایه", "گلدن", "اقامت از طریق", "buy", "invest", "purchase", "off plan",
             "off-plan", "golden visa", "mortgage"]


BUSINESS_VOICE = ["میکنیم", "می‌کنیم", "می کنیم", "میدهیم", "می‌دهیم", "ارائه", "خدمات", "تیم ما", "با ما", "به ما",
                  "پیام دهید", "پیام بدید", "اطلاعات بیشتر", "عضویت", "کانال", "لینک", "ویس", "وکیل", "سفارش", "ارسال بار",
                  "هزینه", "شروع قیمت", "قیمت از", "فرصت", "از دست ندهید", "بسپار", "تضمین", "کمکم کنین", "کمک کنید",
                  "we offer", "our ", "contact", "services", "join", "click", "promo", "discount"]
OTHER_PLACES = ["عمان", "ترکیه", "استانبول", "گرجستان", "تفلیس", "قبرس", "کانادا", "آلمان", "اروپا", "مالزی", "تایلند",
                "عراق", "ارمنستان", "oman", "turkey", "istanbul", "georgia", "cyprus", "canada"]
FIRST_PERSON = ["دنبال", "میخوام", "می‌خوام", "می خوام", "میخواهم", "می‌خواهم", "قصد دارم", "قصد خرید", "سراغ دار",
                "معرفی کنید", "معرفی کنین", "معرفی میکنید", "راهنمایی کنید", "راهنمایی کنین", "راهنماییم", "بخرم", "بخریم",
                "اجاره کنم", "بگیرم", "نیاز دارم", "لازم دارم", "کسی میتونه", "کسی می‌تونه", "کسی تجربه", "تجربه دارید",
                "ارزش داره", "پیشنهادتون", "نظرتون", "مشورت",
                "looking for", "looking to", "want to buy", "planning to buy", "thinking of buying", "should i buy",
                "any recommendation", "any advice", "which area", "is it worth"]


def keyword_score(it):
    """فقط کسی که خودش دنبال ملک در دبی است. آگهی، مشاور، خدمات، کمک‌خواهی و کشورهای دیگر رد می‌شوند."""
    raw = it["title"] + "\n" + it["text"]
    t = norm(raw)
    sub = it["where"].lower().removeprefix("r/")
    in_dubai = it.get("dubai_context") or sub in DUBAI_SUBS or any(w in t for w in CONFIG["location_words"])
    if not in_dubai:
        return 0
    if PHONE_RE.search(raw) or LINK_RE.search(raw) or re.search(r"\d{12,}", raw):
        return 0
    if len(raw) > 400 or raw.count("\n") > 6 or len(EMOJI_RE.findall(raw)) > 3:
        return 0
    if any(norm(w) in t for w in AGENT_WORDS + BUSINESS_VOICE + OTHER_PLACES):
        return 0
    seek = any(norm(w) in t for w in FIRST_PERSON)
    prop = any(norm(w) in t for w in PROPERTY_WORDS)
    if not (seek and prop):
        return 0
    score = 65
    if any(norm(w) in t for w in BUY_WORDS):
        score += 20
    if "?" in raw or "؟" in raw:
        score += 10
    return min(100, score)


def ai_score(batch):
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key or not batch:
        return None
    posts = [{"id": it["id"], "where": f'{it["source"]} {it["where"]}',
              "text": (it["title"] + "\n" + it["text"])[:1500]} for it in batch]
    prompt = f"""You help Majeed Seraji, an independent Dubai real estate advisor (off-plan specialist, speaks Persian and English), find people who may need help buying or investing in Dubai property.

For each post below decide if the AUTHOR is a potential client: someone who wants to buy, invest in, or get a golden visa through Dubai/UAE property, or is relocating and considering buying. Agents, developers, ads, sellers, job posts, news and pure rental-only questions are NOT leads (rent-to-buy curiosity can be a weak lead).

Return ONLY a JSON array, one object per post:
{{"id": "...", "score": 0-100 (100 = ready buyer with budget/timeline), "kind": "buyer|investor|relocating|renter|agent_or_ad|other",
 "summary_fa": "one short Persian line: who they are and what they want (budget/area if given)",
 "reply": "a short, genuinely helpful public reply in the SAME language as the post (2-4 sentences). Answer their actual question with one concrete useful point, sound like a real person, no hype, no emojis spam, never mention any company or agency name. End by offering more help: on Reddit say they can DM; in Telegram you may add WhatsApp {CONFIG.get('whatsapp')}."}}

Posts:
{json.dumps(posts, ensure_ascii=False)}"""
    try:
        r = session.post("https://api.anthropic.com/v1/messages", timeout=90, headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": os.getenv("CLAUDE_MODEL", "claude-haiku-5-5"), "max_tokens": 4000,
                  "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        txt = "".join(b.get("text", "") for b in r.json().get("content", []))
        m = re.search(r"\[.*\]", txt, re.S)
        return {o["id"]: o for o in json.loads(m.group(0))} if m else None
    except Exception as e:
        problems.append(f"AI: {str(e)[:80]}")
        return None


# ---------------------------------------------------------------- telegram bot
def tg(method, **data):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    r = session.post(f"https://api.telegram.org/bot{token}/{method}", json=data, timeout=25)
    return r.json()


def find_chat_id(st):
    if os.getenv("TELEGRAM_CHAT_ID"):
        return os.getenv("TELEGRAM_CHAT_ID")
    if st.get("chat_id"):
        return st["chat_id"]
    res = tg("getUpdates", offset=st.get("tg_offset", 0), timeout=0)
    for u in res.get("result", []):
        st["tg_offset"] = u["update_id"] + 1
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private" and not st.get("chat_id"):
            st["chat_id"] = chat["id"]
    return st.get("chat_id")


def badge(score):
    return "🔥 داغ" if score >= 80 else ("🟠 گرم" if score >= 60 else "🟡 سرد")


DM_TEMPLATE = ("سلام وقتتون بخیر 🌹 پیامتون رو تو گروه «{where}» دیدم که دنبال ملک در دبی هستید. "
               "من مجید هستم، مشاور مستقل املاک و سرمایه‌گذاری در دبی. اگه دوست داشته باشید، با توجه به بودجه و هدفتون "
               "چند گزینه خوب و مطمئن براتون می‌فرستم. واتساپ: +971503556005")


def alert_buttons(it):
    rows = []
    a = it.get("author") or ""
    if a.startswith("@"):
        rows.append([{"text": "💬 پیام به این مشتری", "url": f"https://t.me/{a[1:]}"}])
    if it.get("url"):
        rows.append([{"text": "🔗 دیدن پیامش در گروه", "url": it["url"]}])
    return {"inline_keyboard": rows} if rows else None


def format_alert(it, ai):
    score = ai.get("score", it["kw"]) if ai else it["kw"]
    e = html.escape
    lines = [f"<b>{badge(score)} — {score}/100</b>",
             f"📍 {e(it['source'])} · {e(it['where'])}"]
    if it.get("author"):
        lines.append(f"👤 {e(it['author'])}")
    if ai and ai.get("summary_fa"):
        lines.append(f"📝 {e(ai['summary_fa'])}")
    body = (it["title"] + ("\n" if it["title"] else "") + it["text"]).strip()
    if len(body) > 600:
        body = body[:600] + "…"
    lines.append(f"\n<blockquote>{e(body)}</blockquote>")
    reply = (ai or {}).get("reply") or DM_TEMPLATE.format(where=it["where"])
    lines.append("✍️ پیام آماده (لمس کن تا کپی بشه، بعد دکمه «پیام به این مشتری» رو بزن):")
    lines.append(f"<code>{e(reply)}</code>")
    return "\n".join(lines)[:4000]


# ---------------------------------------------------------------- main
def main():
    if not os.getenv("TELEGRAM_BOT_TOKEN"):
        log("TELEGRAM_BOT_TOKEN missing"); sys.exit(1)
    st = load_state()
    if st.get("scorer_v") != 3:
        st["seen"] = {k: v for k, v in st["seen"].items() if not k.startswith("tgg_")}
        st["scorer_v"] = 3
    chat_id = find_chat_id(st)
    if not chat_id:
        log("هنوز کسی به ربات پیام نداده — در تلگرام به ربات /start بفرستید.")
        save_state(st); return
    if not st.get("welcomed"):
        tg("sendMessage", chat_id=chat_id, parse_mode="HTML", text=(
            "✅ <b>رادار مشتری روشن شد</b>\n\n"
            "از این به بعد هر نیم ساعت اینترنت رو می‌گردم و هر کس دنبال خرید یا سرمایه‌گذاری ملک در دبی باشه، "
            "همینجا با یه متن جواب آماده برات می‌فرستم.\n\n"
            "🔥 داغ = خریدار جدی · 🟠 گرم = علاقه‌مند\n"
            "تو فقط روی لینک بزن و جواب بده."))
        st["welcomed"] = True

    items = []
    items += fetch_reddit()
    items += fetch_telegram_public()
    items += fetch_telegram_groups()
    log(f"collected {len(items)} items; problems: {problems}")

    fresh, seen_now = [], set()
    for it in items:
        if not it["id"] or it["id"] in st["seen"] or it["id"] in seen_now:
            continue
        seen_now.add(it["id"])
        st["seen"][it["id"]] = NOW
        h = "h_" + hashlib.md5(norm(it["text"])[:300].encode()).hexdigest()
        if h in st["seen"]:
            continue
        st["seen"][h] = NOW
        if it["created"] < NOW - MAX_AGE:
            continue
        it["kw"] = keyword_score(it)
        if it["kw"] >= 50:
            fresh.append(it)
    fresh.sort(key=lambda x: -x["kw"])
    fresh = fresh[:40]
    log(f"candidates after keyword filter: {len(fresh)}")

    ai_all = {}
    for i in range(0, len(fresh), 10):
        res = ai_score(fresh[i:i + 10])
        if res:
            ai_all.update(res)
    use_ai = bool(ai_all)

    min_score = CONFIG.get("min_score_to_alert", 60)
    picked = []
    for it in fresh:
        ai = ai_all.get(it["id"]) if use_ai else None
        if use_ai:
            if not ai or ai.get("kind") in ("agent_or_ad", "other") or ai.get("score", 0) < min_score:
                continue
            it["final"] = ai["score"]
        else:
            if it["kw"] < min_score:
                continue
            it["final"] = it["kw"]
        picked.append((it, ai))
    picked.sort(key=lambda p: -p[0]["final"])
    picked = picked[:CONFIG.get("max_alerts_per_run", 15)]

    for it, ai in picked:
        extra = {"reply_markup": alert_buttons(it)} if alert_buttons(it) else {}
        res = tg("sendMessage", chat_id=chat_id, parse_mode="HTML",
                 text=format_alert(it, ai), disable_web_page_preview=True, **extra)
        if not res.get("ok"):
            log("send failed:", res)
        time.sleep(1.2)
    st["total_alerts"] = st.get("total_alerts", 0) + len(picked)
    st["last_run"] = NOW
    st["last_problems"] = problems[:10]
    save_state(st)
    log(f"sent {len(picked)} alerts")


if __name__ == "__main__":
    main()
