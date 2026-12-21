
import os
import json
import time
import hmac
import uuid
import sqlite3
import asyncio
import threading
from collections import defaultdict, deque
from urllib.parse import urlencode
from pathlib import Path
from functools import wraps

import requests
import discord
from discord.ext import commands
from discord import app_commands
from flask import (
    Flask, request, redirect, session, url_for,
    render_template_string, flash, abort
)
from werkzeug.utils import secure_filename

# =========================================================
# L7 CONFIGURATION
# =========================================================

TOKEN = os.getenv("DISCORD_TOKEN", "")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
DASHBOARD_SECRET = os.getenv("DASHBOARD_SECRET", "")
PUBLIC_URL = os.getenv(
    "PUBLIC_URL", "https://app-4b63e7c8.fadehost.app"
).rstrip("/")
REDIRECT_URI = os.getenv(
    "REDIRECT_URI", PUBLIC_URL + "/callback"
)
PORT = int(os.getenv("PORT", "8080"))

DB_FILE = "l7_data.sqlite3"
UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

MAX_UPLOAD_SIZE = 5 * 1024 * 1024
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

if not TOKEN or not CLIENT_ID or not CLIENT_SECRET or not DASHBOARD_SECRET:
    print("WARNING: Discord environment variables are missing.")

# =========================================================
# DATABASE
# =========================================================

def db():
    con = sqlite3.connect(DB_FILE)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    con = db()
    cur = con.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            guild_id TEXT PRIMARY KEY,
            data TEXT NOT NULL DEFAULT '{}'
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS embeds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id TEXT NOT NULL,
            name TEXT NOT NULL,
            data TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS warnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            moderator_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            channel_id TEXT PRIMARY KEY,
            guild_id TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
        )
    """)

    con.commit()
    con.close()


def get_settings(guild_id):
    con = db()
    row = con.execute(
        "SELECT data FROM settings WHERE guild_id=?",
        (str(guild_id),)
    ).fetchone()
    con.close()

    defaults = {
        "welcome_enabled": False,
        "welcome_channel": "",
        "welcome_message": "Welcome {user} to {server}!",
        "welcome_image": "",
        "leave_enabled": False,
        "leave_channel": "",
        "leave_message": "{user} left the server.",
        "autorole": "",
        "log_channel": "",
        "anti_spam": False,
        "anti_raid": False,
        "anti_nuke": False,
        "automod": False,
        "blocked_words": [],
        "block_links": False,
        "lockdown": False,
        "verification_role": "",
        "verification_channel": "",
        "ticket_channel": "",
        "support_role": ""
    }

    if row:
        try:
            defaults.update(json.loads(row["data"]))
        except Exception:
            pass

    return defaults


def save_settings(guild_id, data):
    con = db()
    con.execute("""
        INSERT INTO settings(guild_id, data)
        VALUES(?, ?)
        ON CONFLICT(guild_id)
        DO UPDATE SET data=excluded.data
    """, (str(guild_id), json.dumps(data)))
    con.commit()
    con.close()


def save_embed(guild_id, name, data, embed_id=None):
    con = db()

    if embed_id:
        con.execute("""
            UPDATE embeds SET name=?, data=?
            WHERE id=? AND guild_id=?
        """, (name, json.dumps(data), embed_id, str(guild_id)))
    else:
        con.execute("""
            INSERT INTO embeds(guild_id, name, data, created_at)
            VALUES(?, ?, ?, ?)
        """, (str(guild_id), name, json.dumps(data), int(time.time())))

    con.commit()
    con.close()


def get_embeds(guild_id):
    con = db()
    rows = con.execute(
        "SELECT * FROM embeds WHERE guild_id=? ORDER BY id DESC",
        (str(guild_id),)
    ).fetchall()
    con.close()
    return rows


def get_embed(guild_id, embed_id):
    con = db()
    row = con.execute("""
        SELECT * FROM embeds WHERE id=? AND guild_id=?
    """, (embed_id, str(guild_id))).fetchone()
    con.close()
    return row


init_db()

# =========================================================
# FLASK
# =========================================================

app = Flask(__name__)
app.secret_key = DASHBOARD_SECRET
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_SIZE
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.permanent_session_lifetime = 60 * 60 * 24 * 7


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = uuid.uuid4().hex
    return session["csrf"]


def check_csrf():
    supplied = request.form.get("csrf", "")
    expected = session.get("csrf", "")
    if not supplied or not expected or not hmac.compare_digest(
        supplied, expected
    ):
        abort(400, "Invalid form token. Refresh the page.")


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login"))
        return func(*args, **kwargs)
    return wrapper


def discord_headers(token=None):
    return {
        "Authorization": "Bearer " + (token or session.get("access_token", ""))
    }


def get_user_guilds():
    response = requests.get(
        "https://discord.com/api/users/@me/guilds",
        headers=discord_headers(),
        timeout=15
    )
    if response.status_code != 200:
        return []
    return response.json()


def can_manage_guild(guild):
    permissions = int(guild.get("permissions", 0))
    return (
        guild.get("owner", False)
        or bool(permissions & 0x8)
        or bool(permissions & 0x20)
    )


def require_guild(guild_id):
    guilds = get_user_guilds()
    selected = next(
        (g for g in guilds if str(g["id"]) == str(guild_id)),
        None
    )

    if not selected or not can_manage_guild(selected):
        abort(403)

    if bot.get_guild(int(guild_id)) is None:
        flash("البوت غير موجود في هذا السيرفر. استخدم Add App أولاً.")

    return selected


def page(title, body, **kwargs):
    return render_template_string("""
    <!doctype html>
    <html lang="ar" dir="rtl">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width,initial-scale=1">
      <title>{{ title }} | L7</title>
      <style>
        *{box-sizing:border-box}
        body{margin:0;background:#080d1b;color:#f2f4fa;
             font-family:Arial,sans-serif}
        header{background:#101a30;padding:18px 24px;
               border-bottom:1px solid #263653}
        header strong{color:#d8b45a;font-size:24px}
        main{max-width:1100px;margin:25px auto;padding:15px}
        .card{background:#111d33;border:1px solid #263653;
              border-radius:14px;padding:20px;margin-bottom:18px}
        h1,h2{color:#e5c36a}
        a{color:#e5c36a;text-decoration:none}
        input,textarea,select{width:100%;padding:12px;margin:7px 0 14px;
          border-radius:8px;border:1px solid #354563;
          background:#091426;color:white}
        textarea{min-height:110px}
        button,.btn{display:inline-block;padding:11px 17px;
          background:#b9923e;color:#101522;border:0;border-radius:8px;
          cursor:pointer;font-weight:bold;margin:4px}
        .secondary{background:#253550;color:white}
        .danger{background:#a43d48;color:white}
        .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
        .muted{color:#aab5c9;font-size:13px}
        .nav{display:flex;gap:13px;flex-wrap:wrap;margin-top:12px}
        .nav a{background:#1a2943;padding:9px 12px;border-radius:8px}
        label{display:block;color:#cbd4e4}
        img.preview{max-width:100%;max-height:220px;object-fit:contain}
        .flash{background:#3a3040;padding:12px;border-radius:8px;margin:8px 0}
      </style>
    </head>
    <body>
      <header>
        <strong>L7</strong>
        <span class="muted"> Dashboard</span>
        <nav class="nav">
          <a href="/">الرئيسية</a>
          <a href="/logout">تسجيل الخروج</a>
        </nav>
      </header>
      <main>
        {% for msg in get_flashed_messages() %}
          <div class="flash">{{msg}}</div>
        {% endfor %}
        <h1>{{title}}</h1>
        {{body|safe}}
      </main>
    </body>
    </html>
    """, title=title, body=body, **kwargs)


# =========================================================
# DISCORD OAUTH
# =========================================================

@app.route("/login")
def login():
    state = uuid.uuid4().hex
    session["oauth_state"] = state

    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "identify guilds",
        "state": state
    }

    return redirect(
        "https://discord.com/oauth2/authorize?" + urlencode(params)
    )


@app.route("/callback")
def callback():
    code = request.args.get("code")
    state = request.args.get("state")

    if not code or not state or not hmac.compare_digest(
        state, session.get("oauth_state", "")
    ):
        abort(400, "Invalid OAuth state")

    response = requests.post(
        "https://discord.com/api/oauth2/token",
        data={
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=15
    )

    if response.status_code != 200:
        abort(400, "Discord login failed")

    token_data = response.json()
    session["access_token"] = token_data["access_token"]

    user_response = requests.get(
        "https://discord.com/api/users/@me",
        headers=discord_headers(),
        timeout=15
    )

    if user_response.status_code != 200:
        abort(400, "Could not get Discord user")

    session["user"] = user_response.json()
    session.permanent = True
    session.pop("oauth_state", None)

    return redirect("/")


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


@app.route("/install")
@login_required
def install():
    permissions = discord.Permissions(
        view_channel=True,
        send_messages=True,
        embed_links=True,
        read_message_history=True,
        add_reactions=True,
        manage_messages=True,
        manage_channels=True,
        manage_roles=True,
        kick_members=True,
        ban_members=True,
        moderate_members=True,
        attach_files=True,
        view_audit_log=True
    )

    params = {
        "client_id": CLIENT_ID,
        "scope": "bot applications.commands",
        "permissions": str(permissions.value)
    }

    return redirect(
        "https://discord.com/oauth2/authorize?" + urlencode(params)
    )


# =========================================================
# BOT
# =========================================================

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.guilds = True

bot = commands.Bot(command_prefix="!", intents=intents)
bot.loop_ready = False

spam_cache = defaultdict(lambda: deque(maxlen=8))
raid_cache = defaultdict(lambda: deque(maxlen=30))
last_alert = {}


def schedule(coro):
    if bot.loop.is_running():
        asyncio.run_coroutine_threadsafe(coro, bot.loop)
    else:
        coro.close()


async def send_log(guild, message):
    settings = get_settings(guild.id)
    channel_id = settings.get("log_channel")

    if not channel_id:
        return

    channel = guild.get_channel(int(channel_id))
    if channel:
        try:
            await channel.send(
                embed=discord.Embed(
                    description=message,
                    color=discord.Color.gold()
                )
            )
        except discord.HTTPException:
            pass


def get_guild(guild_id):
    try:
        return bot.get_guild(int(guild_id))
    except (TypeError, ValueError):
        return None


def channel_choices(guild):
    return [
        f'<option value="{c.id}">{discord.utils.escape_markdown(c.name)}</option>'
        for c in guild.text_channels
    ]


def role_choices(guild):
    return [
        f'<option value="{r.id}">{discord.utils.escape_markdown(r.name)}</option>'
        for r in guild.roles if not r.is_default()
    ]


# =========================================================
# DASHBOARD HOME AND GUILD PAGES
# =========================================================

@app.route("/")
@login_required
def home():
    guilds = [
        g for g in get_user_guilds()
        if can_manage_guild(g)
    ]

    cards = ""
    for g in guilds:
        icon = ""
        if g.get("icon"):
            icon = (
                f'https://cdn.discordapp.com/icons/{g["id"]}/'
                f'{g["icon"]}.png'
            )

        cards += f"""
        <div class="card">
          <h2>{discord.utils.escape_markdown(g["name"])}</h2>
          <p class="muted">Server ID: {g["id"]}</p>
          <a class="btn" href="/guild/{g["id"]}">فتح لوحة التحكم</a>
        </div>
        """

    if not cards:
        cards = '<div class="card">ما عندك سيرفرات تملك صلاحية إدارتها.</div>'

    return page(
        "لوحة L7 الرئيسية",
        f"""
        <div class="card">
          <h2>أهلاً {session["user"].get("username","User")}</h2>
          <p>اختر السيرفر الذي تريد إدارته.</p>
          <a class="btn" href="/install">Add App - إضافة البوت</a>
        </div>
        <div class="grid">{cards}</div>
        """
    )


@app.route("/guild/<guild_id>")
@login_required
def guild_home(guild_id):
    g = require_guild(guild_id)
    guild = get_guild(guild_id)
    bot_status = "متصل" if guild else "غير موجود في السيرفر"

    links = [
        ("Embed Builder", "embeds"),
        ("الترحيب والمغادرة", "welcome"),
        ("الرتب التلقائية", "autorole"),
        ("الردود التلقائية", "autoreplies"),
        ("التذاكر", "tickets"),
        ("الحماية", "protection"),
        ("الإشراف", "moderation"),
        ("السجلات", "logs"),
        ("التحقق", "verification"),
        ("قفل السيرفر", "lockdown")
    ]

    nav = "".join(
        f'<a href="/guild/{guild_id}/{path}">{name}</a>'
        for name, path in links
    )

    return page(
        g["name"],
        f"""
        <div class="card">
          <h2>حالة البوت: {bot_status}</h2>
          <p class="muted">معرّف السيرفر: {guild_id}</p>
        </div>
        <div class="grid">{nav}</div>
        """
    )


# =========================================================
# EMBED BUILDER
# =========================================================

def embed_form(guild, data=None, embed_id=None):
    data = data or {}

    channels = channel_choices(guild)
    channel_options_html = (
        '<option value="">اختر الروم</option>' + "".join(channels)
    )

    fields = data.get("fields", [])
    fields_text = "\n".join(
        f'{f.get("name","")} | {f.get("value","")} | '
        f'{"yes" if f.get("inline") else "no"}'
        for f in fields
    )

    def selected(value):
        return "selected" if str(data.get("channel_id", "")) == str(value) else ""

    for c in guild.text_channels:
        channel_options_html = channel_options_html.replace(
            f'value="{c.id}"',
            f'value="{c.id}" {selected(c.id)}'
        )

    action = (
        f"/guild/{guild.id}/embeds/save"
        if not embed_id else
        f"/guild/{guild.id}/embeds/save/{embed_id}"
    )

    return f"""
    <div class="grid">
      <div class="card">
        <h2>محرر الإيمبد</h2>
        <form method="post" action="{action}" enctype="multipart/form-data">
          <input type="hidden" name="csrf" value="{csrf_token()}">

          <label>اسم الإيمبد للحفظ</label>
          <input name="name" required maxlength="70"
            value="{data.get("name","")}" placeholder="مثال: ترحيب">

          <label>الروم</label>
          <select name="channel_id" required>{channel_options_html}</select>

          <label>العنوان</label>
          <input name="title" maxlength="256"
            value="{data.get("title","")}" placeholder="عنوان الإيمبد">

          <label>الوصف</label>
          <textarea name="description" maxlength="4000"
            placeholder="اكتب محتوى الإيمبد هنا">{data.get("description","")}</textarea>

          <label>لون الإيمبد (HEX)</label>
          <input name="color" value="{data.get("color","#D8B45A")}"
            placeholder="#D8B45A">

          <label>رابط الصورة الكبيرة (اختياري)</label>
          <input name="image_url" value="{data.get("image_url","")}"
            placeholder="https://...">

          <label>أو ارفع صورة من جهازك</label>
          <input type="file" name="image_file" accept="image/*">

          <label>رابط الصورة المصغرة</label>
          <input name="thumbnail_url"
            value="{data.get("thumbnail_url","")}" placeholder="https://...">

          <label>اسم الكاتب</label>
          <input name="author" value="{data.get("author","")}">

          <label>رابط الكاتب (اختياري)</label>
          <input name="author_url" value="{data.get("author_url","")}">

          <label>نص التذييل</label>
          <input name="footer" value="{data.get("footer","")}">

          <label>الحقول - كل سطر بهذا الشكل: الاسم | المحتوى | yes/no</label>
          <textarea name="fields" placeholder="القوانين | اقرأ القوانين | no">{fields_text}</textarea>

          <label>نص زر الرابط</label>
          <input name="button_label" value="{data.get("button_label","")}">

          <label>رابط الزر (https فقط)</label>
          <input name="button_url" value="{data.get("button_url","")}">

          <button type="submit">حفظ الإيمبد</button>
        </form>
      </div>

      <div class="card">
        <h2>معاينة الإيمبد</h2>
        <p class="muted">المعاينة هنا تقريبية، والشكل النهائي يظهر في Discord.</p>
        <div id="preview" style="background:#18243a;border-right:5px solid #d8b45a;padding:15px;border-radius:8px">
          <h3 id="p-title"></h3>
          <p id="p-description"></p>
          <img id="p-image" class="preview" style="display:none">
          <p id="p-footer" class="muted"></p>
        </div>
      </div>
    </div>

    <script>
    const fields = ["title","description","color","footer","image_url"];
    function updatePreview(){
      document.getElementById("p-title").textContent =
        document.querySelector('[name=title]').value;
      document.getElementById("p-description").textContent =
        document.querySelector('[name=description]').value;
      document.getElementById("p-footer").textContent =
        document.querySelector('[name=footer]').value;

      const color = document.querySelector('[name=color]').value;
      if(/^#[0-9a-fA-F]{{6}}$/.test(color)){
        document.getElementById("preview").style.borderColor = color;
      }

      const url = document.querySelector('[name=image_url]').value;
      const image = document.getElementById("p-image");
      if(url){
        image.src = url;
        image.style.display = "block";
      }else{
        image.style.display = "none";
      }
    }
    fields.forEach(n => {
      document.querySelector('[name='+n+']').addEventListener('input',updatePreview);
    });
    updatePreview();
    </script>
    """


@app.route("/guild/<guild_id>/embeds")
@login_required
def embeds_page(guild_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)

    if not guild:
        return page("Embed Builder", "<div class='card'>البوت غير موجود في السيرفر.</div>")

    rows = get_embeds(guild_id)
    items = ""

    for row in rows:
        items += f"""
        <div class="card">
          <h3>{discord.utils.escape_markdown(row["name"])}</h3>
          <a class="btn" href="/guild/{guild_id}/embeds/edit/{row["id"]}">تعديل</a>
          <a class="btn secondary" href="/guild/{guild_id}/embeds/duplicate/{row["id"]}">نسخ</a>
          <form method="post" action="/guild/{guild_id}/embeds/delete/{row["id"]}" style="display:inline">
            <input type="hidden" name="csrf" value="{csrf_token()}">
            <button class="danger">حذف</button>
          </form>
        </div>
        """

    return page(
        "Embed Builder",
        f"""
        <div class="card">
          <a class="btn" href="/guild/{guild_id}/embeds/new">إنشاء إيمبد جديد</a>
          <p class="muted">يمكنك حفظ عدة إيمبدات لكل سيرفر.</p>
        </div>
        {items or '<div class="card">ما فيه إيمبدات محفوظة حتى الآن.</div>'}
        """
    )


@app.route("/guild/<guild_id>/embeds/new")
@login_required
def new_embed(guild_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)
    if not guild:
        abort(503)
    return page("إنشاء إيمبد", embed_form(guild))


@app.route("/guild/<guild_id>/embeds/edit/<int:embed_id>")
@login_required
def edit_embed(guild_id, embed_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)
    row = get_embed(guild_id, embed_id)

    if not guild or not row:
        abort(404)

    data = json.loads(row["data"])
    data["name"] = row["name"]
    return page("تعديل الإيمبد", embed_form(guild, data, embed_id))


@app.route("/guild/<guild_id>/embeds/save", methods=["POST"])
@app.route("/guild/<guild_id>/embeds/save/<int:embed_id>", methods=["POST"])
@login_required
def save_embed_route(guild_id, embed_id=None):
    require_guild(guild_id)
    check_csrf()

    name = request.form.get("name", "").strip()
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    color = request.form.get("color", "#D8B45A").strip()

    if not name:
        abort(400, "Embed name is required")

    if not color.startswith("#") or len(color) != 7:
        color = "#D8B45A"

    try:
        int(color[1:], 16)
    except ValueError:
        color = "#D8B45A"

    image_url = request.form.get("image_url", "").strip()
    upload = request.files.get("image_file")

    if upload and upload.filename:
        filename = secure_filename(upload.filename)
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext not in ALLOWED_EXTENSIONS:
            abort(400, "Unsupported image type")

        stored_name = f"{uuid.uuid4().hex}.{ext}"
        upload.save(UPLOAD_DIR / stored_name)
        image_url = f"{PUBLIC_URL}/uploads/{stored_name}"

    fields = []
    for line in request.form.get("fields", "").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 2 and parts[0] and parts[1]:
            fields.append({
                "name": parts[0][:256],
                "value": parts[1][:1024],
                "inline": len(parts) >= 3 and parts[2].lower() == "yes"
            })

    data = {
        "channel_id": request.form.get("channel_id", ""),
        "title": title[:256],
        "description": description[:4000],
        "color": color,
        "image_url": image_url,
        "thumbnail_url": request.form.get("thumbnail_url", "").strip(),
        "author": request.form.get("author", "").strip()[:256],
        "author_url": request.form.get("author_url", "").strip(),
        "footer": request.form.get("footer", "").strip()[:2048],
        "fields": fields[:25],
        "button_label": request.form.get("button_label", "").strip()[:80],
        "button_url": request.form.get("button_url", "").strip()
    }

    save_embed(guild_id, name, data, embed_id)
    flash("تم حفظ الإيمبد.")
    return redirect(f"/guild/{guild_id}/embeds")


@app.route("/guild/<guild_id>/embeds/delete/<int:embed_id>", methods=["POST"])
@login_required
def delete_embed_route(guild_id, embed_id):
    require_guild(guild_id)
    check_csrf()

    con = db()
    con.execute(
        "DELETE FROM embeds WHERE id=? AND guild_id=?",
        (embed_id, str(guild_id))
    )
    con.commit()
    con.close()

    flash("تم حذف الإيمبد.")
    return redirect(f"/guild/{guild_id}/embeds")


@app.route("/guild/<guild_id>/embeds/duplicate/<int:embed_id>")
@login_required
def duplicate_embed(guild_id, embed_id):
    require_guild(guild_id)
    row = get_embed(guild_id, embed_id)

    if not row:
        abort(404)

    save_embed(
        guild_id,
        row["name"] + " - نسخة",
        json.loads(row["data"])
    )
    flash("تم نسخ الإيمبد.")
    return redirect(f"/guild/{guild_id}/embeds")


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    from flask import send_from_directory
    return send_from_directory(UPLOAD_DIR, filename)


# =========================================================
# EMBED SENDING
# =========================================================

class EmbedLinkView(discord.ui.View):
    def __init__(self, label, url):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(
            label=label,
            url=url,
            style=discord.ButtonStyle.link
        ))


def build_discord_embed(data):
    color = discord.Color.gold()

    try:
        color = discord.Color(int(data.get("color", "#D8B45A").replace("#", ""), 16))
    except Exception:
        pass

    embed = discord.Embed(
        title=data.get("title") or None,
        description=data.get("description") or None,
        color=color
    )

    if data.get("image_url"):
        embed.set_image(url=data["image_url"])

    if data.get("thumbnail_url"):
        embed.set_thumbnail(url=data["thumbnail_url"])

    if data.get("author"):
        author_url = data.get("author_url", "")
        if author_url.startswith("https://"):
            embed.set_author(name=data["author"], url=author_url)
        else:
            embed.set_author(name=data["author"])

    if data.get("footer"):
        embed.set_footer(text=data["footer"])

    for field in data.get("fields", [])[:25]:
        embed.add_field(
            name=field["name"][:256],
            value=field["value"][:1024],
            inline=bool(field.get("inline"))
        )

    return embed


@app.route("/guild/<guild_id>/embeds/send/<int:embed_id>", methods=["POST"])
@login_required
def send_embed_route(guild_id, embed_id):
    require_guild(guild_id)
    check_csrf()

    row = get_embed(guild_id, embed_id)
    if not row:
        abort(404)

    data = json.loads(row["data"])
    guild = get_guild(guild_id)

    if not guild:
        abort(503)

    channel = guild.get_channel(int(data.get("channel_id", 0)))
    if not isinstance(channel, discord.TextChannel):
        abort(400, "Invalid channel")

    embed = build_discord_embed(data)
    view = None

    label = data.get("button_label", "")
    url = data.get("button_url", "")

    if label and url.startswith("https://"):
        view = EmbedLinkView(label, url)

    future = asyncio.run_coroutine_threadsafe(
        channel.send(embed=embed, view=view),
        bot.loop
    )

    try:
        future.result(timeout=20)
    except Exception as exc:
        app.logger.exception("Embed send failed")
        flash("تعذر إرسال الإيمبد: " + str(exc)[:150])
    else:
        flash("تم إرسال الإيمبد بنجاح.")

    return redirect(f"/guild/{guild_id}/embeds")


# =========================================================
# WELCOME / LEAVE / AUTOROLE
# =========================================================

@app.route("/guild/<guild_id>/welcome", methods=["GET", "POST"])
@login_required
def welcome_page(guild_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)

    if not guild:
        abort(503)

    settings = get_settings(guild_id)

    if request.method == "POST":
        check_csrf()
        settings["welcome_enabled"] = request.form.get("welcome_enabled") == "on"
        settings["welcome_channel"] = request.form.get("welcome_channel", "")
        settings["welcome_message"] = request.form.get("welcome_message", "")[:1800]
        settings["leave_enabled"] = request.form.get("leave_enabled") == "on"
        settings["leave_channel"] = request.form.get("leave_channel", "")
        settings["leave_message"] = request.form.get("leave_message", "")[:1800]
        settings["welcome_image"] = request.form.get("welcome_image", "")
        save_settings(guild_id, settings)
        flash("تم حفظ إعدادات الترحيب والمغادرة.")
        return redirect(request.path)

    channels = '<option value="">اختر روم</option>' + "".join(channel_choices(guild))

    body = f"""
    <div class="card">
      <form method="post">
        <input type="hidden" name="csrf" value="{csrf_token()}">
        <label><input type="checkbox" name="welcome_enabled"
          {"checked" if settings["welcome_enabled"] else ""}> تفعيل الترحيب</label>
        <label>روم الترحيب</label>
        <select name="welcome_channel">{channels}</select>
        <label>رسالة الترحيب - المتغيرات: {{user}} و {{server}}</label>
        <textarea name="welcome_message">{settings["welcome_message"]}</textarea>
        <label>رابط صورة الترحيب</label>
        <input name="welcome_image" value="{settings["welcome_image"]}">
        <hr>
        <label><input type="checkbox" name="leave_enabled"
          {"checked" if settings["leave_enabled"] else ""}> تفعيل رسالة المغادرة</label>
        <label>روم المغادرة</label>
        <select name="leave_channel">{channels}</select>
        <label>رسالة المغادرة</label>
        <textarea name="leave_message">{settings["leave_message"]}</textarea>
        <button>حفظ الإعدادات</button>
      </form>
    </div>
    """
    return page("الترحيب والمغادرة", body)


@app.route("/guild/<guild_id>/autorole", methods=["GET", "POST"])
@login_required
def autorole_page(guild_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)

    if not guild:
        abort(503)

    settings = get_settings(guild_id)

    if request.method == "POST":
        check_csrf()
        settings["autorole"] = request.form.get("autorole", "")
        save_settings(guild_id, settings)
        flash("تم حفظ الرتبة التلقائية.")
        return redirect(request.path)

    options = '<option value="">بدون رتبة</option>'
    for role in guild.roles:
        if role.is_default() or role.managed:
            continue
        selected = "selected" if str(role.id) == str(settings["autorole"]) else ""
        options += f'<option value="{role.id}" {selected}>{discord.utils.escape_markdown(role.name)}</option>'

    return page("الرتبة التلقائية", f"""
      <div class="card">
        <form method="post">
          <input type="hidden" name="csrf" value="{csrf_token()}">
          <label>اختر الرتبة</label>
          <select name="autorole">{options}</select>
          <button>حفظ</button>
        </form>
      </div>
    """)


# =========================================================
# PROTECTION / LOGS / LOCKDOWN
# =========================================================

@app.route("/guild/<guild_id>/protection", methods=["GET", "POST"])
@login_required
def protection_page(guild_id):
    require_guild(guild_id)
    settings = get_settings(guild_id)

    if request.method == "POST":
        check_csrf()
        for key in (
            "anti_spam", "anti_raid", "anti_nuke",
            "automod", "block_links"
        ):
            settings[key] = request.form.get(key) == "on"

        settings["blocked_words"] = [
            w.strip().lower()
            for w in request.form.get("blocked_words", "").splitlines()
            if w.strip()
        ][:100]

        save_settings(guild_id, settings)
        flash("تم حفظ إعدادات الحماية.")
        return redirect(request.path)

    def check(name, key):
        return (
            f'<label><input type="checkbox" name="{name}" '
            f'{"checked" if settings[key] else ""}> {name}</label>'
        )

    words = "\n".join(settings.get("blocked_words", []))

    return page("أنظمة الحماية", f"""
    <div class="card">
      <form method="post">
        <input type="hidden" name="csrf" value="{csrf_token()}">
        {check("anti_spam", "anti_spam")}
        {check("anti_raid", "anti_raid")}
        {check("anti_nuke", "anti_nuke")}
        {check("automod", "automod")}
        {check("block_links", "block_links")}
        <label>الكلمات المحظورة - كل كلمة في سطر</label>
        <textarea name="blocked_words">{words}</textarea>
        <button>حفظ الحماية</button>
      </form>
    </div>
    <div class="card">
      <p class="muted">
      Anti-Nuke يسجل الأحداث الخطرة ويرسل تنبيهات للمشرفين.
      لا ينفذ حظرًا جماعيًا أو طردًا تلقائيًا.
      </p>
    </div>
    """)


@app.route("/guild/<guild_id>/logs", methods=["GET", "POST"])
@login_required
def logs_page(guild_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)

    if not guild:
        abort(503)

    settings = get_settings(guild_id)

    if request.method == "POST":
        check_csrf()
        settings["log_channel"] = request.form.get("log_channel", "")
        save_settings(guild_id, settings)
        flash("تم حفظ روم السجلات.")
        return redirect(request.path)

    options = '<option value="">اختر روم السجلات</option>'
    for channel in guild.text_channels:
        selected = "selected" if str(channel.id) == str(settings["log_channel"]) else ""
        options += f'<option value="{channel.id}" {selected}>#{channel.name}</option>'

    return page("السجلات", f"""
      <div class="card">
        <form method="post">
          <input type="hidden" name="csrf" value="{csrf_token()}">
          <label>روم السجلات</label>
          <select name="log_channel">{options}</select>
          <button>حفظ</button>
        </form>
      </div>
    """)


@app.route("/guild/<guild_id>/lockdown", methods=["GET", "POST"])
@login_required
def lockdown_page(guild_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)

    if not guild:
        abort(503)

    if request.method == "POST":
        check_csrf()
        enabled = request.form.get("enabled") == "yes"
        future = asyncio.run_coroutine_threadsafe(
            set_lockdown(guild, enabled),
            bot.loop
        )
        try:
            future.result(timeout=30)
            settings = get_settings(guild_id)
            settings["lockdown"] = enabled
            save_settings(guild_id, settings)
            flash("تم تنفيذ أمر القفل." if enabled else "تم تنفيذ أمر الفتح.")
        except Exception as exc:
            flash("تعذر تنفيذ الأمر: " + str(exc)[:150])
        return redirect(request.path)

    return page("قفل وفتح السيرفر", f"""
      <div class="card">
        <p>القفل يمنع الأعضاء العاديين من إرسال الرسائل في الرومات النصية.</p>
        <form method="post">
          <input type="hidden" name="csrf" value="{csrf_token()}">
          <button name="enabled" value="yes">قفل الرومات</button>
          <button class="secondary" name="enabled" value="no">فتح الرومات</button>
        </form>
      </div>
    """)


async def set_lockdown(guild, enabled):
    for channel in guild.text_channels:
        overwrite = channel.overwrites_for(guild.default_role)

        if enabled:
            overwrite.send_messages = False
        else:
            overwrite.send_messages = None

        try:
            await channel.set_permissions(
                guild.default_role,
                overwrite=overwrite,
                reason="L7 Lockdown"
            )
        except discord.Forbidden:
            continue


# =========================================================
# AUTOREPLIES
# =========================================================

@app.route("/guild/<guild_id>/autoreplies", methods=["GET", "POST"])
@login_required
def autoreplies_page(guild_id):
    require_guild(guild_id)
    settings = get_settings(guild_id)

    replies = settings.get("auto_replies", [])

    if request.method == "POST":
        check_csrf()
        action = request.form.get("action")

        if action == "add":
            trigger = request.form.get("trigger", "").strip()
            response = request.form.get("response", "").strip()

            if trigger and response and len(replies) < 50:
                replies.append({
                    "trigger": trigger[:100],
                    "response": response[:1500]
                })

        elif action == "delete":
            try:
                index = int(request.form.get("index", "-1"))
                if 0 <= index < len(replies):
                    replies.pop(index)
            except ValueError:
                pass

        settings["auto_replies"] = replies
        save_settings(guild_id, settings)
        return redirect(request.path)

    items = ""
    for index, item in enumerate(replies):
        items += f"""
        <div class="card">
          <b>{discord.utils.escape_markdown(item["trigger"])}</b>
          <p>{discord.utils.escape_markdown(item["response"])}</p>
          <form method="post">
            <input type="hidden" name="csrf" value="{csrf_token()}">
            <input type="hidden" name="action" value="delete">
            <input type="hidden" name="index" value="{index}">
            <button class="danger">حذف</button>
          </form>
        </div>
        """

    return page("الردود التلقائية", f"""
      <div class="card">
        <form method="post">
          <input type="hidden" name="csrf" value="{csrf_token()}">
          <input type="hidden" name="action" value="add">
          <label>الكلمة أو العبارة</label>
          <input name="trigger" required>
          <label>الرد</label>
          <textarea name="response" required></textarea>
          <button>إضافة رد</button>
        </form>
      </div>
      {items}
    """)


# =========================================================
# TICKETS
# =========================================================

class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="فتح تذكرة",
        style=discord.ButtonStyle.primary,
        custom_id="l7:ticket:create"
    )
    async def create_ticket(self, interaction, button):
        guild = interaction.guild
        if not guild:
            return

        existing = discord.utils.get(
            guild.text_channels,
            name=f"ticket-{interaction.user.id}"
        )

        if existing:
            await interaction.response.send_message(
                f"لديك تذكرة مفتوحة: {existing.mention}",
                ephemeral=True
            )
            return

        settings = get_settings(guild.id)
        role_id = settings.get("support_role")
        support_role = guild.get_role(int(role_id)) if role_id else None

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=False
            ),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True
            )
        }

        if support_role:
            overwrites[support_role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True
            )

        channel = await guild.create_text_channel(
            f"ticket-{interaction.user.id}",
            overwrites=overwrites,
            topic=f"L7 ticket owner: {interaction.user.id}"
        )

        con = db()
        con.execute("""
            INSERT OR REPLACE INTO tickets(channel_id,guild_id,owner_id,status)
            VALUES(?,?,?,'open')
        """, (str(channel.id), str(guild.id), str(interaction.user.id)))
        con.commit()
        con.close()

        await channel.send(
            f"{interaction.user.mention} تم فتح تذكرتك.",
            view=TicketCloseView()
        )
        await interaction.response.send_message(
            f"تم فتح التذكرة: {channel.mention}",
            ephemeral=True
        )


class TicketCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="إغلاق التذكرة",
        style=discord.ButtonStyle.danger,
        custom_id="l7:ticket:close"
    )
    async def close_ticket(self, interaction, button):
        con = db()
        row = con.execute(
            "SELECT * FROM tickets WHERE channel_id=?",
            (str(interaction.channel_id),)
        ).fetchone()
        con.close()

        if not row:
            await interaction.response.send_message(
                "هذه ليست تذكرة مسجلة في L7.",
                ephemeral=True
            )
            return

        if (
            str(interaction.user.id) != row["owner_id"]
            and not interaction.user.guild_permissions.manage_channels
        ):
            await interaction.response.send_message(
                "ليس لديك صلاحية إغلاق هذه التذكرة.",
                ephemeral=True
            )
            return

        await interaction.response.send_message("سيتم إغلاق التذكرة.")
        con = db()
        con.execute(
            "UPDATE tickets SET status='closed' WHERE channel_id=?",
            (str(interaction.channel_id),)
        )
        con.commit()
        con.close()

        await interaction.channel.delete(reason="L7 ticket closed")


@app.route("/guild/<guild_id>/tickets", methods=["GET", "POST"])
@login_required
def tickets_page(guild_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)

    if not guild:
        abort(503)

    settings = get_settings(guild_id)

    if request.method == "POST":
        check_csrf()
        settings["ticket_channel"] = request.form.get("ticket_channel", "")
        settings["support_role"] = request.form.get("support_role", "")
        save_settings(guild_id, settings)

        channel_id = settings["ticket_channel"]
        channel = guild.get_channel(int(channel_id)) if channel_id else None

        if channel:
            future = asyncio.run_coroutine_threadsafe(
                channel.send(
                    "للحصول على المساعدة اضغط الزر:",
                    view=TicketPanel()
                ),
                bot.loop
            )
            try:
                future.result(timeout=20)
                flash("تم إرسال لوحة التذاكر.")
            except Exception as exc:
                flash("تعذر إرسال لوحة التذاكر: " + str(exc)[:100])

        return redirect(request.path)

    channel_options_html = '<option value="">اختر روم</option>'
    for c in guild.text_channels:
        selected = "selected" if str(c.id) == str(settings["ticket_channel"]) else ""
        channel_options_html += f'<option value="{c.id}" {selected}>#{c.name}</option>'

    role_options_html = '<option value="">بدون رتبة دعم</option>'
    for r in guild.roles:
        if not r.is_default() and not r.managed:
            selected = "selected" if str(r.id) == str(settings["support_role"]) else ""
            role_options_html += f'<option value="{r.id}" {selected}>{r.name}</option>'

    return page("التذاكر", f"""
      <div class="card">
        <form method="post">
          <input type="hidden" name="csrf" value="{csrf_token()}">
          <label>روم لوحة التذاكر</label>
          <select name="ticket_channel">{channel_options_html}</select>
          <label>رتبة فريق الدعم</label>
          <select name="support_role">{role_options_html}</select>
          <button>حفظ وإرسال لوحة التذاكر</button>
        </form>
      </div>
    """)


# =========================================================
# VERIFICATION
# =========================================================

class VerifyView(discord.ui.View):
    def __init__(self, role_id):
        super().__init__(timeout=None)
        self.role_id = int(role_id)

    @discord.ui.button(
        label="تحقق من نفسك",
        style=discord.ButtonStyle.success,
        custom_id="l7:verify:button"
    )
    async def verify(self, interaction, button):
        role = interaction.guild.get_role(self.role_id)

        if not role:
            await interaction.response.send_message(
                "رتبة التحقق غير موجودة.",
                ephemeral=True
            )
            return

        try:
            await interaction.user.add_roles(role, reason="L7 verification")
            await interaction.response.send_message(
                "تم التحقق بنجاح.",
                ephemeral=True
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "البوت لا يملك صلاحية إعطاء هذه الرتبة.",
                ephemeral=True
            )


@app.route("/guild/<guild_id>/verification", methods=["GET", "POST"])
@login_required
def verification_page(guild_id):
    require_guild(guild_id)
    guild = get_guild(guild_id)

    if not guild:
        abort(503)

    settings = get_settings(guild_id)

    if request.method == "POST":
        check_csrf()
        settings["verification_channel"] = request.form.get("channel", "")
        settings["verification_role"] = request.form.get("role", "")
        save_settings(guild_id, settings)

        channel = guild.get_channel(
            int(settings["verification_channel"] or 0)
        )
        role_id = settings["verification_role"]

        if channel and role_id:
            future = asyncio.run_coroutine_threadsafe(
                channel.send(
                    "اضغط الزر لإكمال التحقق:",
                    view=VerifyView(role_id)
                ),
                bot.loop
            )
            try:
                future.result(timeout=20)
                flash("تم إرسال رسالة التحقق.")
            except Exception as exc:
                flash("تعذر إرسال الرسالة: " + str(exc)[:100])

        return redirect(request.path)

    channels = '<option value="">اختر روم</option>'
    for c in guild.text_channels:
        channels += f'<option value="{c.id}">#{c.name}</option>'

    roles = '<option value="">اختر رتبة التحقق</option>'
    for r in guild.roles:
        if not r.is_default() and not r.managed:
            roles += f'<option value="{r.id}">{r.name}</option>'

    return page("التحقق", f"""
      <div class="card">
        <form method="post">
          <input type="hidden" name="csrf" value="{csrf_token()}">
          <label>روم التحقق</label>
          <select name="channel">{channels}</select>
          <label>الرتبة التي يحصل عليها العضو</label>
          <select name="role">{roles}</select>
          <button>حفظ وإرسال رسالة التحقق</button>
        </form>
      </div>
    """)


# =========================================================
# MODERATION SLASH COMMANDS
# =========================================================

def moderator_check(interaction):
    return (
        interaction.guild is not None
        and interaction.user.guild_permissions.manage_messages
    )


@bot.tree.command(name="warn", description="تحذير عضو")
@app_commands.describe(member="العضو", reason="سبب التحذير")
async def warn_command(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str
):
    if not moderator_check(interaction):
        await interaction.response.send_message(
            "تحتاج صلاحية إدارة الرسائل.",
            ephemeral=True
        )
        return

    con = db()
    con.execute("""
        INSERT INTO warnings(guild_id,user_id,moderator_id,reason,created_at)
        VALUES(?,?,?,?,?)
    """, (
        str(interaction.guild_id),
        str(member.id),
        str(interaction.user.id),
        reason[:1000],
        int(time.time())
    ))
    con.commit()
    con.close()

    await interaction.response.send_message(
        f"تم تحذير {member.mention}. السبب: {reason}"
    )
    await send_log(
        interaction.guild,
        f"تحذير {member.mention} بواسطة {interaction.user.mention}: {reason}"
    )


@bot.tree.command(name="clear", description="حذف عدد من الرسائل")
@app_commands.describe(amount="عدد الرسائل من 1 إلى 100")
async def clear_command(
    interaction: discord.Interaction,
    amount: app_commands.Range[int, 1, 100]
):
    if not interaction.user.guild_permissions.manage_messages:
        await interaction.response.send_message(
            "ليس لديك صلاحية.",
            ephemeral=True
        )
        return

    if not interaction.channel.permissions_for(
        interaction.guild.me
    ).manage_messages:
        await interaction.response.send_message(
            "البوت يحتاج صلاحية إدارة الرسائل.",
            ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=amount)
    await interaction.followup.send(
        f"تم حذف {len(deleted)} رسالة.",
        ephemeral=True
    )


@bot.tree.command(name="kick", description="طرد عضو")
async def kick_command(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "No reason"
):
    if not interaction.user.guild_permissions.kick_members:
        await interaction.response.send_message(
            "ليس لديك صلاحية.",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "لا يمكنك معاقبة عضو رتبته مساوية أو أعلى من رتبتك.",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message(
            "رتبة العضو أعلى من رتبة البوت.",
            ephemeral=True
        )
        return

    await member.kick(reason=reason)
    await interaction.response.send_message(
        f"تم طرد {member.mention}."
    )


@bot.tree.command(name="ban", description="حظر عضو")
async def ban_command(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "No reason"
):
    if not interaction.user.guild_permissions.ban_members:
        await interaction.response.send_message(
            "ليس لديك صلاحية.",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "لا يمكنك معاقبة عضو رتبته مساوية أو أعلى من رتبتك.",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message(
            "رتبة العضو أعلى من رتبة البوت.",
            ephemeral=True
        )
        return

    await member.ban(reason=reason)
    await interaction.response.send_message(
        f"تم حظر {member.mention}."
    )


@bot.tree.command(name="timeout", description="إعطاء عضو مهلة")
@app_commands.describe(minutes="المدة بالدقائق من 1 إلى 10080")
async def timeout_command(
    interaction: discord.Interaction,
    member: discord.Member,
    minutes: app_commands.Range[int, 1, 10080],
    reason: str = "No reason"
):
    if not interaction.user.guild_permissions.moderate_members:
        await interaction.response.send_message(
            "ليس لديك صلاحية.",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "رتبة العضو مساوية أو أعلى من رتبتك.",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message(
            "رتبة العضو أعلى من رتبة البوت.",
            ephemeral=True
        )
        return

    from datetime import timedelta
    await member.timeout(
        timedelta(minutes=minutes),
        reason=reason
    )
    await interaction.response.send_message(
        f"تم إعطاء {member.mention} مهلة لمدة {minutes} دقيقة."
    )


# =========================================================
# EVENTS
# =========================================================

@bot.event
async def on_ready():
    print(f"L7 connected as {bot.user}")

    if not bot.loop_ready:
        bot.add_view(TicketPanel())
        bot.add_view(TicketCloseView())
        bot.loop_ready = True

    try:
        synced = await bot.tree.sync()
        print(f"Synced {len(synced)} slash commands.")
    except Exception as exc:
        print("Slash sync error:", exc)


@bot.event
async def on_member_join(member):
    settings = get_settings(member.guild.id)

    # Autorole
    role_id = settings.get("autorole")
    if role_id:
        role = member.guild.get_role(int(role_id))
        if role:
            try:
                await member.add_roles(role, reason="L7 Autorole")
            except discord.Forbidden:
                pass

    # Welcome
    if settings.get("welcome_enabled"):
        channel_id = settings.get("welcome_channel")
        channel = member.guild.get_channel(int(channel_id or 0))

        if channel:
            message = settings.get("welcome_message", "Welcome {user}")
            message = (
                message.replace("{user}", member.mention)
                .replace("{server}", member.guild.name)
            )

            embed = discord.Embed(
                description=message,
                color=discord.Color.gold()
            )

            image = settings.get("welcome_image")
            if image:
                embed.set_image(url=image)

            embed.set_thumbnail(url=member.display_avatar.url)

            try:
                await channel.send(embed=embed)
            except discord.HTTPException:
                pass

    # Anti-raid: alert only; no mass kick
    if settings.get("anti_raid"):
        now = time.time()
        queue = raid_cache[member.guild.id]
        queue.append(now)

        while queue and now - queue[0] > 20:
            queue.popleft()

        if len(queue) >= 8:
            last = last_alert.get(("raid", member.guild.id), 0)
            if now - last > 60:
                last_alert[("raid", member.guild.id)] = now
                await send_log(
                    member.guild,
                    "تنبيه Anti-Raid: انضم عدد كبير من الأعضاء خلال فترة قصيرة."
                )


@bot.event
async def on_member_remove(member):
    settings = get_settings(member.guild.id)

    if settings.get("leave_enabled"):
        channel_id = settings.get("leave_channel")
        channel = member.guild.get_channel(int(channel_id or 0))

        if channel:
            message = settings.get("leave_message", "{user} left.")
            message = (
                message.replace("{user}", member.name)
                .replace("{server}", member.guild.name)
            )
            try:
                await channel.send(message)
            except discord.HTTPException:
                pass

    await send_log(
        member.guild,
        f"غادر العضو: {member} ({member.id})"
    )


@bot.event
async def on_message(message):
    if message.author.bot or not message.guild:
        return

    settings = get_settings(message.guild.id)
    member = message.author

    if not isinstance(member, discord.Member):
        return

    # Auto replies
    for item in settings.get("auto_replies", []):
        if item["trigger"].lower() in message.content.lower():
            try:
                await message.channel.send(item["response"])
            except discord.HTTPException:
                pass
            break

    # Auto moderation
    if settings.get("automod"):
        if member.guild_permissions.manage_messages:
            await bot.process_commands(message)
            return

        content = message.content.lower()
        blocked = settings.get("blocked_words", [])

        matched = any(word and word in content for word in blocked)
        has_link = (
            "http://" in content or "https://" in content
        )

        if matched or (settings.get("block_links") and has_link):
            try:
                await message.delete()
                await message.channel.send(
                    f"{member.mention} تم حذف رسالتك لمخالفة قواعد السيرفر.",
                    delete_after=5
                )
            except discord.HTTPException:
                pass

            await send_log(
                message.guild,
                f"AutoMod حذف رسالة من {member.mention} في {message.channel.mention}"
            )
            return

    # Anti-spam: repeated messages, bounded timeout
    if settings.get("anti_spam"):
        if not member.guild_permissions.manage_messages:
            queue = spam_cache[(message.guild.id, member.id)]
            now = time.time()
            queue.append((now, message.content))

            recent = [
                item for item in queue
                if now - item[0] <= 8
            ]

            repeated = (
                len(recent) >= 5
                and len({item[1] for item in recent}) <= 2
            )

            if repeated:
                try:
                    await message.delete()
                    from datetime import timedelta
                    await member.timeout(
                        timedelta(seconds=60),
                        reason="L7 Anti-Spam"
                    )
                    await send_log(
                        message.guild,
                        f"Anti-Spam: تم إعطاء مهلة قصيرة لـ {member.mention}"
                    )
                except discord.Forbidden:
                    await send_log(
                        message.guild,
                        "Anti-Spam اكتشف سبامًا لكن صلاحيات البوت لا تكفي لاتخاذ الإجراء."
                    )
                return

    await bot.process_commands(message)


@bot.event
async def on_message_delete(message):
    if message.guild and not message.author.bot:
        await send_log(
            message.guild,
            f"حذف رسالة من {message.author.mention} في {message.channel.mention}"
        )


@bot.event
async def on_message_edit(before, after):
    if (
        before.guild and not before.author.bot
        and before.content != after.content
    ):
        await send_log(
            before.guild,
            f"تم تعديل رسالة من {before.author.mention} في {before.channel.mention}"
        )


@bot.event
async def on_guild_channel_delete(channel):
    settings = get_settings(channel.guild.id)

    if settings.get("anti_nuke"):
        await send_log(
            channel.guild,
            f"تنبيه Anti-Nuke: تم حذف روم {channel.name}. راجع سجل التدقيق."
        )


@bot.event
async def on_guild_role_delete(role):
    settings = get_settings(role.guild.id)

    if settings.get("anti_nuke"):
        await send_log(
            role.guild,
            f"تنبيه Anti-Nuke: تم حذف رتبة {role.name}. راجع سجل التدقيق."
        )


# =========================================================
# FLASK START + BOT START
# =========================================================

def run_flask():
    app.run(
        host="0.0.0.0",
        port=PORT,
        debug=False,
        use_reloader=False
    )


if __name__ == "__main__":
    threading.Thread(
        target=run_flask,
        daemon=True
    ).start()

    bot.run(TOKEN)
