import os
import re
import io
import json
import time
import uuid
import hmac
import html
import sqlite3
import secrets
import asyncio
import threading
from pathlib import Path
from functools import wraps
from urllib.parse import urlencode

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
# CONFIGURATION
# =========================================================

TOKEN = os.getenv("DISCORD_TOKEN", "")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
DASHBOARD_SECRET = os.getenv("DASHBOARD_SECRET", secrets.token_hex(32))

PUBLIC_URL = os.getenv(
    "PUBLIC_URL",
    "https://app-4b63e7c8.fadehost.app"
).rstrip("/")

REDIRECT_URI = os.getenv(
    "REDIRECT_URI",
    PUBLIC_URL + "/callback"
)

INSTALL_REDIRECT_URI = (
    PUBLIC_URL + "/install-callback"
)

PORT = int(os.getenv("PORT", "8080"))

ALLOWED_GUILDS = {
    1508918477379862640,
    1529233096308953311,
    1579572179824021535,
    1584193235918786711
}

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

DATABASE = BASE_DIR / "l7_database.sqlite3"

MAX_UPLOAD_SIZE = 5 * 1024 * 1024

ALLOWED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp"
}


# =========================================================
# FLASK
# =========================================================

app = Flask(__name__)
app.secret_key = DASHBOARD_SECRET

app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_SIZE
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = 86400


# =========================================================
# DATABASE
# =========================================================

def db():
    connection = sqlite3.connect(DATABASE, timeout=20)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
            guild_id TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT,
            PRIMARY KEY (guild_id, key)
        );

        CREATE TABLE IF NOT EXISTS embeds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id TEXT NOT NULL,
            name TEXT NOT NULL,
            data TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS warnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            moderator_id TEXT NOT NULL,
            reason TEXT,
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            status TEXT DEFAULT 'open',
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ticket_panels (
            guild_id TEXT PRIMARY KEY,
            channel_id TEXT,
            message_id TEXT
        );
        """)


init_db()


def get_setting(guild_id, key, default=None):
    with db() as con:
        row = con.execute(
            "SELECT value FROM settings WHERE guild_id=? AND key=?",
            (str(guild_id), key)
        ).fetchone()

    if not row:
        return default

    try:
        return json.loads(row["value"])
    except Exception:
        return row["value"]


def set_setting(guild_id, key, value):
    encoded = json.dumps(value, ensure_ascii=False)

    with db() as con:
        con.execute("""
            INSERT INTO settings(guild_id,key,value)
            VALUES(?,?,?)
            ON CONFLICT(guild_id,key)
            DO UPDATE SET value=excluded.value
        """, (str(guild_id), key, encoded))


# =========================================================
# SECURITY
# =========================================================

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)

    return session["csrf"]


def check_csrf():
    sent = request.form.get("csrf", "")

    if not sent or not hmac.compare_digest(
        sent,
        session.get("csrf", "")
    ):
        abort(400, "Invalid request token")


def safe_int(value, default=0):
    try:
        return int(value)
    except Exception:
        return default


def allowed_file(filename):
    suffix = Path(filename).suffix.lower()
    return suffix in ALLOWED_EXTENSIONS


def save_upload(file):
    if not file or not file.filename:
        return None

    original = secure_filename(file.filename)

    if not original or not allowed_file(original):
        raise ValueError("نوع الصورة غير مدعوم")

    extension = Path(original).suffix.lower()
    filename = uuid.uuid4().hex + extension

    destination = UPLOAD_DIR / filename
    file.save(destination)

    if destination.stat().st_size > MAX_UPLOAD_SIZE:
        destination.unlink(missing_ok=True)
        raise ValueError("حجم الصورة أكبر من الحد المسموح")

    return "/uploads/" + filename


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login"))

        return func(*args, **kwargs)

    return wrapper


def current_user():
    return session.get("user", {})


def current_guild_id():
    guild_id = safe_int(
        session.get("guild_id"),
        0
    )

    if guild_id not in ALLOWED_GUILDS:
        abort(403)

    return guild_id


def guild_access_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        current_guild_id()
        return func(*args, **kwargs)

    return wrapper


# =========================================================
# DISCORD OAUTH
# =========================================================

OAUTH_URL = "https://discord.com/oauth2/authorize"
TOKEN_URL = "https://discord.com/api/oauth2/token"
API_URL = "https://discord.com/api/v10"


def oauth_headers():
    token = session.get("access_token")

    if not token:
        return {}

    return {
        "Authorization": "Bearer " + token
    }


def refresh_oauth_token():
    refresh_token = session.get("refresh_token")

    if not refresh_token:
        return False

    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token
            },
            timeout=15
        )

        if response.status_code != 200:
            return False

        data = response.json()

        session["access_token"] = data["access_token"]
        session["refresh_token"] = data.get(
            "refresh_token",
            refresh_token
        )

        return True

    except Exception:
        return False


def discord_get(endpoint):
    response = requests.get(
        API_URL + endpoint,
        headers=oauth_headers(),
        timeout=15
    )

    if response.status_code == 401:
        if refresh_oauth_token():
            response = requests.get(
                API_URL + endpoint,
                headers=oauth_headers(),
                timeout=15
            )

    return response


@app.route("/login")
def login():
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state

    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "identify guilds"
    }

    return redirect(
        OAUTH_URL + "?" + urlencode(params) +
        "&state=" + state
    )


@app.route("/callback")
def callback():
    code = request.args.get("code")
    state = request.args.get("state")

    if not code:
        flash("تعذر تسجيل الدخول")
        return redirect(url_for("login"))

    expected_state = session.pop("oauth_state", None)

    if not expected_state or not hmac.compare_digest(
        expected_state,
        state or ""
    ):
        abort(400, "Invalid OAuth state")

    try:
        response = requests.post(
            TOKEN_URL,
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

        if response.status_code != 200:
            flash("فشل تسجيل الدخول إلى Discord")
            return redirect(url_for("login"))

        data = response.json()

        session["access_token"] = data["access_token"]
        session["refresh_token"] = data.get("refresh_token")

        user_response = discord_get("/users/@me")

        if user_response.status_code != 200:
            flash("تعذر قراءة حساب Discord")
            return redirect(url_for("login"))

        session["user"] = user_response.json()
        session.permanent = True

        return redirect(url_for("home"))

    except Exception:
        flash("حدث خطأ أثناء تسجيل الدخول")
        return redirect(url_for("login"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


def get_user_guilds():
    response = discord_get("/users/@me/guilds")

    if response.status_code != 200:
        return None

    try:
        return response.json()
    except Exception:
        return None


# =========================================================
# DISCORD BOT
# =========================================================

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.guilds = True
intents.messages = True


class L7Bot(commands.Bot):
    async def setup_hook(self):
        self.add_view(TicketPanel())
        self.add_view(TicketCloseView())
        self.add_view(VerifyView())

        try:
            await self.tree.sync()
            print("Slash commands synced")
        except Exception as error:
            print("Command sync error:", error)


bot = L7Bot(
    command_prefix="!",
    intents=intents
)

bot_ready = threading.Event()
bot_loop = None


@bot.event
async def on_ready():
    global bot_loop

    bot_loop = asyncio.get_running_loop()
    bot_ready.set()

    print(f"L7 connected as {bot.user}")


def run_bot():
    if not TOKEN:
        print("DISCORD_TOKEN is missing")
        return

    bot.run(TOKEN)


threading.Thread(
    target=run_bot,
    daemon=True
).start()


def run_discord(coroutine, timeout=25):
    if not bot_ready.is_set() or not bot_loop:
        raise RuntimeError("البوت غير متصل حاليا")

    future = asyncio.run_coroutine_threadsafe(
        coroutine,
        bot_loop
    )

    return future.result(timeout=timeout)


# =========================================================
# HTML BASE / RESPONSIVE DASHBOARD
# =========================================================

BASE = r"""
<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} - L7</title>

<style>
:root {
    --bg:#090d18;
    --panel:#111827;
    --panel2:#172235;
    --gold:#d5b46a;
    --gold2:#f0d99c;
    --text:#f5f1e8;
    --muted:#9ba8ba;
    --border:rgba(255,255,255,.08);
    --danger:#e15e69;
    --success:#48b68b;
}

* {
    box-sizing:border-box;
}

body {
    margin:0;
    background:var(--bg);
    color:var(--text);
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Arial,sans-serif;
}

button,input,textarea,select {
    font:inherit;
}

a {
    color:inherit;
    text-decoration:none;
}

.topbar {
    height:68px;
    padding:0 18px;
    display:flex;
    align-items:center;
    justify-content:space-between;
    background:#0e1524;
    border-bottom:1px solid var(--border);
    position:sticky;
    top:0;
    z-index:30;
}

.brand {
    display:flex;
    align-items:center;
    gap:12px;
    font-size:21px;
    font-weight:900;
    letter-spacing:2px;
    color:var(--gold);
}

.menu-btn {
    width:44px;
    height:44px;
    border:1px solid var(--border);
    border-radius:13px;
    background:var(--panel2);
    color:white;
    font-size:24px;
    cursor:pointer;
}

.layout {
    display:flex;
    min-height:calc(100vh - 68px);
}

.sidebar {
    width:255px;
    background:#0d1422;
    border-left:1px solid var(--border);
    padding:20px 14px;
    flex-shrink:0;
}

.sidebar-title {
    color:var(--muted);
    font-size:12px;
    margin:14px 10px;
}

.nav-link {
    display:flex;
    align-items:center;
    gap:12px;
    padding:13px 14px;
    margin:5px 0;
    border-radius:12px;
    color:#cbd5e1;
    font-size:14px;
}

.nav-link:hover,.nav-link.active {
    background:rgba(213,180,106,.13);
    color:var(--gold2);
}

.main {
    flex:1;
    min-width:0;
    padding:28px;
}

.page-title {
    font-size:25px;
    margin:0 0 8px;
}

.subtitle {
    color:var(--muted);
    margin-bottom:25px;
    font-size:14px;
}

.grid {
    display:grid;
    grid-template-columns:repeat(2,minmax(0,1fr));
    gap:16px;
}

.card {
    background:var(--panel);
    border:1px solid var(--border);
    border-radius:17px;
    padding:20px;
    min-width:0;
}

.card h3 {
    margin:0 0 12px;
    font-size:17px;
}

.stat {
    font-size:28px;
    color:var(--gold);
    font-weight:800;
}

label {
    display:block;
    color:#d8dfeb;
    font-size:13px;
    margin:15px 0 8px;
}

input,textarea,select {
    width:100%;
    background:#0b1321;
    color:white;
    border:1px solid #29374d;
    border-radius:11px;
    padding:13px;
    outline:none;
    min-width:0;
}

textarea {
    min-height:115px;
    resize:vertical;
}

input:focus,textarea:focus,select:focus {
    border-color:var(--gold);
}

.btn {
    display:inline-flex;
    justify-content:center;
    align-items:center;
    gap:7px;
    border:0;
    border-radius:11px;
    padding:12px 17px;
    background:var(--gold);
    color:#16120a;
    font-weight:800;
    cursor:pointer;
    margin-top:12px;
}

.btn.secondary {
    background:#26344a;
    color:white;
}

.btn.danger {
    background:#512630;
    color:#ffdce0;
}

.btn.success {
    background:#174735;
    color:#d4ffeb;
}

.btn.full {
    width:100%;
}

.row {
    display:flex;
    gap:12px;
    align-items:center;
    flex-wrap:wrap;
}

.row > * {
    flex:1;
}

.notice {
    padding:13px 15px;
    border-radius:12px;
    background:#1b2b40;
    color:#e5edf8;
    margin-bottom:15px;
}

.notice.error {
    background:#42232c;
}

.notice.success {
    background:#173b31;
}

.item {
    padding:15px;
    background:#101b2c;
    border:1px solid var(--border);
    border-radius:13px;
    margin:10px 0;
}

.muted {
    color:var(--muted);
    font-size:13px;
}

.preview {
    background:#101722;
    border-right:4px solid var(--gold);
    padding:16px;
    border-radius:9px;
    margin-top:15px;
    white-space:pre-wrap;
    overflow-wrap:anywhere;
}

.overlay {
    display:none;
    position:fixed;
    inset:0;
    background:rgba(0,0,0,.65);
    z-index:39;
}

.overlay.show {
    display:block;
}

@media(max-width:800px) {
    .sidebar {
        position:fixed;
        top:68px;
        right:0;
        bottom:0;
        width:min(285px,85vw);
        z-index:40;
        transform:translateX(110%);
        transition:.25s ease;
        overflow-y:auto;
    }

    .sidebar.open {
        transform:translateX(0);
    }

    .main {
        padding:19px 14px;
    }

    .grid {
        grid-template-columns:1fr;
    }

    .page-title {
        font-size:22px;
    }

    .row {
        flex-direction:column;
        align-items:stretch;
    }

    .row > * {
        width:100%;
    }

    .card {
        padding:16px;
    }

    .btn {
        min-height:45px;
    }
}
</style>
</head>

<body>

<header class="topbar">
    <button class="menu-btn" onclick="toggleMenu()">☰</button>
    <div class="brand">L7 <span style="font-size:11px;color:#aab4c3">DASHBOARD</span></div>
    <div style="font-size:12px;color:#aab4c3">{{ username }}</div>
</header>

<div class="overlay" id="overlay" onclick="toggleMenu()"></div>

<div class="layout">

<aside class="sidebar" id="sidebar">

<div class="sidebar-title">الرئيسية</div>

<a class="nav-link" href="{{ url_for('home') }}">⌂ نظرة عامة</a>

<div class="sidebar-title">إدارة السيرفر</div>

<a class="nav-link" href="{{ url_for('guild_page') }}">⚙ الإعدادات</a>
<a class="nav-link" href="{{ url_for('protection_page') }}">🛡 الحماية</a>
<a class="nav-link" href="{{ url_for('moderation_page') }}">🔨 الإشراف</a>
<a class="nav-link" href="{{ url_for('logs_page') }}">📋 السجلات</a>
<a class="nav-link" href="{{ url_for('autorole_page') }}">🎭 الرتب التلقائية</a>
<a class="nav-link" href="{{ url_for('welcome_page') }}">👋 الترحيب والمغادرة</a>
<a class="nav-link" href="{{ url_for('verification_page') }}">✅ التحقق</a>
<a class="nav-link" href="{{ url_for('lockdown_page') }}">🔒 القفل العام</a>

<div class="sidebar-title">الأنظمة</div>

<a class="nav-link" href="{{ url_for('embeds_page') }}">🧩 منشئ الإيمبدات</a>
<a class="nav-link" href="{{ url_for('autoreplies_page') }}">💬 الردود التلقائية</a>
<a class="nav-link" href="{{ url_for('tickets_page') }}">🎫 التذاكر</a>

<div class="sidebar-title">الحساب</div>
<a class="nav-link" href="{{ url_for('logout') }}">↪ تسجيل الخروج</a>

</aside>

<main class="main">

{% with messages = get_flashed_messages(with_categories=true) %}
{% for category, message in messages %}
<div class="notice {{ category }}">{{ message }}</div>
{% endfor %}
{% endwith %}

{{ content|safe }}

</main>
</div>

<script>
function toggleMenu() {
    document.getElementById("sidebar").classList.toggle("open");
    document.getElementById("overlay").classList.toggle("show");
}

document.querySelectorAll(".nav-link").forEach(function(link) {
    link.addEventListener("click", function() {
        document.getElementById("sidebar").classList.remove("open");
        document.getElementById("overlay").classList.remove("show");
    });
});
</script>

</body>
</html>
"""


def render_page(title, content, **kwargs):
    return render_template_string(
        BASE,
        title=title,
        content=content,
        username=html.escape(
            current_user().get("username", "User")
        ),
        **kwargs
    )


def page_content(title, subtitle="", body=""):
    return f"""
    <h1 class="page-title">{html.escape(title)}</h1>
    <div class="subtitle">{html.escape(subtitle)}</div>
    {body}
    """


# =========================================================
# HOME
# =========================================================

@app.route("/")
def home():
    if not session.get("user"):
        content = """
        <div style="max-width:650px;margin:10vh auto;text-align:center">
            <div style="font-size:65px;color:#d5b46a;font-weight:900">L7</div>
            <h1>لوحة تحكم L7</h1>
            <p class="muted">تحكم بأنظمة سيرفرك من مكان واحد</p>
            <a class="btn" href="/login">الدخول باستخدام Discord</a>
        </div>
        """

        return render_page("الرئيسية", content)

    guilds = get_user_guilds()

    if guilds is None:
        session.pop("access_token", None)
        session.pop("refresh_token", None)
        session.pop("user", None)
        flash("انتهت جلسة Discord، سجل الدخول مرة ثانية", "error")
        return redirect(url_for("login"))

    available = []

    for guild in guilds:
        gid = safe_int(guild.get("id"))

        if gid not in ALLOWED_GUILDS:
            continue

        permissions = safe_int(guild.get("permissions"))

        if permissions & 0x20:
            available.append(guild)

    cards = ""

    for guild in available:
        name = html.escape(guild.get("name", "Server"))
        icon = guild.get("icon")

        if icon:
            icon_url = (
                f"https://cdn.discordapp.com/icons/"
                f"{guild['id']}/{icon}.png?size=128"
            )
            image = (
                f'<img src="{html.escape(icon_url)}" '
                f'style="width:48px;height:48px;border-radius:14px">'
            )
        else:
            image = '<div class="stat">◈</div>'

        cards += f"""
        <a href="/select-guild/{gid}" class="card">
            <div class="row">
                {image}
                <div>
                    <h3>{name}</h3>
                    <div class="muted">فتح لوحة التحكم</div>
                </div>
            </div>
        </a>
        """

    if not cards:
        cards = """
        <div class="card">
            <h3>لا توجد سيرفرات متاحة</h3>
            <p class="muted">تأكد أنك عضو في أحد السيرفرات المسموحة
            ولديك صلاحية إدارة السيرفر.</p>
        </div>
        """

    body = page_content(
        "اختر السيرفر",
        "حدد السيرفر الذي تريد إدارة إعداداته",
        f'<div class="grid">{cards}</div>'
    )

    return render_page("السيرفرات", body)


@app.route("/select-guild/<int:guild_id>")
@login_required
def select_guild(guild_id):
    if guild_id not in ALLOWED_GUILDS:
        abort(403)

    guilds = get_user_guilds()

    if guilds is None:
        return redirect(url_for("login"))

    found = False

    for guild in guilds:
        if safe_int(guild.get("id")) == guild_id:
            permissions = safe_int(guild.get("permissions"))

            if permissions & 0x20:
                found = True
                break

    if not found:
        abort(403)

    session["guild_id"] = guild_id

    return redirect(url_for("guild_page"))


# =========================================================
# GUILD DASHBOARD
# =========================================================

@app.route("/guild")
@login_required
@guild_access_required
def guild_page():
    gid = current_guild_id()
    guild = bot.get_guild(gid) if bot_ready.is_set() else None

    member_count = guild.member_count if guild else "—"
    channel_count = len(guild.channels) if guild else "—"
    role_count = len(guild.roles) if guild else "—"

    body = page_content(
        "نظرة عامة",
        "ملخص إعدادات السيرفر",
        f"""
        <div class="grid">
            <div class="card">
                <div class="muted">الأعضاء</div>
                <div class="stat">{member_count}</div>
            </div>
            <div class="card">
                <div class="muted">الرومات</div>
                <div class="stat">{channel_count}</div>
            </div>
            <div class="card">
                <div class="muted">الرتب</div>
                <div class="stat">{role_count}</div>
            </div>
            <div class="card">
                <div class="muted">حالة البوت</div>
                <div class="stat" style="font-size:20px">
                    {"متصل" if bot_ready.is_set() else "غير متصل"}
                </div>
            </div>
        </div>
        """
    )

    return render_page("نظرة عامة", body)


# =========================================================
# DISCORD SELECT OPTIONS
# =========================================================

def channel_choices(guild, selected=None):
    output = '<option value="">اختر الروم</option>'

    if not guild:
        return output

    for channel in guild.text_channels:
        name = html.escape(channel.name)
        is_selected = (
            "selected" if selected == channel.id else ""
        )

        output += (
            f'<option value="{channel.id}" {is_selected}>'
            f'#{name}</option>'
        )

    return output


def role_choices(guild, selected=None):
    output = '<option value="">اختر الرتبة</option>'

    if not guild:
        return output

    for role in guild.roles:
        if role.is_default:
            continue

        name = html.escape(role.name)
        is_selected = (
            "selected" if selected == role.id else ""
        )

        output += (
            f'<option value="{role.id}" {is_selected}>'
            f'{name}</option>'
        )

    return output


def get_selected_guild():
    if not bot_ready.is_set():
        return None

    return bot.get_guild(current_guild_id())


# =========================================================
# GENERAL SETTINGS
# =========================================================

@app.route("/settings", methods=["GET", "POST"])
@login_required
@guild_access_required
def guild_page_settings():
    gid = current_guild_id()

    if request.method == "POST":
        check_csrf()

        set_setting(
            gid,
            "prefix",
            request.form.get("prefix", "!")[:5]
        )

        flash("تم حفظ الإعدادات", "success")

    prefix = get_setting(gid, "prefix", "!")

    body = page_content(
        "إعدادات السيرفر",
        "الإعدادات العامة",
        f"""
        <div class="card">
            <form method="POST">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <label>بادئة الأوامر</label>
                <input name="prefix" maxlength="5"
                    value="{html.escape(str(prefix))}">
                <button class="btn">حفظ الإعدادات</button>
            </form>
        </div>
        """
    )

    return render_page("الإعدادات", body)


# =========================================================
# PROTECTION
# =========================================================

@app.route("/protection", methods=["GET", "POST"])
@login_required
@guild_access_required
def protection_page():
    gid = current_guild_id()

    defaults = {
        "anti_spam": False,
        "anti_links": False,
        "anti_mass_mentions": False,
        "anti_raid": False,
        "anti_nuke_alerts": False,
        "blocked_words": []
    }

    settings = {
        key: get_setting(gid, key, value)
        for key, value in defaults.items()
    }

    if request.method == "POST":
        check_csrf()

        for key in defaults:
            if key == "blocked_words":
                words = request.form.get(
                    "blocked_words", ""
                )

                set_setting(
                    gid,
                    key,
                    [
                        word.strip()
                        for word in words.splitlines()
                        if word.strip()
                    ]
                )
            else:
                set_setting(
                    gid,
                    key,
                    request.form.get(key) == "on"
                )

        flash("تم حفظ إعدادات الحماية", "success")
        return redirect(url_for("protection_page"))

    def checked(key):
        return "checked" if settings[key] else ""

    words = "\n".join(settings["blocked_words"])

    body = page_content(
        "الحماية",
        "إعدادات الحماية ومراقبة الرسائل",
        f"""
        <div class="card">
        <form method="POST">
            <input type="hidden" name="csrf" value="{csrf_token()}">

            <label><input type="checkbox" name="anti_spam"
            style="width:auto" {checked("anti_spam")}> مكافحة السبام</label>

            <label><input type="checkbox" name="anti_links"
            style="width:auto" {checked("anti_links")}> منع الروابط</label>

            <label><input type="checkbox" name="anti_mass_mentions"
            style="width:auto" {checked("anti_mass_mentions")}>
            منع المنشن الجماعي</label>

            <label><input type="checkbox" name="anti_raid"
            style="width:auto" {checked("anti_raid")}> تنبيه دخول جماعي</label>

            <label><input type="checkbox" name="anti_nuke_alerts"
            style="width:auto" {checked("anti_nuke_alerts")}>
            تنبيهات حذف الرومات والرتب</label>

            <label>الكلمات المحظورة - كل كلمة في سطر</label>
            <textarea name="blocked_words">{html.escape(words)}</textarea>

            <button class="btn">حفظ الحماية</button>
        </form>
        </div>
        """
    )

    return render_page("الحماية", body)


# =========================================================
# MODERATION
# =========================================================

@app.route("/moderation")
@login_required
@guild_access_required
def moderation_page():
    gid = current_guild_id()

    with db() as con:
        warnings = con.execute(
            "SELECT * FROM warnings WHERE guild_id=? "
            "ORDER BY id DESC LIMIT 20",
            (str(gid),)
        ).fetchall()

    items = ""

    for warning in warnings:
        items += f"""
        <div class="item">
            <b>المستخدم:</b> {html.escape(warning["user_id"])}
            <br>
            <b>السبب:</b> {html.escape(warning["reason"] or "بدون سبب")}
        </div>
        """

    if not items:
        items = '<div class="muted">لا توجد تحذيرات حاليا</div>'

    body = page_content(
        "الإشراف",
        "سجل التحذيرات الأخيرة",
        f'<div class="card">{items}</div>'
    )

    return render_page("الإشراف", body)


# =========================================================
# LOGS
# =========================================================

@app.route("/logs", methods=["GET", "POST"])
@login_required
@guild_access_required
def logs_page():
    gid = current_guild_id()
    guild = get_selected_guild()

    if request.method == "POST":
        check_csrf()

        channel_id = safe_int(
            request.form.get("log_channel")
        )

        if guild and guild.get_channel(channel_id):
            set_setting(gid, "log_channel", channel_id)
            flash("تم حفظ روم السجلات", "success")
        else:
            flash("اختر روم صحيح", "error")

        return redirect(url_for("logs_page"))

    selected = get_setting(gid, "log_channel")
    options = channel_choices(guild, selected)

    body = page_content(
        "السجلات",
        "حدد الروم الذي يستقبل سجلات البوت",
        f"""
        <div class="card">
            <form method="POST">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <label>روم السجلات</label>
                <select name="log_channel">{options}</select>
                <button class="btn">حفظ</button>
            </form>
        </div>
        """
    )

    return render_page("السجلات", body)


async def send_log(guild, title, description, color=0xD5B46A):
    channel_id = get_setting(guild.id, "log_channel")

    if not channel_id:
        return

    channel = guild.get_channel(safe_int(channel_id))

    if not channel:
        return

    embed = discord.Embed(
        title=title,
        description=description[:4000],
        color=color,
        timestamp=discord.utils.utcnow()
    )

    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        pass


# =========================================================
# AUTOROLE
# =========================================================

@app.route("/autorole", methods=["GET", "POST"])
@login_required
@guild_access_required
def autorole_page():
    gid = current_guild_id()
    guild = get_selected_guild()

    selected = safe_int(
        get_setting(gid, "autorole_id", 0)
    )

    if request.method == "POST":
        check_csrf()

        role_id = safe_int(request.form.get("role_id"))

        if role_id and guild and guild.get_role(role_id):
            set_setting(gid, "autorole_id", role_id)
            flash("تم حفظ الرتبة التلقائية", "success")
        else:
            set_setting(gid, "autorole_id", 0)
            flash("تم إيقاف الرتبة التلقائية", "success")

        return redirect(url_for("autorole_page"))

    options = role_choices(guild, selected)

    body = page_content(
        "الرتب التلقائية",
        "إعطاء رتبة للعضو عند دخوله السيرفر",
        f"""
        <div class="card">
            <form method="POST">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <label>الرتبة</label>
                <select name="role_id">{options}</select>
                <button class="btn">حفظ</button>
            </form>
        </div>
        """
    )

    return render_page("الرتب التلقائية", body)


# =========================================================
# WELCOME / LEAVE
# =========================================================

@app.route("/welcome", methods=["GET", "POST"])
@login_required
@guild_access_required
def welcome_page():
    gid = current_guild_id()
    guild = get_selected_guild()

    settings = {
        "welcome_enabled": get_setting(gid, "welcome_enabled", False),
        "welcome_channel": get_setting(gid, "welcome_channel", 0),
        "welcome_text": get_setting(
            gid,
            "welcome_text",
            "حياك الله {user} في سيرفر {server}"
        ),
        "welcome_image": get_setting(gid, "welcome_image", ""),
        "leave_enabled": get_setting(gid, "leave_enabled", False),
        "leave_channel": get_setting(gid, "leave_channel", 0),
        "leave_text": get_setting(
            gid,
            "leave_text",
            "غادر {user} السيرفر"
        )
    }

    if request.method == "POST":
        check_csrf()

        set_setting(
            gid,
            "welcome_enabled",
            request.form.get("welcome_enabled") == "on"
        )

        set_setting(
            gid,
            "welcome_channel",
            safe_int(request.form.get("welcome_channel"))
        )

        set_setting(
            gid,
            "welcome_text",
            request.form.get("welcome_text", "")[:1800]
        )

        set_setting(
            gid,
            "leave_enabled",
            request.form.get("leave_enabled") == "on"
        )

        set_setting(
            gid,
            "leave_channel",
            safe_int(request.form.get("leave_channel"))
        )

        set_setting(
            gid,
            "leave_text",
            request.form.get("leave_text", "")[:1800]
        )

        image = request.files.get("welcome_image")

        if image and image.filename:
            try:
                image_url = save_upload(image)
                set_setting(gid, "welcome_image", image_url)
            except Exception as error:
                flash(str(error), "error")

        flash("تم حفظ إعدادات الترحيب", "success")
        return redirect(url_for("welcome_page"))

    welcome_channel_options = channel_choices(
        guild,
        safe_int(settings["welcome_channel"])
    )

    leave_channel_options = channel_choices(
        guild,
        safe_int(settings["leave_channel"])
    )

    def checked(key):
        return "checked" if settings[key] else ""

    body = page_content(
        "الترحيب والمغادرة",
        "خصص رسالة دخول وخروج الأعضاء",
        f"""
        <div class="card">
        <form method="POST" enctype="multipart/form-data">
            <input type="hidden" name="csrf" value="{csrf_token()}">

            <h3>رسالة الترحيب</h3>

            <label>
                <input type="checkbox" name="welcome_enabled"
                style="width:auto" {checked("welcome_enabled")}>
                تفعيل الترحيب
            </label>

            <label>روم الترحيب</label>
            <select name="welcome_channel">
                {welcome_channel_options}
            </select>

            <label>نص الترحيب</label>
            <textarea name="welcome_text">{html.escape(str(settings["welcome_text"]))}</textarea>

            <p class="muted">
                المتغيرات:
                {{user}} اسم العضو،
                {{server}} اسم السيرفر،
                {{mention}} منشن العضو
            </p>

            <label>صورة الترحيب</label>
            <input type="file" name="welcome_image" accept="image/*">

            <hr style="border-color:#29374d;margin:25px 0">

            <h3>رسالة المغادرة</h3>

            <label>
                <input type="checkbox" name="leave_enabled"
                style="width:auto" {checked("leave_enabled")}>
                تفعيل المغادرة
            </label>

            <label>روم المغادرة</label>
            <select name="leave_channel">
                {leave_channel_options}
            </select>

            <label>نص المغادرة</label>
            <textarea name="leave_text">{html.escape(str(settings["leave_text"]))}</textarea>

            <button class="btn">حفظ الإعدادات</button>
        </form>
        </div>
        """
    )

    return render_page("الترحيب", body)


# =========================================================
# VERIFICATION
# =========================================================

class VerifyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="تحقق من نفسك",
        style=discord.ButtonStyle.success,
        custom_id="l7_verify_member"
    )
    async def verify(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        if not interaction.guild:
            return

        role_id = get_setting(
            interaction.guild.id,
            "verify_role",
            0
        )

        role = interaction.guild.get_role(
            safe_int(role_id)
        )

        if not role:
            await interaction.response.send_message(
                "لم يتم إعداد رتبة التحقق",
                ephemeral=True
            )
            return

        try:
            await interaction.user.add_roles(
                role,
                reason="L7 verification"
            )

            await interaction.response.send_message(
                "تم التحقق بنجاح",
                ephemeral=True
            )

        except discord.Forbidden:
            await interaction.response.send_message(
                "البوت لا يملك صلاحية إعطاء هذه الرتبة",
                ephemeral=True
            )


@app.route("/verification", methods=["GET", "POST"])
@login_required
@guild_access_required
def verification_page():
    gid = current_guild_id()
    guild = get_selected_guild()

    if request.method == "POST":
        check_csrf()

        role_id = safe_int(
            request.form.get("verify_role")
        )

        if not guild or not guild.get_role(role_id):
            flash("اختر رتبة صحيحة", "error")
            return redirect(url_for("verification_page"))

        set_setting(gid, "verify_role", role_id)

        flash("تم حفظ إعدادات التحقق", "success")
        return redirect(url_for("verification_page"))

    selected = safe_int(
        get_setting(gid, "verify_role", 0)
    )

    body = page_content(
        "التحقق",
        "إعداد رتبة التحقق",
        f"""
        <div class="card">
            <form method="POST">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <label>رتبة التحقق</label>
                <select name="verify_role">
                    {role_choices(guild, selected)}
                </select>
                <button class="btn">حفظ</button>
            </form>
        </div>
        <div class="card" style="margin-top:15px">
            <h3>رسالة التحقق</h3>
            <p class="muted">يمكن إرسال لوحة التحقق من خلال أمر البوت.</p>
            <code>/verify-panel</code>
        </div>
        """
    )

    return render_page("التحقق", body)


# =========================================================
# LOCKDOWN
# =========================================================

@app.route("/lockdown", methods=["GET", "POST"])
@login_required
@guild_access_required
def lockdown_page():
    gid = current_guild_id()

    if request.method == "POST":
        check_csrf()

        action = request.form.get("action")

        try:
            if action == "lock":
                run_discord(lock_guild(gid))
                flash("تم تنفيذ القفل", "success")

            elif action == "unlock":
                run_discord(unlock_guild(gid))
                flash("تم تنفيذ فتح القفل", "success")

        except Exception as error:
            flash("تعذر تنفيذ العملية: " + str(error), "error")

        return redirect(url_for("lockdown_page"))

    body = page_content(
        "القفل العام",
        "قفل أو فتح إرسال الرسائل في رومات السيرفر",
        f"""
        <div class="card">
            <form method="POST">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <button class="btn danger full" name="action" value="lock">
                    🔒 قفل الرومات
                </button>
                <button class="btn success full" name="action" value="unlock">
                    🔓 فتح الرومات
                </button>
            </form>
            <p class="muted">
                يحفظ النظام صلاحيات الإرسال السابقة ويستعيدها عند الفتح.
            </p>
        </div>
        """
    )

    return render_page("القفل العام", body)


async def lock_guild(guild_id):
    guild = bot.get_guild(guild_id)

    if not guild:
        raise RuntimeError("السيرفر غير متاح")

    saved = {}

    for channel in guild.text_channels:
        overwrite = channel.overwrites_for(guild.default_role)

        saved[str(channel.id)] = {
            "send_messages": overwrite.send_messages
        }

        overwrite.send_messages = False

        try:
            await channel.set_permissions(
                guild.default_role,
                overwrite=overwrite,
                reason="L7 lockdown"
            )
        except discord.HTTPException:
            continue

    set_setting(guild_id, "lockdown_saved", saved)


async def unlock_guild(guild_id):
    guild = bot.get_guild(guild_id)

    if not guild:
        raise RuntimeError("السيرفر غير متاح")

    saved = get_setting(guild_id, "lockdown_saved", {})

    for channel in guild.text_channels:
        old = saved.get(str(channel.id))

        if old is None:
            continue

        overwrite = channel.overwrites_for(guild.default_role)

        overwrite.send_messages = old.get("send_messages")

        try:
            await channel.set_permissions(
                guild.default_role,
                overwrite=overwrite,
                reason="L7 lockdown release"
            )
        except discord.HTTPException:
            continue

    set_setting(guild_id, "lockdown_saved", {})


# =========================================================
# AUTO REPLIES
# =========================================================

@app.route("/autoreplies", methods=["GET", "POST"])
@login_required
@guild_access_required
def autoreplies_page():
    gid = current_guild_id()

    replies = get_setting(gid, "auto_replies", {})

    if request.method == "POST":
        check_csrf()

        trigger = request.form.get("trigger", "").strip()
        response = request.form.get("response", "").strip()

        if not trigger or not response:
            flash("اكتب الكلمة والرد", "error")
        elif len(trigger) > 100 or len(response) > 1800:
            flash("النص أطول من الحد المسموح", "error")
        else:
            replies[trigger.lower()] = response
            set_setting(gid, "auto_replies", replies)
            flash("تمت إضافة الرد التلقائي", "success")

        return redirect(url_for("autoreplies_page"))

    if request.form.get("delete"):
        pass

    items = ""

    for trigger, response in replies.items():
        items += f"""
        <div class="item">
            <b>{html.escape(trigger)}</b>
            <p>{html.escape(response)}</p>
            <form method="POST" action="/autoreplies/delete">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <input type="hidden" name="trigger" value="{html.escape(trigger, quote=True)}">
                <button class="btn danger">حذف</button>
            </form>
        </div>
        """

    body = page_content(
        "الردود التلقائية",
        "أضف كلمة أو عبارة واجعل البوت يرد عليها",
        f"""
        <div class="card">
            <form method="POST">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <label>الكلمة أو العبارة</label>
                <input name="trigger" required>
                <label>الرد</label>
                <textarea name="response" required></textarea>
                <button class="btn">إضافة رد</button>
            </form>
        </div>
        <div class="card" style="margin-top:15px">
            <h3>الردود الحالية</h3>
            {items or '<p class="muted">لا توجد ردود محفوظة</p>'}
        </div>
        """
    )

    return render_page("الردود التلقائية", body)


@app.route("/autoreplies/delete", methods=["POST"])
@login_required
@guild_access_required
def delete_autoreply():
    check_csrf()

    gid = current_guild_id()
    trigger = request.form.get("trigger", "").lower()

    replies = get_setting(gid, "auto_replies", {})
    replies.pop(trigger, None)

    set_setting(gid, "auto_replies", replies)

    flash("تم حذف الرد", "success")
    return redirect(url_for("autoreplies_page"))


# =========================================================
# EMBED BUILDER
# =========================================================

def get_embeds(guild_id):
    with db() as con:
        return con.execute(
            "SELECT * FROM embeds WHERE guild_id=? ORDER BY id DESC",
            (str(guild_id),)
        ).fetchall()


@app.route("/embeds")
@login_required
@guild_access_required
def embeds_page():
    gid = current_guild_id()
    embeds = get_embeds(gid)

    items = ""

    for item in embeds:
        name = html.escape(item["name"])

        items += f"""
        <div class="item">
            <h3>{name}</h3>
            <div class="row">
                <a class="btn" href="/embeds/edit/{item['id']}">تعديل</a>
                <a class="btn secondary" href="/embeds/duplicate/{item['id']}">نسخ</a>
                <a class="btn success" href="/embeds/send/{item['id']}">إرسال</a>
                <form method="POST" action="/embeds/delete/{item['id']}">
                    <input type="hidden" name="csrf" value="{csrf_token()}">
                    <button class="btn danger">حذف</button>
                </form>
            </div>
        </div>
        """

    body = page_content(
        "منشئ الإيمبدات",
        "أنشئ إيمبدات متعددة واحفظها وأرسلها للسيرفر",
        f"""
        <a class="btn" href="/embeds/new">+ إنشاء إيمبد جديد</a>
        <div class="card" style="margin-top:15px">
            {items or '<p class="muted">لم تنشئ أي إيمبد حتى الآن</p>'}
        </div>
        """
    )

    return render_page("الإيمبدات", body)


@app.route("/embeds/new", methods=["GET", "POST"])
@login_required
@guild_access_required
def embed_new():
    return embed_form()


@app.route("/embeds/edit/<int:embed_id>", methods=["GET", "POST"])
@login_required
@guild_access_required
def embed_edit(embed_id):
    gid = current_guild_id()

    with db() as con:
        item = con.execute(
            "SELECT * FROM embeds WHERE id=? AND guild_id=?",
            (embed_id, str(gid))
        ).fetchone()

    if not item:
        abort(404)

    return embed_form(item)


def embed_form(item=None):
    gid = current_guild_id()
    guild = get_selected_guild()

    data = {}

    if item:
        try:
            data = json.loads(item["data"])
        except Exception:
            data = {}

    defaults = {
        "name": "إيمبد جديد",
        "title": "",
        "description": "",
        "color": "#d5b46a",
        "footer": "",
        "author": "",
        "thumbnail": "",
        "image": "",
        "button_label": "",
        "button_url": "",
        "fields": ""
    }

    for key, value in defaults.items():
        data.setdefault(key, value)

    if request.method == "POST":
        check_csrf()

        name = request.form.get("name", "").strip()
        if not name:
            name = "إيمبد بدون اسم"

        data = {
            "name": name[:80],
            "title": request.form.get("title", "")[:256],
            "description": request.form.get("description", "")[:4000],
            "color": request.form.get("color", "#d5b46a"),
            "footer": request.form.get("footer", "")[:2048],
            "author": request.form.get("author", "")[:256],
            "thumbnail": request.form.get("thumbnail", "")[:500],
            "image": request.form.get("image", "")[:500],
            "button_label": request.form.get("button_label", "")[:80],
            "button_url": request.form.get("button_url", "")[:500],
            "fields": request.form.get("fields", "")[:4000]
        }

        for field_name in ("image_file", "thumbnail_file"):
            uploaded = request.files.get(field_name)

            if uploaded and uploaded.filename:
                try:
                    image_url = save_upload(uploaded)

                    if field_name == "image_file":
                        data["image"] = image_url
                    else:
                        data["thumbnail"] = image_url

                except Exception as error:
                    flash(str(error), "error")
                    return redirect(request.url)

        if item:
            with db() as con:
                con.execute(
                    "UPDATE embeds SET name=?,data=? WHERE id=? AND guild_id=?",
                    (
                        data["name"],
                        json.dumps(data, ensure_ascii=False),
                        item["id"],
                        str(gid)
                    )
                )
        else:
            with db() as con:
                con.execute(
                    "INSERT INTO embeds(guild_id,name,data,created_at) VALUES(?,?,?,?)",
                    (
                        str(gid),
                        data["name"],
                        json.dumps(data, ensure_ascii=False),
                        int(time.time())
                    )
                )

        flash("تم حفظ الإيمبد", "success")
        return redirect(url_for("embeds_page"))

    def value(key):
        return html.escape(str(data.get(key, "")), quote=True)

    preview_description = html.escape(
        str(data.get("description", ""))
    )

    body = page_content(
        "محرر الإيمبد",
        "خصص محتوى الإيمبد وشكله",
        f"""
        <div class="grid">
        <div class="card">
        <form method="POST" enctype="multipart/form-data">
            <input type="hidden" name="csrf" value="{csrf_token()}">

            <label>اسم الإيمبد داخل اللوحة</label>
            <input name="name" value="{value('name')}" required>

            <label>العنوان</label>
            <input name="title" maxlength="256" value="{value('title')}">

            <label>الوصف</label>
            <textarea name="description">{html.escape(str(data.get("description","")))}</textarea>

            <label>لون الإيمبد</label>
            <input type="color" name="color" value="{value('color')}">

            <label>اسم الكاتب</label>
            <input name="author" value="{value('author')}">

            <label>الفوتر</label>
            <input name="footer" value="{value('footer')}">

            <label>الصورة الكبيرة - رابط</label>
            <input name="image" value="{value('image')}">

            <label>أو اختر صورة من جهازك</label>
            <input type="file" name="image_file" accept="image/*">

            <label>الصورة المصغرة - رابط</label>
            <input name="thumbnail" value="{value('thumbnail')}">

            <label>أو اختر صورة مصغرة من جهازك</label>
            <input type="file" name="thumbnail_file" accept="image/*">

            <label>الحقول - كل سطر عنوان|وصف</label>
            <textarea name="fields">{html.escape(str(data.get("fields","")))}</textarea>

            <label>نص الزر</label>
            <input name="button_label" value="{value('button_label')}">

            <label>رابط الزر</label>
            <input name="button_url" value="{value('button_url')}">

            <button class="btn full">حفظ الإيمبد</button>
        </form>
        </div>

        <div class="card">
            <h3>معاينة الإيمبد</h3>
            <div class="preview" id="preview">
                <b id="p-title">{html.escape(str(data.get("title","")))}</b>
                <p id="p-description">{preview_description}</p>
                <div class="muted" id="p-footer">
                    {html.escape(str(data.get("footer","")))}
                </div>
            </div>
            <p class="muted">
                المعاينة تقريبية. شكل Discord النهائي قد يختلف قليلا.
            </p>
        </div>
        </div>

        <script>
        const titleInput = document.querySelector('[name="title"]');
        const descInput = document.querySelector('[name="description"]');
        const footerInput = document.querySelector('[name="footer"]');

        titleInput.addEventListener("input", function() {{
            document.getElementById("p-title").textContent = this.value;
        }});

        descInput.addEventListener("input", function() {{
            document.getElementById("p-description").textContent = this.value;
        }});

        footerInput.addEventListener("input", function() {{
            document.getElementById("p-footer").textContent = this.value;
        }});
        </script>
        """
    )

    return render_page("محرر الإيمبد", body)


@app.route("/embeds/delete/<int:embed_id>", methods=["POST"])
@login_required
@guild_access_required
def embed_delete(embed_id):
    check_csrf()

    with db() as con:
        con.execute(
            "DELETE FROM embeds WHERE id=? AND guild_id=?",
            (embed_id, str(current_guild_id()))
        )

    flash("تم حذف الإيمبد", "success")
    return redirect(url_for("embeds_page"))


@app.route("/embeds/duplicate/<int:embed_id>")
@login_required
@guild_access_required
def embed_duplicate(embed_id):
    gid = current_guild_id()

    with db() as con:
        item = con.execute(
            "SELECT * FROM embeds WHERE id=? AND guild_id=?",
            (embed_id, str(gid))
        ).fetchone()

        if not item:
            abort(404)

        data = json.loads(item["data"])
        data["name"] = data.get("name", "Embed") + " - نسخة"

        con.execute(
            "INSERT INTO embeds(guild_id,name,data,created_at) VALUES(?,?,?,?)",
            (
                str(gid),
                data["name"],
                json.dumps(data, ensure_ascii=False),
                int(time.time())
            )
        )

    flash("تم نسخ الإيمبد", "success")
    return redirect(url_for("embeds_page"))


@app.route("/embeds/send/<int:embed_id>", methods=["GET", "POST"])
@login_required
@guild_access_required
def embed_send(embed_id):
    gid = current_guild_id()
    guild = get_selected_guild()

    with db() as con:
        item = con.execute(
            "SELECT * FROM embeds WHERE id=? AND guild_id=?",
            (embed_id, str(gid))
        ).fetchone()

    if not item:
        abort(404)

    if request.method == "POST":
        check_csrf()

        channel_id = safe_int(
            request.form.get("channel_id")
        )

        if not guild or not guild.get_channel(channel_id):
            flash("الروم غير صحيح", "error")
            return redirect(request.url)

        try:
            run_discord(
                send_saved_embed(gid, embed_id, channel_id)
            )

            flash("تم إرسال الإيمبد", "success")
            return redirect(url_for("embeds_page"))

        except Exception as error:
            flash("تعذر الإرسال: " + str(error), "error")

    body = page_content(
        "إرسال الإيمبد",
        "اختر الروم الذي تريد إرسال الإيمبد إليه",
        f"""
        <div class="card">
            <form method="POST">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <label>الروم</label>
                <select name="channel_id">
                    {channel_choices(guild)}
                </select>
                <button class="btn full">إرسال الإيمبد</button>
            </form>
        </div>
        """
    )

    return render_page("إرسال الإيمبد", body)


async def send_saved_embed(guild_id, embed_id, channel_id):
    guild = bot.get_guild(guild_id)

    if not guild:
        raise RuntimeError("السيرفر غير موجود")

    channel = guild.get_channel(channel_id)

    if not channel:
        raise RuntimeError("الروم غير موجود")

    with db() as con:
        item = con.execute(
            "SELECT data FROM embeds WHERE id=? AND guild_id=?",
            (embed_id, str(guild_id))
        ).fetchone()

    if not item:
        raise RuntimeError("الإيمبد غير موجود")

    data = json.loads(item["data"])

    try:
        color_value = int(
            str(data.get("color", "#d5b46a")).replace("#", ""),
            16
        )
    except Exception:
        color_value = 0xD5B46A

    embed = discord.Embed(
        title=data.get("title") or None,
        description=data.get("description") or None,
        color=color_value
    )

    if data.get("author"):
        embed.set_author(name=data["author"])

    if data.get("footer"):
        embed.set_footer(text=data["footer"])

    if data.get("image"):
        embed.set_image(url=data["image"])

    if data.get("thumbnail"):
        embed.set_thumbnail(url=data["thumbnail"])

    for line in data.get("fields", "").splitlines():
        if "|" not in line:
            continue

        name, value = line.split("|", 1)

        if name.strip() and value.strip():
            embed.add_field(
                name=name.strip()[:256],
                value=value.strip()[:1024],
                inline=False
            )

    view = None

    button_label = data.get("button_label")
    button_url = data.get("button_url")

    if button_label and button_url:
        if not button_url.startswith(("https://", "http://")):
            raise RuntimeError("رابط الزر غير صالح")

        view = discord.ui.View(timeout=None)
        view.add_item(
            discord.ui.Button(
                label=button_label[:80],
                url=button_url
            )
        )

    await channel.send(
        embed=embed,
        view=view
    )


# =========================================================
# TICKETS
# =========================================================

class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="فتح تذكرة",
        style=discord.ButtonStyle.primary,
        emoji="🎫",
        custom_id="l7_ticket_open"
    )
    async def open_ticket(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        guild = interaction.guild

        if not guild:
            return

        existing = None

        with db() as con:
            existing = con.execute(
                "SELECT * FROM tickets WHERE guild_id=? "
                "AND user_id=? AND status='open'",
                (str(guild.id), str(interaction.user.id))
            ).fetchone()

        if existing:
            channel = guild.get_channel(
                safe_int(existing["channel_id"])
            )

            if channel:
                await interaction.response.send_message(
                    f"لديك تذكرة مفتوحة: {channel.mention}",
                    ephemeral=True
                )
                return

        category_id = get_setting(
            guild.id,
            "ticket_category",
            0
        )

        category = guild.get_channel(
            safe_int(category_id)
        ) if category_id else None

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=False
            ),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True
            )
        }

        try:
            channel = await guild.create_text_channel(
                name=f"ticket-{interaction.user.name}"[:90],
                category=category,
                overwrites=overwrites
            )

            with db() as con:
                con.execute(
                    "INSERT INTO tickets(guild_id,channel_id,user_id,status,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (
                        str(guild.id),
                        str(channel.id),
                        str(interaction.user.id),
                        "open",
                        int(time.time())
                    )
                )

            embed = discord.Embed(
                title="تذكرة دعم",
                description=(
                    f"أهلا {interaction.user.mention}\n"
                    "اكتب تفاصيل طلبك وسيتم الرد عليك."
                ),
                color=0xD5B46A
            )

            await channel.send(
                embed=embed,
                view=TicketCloseView()
            )

            await interaction.response.send_message(
                f"تم فتح تذكرتك: {channel.mention}",
                ephemeral=True
            )

        except discord.Forbidden:
            await interaction.response.send_message(
                "البوت لا يملك صلاحية إنشاء الرومات",
                ephemeral=True
            )


class TicketCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="إغلاق التذكرة",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="l7_ticket_close"
    )
    async def close_ticket(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        if not interaction.guild:
            return

        with db() as con:
            row = con.execute(
                "SELECT * FROM tickets WHERE channel_id=? AND status='open'",
                (str(interaction.channel_id),)
            ).fetchone()

        if not row:
            await interaction.response.send_message(
                "هذه التذكرة غير مسجلة",
                ephemeral=True
            )
            return

        member = interaction.user

        if (
            safe_int(row["user_id"]) != member.id
            and not member.guild_permissions.manage_channels
        ):
            await interaction.response.send_message(
                "لا يمكنك إغلاق هذه التذكرة",
                ephemeral=True
            )
            return

        with db() as con:
            con.execute(
                "UPDATE tickets SET status='closed' WHERE channel_id=?",
                (str(interaction.channel_id),)
            )

        await interaction.response.send_message(
            "سيتم إغلاق التذكرة",
            ephemeral=True
        )

        await interaction.channel.delete(
            reason="Ticket closed"
        )


@app.route("/tickets", methods=["GET", "POST"])
@login_required
@guild_access_required
def tickets_page():
    gid = current_guild_id()
    guild = get_selected_guild()

    if request.method == "POST":
        check_csrf()

        channel_id = safe_int(
            request.form.get("channel_id")
        )

        category_id = safe_int(
            request.form.get("category_id")
        )

        if not guild or not guild.get_channel(channel_id):
            flash("اختر روم صحيح", "error")
            return redirect(url_for("tickets_page"))

        category = guild.get_channel(category_id) if category_id else None

        if category_id and not isinstance(
            category,
            discord.CategoryChannel
        ):
            flash("التصنيف غير صحيح", "error")
            return redirect(url_for("tickets_page"))

        set_setting(gid, "ticket_category", category_id)

        try:
            run_discord(
                send_ticket_panel(gid, channel_id)
            )

            flash("تم إرسال لوحة التذاكر", "success")

        except Exception as error:
            flash("تعذر إرسال اللوحة: " + str(error), "error")

        return redirect(url_for("tickets_page"))

    body = page_content(
        "التذاكر",
        "أنشئ لوحة تذاكر داخل السيرفر",
        f"""
        <div class="card">
            <form method="POST">
                <input type="hidden" name="csrf" value="{csrf_token()}">
                <label>روم لوحة التذاكر</label>
                <select name="channel_id">
                    {channel_choices(guild)}
                </select>

                <label>رقم التصنيف (اختياري)</label>
                <input name="category_id" type="number"
                    placeholder="ID التصنيف">

                <button class="btn full">إرسال لوحة التذاكر</button>
            </form>
        </div>
        """
    )

    return render_page("التذاكر", body)


async def send_ticket_panel(guild_id, channel_id):
    guild = bot.get_guild(guild_id)

    if not guild:
        raise RuntimeError("السيرفر غير موجود")

    channel = guild.get_channel(channel_id)

    if not channel:
        raise RuntimeError("الروم غير موجود")

    embed = discord.Embed(
        title="الدعم الفني",
        description="اضغط الزر بالأسفل لفتح تذكرة جديدة.",
        color=0xD5B46A
    )

    message = await channel.send(
        embed=embed,
        view=TicketPanel()
    )

    with db() as con:
        con.execute(
            "INSERT OR REPLACE INTO ticket_panels(guild_id,channel_id,message_id) "
            "VALUES(?,?,?)",
            (
                str(guild_id),
                str(channel_id),
                str(message.id)
            )
        )


# =========================================================
# MEMBER EVENTS
# =========================================================

@bot.event
async def on_member_join(member):
    guild = member.guild
    gid = guild.id

    autorole_id = safe_int(
        get_setting(gid, "autorole_id", 0)
    )

    role = guild.get_role(autorole_id) if autorole_id else None

    if role:
        try:
            await member.add_roles(
                role,
                reason="L7 autorole"
            )
        except discord.HTTPException:
            pass

    if get_setting(gid, "welcome_enabled", False):
        channel_id = safe_int(
            get_setting(gid, "welcome_channel", 0)
        )

        channel = guild.get_channel(channel_id)

        if channel:
            text = get_setting(
                gid,
                "welcome_text",
                "حياك الله {user} في سيرفر {server}"
            )

            text = (
                str(text)
                .replace("{user}", member.display_name)
                .replace("{mention}", member.mention)
                .replace("{server}", guild.name)
            )

            image = get_setting(
                gid,
                "welcome_image",
                ""
            )

            embed = discord.Embed(
                description=text,
                color=0xD5B46A
            )

            if image:
                if image.startswith("http"):
                    embed.set_image(url=image)
                elif image.startswith("/uploads/"):
                    local_file = UPLOAD_DIR / image.split("/")[-1]

                    if local_file.exists():
                        try:
                            file = discord.File(
                                local_file,
                                filename=local_file.name
                            )
                            embed.set_image(
                                url="attachment://" + local_file.name
                            )
                            await channel.send(
                                embed=embed,
                                file=file
                            )
                            return
                        except Exception:
                            pass

            await channel.send(embed=embed)

    await send_log(
        guild,
        "عضو جديد",
        f"{member.mention} انضم إلى السيرفر",
        0x48B68B
    )


@bot.event
async def on_member_remove(member):
    gid = member.guild.id

    if get_setting(gid, "leave_enabled", False):
        channel_id = safe_int(
            get_setting(gid, "leave_channel", 0)
        )

        channel = member.guild.get_channel(channel_id)

        if channel:
            text = get_setting(
                gid,
                "leave_text",
                "غادر {user} السيرفر"
            )

            text = (
                str(text)
                .replace("{user}", member.display_name)
                .replace("{server}", member.guild.name)
                .replace("{mention}", member.mention)
            )

            await channel.send(text[:1800])

    await send_log(
        member.guild,
        "عضو غادر",
        f"{member} غادر السيرفر",
        0xE15E69
    )


# =========================================================
# MESSAGE SYSTEMS
# =========================================================

recent_messages = {}
recent_joins = {}


@bot.event
async def on_message(message):
    if message.author.bot or not message.guild:
        return

    gid = message.guild.id

    # Auto replies
    replies = get_setting(gid, "auto_replies", {})

    content_lower = message.content.lower()

    for trigger, response in replies.items():
        if trigger.lower() in content_lower:
            try:
                await message.reply(
                    str(response)[:1800],
                    mention_author=False
                )
            except discord.HTTPException:
                pass

            break

    # Blocked words
    blocked_words = get_setting(
        gid,
        "blocked_words",
        []
    )

    if any(
        word.lower() in content_lower
        for word in blocked_words
        if word
    ):
        try:
            await message.delete()
        except discord.HTTPException:
            pass

        return

    # Anti links
    if get_setting(gid, "anti_links", False):
        if re.search(
            r"https?://|discord\.gg/",
            message.content,
            re.IGNORECASE
        ):
            try:
                await message.delete()
                await message.channel.send(
                    f"{message.author.mention} الروابط غير مسموحة",
                    delete_after=5
                )
            except discord.HTTPException:
                pass

            return

    # Anti mass mentions
    if get_setting(gid, "anti_mass_mentions", False):
        if message.mention_everyone or len(message.mentions) >= 5:
            try:
                await message.delete()
            except discord.HTTPException:
                pass

            return

    # Anti spam
    if get_setting(gid, "anti_spam", False):
        key = (gid, message.author.id)
        now = time.time()

        previous = recent_messages.get(key, [])

        previous = [
            timestamp
            for timestamp in previous
            if now - timestamp < 7
        ]

        previous.append(now)
        recent_messages[key] = previous

        if len(previous) >= 6:
            try:
                await message.delete()
            except discord.HTTPException:
                pass

            recent_messages[key] = []

            try:
                await message.channel.send(
                    f"{message.author.mention} خفف الرسائل المتكررة",
                    delete_after=5
                )
            except discord.HTTPException:
                pass

            return

    await bot.process_commands(message)


@bot.event
async def on_message_delete(message):
    if not message.guild:
        return

    author = getattr(message, "author", None)

    author_text = (
        author.mention
        if author else "مستخدم غير معروف"
    )

    content = getattr(message, "content", "") or "محتوى غير متاح"

    await send_log(
        message.guild,
        "حذف رسالة",
        f"الكاتب: {author_text}\nالمحتوى: {content[:1500]}",
        0xE15E69
    )


@bot.event
async def on_message_edit(before, after):
    if not after.guild:
        return

    if before.content == after.content:
        return

    await send_log(
        after.guild,
        "تعديل رسالة",
        (
            f"العضو: {after.author.mention}\n"
            f"قبل: {before.content[:700]}\n"
            f"بعد: {after.content[:700]}"
        ),
        0xD5B46A
    )


# =========================================================
# ANTI RAID ALERTS
# =========================================================

@bot.event
async def on_member_join(member):
    gid = member.guild.id

    now = time.time()
    joins = recent_joins.get(gid, [])

    joins = [
        timestamp
        for timestamp in joins
        if now - timestamp < 20
    ]

    joins.append(now)
    recent_joins[gid] = joins

    if (
        get_setting(gid, "anti_raid", False)
        and len(joins) >= 8
    ):
        await send_log(
            member.guild,
            "تنبيه دخول جماعي",
            "تم رصد دخول عدد كبير من الأعضاء خلال فترة قصيرة.",
            0xE15E69
        )

        recent_joins[gid] = []

    # Continue with normal join actions
    autorole_id = safe_int(
        get_setting(gid, "autorole_id", 0)
    )

    role = member.guild.get_role(autorole_id) if autorole_id else None

    if role:
        try:
            await member.add_roles(role, reason="L7 autorole")
        except discord.HTTPException:
            pass

    if get_setting(gid, "welcome_enabled", False):
        channel_id = safe_int(
            get_setting(gid, "welcome_channel", 0)
        )

        channel = member.guild.get_channel(channel_id)

        if channel:
            text = get_setting(
                gid,
                "welcome_text",
                "حياك الله {user} في سيرفر {server}"
            )

            text = (
                str(text)
                .replace("{user}", member.display_name)
                .replace("{mention}", member.mention)
                .replace("{server}", member.guild.name)
            )

            image = get_setting(gid, "welcome_image", "")

            embed = discord.Embed(
                description=text,
                color=0xD5B46A
            )

            if image.startswith("http"):
                embed.set_image(url=image)

            await channel.send(embed=embed)

    await send_log(
        member.guild,
        "عضو جديد",
        f"{member.mention} انضم إلى السيرفر",
        0x48B68B
    )


# =========================================================
# CHANNEL / ROLE DELETE ALERTS
# =========================================================

@bot.event
async def on_guild_channel_delete(channel):
    if get_setting(
        channel.guild.id,
        "anti_nuke_alerts",
        False
    ):
        await send_log(
            channel.guild,
            "تنبيه حذف روم",
            f"تم حذف الروم: {channel.name}",
            0xE15E69
        )


@bot.event
async def on_guild_role_delete(role):
    if get_setting(
        role.guild.id,
        "anti_nuke_alerts",
        False
    ):
        await send_log(
            role.guild,
            "تنبيه حذف رتبة",
            f"تم حذف الرتبة: {role.name}",
            0xE15E69
        )


# =========================================================
# SLASH COMMANDS
# =========================================================

@bot.tree.command(
    name="warn",
    description="تحذير عضو"
)
@app_commands.describe(
    member="العضو",
    reason="السبب"
)
@app_commands.checks.has_permissions(moderate_members=True)
async def warn(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "بدون سبب"
):
    if member.bot:
        await interaction.response.send_message(
            "لا يمكن تحذير البوتات",
            ephemeral=True
        )
        return

    with db() as con:
        con.execute(
            "INSERT INTO warnings(guild_id,user_id,moderator_id,reason,created_at) "
            "VALUES(?,?,?,?,?)",
            (
                str(interaction.guild_id),
                str(member.id),
                str(interaction.user.id),
                reason[:500],
                int(time.time())
            )
        )

    await interaction.response.send_message(
        f"تم تحذير {member.mention}\nالسبب: {reason[:500]}"
    )

    await send_log(
        interaction.guild,
        "تحذير عضو",
        f"العضو: {member.mention}\nالمشرف: {interaction.user.mention}\nالسبب: {reason}"
    )


@bot.tree.command(
    name="clear",
    description="حذف عدد من الرسائل"
)
@app_commands.describe(amount="عدد الرسائل")
@app_commands.checks.has_permissions(manage_messages=True)
async def clear(
    interaction: discord.Interaction,
    amount: app_commands.Range[int, 1, 100]
):
    await interaction.response.defer(ephemeral=True)

    deleted = await interaction.channel.purge(
        limit=amount
    )

    await interaction.followup.send(
        f"تم حذف {len(deleted)} رسالة",
        ephemeral=True
    )


@bot.tree.command(
    name="kick",
    description="طرد عضو"
)
@app_commands.describe(
    member="العضو",
    reason="السبب"
)
@app_commands.checks.has_permissions(kick_members=True)
async def kick(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "بدون سبب"
):
    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "لا يمكنك طرد عضو رتبته أعلى أو مساوية لرتبتك",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message(
            "رتبة العضو أعلى من رتبة البوت",
            ephemeral=True
        )
        return

    await member.kick(reason=reason[:500])

    await interaction.response.send_message(
        f"تم طرد {member}"
    )


@bot.tree.command(
    name="ban",
    description="حظر عضو"
)
@app_commands.describe(
    member="العضو",
    reason="السبب"
)
@app_commands.checks.has_permissions(ban_members=True)
async def ban(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "بدون سبب"
):
    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "لا يمكنك حظر عضو رتبته أعلى أو مساوية لرتبتك",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message(
            "رتبة العضو أعلى من رتبة البوت",
            ephemeral=True
        )
        return

    await member.ban(reason=reason[:500])

    await interaction.response.send_message(
        f"تم حظر {member}"
    )


@bot.tree.command(
    name="timeout",
    description="إعطاء عضو مهلة"
)
@app_commands.describe(
    member="العضو",
    minutes="المدة بالدقائق",
    reason="السبب"
)
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout(
    interaction: discord.Interaction,
    member: discord.Member,
    minutes: app_commands.Range[int, 1, 40320],
    reason: str = "بدون سبب"
):
    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "لا يمكنك معاقبة عضو رتبته أعلى أو مساوية لرتبتك",
            ephemeral=True
        )
        return

    if member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message(
            "رتبة العضو أعلى من رتبة البوت",
            ephemeral=True
        )
        return

    duration = discord.utils.utcnow() + discord.timedelta(
        minutes=minutes
    )

    await member.timeout(
        duration,
        reason=reason[:500]
    )

    await interaction.response.send_message(
        f"تم إعطاء {member.mention} مهلة لمدة {minutes} دقيقة"
    )


@bot.tree.command(
    name="verify-panel",
    description="إرسال لوحة التحقق"
)
@app_commands.checks.has_permissions(manage_guild=True)
async def verify_panel(interaction: discord.Interaction):
    embed = discord.Embed(
        title="التحقق من العضوية",
        description="اضغط الزر بالأسفل للحصول على رتبة العضو.",
        color=0xD5B46A
    )

    await interaction.channel.send(
        embed=embed,
        view=VerifyView()
    )

    await interaction.response.send_message(
        "تم إرسال لوحة التحقق",
        ephemeral=True
    )


@bot.tree.command(
    name="ticket-panel",
    description="إرسال لوحة التذاكر"
)
@app_commands.checks.has_permissions(manage_guild=True)
async def ticket_panel_command(
    interaction: discord.Interaction
):
    embed = discord.Embed(
        title="الدعم الفني",
        description="اضغط الزر بالأسفل لفتح تذكرة.",
        color=0xD5B46A
    )

    await interaction.channel.send(
        embed=embed,
        view=TicketPanel()
    )

    await interaction.response.send_message(
        "تم إرسال لوحة التذاكر",
        ephemeral=True
    )


# =========================================================
# COMMAND ERROR HANDLING
# =========================================================

@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError
):
    if isinstance(
        error,
        app_commands.MissingPermissions
    ):
        message = "لا تملك الصلاحيات اللازمة لهذا الأمر"

    elif isinstance(
        error,
        app_commands.CommandOnCooldown
    ):
        message = "انتظر قليلا قبل استخدام الأمر مرة أخرى"

    elif isinstance(
        error,
        app_commands.CheckFailure
    ):
        message = "لا يمكنك استخدام هذا الأمر"

    else:
        print("Slash command error:", repr(error))
        message = "حدث خطأ أثناء تنفيذ الأمر"

    try:
        if interaction.response.is_done():
            await interaction.followup.send(
                message,
                ephemeral=True
            )
        else:
            await interaction.response.send_message(
                message,
                ephemeral=True
            )
    except discord.HTTPException:
        pass

# =========================================================
# INSTALL BOT
# =========================================================

@app.route("/install")
def install():
    if not CLIENT_ID:
        return "DISCORD_CLIENT_ID غير مضبوط", 500

    state = secrets.token_urlsafe(32)
    session["install_oauth_state"] = state

    params = {
        "client_id": CLIENT_ID,
        "scope": "bot applications.commands identify guilds",
        "response_type": "code",
        "redirect_uri": INSTALL_REDIRECT_URI,
        "permissions": "0",
        "integration_type": "0",
        "state": state
    }

    return redirect(OAUTH_URL + "?" + urlencode(params))


@app.route("/install-callback")
def install_callback():
    code = request.args.get("code")
    state = request.args.get("state")
    guild_id = request.args.get("guild_id")
    issuer = request.args.get("iss")

    expected_state = session.pop("install_oauth_state", None)

    if not expected_state or not hmac.compare_digest(
        expected_state, state or ""
    ):
        abort(400, "Invalid OAuth state")

    if issuer and issuer != "https://discord.com":
        abort(400, "Invalid OAuth issuer")

    if not code:
        flash("لم يكتمل تثبيت البوت")
        return redirect(url_for("home"))

    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": INSTALL_REDIRECT_URI
            },
            headers={
                "Content-Type": "application/x-www-form-urlencoded"
            },
            timeout=15
        )

        if response.status_code != 200:
            flash("فشل تأكيد تثبيت البوت")
            return redirect(url_for("home"))

        data = response.json()
        session["access_token"] = data["access_token"]
        session["refresh_token"] = data.get("refresh_token")

        user_response = discord_get("/users/@me")

        if user_response.status_code != 200:
            flash("تعذر قراءة حساب Discord")
            return redirect(url_for("home"))

        session["user"] = user_response.json()
        session.permanent = True

        if guild_id and guild_id.isdigit():
            return redirect(f"/select-guild/{guild_id}")

        return redirect(url_for("home"))

    except Exception:
        flash("حدث خطأ أثناء استقبال نتيجة التثبيت")
        return redirect(url_for("home"))

# =========================================================
# UPLOAD ROUTE
# =========================================================

@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    from flask import send_from_directory

    safe_name = secure_filename(filename)

    if safe_name != filename:
        abort(404)

    return send_from_directory(
        UPLOAD_DIR,
        safe_name
    )


# =========================================================
# HEALTH CHECK
# =========================================================

@app.route("/health")
def health():
    return {
        "app": "L7",
        "status": "online",
        "discord": bot_ready.is_set()
    }


# =========================================================
# START FLASK
# =========================================================

if __name__ == "__main__":
    print("Starting L7 dashboard...")

    app.run(
        host="0.0.0.0",
        port=PORT,
        debug=False,
        threaded=True
    )
