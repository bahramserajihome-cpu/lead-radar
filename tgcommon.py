"""ابزار مشترک اکانت دوم تلگرام (Telethon). کلید فقط از GitHub Secrets خوانده می‌شود."""
import os


def tg_creds():
    api_id, api_hash, sess = os.getenv("TG_API_ID"), os.getenv("TG_API_HASH"), os.getenv("TG_SESSION")
    if not (api_id and api_hash and sess):
        return None
    return int(api_id), api_hash, sess
