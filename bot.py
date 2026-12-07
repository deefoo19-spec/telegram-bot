import asyncio, base64, logging, os, re, tempfile, urllib.parse
import requests, yt_dlp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, ContextTypes, filters

# load .env next to this file; real environment variables win
_env = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_env):
    for _l in open(_env, encoding="utf-8"):
        if "=" in _l and not _l.lstrip().startswith("#"):
            _k, _v = _l.strip().split("=", 1)
            if _v:
                os.environ.setdefault(_k, _v)
logging.basicConfig(filename=os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.log"),
                    level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
TOKEN = os.environ["BOT_TOKEN"]
SD_HEADERS = {"X-Key": os.environ.get("SD_KEY", "")}
URL_RE = re.compile(r"https?://\S+")
links = {}  # (chat_id, message_id) -> url or photo file_id; message ids repeat across chats
LINKS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "links.txt")

async def start(u: Update, c: ContextTypes.DEFAULT_TYPE):
    await u.message.reply_text("أرسل:\n• رابط فيديو (تيك توك، انستا، يوتيوب، X…) للتحميل\n• صورة لأكتب لك البرومبت حقها\n• /img وصف الصورة لتوليد صورة\n• /links روابطي في تيليجرام")

async def on_link(u: Update, c: ContextTypes.DEFAULT_TYPE):
    url = URL_RE.search(u.message.text).group()
    links[(u.message.chat_id, u.message.message_id)] = url
    kb = [[InlineKeyboardButton("🎬 فيديو", callback_data=f"v{u.message.message_id}"),
           InlineKeyboardButton("🎵 صوت", callback_data=f"a{u.message.message_id}")]]
    await u.message.reply_text("وش تبي؟", reply_markup=InlineKeyboardMarkup(kb))

async def on_choice(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    await q.answer()
    kind, url = q.data[0], links.get((q.message.chat_id, int(q.data[1:])))
    if not url:
        return await q.edit_message_text("انتهت صلاحيته، أرسله مرة ثانية")
    if kind == "d":
        return await describe(q, c, url)
    if kind == "g":
        c.user_data["edit_photo"] = url
        return await q.edit_message_text("✍️ اكتب البرومبت (بالإنجليزي أفضل):")
    if kind == "v" and "snapchat.com" in url and "/spotlight/" not in url:
        try:
            return await send_snap(q, url)
        except Exception as e:
            return await q.edit_message_text(f"❌ فشل التحميل: {str(e)[:300]}")
    await q.edit_message_text("⏳ جاري التحميل…")
    with tempfile.TemporaryDirectory() as d:
        opts = {"outtmpl": f"{d}/%(id)s.%(ext)s", "quiet": True, "noplaylist": True}
        if kind == "a":
            opts |= {"format": "bestaudio/best", "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}]}
        else:
            # YouTube rarely has single-file mp4s or known sizes, so cap height and merge with ffmpeg
            opts |= {"format": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/bv*[height<=720]+ba/b[height<=720]/b", "merge_output_format": "mp4"}
        try:
            with yt_dlp.YoutubeDL(opts) as y:
                await asyncio.to_thread(y.extract_info, url)
            path = os.path.join(d, os.listdir(d)[0])
            if os.path.getsize(path) > 50 * 1024 * 1024:  # Telegram bot upload limit
                return await q.edit_message_text("❌ الملف أكبر من 50 ميجا، تيليجرام ما يسمح للبوت يرسله. جرّب 🎵 صوت")
            with open(path, "rb") as f:
                if kind == "a":
                    await q.message.reply_audio(f, read_timeout=300, write_timeout=300)
                else:
                    await q.message.reply_video(f, read_timeout=300, write_timeout=300, supports_streaming=True)
            await q.delete_message()
        except Exception as e:
            await q.edit_message_text(f"❌ فشل التحميل: {str(e)[:300]}")

def snap_story(url):  # blocking; call via asyncio.to_thread
    # yt-dlp only knows Spotlight; public stories/highlights sit in the page's RSC payload as sequence items
    # shortcut: scrapes snapchat.com's page markup, breaks when they change it
    t = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text.replace('\\"', '"').replace(r"\u0026", "&")
    # the first sequence is the story the link opens; later ones are the profile's highlights (100+ clips)
    for seq in re.findall(r'"sequence":\{"items":\[(.*?)\]', t):
        items = re.findall(r'"kind":"(video|image)","id":"[^"]+","src":"([^"]+)"', seq)
        if items:
            return items
    return []

MAX_SNAPS = 20

async def send_snap(q, url):
    items = await asyncio.to_thread(snap_story, url)
    if not items:
        return await q.edit_message_text("❌ ما لقيت ستوري عامة في هالرابط (ستوريات الأصدقاء الخاصة ما تنزل)")
    await q.edit_message_text(f"⏳ لقيت {len(items)}، أرسل {min(len(items), MAX_SNAPS)}…")
    for kind, src in items[:MAX_SNAPS]:
        data = (await asyncio.to_thread(requests.get, src, timeout=120)).content
        if kind == "video":
            await q.message.reply_video(data, read_timeout=300, write_timeout=300, supports_streaming=True)
        else:
            await q.message.reply_photo(data)
    await q.delete_message()

async def on_photo(u: Update, c: ContextTypes.DEFAULT_TYPE):
    mid = u.message.message_id
    links[(u.message.chat_id, mid)] = u.message.photo[-1].file_id
    kb = [[InlineKeyboardButton("🔍 تحليل", callback_data=f"d{mid}"),
           InlineKeyboardButton("🎨 توليد صورة", callback_data=f"g{mid}")]]
    await u.message.reply_text("وش تبي أسوي بالصورة؟", reply_markup=InlineKeyboardMarkup(kb))

async def on_text(u: Update, c: ContextTypes.DEFAULT_TYPE):
    file_id = c.user_data.pop("edit_photo", None)
    if not file_id:
        if URL_RE.search(u.message.text):
            return await on_link(u, c)
        return
    sd = os.environ.get("SD_URL")
    if not sd:
        return await u.message.reply_text("❌ التوليد من صورة يحتاج سيرفر Colab شغال")
    msg = await u.message.reply_text("🎨 جاري التوليد…")
    try:
        data = await (await c.bot.get_file(file_id)).download_as_bytearray()
        r = await asyncio.to_thread(requests.post, f"{sd}/describe?prompt={urllib.parse.quote(u.message.text)}", data=bytes(data), timeout=180,
                          headers={**SD_HEADERS, "Content-Type": "application/octet-stream"})
        if r.status_code == 501:
            return await msg.edit_text("❌ " + r.text)
        r.raise_for_status()
        await u.message.reply_photo(r.content, caption=u.message.text[:1000])
        await msg.delete()
    except Exception as e:
        await msg.edit_text(f"❌ فشل: {str(e)[:300]}")

async def describe(q, c, file_id):
    msg = await q.edit_message_text("⏳ أحلل الصورة…")
    data = await (await c.bot.get_file(file_id)).download_as_bytearray()
    sd = os.environ.get("SD_URL")
    if sd:
        try:
            r = await asyncio.to_thread(requests.post, f"{sd}/describe", data=bytes(data), timeout=180, headers=SD_HEADERS)
            r.raise_for_status()
            return await msg.edit_text(r.text)
        except Exception as e:
            return await msg.edit_text(f"❌ فشل: {str(e)[:300]}")
    # Pollinations dropped anonymous image input (Dec 2026); Gemini's free API key needs no card
    key = os.environ.get("GEMINI_KEY")
    if not key:
        return await msg.edit_text("❌ تحليل الصورة يحتاج GEMINI_KEY في ملف .env أو سيرفر Colab شغال")
    try:
        body = {"contents": [{"parts": [
            {"text": "Write a detailed English text-to-image prompt that would recreate this image: subject, style, composition, lighting, colors, camera/lens, mood. Output only the prompt."},
            {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(bytes(data)).decode()}}]}]}
        for model in ("gemini-flash-latest", "gemini-flash-lite-latest"):  # free tier often 503s on the main model
            r = await asyncio.to_thread(requests.post, f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": key}, timeout=120, json=body)
            if r.status_code not in (429, 503):
                break
        r.raise_for_status()
        await msg.edit_text(r.json()["candidates"][0]["content"]["parts"][0]["text"][:4000])
    except Exception as e:
        await msg.edit_text(f"❌ فشل: {str(e)[:300]}")

async def img(u: Update, c: ContextTypes.DEFAULT_TYPE):
    prompt = " ".join(c.args)
    if not prompt:
        return await u.message.reply_text("اكتب: /img قطة تلبس نظارة")
    msg = await u.message.reply_text("🎨 جاري التوليد…")
    try:
        sd = os.environ.get("SD_URL")  # Colab server; falls back to Pollinations when unset
        url = f"{sd}/?prompt={urllib.parse.quote(prompt)}" if sd else f"https://image.pollinations.ai/prompt/{urllib.parse.quote(prompt)}?width=1024&height=1024&nologo=true"
        r = await asyncio.to_thread(requests.get, url, timeout=180, headers=SD_HEADERS if sd else {})
        r.raise_for_status()
        await u.message.reply_photo(r.content, caption=prompt[:1000])
        await msg.delete()
    except Exception as e:
        await msg.edit_text(f"❌ فشل: {str(e)[:300]}")

def read_links():
    out = []
    for line in open(LINKS_FILE, encoding="utf-8") if os.path.exists(LINKS_FILE) else []:
        if line.lstrip().startswith("#") or "=" not in line:
            continue
        value = line.split("=", 1)[1].strip()
        if not value:
            continue  # empty slot
        name, _, target = value.rpartition("|")
        target = target.strip()
        url = target if target.startswith("http") else "https://t.me/" + target.lstrip("@")
        out.append((name.strip() or target, url))
    return out

async def my_links(u: Update, c: ContextTypes.DEFAULT_TYPE):
    items = read_links()  # read every time so edits to links.txt need no restart
    if not items:
        return await u.message.reply_text("ما فيه روابط للحين. عبّها في ملف links.txt جنب البوت")
    kb = [[InlineKeyboardButton(n, url=l)] for n, l in items]
    await u.message.reply_text("📌 روابطي:", reply_markup=InlineKeyboardMarkup(kb))

app = Application.builder().token(TOKEN).build()
app.add_handler(CommandHandler("start", start))
app.add_handler(CommandHandler("img", img))
app.add_handler(CommandHandler("links", my_links))
app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
app.add_handler(MessageHandler(filters.PHOTO, on_photo))
app.add_handler(CallbackQueryHandler(on_choice))
app.run_polling()
