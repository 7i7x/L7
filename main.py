
import os
import json
import time
import hmac
import uuid
import asyncio
import secrets
import sqlite3
import threading
from urllib.parse import urlencode
from pathlib import Path
from html import escape

import requests
import discord
from discord.ext import commands
from flask import (
    Flask, redirect, request, session, render_template_string,
    abort, url_for, flash, send_from_directory
)
from jinja2 import DictLoader
from werkzeug.utils import secure_filename

# =========================================================
# CONFIGURATION
# =========================================================

TOKEN = os.getenv("DISCORD_TOKEN")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET")
DASHBOARD_SECRET = os.getenv("DASHBOARD_SECRET")

REDIRECT_URI = os.getenv(
    "REDIRECT_URI",
    "https://app-4b63e7c8.fadehost.app/callback"
)

PUBLIC_URL = os.getenv(
    "PUBLIC_URL",
    "https://app-4b63e7c8.fadehost.app"
).rstrip("/")

PORT = int(os.getenv("PORT", "8080"))
DB_PATH = os.getenv("L7_DATABASE_PATH", "l7_data.sqlite3")

UPLOAD_FOLDER = Path("uploads")
UPLOAD_FOLDER.mkdir(exist_ok=True)

ALLOWED_GUILDS = {
    "1508918477379862640",
    "1529233096308953311",
    "1579572179824021535",
    "1584193235918786711",
}

ALLOWED_IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp"
}

if not all([TOKEN, CLIENT_ID, CLIENT_SECRET, DASHBOARD_SECRET]):
    raise RuntimeError("Missing required environment variables")


# =========================================================
# DATABASE
# =========================================================

def db():
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def default_settings():
    return {
        "auto_replies": [],

        "welcome_channel": "",
        "welcome_message": "ياهلا {user} نورت السيرفر!",
        "welcome_image": "",

        "leave_channel": "",
        "leave_message": "{user} غادر السيرفر.",
        "leave_image": "",

        "autorole": "",

        "log_channel": "",

        "prefix": "!",

        "tickets_channel": "",
        "support_role": "",
        "ticket_image": "",

        "embed_channel": "",
        "embed_title": "",
        "embed_description": "",
        "embed_color": "#d4b15c",
        "embed_image": "",
    }


def init_db():
    with db() as con:
        con.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            guild_id TEXT PRIMARY KEY,
            data TEXT NOT NULL
        )
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS oauth_sessions (
            sid TEXT PRIMARY KEY,
            access_token TEXT NOT NULL,
            refresh_token TEXT,
            expires_at INTEGER NOT NULL,
            user_json TEXT NOT NULL,
            guilds_json TEXT NOT NULL
        )
        """)


def get_settings(guild_id):
    with db() as con:
        row = con.execute(
            "SELECT data FROM settings WHERE guild_id=?",
            (str(guild_id),)
        ).fetchone()

    defaults = default_settings()

    if not row:
        return defaults

    try:
        saved = json.loads(row["data"])
        defaults.update(saved)
        return defaults
    except Exception:
        return defaults


def save_settings(guild_id, data):
    with db() as con:
        con.execute(
            """
            INSERT INTO settings(guild_id,data)
            VALUES(?,?)
            ON CONFLICT(guild_id)
            DO UPDATE SET data=excluded.data
            """,
            (
                str(guild_id),
                json.dumps(data, ensure_ascii=False)
            )
        )


# =========================================================
# FLASK
# =========================================================

app = Flask(__name__)
app.secret_key = DASHBOARD_SECRET

app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 7,
)


STYLE = """
:root {
    --bg:#080d1b;
    --panel:#111a2d;
    --line:#28344d;
    --gold:#d4b15c;
    --muted:#9ca8bc;
}

* {
    box-sizing:border-box;
}

body {
    margin:0;
    background:var(--bg);
    color:white;
    font-family:Arial,sans-serif;
}

a {
    color:inherit;
    text-decoration:none;
}

.top {
    height:70px;
    border-bottom:1px solid var(--line);
    display:flex;
    align-items:center;
    justify-content:space-between;
    padding:0 20px;
    background:#0b1222;
}

.logo {
    font-size:29px;
    font-weight:900;
    color:var(--gold);
    letter-spacing:2px;
}

.menu-button {
    position:fixed;
    top:16px;
    left:17px;
    z-index:1002;
    background:#111a2d;
    color:var(--gold);
    border:1px solid var(--line);
    border-radius:10px;
    padding:10px 13px;
    font-size:22px;
    cursor:pointer;
}

.wrap {
    max-width:1150px;
    margin:35px auto;
    padding:0 18px;
}

.muted {
    color:var(--muted);
}

.panel {
    background:var(--panel);
    border:1px solid var(--line);
    border-radius:16px;
    padding:22px;
    margin:14px 0;
}

.grid {
    display:grid;
    grid-template-columns:repeat(auto-fit,minmax(220px,1fr));
    gap:14px;
}

.card {
    background:#0d1628;
    border:1px solid var(--line);
    padding:18px;
    border-radius:14px;
    min-height:100px;
}

.btn {
    display:inline-block;
    background:#5865f2;
    color:white;
    border:0;
    border-radius:9px;
    padding:12px 18px;
    cursor:pointer;
    font-size:15px;
}

.btn.gold {
    background:var(--gold);
    color:#111;
}

.btn.gray {
    background:#28344d;
}

input,textarea,select {
    width:100%;
    padding:12px;
    border:1px solid var(--line);
    border-radius:9px;
    background:#080f1e;
    color:white;
    margin:7px 0 14px;
}

textarea {
    min-height:110px;
    resize:vertical;
}

label {
    color:#dce3ef;
    font-size:14px;
    display:block;
    margin-top:10px;
}

.server {
    display:flex;
    align-items:center;
    gap:14px;
}

.server img {
    width:52px;
    height:52px;
    border-radius:14px;
}

h1,h2 {
    color:var(--gold);
}

h1 {
    font-size:30px;
}

.small {
    font-size:12px;
    color:var(--muted);
}

.alert {
    background:#24334c;
    padding:12px;
    border-radius:9px;
    margin:12px 0;
}

.drawer {
    position:fixed;
    top:0;
    left:0;
    width:280px;
    max-width:85%;
    height:100%;
    background:#0d1628;
    border-right:1px solid var(--line);
    z-index:1001;
    padding:85px 15px 20px;
    transform:translateX(-105%);
    transition:transform .25s ease;
    overflow-y:auto;
}

.drawer.open {
    transform:translateX(0);
}

.drawer a {
    display:block;
    padding:14px;
    margin:5px 0;
    border-radius:9px;
    color:#dce3ef;
}

.drawer a:hover {
    background:#202d46;
    color:var(--gold);
}

.overlay {
    display:none;
    position:fixed;
    inset:0;
    background:#0009;
    z-index:1000;
}

.overlay.show {
    display:block;
}

.preview {
    background:#111a2d;
    border-left:4px solid var(--gold);
    border-radius:9px;
    padding:15px;
    margin-top:15px;
}

.preview img {
    max-width:100%;
    border-radius:8px;
    margin-top:10px;
}

.upload-preview {
    max-width:250px;
    max-height:160px;
    display:block;
    border-radius:10px;
    margin:10px 0;
}

@media(max-width:720px) {
    .wrap {
        margin:20px auto;
    }

    h1 {
        font-size:25px;
    }
}
"""


BASE = """
<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>L7 Dashboard</title>
<style>""" + STYLE + """</style>
</head>

<body>

<header class="top">
    <a class="logo" href="/">L7</a>

    <div>
    {% if user %}
        <span>{{ user.username }}</span>
        &nbsp;
        <a class="btn gray" href="/logout">خروج</a>
    {% endif %}
    </div>
</header>

<button class="menu-button" onclick="toggleMenu()">☰</button>

<div class="overlay" id="overlay" onclick="toggleMenu()"></div>

<nav class="drawer" id="drawer">
    <h2>L7 MENU</h2>

    {% if gid %}
        <a href="/guild/{{gid}}">الرئيسية</a>
        <a href="/guild/{{gid}}/autoreplies">الردود التلقائية</a>
        <a href="/guild/{{gid}}/welcome">الترحيب والمغادرة</a>
        <a href="/guild/{{gid}}/autorole">الرتبة التلقائية</a>
        <a href="/guild/{{gid}}/embed">صانع الإمبيد</a>
        <a href="/guild/{{gid}}/tickets">التذاكر</a>
        <a href="/guild/{{gid}}/moderation">الإشراف والحماية</a>
        <a href="/guild/{{gid}}/logs">السجلات</a>
        <a href="/">السيرفرات</a>
    {% else %}
        <a href="/">الرئيسية</a>
        <a href="/login">تسجيل الدخول</a>
    {% endif %}
</nav>

<div class="wrap">

{% with messages=get_flashed_messages() %}
    {% for m in messages %}
        <div class="alert">{{m}}</div>
    {% endfor %}
{% endwith %}

{% block body %}{% endblock %}

</div>

<script>
function toggleMenu() {
    document.getElementById("drawer").classList.toggle("open");
    document.getElementById("overlay").classList.toggle("show");
}

function previewImage(input, target) {
    const file = input.files[0];
    const img = document.getElementById(target);

    if (file && img) {
        img.src = URL.createObjectURL(file);
        img.style.display = "block";
    }
}

function updateEmbedPreview() {
    const title = document.getElementById("embed_title");
    const desc = document.getElementById("embed_description");
    const color = document.getElementById("embed_color");
    const ptitle = document.getElementById("preview_title");
    const pdesc = document.getElementById("preview_description");
    const box = document.getElementById("embed_preview");

    if (!title || !desc || !color || !ptitle || !pdesc || !box) return;

    ptitle.textContent = title.value || "عنوان الإمبيد";
    pdesc.textContent = desc.value || "وصف الإمبيد";
    box.style.borderColor = color.value || "#d4b15c";
}
</script>

</body>
</html>
"""


HOME = """
{% extends "base.html" %}
{% block body %}

<h1>L7 Dashboard</h1>
<p class="muted">لوحة التحكم الخاصة بسيرفراتك</p>

{% if not user %}

<div class="panel">
    <h2>مرحباً بك في L7</h2>
    <p class="muted">سجل دخولك عبر Discord لإدارة سيرفراتك.</p>
    <a class="btn" href="/login">Login with Discord</a>
</div>

{% else %}

<div class="panel">
    <h2>أهلاً {{user.username}}</h2>
    <p class="muted">اختر السيرفر الذي تريد إدارته.</p>

    <div class="grid">
    {% for g in guilds %}
        <a class="card server" href="/guild/{{g.id}}">
            <img src="{{g.icon}}" alt="">
            <div>
                <b>{{g.name}}</b>
                <div class="small">فتح لوحة التحكم ←</div>
            </div>
        </a>
    {% else %}
        <p>لا توجد سيرفرات مسموح بها في حسابك.</p>
    {% endfor %}
    </div>
</div>

{% endif %}

<p class="small">L7 Bot · Private dashboard</p>

{% endblock %}
"""


GUILD = """
{% extends "base.html" %}
{% block body %}

<h1>{{guild.name}}</h1>
<p class="muted">إعدادات هذا السيرفر مستقلة عن بقية السيرفرات.</p>

<div class="grid">

<div class="card">
    <h2>الردود التلقائية</h2>
    <p class="muted">إضافة كلمات وردود مخصصة.</p>
    <a class="btn" href="/guild/{{gid}}/autoreplies">إدارة</a>
</div>

<div class="card">
    <h2>الترحيب والمغادرة</h2>
    <p class="muted">رسائل وصور دخول وخروج الأعضاء.</p>
    <a class="btn" href="/guild/{{gid}}/welcome">إعداد</a>
</div>

<div class="card">
    <h2>الرتبة التلقائية</h2>
    <p class="muted">رتبة يحصل عليها العضو عند دخوله.</p>
    <a class="btn" href="/guild/{{gid}}/autorole">إعداد</a>
</div>

<div class="card">
    <h2>صانع الإمبيد</h2>
    <p class="muted">تصميم وإرسال إمبيد مع صورة.</p>
    <a class="btn" href="/guild/{{gid}}/embed">فتح</a>
</div>

<div class="card">
    <h2>التذاكر</h2>
    <p class="muted">لوحة تذاكر مع رتبة دعم.</p>
    <a class="btn" href="/guild/{{gid}}/tickets">إعداد</a>
</div>

<div class="card">
    <h2>الإشراف والحماية</h2>
    <p class="muted">أوامر الإشراف الأساسية.</p>
    <a class="btn" href="/guild/{{gid}}/moderation">عرض</a>
</div>

<div class="card">
    <h2>السجلات</h2>
    <p class="muted">تسجيل الأحداث الأساسية.</p>
    <a class="btn" href="/guild/{{gid}}/logs">إعداد</a>
</div>

</div>

{% endblock %}
"""


FORM_PAGE = """
{% extends "base.html" %}
{% block body %}

<h1>{{title}}</h1>
<p class="muted">{{guild.name}}</p>

<div class="panel">
    {{content|safe}}
</div>

{% endblock %}
"""

def render_page(template, **kwargs):
    app.jinja_loader = DictLoader({
        "base.html": BASE
    })

    app.jinja_env.cache.clear()

    return app.jinja_env.from_string(template).render(
        user=session.get("user"),
        **kwargs
    )
    return render_template_string(
        template,
        user=session.get("user"),
        **kwargs
    )

# =========================================================
# IMAGE UPLOADS
# =========================================================

def save_uploaded_image(field_name):
    file = request.files.get(field_name)

    if not file or not file.filename:
        return None

    ext = Path(secure_filename(file.filename)).suffix.lower()

    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("صيغة الصورة غير مدعومة.")

    if not file.mimetype or not file.mimetype.startswith("image/"):
        raise ValueError("الملف المرفوع ليس صورة.")

    filename = secrets.token_hex(16) + ext
    file.save(UPLOAD_FOLDER / filename)

    return PUBLIC_URL + "/uploads/" + filename


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    if Path(filename).name != filename:
        abort(404)

    return send_from_directory(UPLOAD_FOLDER, filename)


def image_url(value):
    if not value:
        return None
    return value


def image_field(name, current=""):
    current_html = ""

    if current:
        current_html = (
            f'<img class="upload-preview" src="{escape(current)}" '
            f'alt="الصورة الحالية">'
        )

    return f"""
    <label>{escape(name)}</label>
    <input type="file" name="{escape(name)}_file"
        accept="image/png,image/jpeg,image/gif,image/webp"
        onchange="previewImage(this,'preview_{escape(name)}')">
    {current_html}
    <img id="preview_{escape(name)}"
        class="upload-preview" style="display:none">
    """


# =========================================================
# DISCORD OAUTH
# =========================================================

def current_oauth():
    sid = session.get("sid")

    if not sid:
        return None

    with db() as con:
        row = con.execute(
            "SELECT * FROM oauth_sessions WHERE sid=?",
            (sid,)
        ).fetchone()

    if not row:
        return None

    if row["expires_at"] < int(time.time()) + 60 and row["refresh_token"]:
        try:
            r = requests.post(
                "https://discord.com/api/v10/oauth2/token",
                data={
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "grant_type": "refresh_token",
                    "refresh_token": row["refresh_token"]
                },
                timeout=15
            )

            r.raise_for_status()
            data = r.json()

            with db() as con:
                con.execute(
                    """
                    UPDATE oauth_sessions
                    SET access_token=?,refresh_token=?,expires_at=?
                    WHERE sid=?
                    """,
                    (
                        data["access_token"],
                        data.get("refresh_token", row["refresh_token"]),
                        int(time.time()) + int(data.get("expires_in", 604800)),
                        sid
                    )
                )

            row = dict(row)
            row["access_token"] = data["access_token"]

        except Exception:
            app.logger.exception("OAuth refresh failed")
            return None

    return dict(row)


def allowed_guilds():
    auth = current_oauth()

    if not auth:
        return []

    try:
        data = json.loads(auth["guilds_json"])
        return [
            g for g in data
            if str(g["id"]) in ALLOWED_GUILDS
        ]
    except Exception:
        return []


def require_guild(guild_id):
    if not session.get("user"):
        return None, redirect("/login")

    guild_id = str(guild_id)

    if guild_id not in ALLOWED_GUILDS:
        abort(403)

    guild = next(
        (
            g for g in allowed_guilds()
            if str(g["id"]) == guild_id
        ),
        None
    )

    if not guild:
        abort(403)

    auth = current_oauth()

    if not auth:
        session.clear()
        return None, redirect("/login")

    try:
        r = requests.get(
            "https://discord.com/api/v10/users/@me/guilds",
            headers={
                "Authorization": "Bearer " + auth["access_token"]
            },
            timeout=15
        )

        r.raise_for_status()

        fresh = next(
            (
                x for x in r.json()
                if str(x["id"]) == guild_id
            ),
            None
        )

        perms = int(fresh.get("permissions", "0")) if fresh else 0

        if not fresh or not (
            fresh.get("owner") or perms & (0x8 | 0x20)
        ):
            abort(403)

    except requests.RequestException:
        abort(502)

    return guild, None


# =========================================================
# DISCORD BOT
# =========================================================

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(
    command_prefix="!",
    intents=intents,
    help_command=None
)


def get_bot_guild(guild_id):
    try:
        return bot.get_guild(int(guild_id))
    except Exception:
        return None


def channel_options(guild_id, selected=""):
    guild = get_bot_guild(guild_id)

    options = ['<option value="">اختر الروم</option>']

    if not guild:
        return "".join(options)

    for channel in guild.text_channels:
        value = str(channel.id)
        is_selected = "selected" if value == str(selected) else ""

        options.append(
            f'<option value="{value}" {is_selected}>'
            f'{escape(channel.name)}</option>'
        )

    return "".join(options)


def role_options(guild_id, selected=""):
    guild = get_bot_guild(guild_id)

    options = ['<option value="">بدون رتبة</option>']

    if not guild:
        return "".join(options)

    for role in guild.roles:
        if role.is_default():
            continue

        value = str(role.id)
        is_selected = "selected" if value == str(selected) else ""

        options.append(
            f'<option value="{value}" {is_selected}>'
            f'{escape(role.name)}</option>'
        )

    return "".join(options)


def valid_channel(guild_id, channel_id):
    guild = get_bot_guild(guild_id)

    if not guild or not channel_id:
        return False

    try:
        channel = guild.get_channel(int(channel_id))
        return isinstance(channel, discord.TextChannel)
    except (ValueError, TypeError):
        return False


def valid_role(guild_id, role_id):
    guild = get_bot_guild(guild_id)

    if not guild or not role_id:
        return False

    try:
        role = guild.get_role(int(role_id))
        return role is not None and not role.is_default()
    except (ValueError, TypeError):
        return False


def schedule_coroutine(coro):
    if not bot.loop or not bot.loop.is_running():
        coro.close()
        raise RuntimeError("البوت غير متصل حالياً.")

    return asyncio.run_coroutine_threadsafe(coro, bot.loop)


async def log_event(guild, message):
    if str(guild.id) not in ALLOWED_GUILDS:
        return

    settings = get_settings(guild.id)
    channel_id = settings.get("log_channel")

    if not channel_id:
        return

    try:
        channel = guild.get_channel(int(channel_id))

        if channel:
            await channel.send(message)

    except (ValueError, discord.HTTPException):
        pass


async def send_embed(channel_id, title, description, color, image=None):
    channel = bot.get_channel(int(channel_id))

    if channel is None:
        try:
            channel = await bot.fetch_channel(int(channel_id))
        except discord.HTTPException:
            return False

    if not isinstance(channel, discord.TextChannel):
        return False

    embed = discord.Embed(
        title=title or None,
        description=description or None,
        color=int(color, 16)
    )

    if image:
        embed.set_image(url=image)

    await channel.send(embed=embed)
    return True


# =========================================================
# TICKET BUTTON
# =========================================================

class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="فتح تذكرة",
        style=discord.ButtonStyle.primary,
        emoji="🎫",
        custom_id="l7_open_ticket"
    )
    async def open_ticket(self, interaction, button):
        guild = interaction.guild

        if not guild or str(guild.id) not in ALLOWED_GUILDS:
            return await interaction.response.send_message(
                "هذا النظام غير متاح هنا.",
                ephemeral=True
            )

        settings = get_settings(guild.id)

        existing = discord.utils.get(
            guild.text_channels,
            name=f"ticket-{interaction.user.id}"
        )

        if existing:
            return await interaction.response.send_message(
                f"لديك تذكرة مفتوحة: {existing.mention}",
                ephemeral=True
            )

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

        if guild.me:
            overwrites[guild.me] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True
            )

        support_role = settings.get("support_role")

        if support_role:
            role = guild.get_role(int(support_role))

            if role:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True
                )

        try:
            channel = await guild.create_text_channel(
                f"ticket-{interaction.user.id}",
                overwrites=overwrites,
                reason="L7 ticket opened"
            )

            embed = discord.Embed(
                title="تذكرة الدعم الفني",
                description=(
                    f"أهلاً {interaction.user.mention}\n"
                    "اكتب طلبك هنا وسيتم الرد عليك."
                ),
                color=0xd4b15c
            )

            if settings.get("ticket_image"):
                embed.set_image(url=settings["ticket_image"])

            view = CloseTicketView()

            await channel.send(embed=embed, view=view)

            await interaction.response.send_message(
                f"تم فتح تذكرتك: {channel.mention}",
                ephemeral=True
            )

            await log_event(
                guild,
                f"🎫 تم فتح تذكرة بواسطة {interaction.user.mention}"
            )

        except discord.HTTPException:
            await interaction.response.send_message(
                "تعذر فتح التذكرة. تحقق من صلاحيات البوت.",
                ephemeral=True
            )


class CloseTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="إغلاق التذكرة",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="l7_close_ticket"
    )
    async def close_ticket(self, interaction, button):
        channel = interaction.channel
        guild = interaction.guild

        if not channel or not channel.name.startswith("ticket-"):
            return await interaction.response.send_message(
                "هذه ليست قناة تذكرة.",
                ephemeral=True
            )

        settings = get_settings(guild.id)
        support_role_id = settings.get("support_role")

        is_support = (
            interaction.user.guild_permissions.manage_channels
            or (
                support_role_id
                and any(
                    str(role.id) == str(support_role_id)
                    for role in interaction.user.roles
                )
            )
        )

        is_owner = channel.name == f"ticket-{interaction.user.id}"

        if not is_support and not is_owner:
            return await interaction.response.send_message(
                "ما عندك صلاحية إغلاق هذه التذكرة.",
                ephemeral=True
            )

        await interaction.response.send_message(
            "سيتم إغلاق التذكرة."
        )

        await log_event(
            guild,
            f"🔒 تم إغلاق التذكرة بواسطة {interaction.user.mention}"
        )

        await channel.delete(reason="L7 ticket closed")


# =========================================================
# FLASK ROUTES
# =========================================================

@app.route("/")
def home():
    return render_page(
        HOME,
        guilds=allowed_guilds(),
        gid=None
    )


@app.route("/login")
def login():
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state

    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "identify guilds",
        "state": state
    }

    return redirect(
        "https://discord.com/oauth2/authorize?"
        + urlencode(params)
    )


@app.route("/install")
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
        use_external_emojis=True
    ).value

    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state

    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "identify guilds bot applications.commands",
        "permissions": str(permissions),
        "state": state
    }

    return redirect(
        "https://discord.com/oauth2/authorize?"
        + urlencode(params)
    )


@app.route("/callback")
def callback():
    if request.args.get("error"):
        return "تم إلغاء العملية. <a href='/'>العودة</a>", 400

    code = request.args.get("code")
    state = request.args.get("state")
    saved = session.pop("oauth_state", None)

    if (
        not code or not state or not saved
        or not hmac.compare_digest(saved, state)
    ):
        return "طلب تسجيل دخول غير صالح. ارجع وحاول مرة ثانية.", 400

    try:
        r = requests.post(
            "https://discord.com/api/v10/oauth2/token",
            data={
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI
            },
            headers={
                "Content-Type": "application/x-www-form-urlencoded"
            },
            timeout=15
        )

        r.raise_for_status()
        tok = r.json()

        headers = {
            "Authorization": "Bearer " + tok["access_token"]
        }

        u = requests.get(
            "https://discord.com/api/v10/users/@me",
            headers=headers,
            timeout=15
        )
        u.raise_for_status()

        g = requests.get(
            "https://discord.com/api/v10/users/@me/guilds",
            headers=headers,
            timeout=15
        )
        g.raise_for_status()

        user = u.json()
        guilds = []

        for item in g.json():
            perms = int(item.get("permissions", "0"))

            if item.get("owner") or perms & (0x8 | 0x20):
                icon = item.get("icon")

                icon_url = (
                    f"https://cdn.discordapp.com/icons/"
                    f"{item['id']}/{icon}.png"
                    if icon else
                    "https://cdn.discordapp.com/embed/avatars/0.png"
                )

                guilds.append({
                    "id": str(item["id"]),
                    "name": item["name"],
                    "icon": icon_url
                })

        sid = secrets.token_urlsafe(32)

        with db() as con:
            con.execute(
                "INSERT OR REPLACE INTO oauth_sessions VALUES(?,?,?,?,?,?)",
                (
                    sid,
                    tok["access_token"],
                    tok.get("refresh_token"),
                    int(time.time()) + int(tok.get("expires_in", 604800)),
                    json.dumps({
                        "id": user["id"],
                        "username": user["username"]
                    }),
                    json.dumps(guilds, ensure_ascii=False)
                )
            )

        session.clear()
        session["sid"] = sid
        session["user"] = {
            "id": user["id"],
            "username": user["username"]
        }

        return redirect("/")

    except requests.RequestException:
        app.logger.exception("Discord OAuth failed")
        return "تعذر الاتصال بديسكورد. حاول مرة ثانية.", 502


@app.route("/logout")
def logout():
    sid = session.get("sid")

    if sid:
        with db() as con:
            con.execute(
                "DELETE FROM oauth_sessions WHERE sid=?",
                (sid,)
            )

    session.clear()
    return redirect("/")


@app.route("/guild/<guild_id>")
def guild_home(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    return render_page(
        GUILD,
        guild=guild,
        gid=guild_id
    )


# =========================================================
# AUTO REPLIES
# =========================================================

@app.route("/guild/<guild_id>/autoreplies", methods=["GET", "POST"])
def autoreplies(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    settings = get_settings(guild_id)

    if request.method == "POST":
        trigger = request.form.get("trigger", "").strip()
        response = request.form.get("response", "").strip()

        if trigger and response:
            settings["auto_replies"].append({
                "trigger": trigger[:100],
                "response": response[:1500]
            })

            save_settings(guild_id, settings)
            flash("تم حفظ الرد التلقائي.")

        return redirect(url_for("autoreplies", guild_id=guild_id))

    rows = ""

    for item in settings["auto_replies"]:
        rows += (
            "<li><b>" + escape(item["trigger"]) + "</b> ← "
            + escape(item["response"]) + "</li>"
        )

    content = f"""
    <form method="post">
        <label>الكلمة أو العبارة</label>
        <input name="trigger" maxlength="100" required>

        <label>الرد</label>
        <textarea name="response" maxlength="1500" required></textarea>

        <button class="btn">إضافة الرد</button>
    </form>

    <h3>الردود الحالية</h3>
    <ul>{rows or '<li>لا توجد ردود بعد.</li>'}</ul>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="الردود التلقائية",
        content=content
    )


# =========================================================
# WELCOME AND LEAVE
# =========================================================

@app.route("/guild/<guild_id>/welcome", methods=["GET", "POST"])
def welcome(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    settings = get_settings(guild_id)

    if request.method == "POST":
        channel_id = request.form.get("welcome_channel", "")
        leave_id = request.form.get("leave_channel", "")

        if channel_id and not valid_channel(guild_id, channel_id):
            flash("اختر قناة ترحيب صحيحة.")
            return redirect(url_for("welcome", guild_id=guild_id))

        if leave_id and not valid_channel(guild_id, leave_id):
            flash("اختر قناة مغادرة صحيحة.")
            return redirect(url_for("welcome", guild_id=guild_id))

        try:
            welcome_image = save_uploaded_image("welcome_image_file")
            leave_image = save_uploaded_image("leave_image_file")
        except ValueError as exc:
            flash(str(exc))
            return redirect(url_for("welcome", guild_id=guild_id))

        settings["welcome_channel"] = channel_id
        settings["welcome_message"] = request.form.get(
            "welcome_message", ""
        )[:1500]

        settings["leave_channel"] = leave_id
        settings["leave_message"] = request.form.get(
            "leave_message", ""
        )[:1500]

        if welcome_image:
            settings["welcome_image"] = welcome_image

        if leave_image:
            settings["leave_image"] = leave_image

        save_settings(guild_id, settings)

        flash("تم حفظ إعدادات الترحيب والمغادرة.")
        return redirect(url_for("welcome", guild_id=guild_id))

    content = f"""
    <form method="post" enctype="multipart/form-data">

        <h2>الترحيب</h2>

        <label>قناة الترحيب</label>
        <select name="welcome_channel">
            {channel_options(guild_id, settings["welcome_channel"])}
        </select>

        <label>رسالة الترحيب</label>
        <textarea name="welcome_message">{escape(settings["welcome_message"])}</textarea>

        {image_field("welcome_image", settings["welcome_image"])}

        <hr>

        <h2>المغادرة</h2>

        <label>قناة المغادرة</label>
        <select name="leave_channel">
            {channel_options(guild_id, settings["leave_channel"])}
        </select>

        <label>رسالة المغادرة</label>
        <textarea name="leave_message">{escape(settings["leave_message"])}</textarea>

        {image_field("leave_image", settings["leave_image"])}

        <p class="small">
            المتغيرات: {{user}} و {{server}}
        </p>

        <button class="btn gold">حفظ الإعدادات</button>
    </form>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="الترحيب والمغادرة",
        content=content
    )


# =========================================================
# AUTO ROLE
# =========================================================

@app.route("/guild/<guild_id>/autorole", methods=["GET", "POST"])
def autorole(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    settings = get_settings(guild_id)

    if request.method == "POST":
        role_id = request.form.get("autorole", "")

        if role_id and not valid_role(guild_id, role_id):
            flash("اختر رتبة صحيحة.")
            return redirect(url_for("autorole", guild_id=guild_id))

        settings["autorole"] = role_id
        save_settings(guild_id, settings)

        flash("تم حفظ الرتبة التلقائية.")
        return redirect(url_for("autorole", guild_id=guild_id))

    content = f"""
    <form method="post">
        <label>الرتبة التي يحصل عليها العضو عند دخوله</label>

        <select name="autorole">
            {role_options(guild_id, settings["autorole"])}
        </select>

        <button class="btn gold">حفظ</button>
    </form>

    <p class="small">
        يجب أن تكون رتبة البوت أعلى من الرتبة التي تريد إعطاءها.
    </p>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="الرتبة التلقائية",
        content=content
    )


# =========================================================
# EMBED CREATOR
# =========================================================

@app.route("/guild/<guild_id>/embed", methods=["GET", "POST"])
def embed(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    settings = get_settings(guild_id)

    if request.method == "POST":
        channel_id = request.form.get("channel_id", "")
        title = request.form.get("title", "").strip()[:256]
        description = request.form.get("description", "").strip()[:4000]
        color = request.form.get("color", "#d4b15c").strip().lstrip("#")

        if not valid_channel(guild_id, channel_id):
            flash("اختر قناة صحيحة.")
            return redirect(url_for("embed", guild_id=guild_id))

        try:
            int(color, 16)

            if len(color) != 6:
                raise ValueError()

            if not title and not description:
                raise ValueError()

            uploaded = save_uploaded_image("embed_image_file")
            image = uploaded or settings.get("embed_image", "")

            settings["embed_channel"] = channel_id
            settings["embed_title"] = title
            settings["embed_description"] = description
            settings["embed_color"] = "#" + color
            settings["embed_image"] = image

            save_settings(guild_id, settings)

            schedule_coroutine(
                send_embed(
                    channel_id,
                    title,
                    description,
                    color,
                    image
                )
            )

            flash("تم إرسال الإمبيد.")

        except ValueError:
            flash("تحقق من اللون ومحتوى الإمبيد والصورة.")

        except Exception:
            app.logger.exception("Embed send failed")
            flash("تعذر إرسال الإمبيد. تأكد من اتصال البوت وصلاحياته.")

        return redirect(url_for("embed", guild_id=guild_id))

    content = f"""
    <form method="post" enctype="multipart/form-data">

        <label>قناة الإرسال</label>
        <select name="channel_id">
            {channel_options(guild_id, settings["embed_channel"])}
        </select>

        <label>العنوان</label>
        <input id="embed_title" name="title"
            maxlength="256"
            value="{escape(settings["embed_title"])}"
            oninput="updateEmbedPreview()">

        <label>الوصف</label>
        <textarea id="embed_description" name="description"
            maxlength="4000"
            oninput="updateEmbedPreview()">{escape(settings["embed_description"])}</textarea>

        <label>اللون</label>
        <input id="embed_color" type="color" name="color"
            value="{escape(settings["embed_color"])}"
            oninput="updateEmbedPreview()">

        {image_field("embed_image", settings["embed_image"])}

        <div class="preview" id="embed_preview">
            <h3 id="preview_title">عنوان الإمبيد</h3>
            <p id="preview_description">وصف الإمبيد</p>
        </div>

        <button class="btn gold">حفظ وإرسال الإمبيد</button>

    </form>

    <script>updateEmbedPreview();</script>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="صانع الإمبيد",
        content=content
    )


# =========================================================
# TICKETS
# =========================================================

@app.route("/guild/<guild_id>/tickets", methods=["GET", "POST"])
def tickets(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    settings = get_settings(guild_id)

    if request.method == "POST":
        channel_id = request.form.get("tickets_channel", "")
        role_id = request.form.get("support_role", "")

        if not valid_channel(guild_id, channel_id):
            flash("اختر قناة لوحة التذاكر.")
            return redirect(url_for("tickets", guild_id=guild_id))

        if role_id and not valid_role(guild_id, role_id):
            flash("اختر رتبة دعم صحيحة.")
            return redirect(url_for("tickets", guild_id=guild_id))

        try:
            uploaded = save_uploaded_image("ticket_image_file")
        except ValueError as exc:
            flash(str(exc))
            return redirect(url_for("tickets", guild_id=guild_id))

        settings["tickets_channel"] = channel_id
        settings["support_role"] = role_id

        if uploaded:
            settings["ticket_image"] = uploaded

        save_settings(guild_id, settings)

        flash("تم حفظ إعدادات التذاكر.")
        return redirect(url_for("tickets", guild_id=guild_id))

    content = f"""
    <form method="post" enctype="multipart/form-data">

        <label>قناة لوحة التذاكر</label>
        <select name="tickets_channel">
            {channel_options(guild_id, settings["tickets_channel"])}
        </select>

        <label>رتبة الدعم الفني</label>
        <select name="support_role">
            {role_options(guild_id, settings["support_role"])}
        </select>

        {image_field("ticket_image", settings["ticket_image"])}

        <button class="btn gold">حفظ الإعدادات</button>

    </form>

    <p class="small">
        بعد الحفظ استخدم الأمر !ticket في السيرفر لنشر لوحة فتح التذاكر.
    </p>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="نظام التذاكر",
        content=content
    )


# =========================================================
# MODERATION
# =========================================================

@app.route("/guild/<guild_id>/moderation")
def moderation(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    content = """
    <h2>أوامر الإشراف</h2>

    <ul>
        <li>!warn @عضو السبب</li>
        <li>!clear عدد</li>
        <li>!kick @عضو السبب</li>
        <li>!ban @عضو السبب</li>
    </ul>

    <p class="small">
        تتطلب الأوامر صلاحيات Discord المناسبة.
    </p>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="الإشراف والحماية",
        content=content
    )


# =========================================================
# LOGS
# =========================================================

@app.route("/guild/<guild_id>/logs", methods=["GET", "POST"])
def logs(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    settings = get_settings(guild_id)

    if request.method == "POST":
        channel_id = request.form.get("log_channel", "")

        if channel_id and not valid_channel(guild_id, channel_id):
            flash("اختر قناة سجلات صحيحة.")
            return redirect(url_for("logs", guild_id=guild_id))

        settings["log_channel"] = channel_id
        save_settings(guild_id, settings)

        flash("تم حفظ قناة السجلات.")
        return redirect(url_for("logs", guild_id=guild_id))

    content = f"""
    <form method="post">

        <label>قناة السجلات</label>

        <select name="log_channel">
            {channel_options(guild_id, settings["log_channel"])}
        </select>

        <button class="btn gold">حفظ</button>

    </form>

    <p class="small">
        يتم تسجيل دخول وخروج الأعضاء وفتح وإغلاق التذاكر.
    </p>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="السجلات",
        content=content
    )


# =========================================================
# BOT EVENTS
# =========================================================

@bot.event
async def on_ready():
    bot.add_view(TicketView())
    bot.add_view(CloseTicketView())

    print(f"L7 connected as {bot.user}")


@bot.event
async def on_member_join(member):
    if str(member.guild.id) not in ALLOWED_GUILDS:
        return

    settings = get_settings(member.guild.id)

    # Autorole
    role_id = settings.get("autorole")

    if role_id:
        try:
            role = member.guild.get_role(int(role_id))

            if role and member.guild.me.top_role > role:
                await member.add_roles(
                    role,
                    reason="L7 automatic role"
                )

        except (ValueError, discord.HTTPException):
            pass

    # Welcome
    channel_id = settings.get("welcome_channel")

    if channel_id:
        try:
            channel = member.guild.get_channel(int(channel_id))

            if channel:
                message = (
                    settings["welcome_message"]
                    .replace("{user}", member.mention)
                    .replace("{server}", member.guild.name)
                )

                embed = None

                if settings.get("welcome_image"):
                    embed = discord.Embed(
                        color=0xd4b15c
                    )
                    embed.set_image(
                        url=settings["welcome_image"]
                    )

                await channel.send(
                    content=message,
                    embed=embed
                )

        except (ValueError, discord.HTTPException):
            pass

    await log_event(
        member.guild,
        f"📥 دخل العضو {member.mention} إلى السيرفر."
    )


@bot.event
async def on_member_remove(member):
    if str(member.guild.id) not in ALLOWED_GUILDS:
        return

    settings = get_settings(member.guild.id)
    channel_id = settings.get("leave_channel")

    if channel_id:
        try:
            channel = member.guild.get_channel(int(channel_id))

            if channel:
                message = (
                    settings["leave_message"]
                    .replace("{user}", member.display_name)
                    .replace("{server}", member.guild.name)
                )

                embed = None

                if settings.get("leave_image"):
                    embed = discord.Embed(
                        color=0xd4b15c
                    )
                    embed.set_image(
                        url=settings["leave_image"]
                    )

                await channel.send(
                    content=message,
                    embed=embed
                )

        except (ValueError, discord.HTTPException):
            pass

    await log_event(
        member.guild,
        f"📤 غادر العضو {escape(member.display_name)} السيرفر."
    )


@bot.event
async def on_message(message):
    if message.author.bot or not message.guild:
        return

    if str(message.guild.id) not in ALLOWED_GUILDS:
        return

    settings = get_settings(message.guild.id)
    text_msg = message.content.casefold()

    for item in settings["auto_replies"]:
        if item["trigger"].casefold() in text_msg:
            await message.reply(
                item["response"],
                mention_author=False
            )
            break

    await bot.process_commands(message)


# =========================================================
# BOT COMMANDS
# =========================================================

@bot.check
async def private_guild_check(ctx):
    return (
        ctx.guild is not None
        and str(ctx.guild.id) in ALLOWED_GUILDS
    )


@bot.command(name="l7help")
async def l7help(ctx):
    await ctx.reply(
        "**L7 Assistant**\n"
        "`!ticket` — نشر لوحة التذاكر\n"
        "`!warn` — تحذير عضو\n"
        "`!clear` — حذف رسائل\n"
        "`!kick` — إخراج عضو\n"
        "`!ban` — حظر عضو"
    )


@bot.command(name="ticket")
@commands.has_guild_permissions(manage_guild=True)
async def ticket(ctx):
    settings = get_settings(ctx.guild.id)
    channel_id = settings.get("tickets_channel")

    if not channel_id:
        return await ctx.reply(
            "حدد قناة التذاكر من لوحة التحكم أولاً."
        )

    channel = ctx.guild.get_channel(int(channel_id))

    if not isinstance(channel, discord.TextChannel):
        return await ctx.reply(
            "لم أجد القناة المحددة."
        )

    embed = discord.Embed(
        title="الدعم الفني - L7",
        description="اضغط الزر بالأسفل لفتح تذكرة دعم فني.",
        color=0xd4b15c
    )

    if settings.get("ticket_image"):
        embed.set_image(url=settings["ticket_image"])

    await channel.send(
        embed=embed,
        view=TicketView()
    )

    await ctx.reply("تم نشر لوحة التذاكر.")


@bot.command(name="openticket")
@commands.cooldown(1, 30, commands.BucketType.user)
async def openticket(ctx):
    # يظل الأمر القديم متاحاً
    settings = get_settings(ctx.guild.id)

    existing = discord.utils.get(
        ctx.guild.text_channels,
        name=f"ticket-{ctx.author.id}"
    )

    if existing:
        return await ctx.reply(
            f"لديك تذكرة مفتوحة: {existing.mention}"
        )

    overwrites = {
        ctx.guild.default_role: discord.PermissionOverwrite(
            view_channel=False
        ),
        ctx.author: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True
        )
    }

    if ctx.guild.me:
        overwrites[ctx.guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            manage_channels=True
        )

    support_role_id = settings.get("support_role")

    if support_role_id:
        role = ctx.guild.get_role(int(support_role_id))

        if role:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True
            )

    channel = await ctx.guild.create_text_channel(
        f"ticket-{ctx.author.id}",
        overwrites=overwrites
    )

    await channel.send(
        f"{ctx.author.mention} أهلاً بك! اكتب طلبك هنا.",
        view=CloseTicketView()
    )

    await ctx.reply(
        f"تم فتح تذكرتك: {channel.mention}"
    )


@bot.command(name="closeticket")
async def closeticket(ctx):
    if not ctx.channel.name.startswith("ticket-"):
        return await ctx.reply(
            "هذا الأمر يعمل داخل التذكرة فقط."
        )

    settings = get_settings(ctx.guild.id)
    support_role_id = settings.get("support_role")

    is_support = (
        ctx.author.guild_permissions.manage_channels
        or (
            support_role_id
            and any(
                str(role.id) == str(support_role_id)
                for role in ctx.author.roles
            )
        )
    )

    is_owner = ctx.channel.name == f"ticket-{ctx.author.id}"

    if not is_support and not is_owner:
        return await ctx.reply(
            "ما عندك صلاحية إغلاق هذه التذكرة."
        )

    await ctx.reply("سيتم إغلاق التذكرة.")

    await log_event(
        ctx.guild,
        f"🔒 تم إغلاق التذكرة بواسطة {ctx.author.mention}"
    )

    await ctx.channel.delete(
        reason=f"Ticket closed by {ctx.author}"
    )


@bot.command(name="warn")
@commands.has_guild_permissions(moderate_members=True)
async def warn(ctx, member: discord.Member, *, reason="لم يتم تحديد السبب"):
    await ctx.send(
        f"⚠️ {member.mention} تم تحذيره. السبب: {reason}"
    )

    await log_event(
        ctx.guild,
        f"⚠️ تم تحذير {member.mention} بواسطة {ctx.author.mention}. السبب: {reason}"
    )


@bot.command(name="clear")
@commands.has_guild_permissions(manage_messages=True)
async def clear(ctx, amount: int):
    if amount < 1 or amount > 100:
        return await ctx.reply(
            "اختر رقماً من 1 إلى 100."
        )

    deleted = await ctx.channel.purge(
        limit=amount + 1
    )

    await ctx.send(
        f"تم حذف {len(deleted)-1} رسالة.",
        delete_after=5
    )

    await log_event(
        ctx.guild,
        f"🧹 حذف {ctx.author.mention} رسائل من {ctx.channel.mention}."
    )


@bot.command(name="kick")
@commands.has_guild_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason="لم يتم تحديد السبب"):
    await member.kick(reason=reason)

    await ctx.send(
        f"تم إخراج {member.mention}. السبب: {reason}"
    )

    await log_event(
        ctx.guild,
        f"👢 تم إخراج {member.mention} بواسطة {ctx.author.mention}."
    )


@bot.command(name="ban")
@commands.has_guild_permissions(ban_members=True)
async def ban(ctx, member: discord.Member, *, reason="لم يتم تحديد السبب"):
    await member.ban(reason=reason)

    await ctx.send(
        f"تم حظر {member.mention}. السبب: {reason}"
    )

    await log_event(
        ctx.guild,
        f"🔨 تم حظر {member.mention} بواسطة {ctx.author.mention}."
    )


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.reply("ما عندك الصلاحيات المطلوبة.")

    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.reply(
            "ناقصك جزء من الأمر. استخدم !l7help."
        )

    elif isinstance(error, commands.CommandOnCooldown):
        await ctx.reply(
            "انتظر شوي قبل تكرار الأمر."
        )

    elif isinstance(error, commands.BadArgument):
        await ctx.reply(
            "تأكد من منشن العضو أو الرقم."
        )

    elif isinstance(error, commands.CommandNotFound):
        return

    elif isinstance(error, commands.CheckFailure):
        await ctx.reply(
            "هذا الأمر غير متاح في هذا السيرفر."
        )

    else:
        app.logger.exception(
            "Discord command error",
            exc_info=error
        )

        await ctx.reply(
            "صار خطأ أثناء تنفيذ الأمر."
        )


# =========================================================
# START
# =========================================================

def run_dashboard():
    app.run(
        host="0.0.0.0",
        port=PORT,
        use_reloader=False
    )


if __name__ == "__main__":
    init_db()

    threading.Thread(
        target=run_dashboard,
        daemon=True
    ).start()

    bot.run(TOKEN)
