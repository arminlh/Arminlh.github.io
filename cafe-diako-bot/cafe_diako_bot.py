#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ربات مدیریت منوی کافه دیاکو
---------------------------
مدیر از داخل تلگرام آیتم اضافه/حذف می‌کند، قیمت را عوض می‌کند و
موجود/ناموجود را تغییر می‌دهد. هر تغییر در فایل menu.json روی گیت‌هاب
کامیت می‌شود و سایت منو (GitHub Pages) تا حدود یک دقیقه بعد به‌روز می‌شود.

متغیرهای محیطی:
  BOT_TOKEN      توکن ربات از BotFather (هرگز داخل چت نفرستید)
  ADMIN_IDS      آیدی عددی تلگرام مدیرها، با کاما جدا شود: 111,222
  GITHUB_TOKEN   توکن محدود گیت‌هاب با دسترسی نوشتن روی همان ریپو
  GITHUB_REPO    مثل arminlh/Arminlh.github.io
  GITHUB_BRANCH  پیش‌فرض main
  MENU_PATH      پیش‌فرض cafe-diako/menu.json
  MENU_URL       پیش‌فرض https://arminlh.github.io/cafe-diako/
  LOCAL_MENU     اگر GITHUB_TOKEN نباشد، منو در این فایل محلی ذخیره می‌شود (تست)
  QR_CARD        مسیر اختیاری عکس کارت QR برای ارسال از ربات
"""
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")  # فقط برای تست محلی؛ در اجرا از Secure Vault می‌آید
TG_CREDENTIAL = "custom.telegram-cafe-diako-bot"
GH_CREDENTIAL = "custom.cafe-diako-github"
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x}
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "arminlh/Arminlh.github.io")
GITHUB_BRANCH = os.environ.get("GITHUB_BRANCH", "main")
MENU_PATH = os.environ.get("MENU_PATH", "cafe-diako/menu.json")
MENU_URL = os.environ.get("MENU_URL", "https://arminlh.github.io/cafe-diako/")
LOCAL_MENU = os.environ.get("LOCAL_MENU", os.path.join(os.path.dirname(__file__), "..", "site", "menu.json"))
USE_GITHUB = os.environ.get("USE_GITHUB", "1") == "1"  # در تست محلی 0 می‌شود
# حالت مستقل: ربات روی GitHub Actions اجرا می‌شود، بدون Muse و بدون توکن گیت‌هاب؛
# خودش فایل‌ها را در ریپو می‌نویسد و ورک‌فلو آن‌ها را کامیت می‌کند.
ACTIONS_MODE = os.environ.get("BOT_MODE") == "actions"
STATE_FILE = os.environ.get("STATE_FILE", "")
QR_CARD = os.environ.get("QR_CARD", "")
IMAGES_DIR = os.environ.get("IMAGES_DIR", "")  # خالی یعنی کنار menu.json پوشه images

FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


# ---------------------------------------------------------------- منطق منو
def parse_price(text):
    """«۱۲۰» یعنی ۱۲۰ هزار تومان؛ «120000» یعنی همان ۱۲۰٬۰۰۰ تومان."""
    t = str(text).translate(FA_DIGITS)
    t = re.sub(r"[^\d]", "", t)
    if not t:
        return None
    n = int(t)
    if n < 10000:            # مدیرها معمولاً به هزار تومان می‌گویند
        n *= 1000
    return n


def fa_money(n):
    return f"{int(n):,}".replace(",", "٬").translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def slugify(name, taken):
    base = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-") or "item"
    slug, i = base, 2
    while slug in taken:
        slug = f"{base}-{i}"
        i += 1
    return slug


def all_ids(menu):
    ids = set()
    for cat in menu["categories"]:
        ids.add(cat["id"])
        for it in cat["items"]:
            ids.add(it["id"])
    return ids


def find_category(menu, cat_id):
    return next((c for c in menu["categories"] if c["id"] == cat_id), None)


def find_item(menu, item_id):
    for cat in menu["categories"]:
        for it in cat["items"]:
            if it["id"] == item_id:
                return cat, it
    return None, None


def add_item(menu, cat_id, name, price, desc=""):
    cat = find_category(menu, cat_id)
    if cat is None:
        raise ValueError("دسته پیدا نشد")
    item = {"id": slugify(name, all_ids(menu)), "name": name.strip(),
            "desc": desc.strip(), "price": int(price), "available": True, "badge": ""}
    cat["items"].append(item)
    return item


def add_category(menu, name, icon="☕"):
    cat = {"id": slugify(name, all_ids(menu)), "name": name.strip(), "icon": icon, "items": []}
    menu["categories"].append(cat)
    return cat


def set_price(menu, item_id, price):
    _, it = find_item(menu, item_id)
    if it is None:
        raise ValueError("آیتم پیدا نشد")
    it["price"] = int(price)
    return it


def toggle_item(menu, item_id):
    _, it = find_item(menu, item_id)
    if it is None:
        raise ValueError("آیتم پیدا نشد")
    it["available"] = not it.get("available", True)
    return it


def delete_item(menu, item_id):
    cat, it = find_item(menu, item_id)
    if it is None:
        raise ValueError("آیتم پیدا نشد")
    cat["items"].remove(it)
    return it


def menu_summary(menu):
    lines = []
    for cat in menu["categories"]:
        lines.append(f"\n{cat.get('icon','☕')} <b>{cat['name']}</b>")
        for it in cat["items"]:
            mark = "" if it.get("available", True) else " 🔴 ناموجود"
            lines.append(f"• {it['name']} — {fa_money(it['price'])} تومان{mark}")
    return "\n".join(lines).strip() or "منو خالی است."


# ---------------------------------------------------------------- ذخیره‌سازی
class MenuStore:
    """خواندن/نوشتن menu.json؛ روی گیت‌هاب یا فایل محلی (برای تست)."""

    def __init__(self):
        self._sha = None

    def _gh(self, method, path, payload=None):
        req = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}",
            method=method,
            data=json.dumps(payload).encode() if payload else None,
            headers={"Accept": "application/vnd.github+json",
                     "Content-Type": "application/json",
                     "User-Agent": "cafe-diako-menu-bot"})
        if GITHUB_TOKEN:
            req.add_header("Authorization", f"Bearer {GITHUB_TOKEN}")
        else:  # توکن محدود گیت‌هاب از Secure Vault، به‌صورت surrogate
            sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
            from dynamic_credentials import add_surrogate_to_request
            add_surrogate_to_request(req, GH_CREDENTIAL,
                                     allowed_hosts=["api.github.com"])
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())

    def load(self):
        if GITHUB_TOKEN or USE_GITHUB:
            try:
                data = self._gh("GET", f"{MENU_PATH}?ref={GITHUB_BRANCH}")
                self._sha = data["sha"]
                return json.loads(base64.b64decode(data["content"]).decode("utf-8"))
            except Exception as e:  # noqa: BLE001 - خواندن از نسخه محلی تا وصل شدن گیت‌هاب
                print("github load failed, local fallback:", e, file=sys.stderr)
        with open(LOCAL_MENU, encoding="utf-8") as f:
            return json.load(f)

    def save(self, menu, message):
        # برچسب «نمونه» فقط با دکمه‌ی انتشار رسمی در پنل برداشته می‌شود
        body = json.dumps(menu, ensure_ascii=False, indent=1)
        if GITHUB_TOKEN or USE_GITHUB:
            if self._sha is None:
                self.load()
            payload = {"message": message, "branch": GITHUB_BRANCH,
                       "content": base64.b64encode(body.encode()).decode(),
                       "sha": self._sha}
            result = self._gh("PUT", MENU_PATH, payload)
            self._sha = result["content"]["sha"]
        else:
            with open(LOCAL_MENU, "w", encoding="utf-8") as f:
                f.write(body)


STORE = MenuStore()
STATE = {}   # هش chat_id -> {"step":..., ...}
OFFSET = 0


def _sk(chat_id):
    return hashlib.sha256(str(chat_id).encode()).hexdigest()[:16]


def load_state():
    global OFFSET
    if STATE_FILE and os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        OFFSET = int(data.get("offset", 0))
        STATE.clear()
        STATE.update(data.get("chats", {}))


def save_state():
    if STATE_FILE:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"offset": OFFSET, "chats": STATE}, f, ensure_ascii=False)


# ---------------------------------------------------------------- تلگرام
def tg_url(method):
    if BOT_TOKEN:
        return f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
    from dynamic_credentials import dynamic_credential_entry, ensure_allowed_url
    entry = dynamic_credential_entry(TG_CREDENTIAL)
    # surrogate باید خام (با دونقطه) بنشیند؛ فرم URL-encode شده عوض نمی‌شود و 404 می‌دهد
    url = f"https://api.telegram.org/bot{entry['surrogate']}/{method}"
    ensure_allowed_url(url, ["api.telegram.org"])
    return url


def tg(method, **params):
    req = urllib.request.Request(
        tg_url(method),
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=65) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        print("telegram error", method, e.code, e.read().decode()[:300], file=sys.stderr)
        return {"ok": False}


def kb(rows):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


def send(chat_id, text, rows=None):
    params = dict(chat_id=chat_id, text=text, parse_mode="HTML",
                  disable_web_page_preview=True)
    if rows:
        params["reply_markup"] = kb(rows)
    return tg("sendMessage", **params)


def main_panel(chat_id):
    STATE.pop(_sk(chat_id), None)
    send(chat_id,
         "☕ <b>مدیریت منوی کافه دیاکو</b>\nهر تغییری بدهی، مستقیم روی سایت منو منتشر می‌شود.",
         [[("📋 دیدن منو و قیمت‌ها", "list")],
          [("➕ افزودن آیتم", "add"), ("📂 دسته‌ی جدید", "addcat")],
          [("✏️ ویرایش آیتم‌ها", "edit")],
          [("🔗 لینک منو و QR", "link")],
          [("✅ انتشار رسمی منو (برداشتن برچسب نمونه)", "official")]])


def category_rows(prefix, menu):
    return [[(f"{c.get('icon','☕')} {c['name']} ({len(c['items'])})", f"{prefix}:{c['id']}")]
            for c in menu["categories"]]


def item_rows(cat):
    rows = []
    for it in cat["items"]:
        mark = "🟢" if it.get("available", True) else "🔴"
        rows.append([(f"{mark} {it['name']} — {fa_money(it['price'])}", f"item:{it['id']}")])
    rows.append([("⬅️ بازگشت", "edit")])
    return rows


def item_panel(chat_id, item_id):
    menu = STORE.load()
    cat, it = find_item(menu, item_id)
    if it is None:
        send(chat_id, "این آیتم دیگر وجود ندارد.")
        return main_panel(chat_id)
    state = "🟢 موجود" if it.get("available", True) else "🔴 ناموجود"
    if it.get("image"):
        state += "\n📸 عکس دارد"
    send(chat_id,
         f"<b>{it['name']}</b> ({cat['name']})\n{it.get('desc','')}\n"
         f"قیمت: <b>{fa_money(it['price'])} تومان</b>\nوضعیت: {state}",
         [[("💰 تغییر قیمت", f"price:{it['id']}"),
           ("🔴 ناموجود کن" if it.get("available", True) else "🟢 موجود کن", f"toggle:{it['id']}")],
          [("📸 عکس آیتم", f"photo:{it['id']}")] +
          ([("🚫 حذف عکس", f"delphoto:{it['id']}")] if it.get("image") else []),
          [("🗑 حذف آیتم", f"del:{it['id']}")],
          [("⬅️ بازگشت", f"cat:{cat['id']}"), ("🏠 پنل اصلی", "home")]])


def publish(chat_id, menu, message, done_text):
    try:
        STORE.save(menu, message)
    except Exception as e:  # noqa: BLE001 - مدیر باید خطا را ببیند
        send(chat_id, f"⚠️ منتشر نشد: {e}\nدوباره تلاش کن یا به پشتیبانی بگو.")
        return
    when = ("در اجرای بعدی ربات روی گیت‌هاب منتشر می‌شود و تا چند دقیقه بعد روی سایت می‌نشیند"
            if ACTIONS_MODE else "تا حدود یک دقیقه دیگر روی سایت اعمال می‌شود")
    send(chat_id, f"✅ {done_text}\n{when}:\n{MENU_URL}",
         [[("🏠 پنل اصلی", "home")]])


def handle_callback(chat_id, data):
    if data == "home":
        return main_panel(chat_id)
    if data == "list":
        menu = STORE.load()
        return send(chat_id, "📋 <b>منوی فعلی</b>\n" + menu_summary(menu),
                    [[("🏠 پنل اصلی", "home")]])
    if data == "official":
        menu = STORE.load()
        if not menu.get("sample"):
            return send(chat_id, "منو همین حالا رسمی است و برچسب نمونه ندارد ✅",
                        [[("🏠 پنل اصلی", "home")]])
        return send(chat_id,
                    "قیمت‌های واقعی را وارد کرده‌ای و برچسب «نسخه نمونه» از سایت برداشته شود؟",
                    [[("✅ بله، رسمی کن", "official_ok"), ("نه، هنوز نمونه بماند", "home")]])
    if data == "official_ok":
        menu = STORE.load()
        menu["sample"] = False
        return publish(chat_id, menu, "منو: انتشار رسمی",
                       "منو رسمی شد و برچسب نمونه برداشته شد.")
    if data == "link":
        send(chat_id, f"🔗 لینک منو (همین را QR کن و روی میز بگذار):\n{MENU_URL}",
             [[("🏠 پنل اصلی", "home")]])
        if QR_CARD and os.path.exists(QR_CARD):
            send_photo(chat_id, QR_CARD, "کارت QR آماده‌ی چاپ برای روی میزها ☕")
        return
    if data == "add":
        menu = STORE.load()
        STATE[_sk(chat_id)] = {"step": "add_cat"}
        return send(chat_id, "آیتم جدید در کدام دسته است؟",
                    category_rows("addcat_item", menu) + [[("❌ انصراف", "home")]])
    if data == "addcat":
        STATE[_sk(chat_id)] = {"step": "new_cat_name"}
        return send(chat_id, "اسم دسته‌ی جدید را بفرست؛ مثلاً: قلیان", [[("❌ انصراف", "home")]])
    if data == "edit":
        menu = STORE.load()
        return send(chat_id, "کدام دسته را ویرایش می‌کنی؟",
                    category_rows("cat", menu) + [[("🏠 پنل اصلی", "home")]])

    kind, _, arg = data.partition(":")
    if kind == "cat":
        menu = STORE.load()
        cat = find_category(menu, arg)
        if cat:
            return send(chat_id, f"{cat.get('icon','☕')} <b>{cat['name']}</b> — آیتم را انتخاب کن:",
                        item_rows(cat))
    if kind == "item":
        return item_panel(chat_id, arg)
    if kind == "toggle":
        menu = STORE.load()
        it = toggle_item(menu, arg)
        word = "موجود" if it["available"] else "ناموجود"
        return publish(chat_id, menu, f"منو: {it['name']} {word} شد",
                       f"«{it['name']}» {word} شد.")
    if kind == "price":
        STATE[_sk(chat_id)] = {"step": "set_price", "item": arg}
        return send(chat_id, "قیمت جدید را بفرست؛ به هزار تومان هم می‌توانی بگویی، مثلاً <b>۱۵۰</b>",
                    [[("❌ انصراف", "home")]])
    if kind == "photo":
        STATE[_sk(chat_id)] = {"step": "await_photo", "item": arg}
        return send(chat_id, "عکس آیتم را همین‌جا بفرست 📸\nبهتر است افقی و روشن باشد؛ روی سایت بالای اسم آیتم می‌نشیند.",
                    [[("❌ انصراف", f"item:{arg}")]])
    if kind == "delphoto":
        menu = STORE.load()
        _, it = find_item(menu, arg)
        if it:
            it.pop("image", None)
            return publish(chat_id, menu, f"منو: حذف عکس {it['name']}",
                           f"عکس «{it['name']}» از سایت برداشته شد.")
    if kind == "del":
        menu = STORE.load()
        _, it = find_item(menu, arg)
        if it:
            return send(chat_id, f"«{it['name']}» از منو حذف شود؟",
                        [[("🗑 بله، حذف کن", f"delok:{arg}"), ("نه، برگرد", f"item:{arg}")]])
    if kind == "delok":
        menu = STORE.load()
        it = delete_item(menu, arg)
        return publish(chat_id, menu, f"منو: حذف {it['name']}", f"«{it['name']}» حذف شد.")
    if kind == "addcat_item":
        STATE[_sk(chat_id)] = {"step": "add_name", "cat": arg}
        return send(chat_id, "اسم آیتم جدید را بفرست؛ مثلاً: اسپرسو ماکیاتو",
                    [[("❌ انصراف", "home")]])


def download_photo(file_id, item_id):
    """عکس را از تلگرام می‌گیرد و کنار منو ذخیره می‌کند؛ مسیر نسبی سایت را برمی‌گرداند."""
    info = tg("getFile", file_id=file_id)
    file_path = info["result"]["file_path"]
    if BOT_TOKEN:
        url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}"
    else:
        sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
        from dynamic_credentials import dynamic_credential_entry
        entry = dynamic_credential_entry(TG_CREDENTIAL)
        url = f"https://api.telegram.org/file/bot{entry['surrogate']}/{file_path}"
    ext = os.path.splitext(file_path)[1].lower() or ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        ext = ".jpg"
    images_dir = IMAGES_DIR or os.path.join(os.path.dirname(os.path.abspath(LOCAL_MENU)), "images")
    os.makedirs(images_dir, exist_ok=True)
    dest = os.path.join(images_dir, f"{item_id}{ext}")
    with urllib.request.urlopen(url, timeout=60) as r:
        data = r.read()
    with open(dest, "wb") as f:
        f.write(data)
    return f"images/{item_id}{ext}"


def handle_photo(chat_id, photo_sizes):
    st = STATE.get(_sk(chat_id))
    if not st or st.get("step") != "await_photo":
        return send(chat_id, "برای گذاشتن عکس، از پنل مدیریت آیتم را انتخاب کن و «📸 عکس آیتم» را بزن.",
                    [[("🏠 پنل اصلی", "home")]])
    item_id = st["item"]
    STATE.pop(_sk(chat_id), None)
    try:
        rel = download_photo(photo_sizes[-1]["file_id"], item_id)
    except Exception as e:  # noqa: BLE001
        return send(chat_id, f"⚠️ عکس گرفته نشد: {e}\nدوباره بفرست.",
                    [[("🏠 پنل اصلی", "home")]])
    menu = STORE.load()
    _, it = find_item(menu, item_id)
    if it is None:
        return send(chat_id, "این آیتم دیگر وجود ندارد.", [[("🏠 پنل اصلی", "home")]])
    it["image"] = rel
    return publish(chat_id, menu, f"منو: عکس {it['name']}",
                   f"عکس «{it['name']}» روی سایت نشست 📸")


def handle_text(chat_id, text):
    st = STATE.get(_sk(chat_id))
    if text.strip() in ("/start", "/menu", "منو"):
        return main_panel(chat_id)
    if text.strip() == "/myid":
        return send(chat_id, f"آیدی عددی تو: <code>{chat_id}</code>")
    if not st:
        return main_panel(chat_id)

    step = st["step"]
    if step == "new_cat_name":
        menu = STORE.load()
        cat = add_category(menu, text)
        STATE.pop(_sk(chat_id), None)
        return publish(chat_id, menu, f"منو: دسته‌ی {cat['name']}",
                       f"دسته‌ی «{cat['name']}» ساخته شد؛ حالا از «افزودن آیتم» پرش کن.")
    if step == "add_name":
        st.update(step="add_price", name=text.strip())
        return send(chat_id, f"قیمت «{st['name']}» چند تومان است؟ به هزار تومان هم می‌شود، مثلاً <b>۱۵۰</b>",
                    [[("❌ انصراف", "home")]])
    if step == "add_price":
        price = parse_price(text)
        if not price:
            return send(chat_id, "قیمت را عددی بفرست؛ مثلاً ۱۵۰ یا 150000")
        st.update(step="add_desc", price=price)
        return send(chat_id, f"توضیح کوتاهش را بفرست (زیر اسمش در منو می‌آید) یا بزن «رد شو»",
                    [[("رد شو", "skip_desc")], [("❌ انصراف", "home")]])
    if step == "add_desc":
        menu = STORE.load()
        it = add_item(menu, st["cat"], st["name"], st["price"], text)
        STATE.pop(_sk(chat_id), None)
        return publish(chat_id, menu, f"منو: افزودن {it['name']}",
                       f"«{it['name']}» با قیمت {fa_money(it['price'])} تومان اضافه شد.")
    if step == "set_price":
        price = parse_price(text)
        if not price:
            return send(chat_id, "قیمت را عددی بفرست؛ مثلاً ۱۵۰ یا 150000")
        menu = STORE.load()
        it = set_price(menu, st["item"], price)
        STATE.pop(_sk(chat_id), None)
        return publish(chat_id, menu, f"منو: قیمت {it['name']} {price}",
                       f"قیمت «{it['name']}» شد {fa_money(price)} تومان.")
    return main_panel(chat_id)


def send_photo(chat_id, path, caption=""):
    boundary = "----cafediako" + str(int(time.time()))
    with open(path, "rb") as f:
        img = f.read()
    body = b""
    for name, value in (("chat_id", str(chat_id)), ("caption", caption)):
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                 f"{value}\r\n").encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; "
             f"filename=\"qr.png\"\r\nContent-Type: image/png\r\n\r\n").encode() + img
    body += f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        tg_url("sendPhoto"), data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except Exception as e:  # noqa: BLE001
        print("sendPhoto failed", e, file=sys.stderr)


def handle_update(upd):
    msg = upd.get("message") or {}
    cb = upd.get("callback_query") or {}
    chat_id = (msg.get("chat") or (cb.get("message") or {}).get("chat") or {}).get("id")
    if chat_id is None:
        return
    if cb:
        tg("answerCallbackQuery", callback_query_id=cb["id"])
    if chat_id not in ADMIN_IDS:
        if msg.get("text", "").strip() == "/myid":
            return send(chat_id, f"آیدی عددی تو: <code>{chat_id}</code>")
        return send(chat_id,
                    "سلام ☕ این ربات، پنل مدیریت منوی کافه دیاکو است.\n"
                    f"منوی کافه را اینجا ببین:\n{MENU_URL}")
    if cb:
        data = cb.get("data", "")
        if data == "skip_desc" and STATE.get(_sk(chat_id), {}).get("step") == "add_desc":
            st = STATE.pop(_sk(chat_id))
            menu = STORE.load()
            it = add_item(menu, st["cat"], st["name"], st["price"], "")
            return publish(chat_id, menu, f"منو: افزودن {it['name']}",
                           f"«{it['name']}» با قیمت {fa_money(it['price'])} تومان اضافه شد.")
        return handle_callback(chat_id, data)
    if msg.get("photo"):
        return handle_photo(chat_id, msg["photo"])
    if msg.get("text"):
        return handle_text(chat_id, msg["text"])


def run_once():
    """یک دور بررسی پیام‌ها؛ برای GitHub Actions (هر ۵ دقیقه)."""
    global OFFSET
    load_state()
    res = tg("getUpdates", offset=OFFSET, timeout=0,
             allowed_updates=["message", "callback_query"])
    updates = res.get("result", [])
    for upd in updates:
        OFFSET = upd["update_id"] + 1
        try:
            handle_update(upd)
        except Exception as e:  # noqa: BLE001
            print("update failed", e, file=sys.stderr)
    save_state()
    print(f"processed {len(updates)} updates; offset={OFFSET}")


def main():
    if not BOT_TOKEN:
        try:
            tg_url("getMe")
        except Exception as e:  # noqa: BLE001
            sys.exit(f"توکن ربات از Secure Vault خوانده نشد: {e}")
    if not ADMIN_IDS:
        print("هشدار: ADMIN_IDS خالی است؛ هیچ‌کس مدیر نیست. /myid بگیر و تنظیم کن.",
              file=sys.stderr)
    print("cafe diako bot started; github mode:", USE_GITHUB)
    offset = 0
    while True:
        try:
            res = tg("getUpdates", offset=offset, timeout=50,
                     allowed_updates=["message", "callback_query"])
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                try:
                    handle_update(upd)
                except Exception as e:  # noqa: BLE001 - یک آپدیت خراب ربات را نکشد
                    print("update failed", e, file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            print("poll failed", e, file=sys.stderr)
            time.sleep(5)


if __name__ == "__main__":
    if "--once" in sys.argv:
        run_once()
    else:
        main()
