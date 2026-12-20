
import os
import json
import time
import hmac
import html
import asyncio
import secrets
import sqlite3
import threading
from urllib.parse import urlencode

import requests
import discord
from discord.ext import commands
from flask import Flask, redirect, request, session, abort, url_for, flash, render_template_string
from jinja2 import DictLoader

# ================= CONFIG =================

TOKEN = os.getenv("DISCORD_TOKEN")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET")
DASHBOARD_SECRET = os.getenv("DASHBOARD_SECRET")

REDIRECT_URI = os.getenv(
    "REDIRECT_URI",
    "https://app-4b63e7c8.fadehost.app/callback"
)
PORT = int(os.getenv("PORT", "8080"))
DB_PATH = os.getenv("L7_DATABASE_PATH", "l7_data.sqlite3")

ALLOWED_GUILDS = {
    "1508918477379862640",
    "1529233096308953311",
    "1579572179824021535",
    "1584193235918786711",
}

if not all([TOKEN, CLIENT_ID, CLIENT_SECRET, DASHBOARD_SECRET]):
    raise RuntimeError("Missing environment variables")

# ================= DATABASE =================

def db():
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def default_settings():
    return {
        "auto_replies": [],
        "welcome_channel": "",
        "welcome_message": "ياهلا {user} نورت السيرفر!",
        "leave_channel": "",
        "leave_message": "{user} غادر السيرفر.",
        "autorole": "",
        "log_channel": "",
        "prefix": "!",
        "tickets_channel": "",
        "support_role": "",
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
        defaults.update(json.loads(row["data"]))
    except Exception:
        pass

    return defaults


def save_settings(guild_id, settings):
    with db() as con:
        con.execute("""
        INSERT INTO settings(guild_id,data)
        VALUES(?,?)
        ON CONFLICT(guild_id)
        DO UPDATE SET data=excluded.data
        """, (
            str(guild_id),
            json.dumps(settings, ensure_ascii=False)
        ))


# ================= DISCORD BOT =================

intents = discord.Intents.default()
intents.members = True
intents.message_content = True

bot = commands.Bot(
    command_prefix="!",
    intents=intents,
    help_command=None
)

bot_ready = threading.Event()


async def send_log(guild, message):
    if not guild:
        return

    settings = get_settings(guild.id)
    channel_id = settings.get("log_channel")

    if not channel_id:
        return

    try:
        channel = guild.get_channel(int(channel_id))
        if channel:
            await channel.send(message[:1900])
    except (ValueError, discord.HTTPException):
        pass


def schedule_bot_task(coro):
    if not bot.loop or not bot.loop.is_running():
        coro.close()
        return False

    asyncio.run_coroutine_threadsafe(coro, bot.loop)
    return True


# ================= TICKETS =================

class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="فتح تذكرة",
        emoji="🎫",
        style=discord.ButtonStyle.primary,
        custom_id="l7:open_ticket"
    )
    async def open_ticket(self, interaction, button):
        guild = interaction.guild

        if not guild:
            return await interaction.response.send_message(
                "هذا الزر يعمل داخل السيرفر فقط.",
                ephemeral=True
            )

        if str(guild.id) not in ALLOWED_GUILDS:
            return await interaction.response.send_message(
                "هذا السيرفر غير مفعل.",
                ephemeral=True
            )

        existing = discord.utils.get(
            guild.text_channels,
            name=f"ticket-{interaction.user.id}"
        )

        if existing:
            return await interaction.response.send_message(
                f"لديك تذكرة مفتوحة: {existing.mention}",
                ephemeral=True
            )

        settings = get_settings(guild.id)
        role_id = settings.get("support_role")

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

        support_role = None

        if role_id:
            try:
                support_role = guild.get_role(int(role_id))
            except ValueError:
                pass

        if support_role:
            overwrites[support_role] = discord.PermissionOverwrite(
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

            await channel.send(
                f"{interaction.user.mention} أهلاً بك في الدعم الفني.",
                view=TicketCloseView()
            )

            await interaction.response.send_message(
                f"تم فتح تذكرتك: {channel.mention}",
                ephemeral=True
            )

            await send_log(
                guild,
                f"🎫 تم فتح تذكرة بواسطة {interaction.user.mention}"
            )

        except discord.Forbidden:
            await interaction.response.send_message(
                "البوت لا يملك صلاحية إنشاء الرومات.",
                ephemeral=True
            )


class TicketCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="إغلاق التذكرة",
        emoji="🔒",
        style=discord.ButtonStyle.danger,
        custom_id="l7:close_ticket"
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
        support_id = settings.get("support_role")

        is_support = False

        if support_id:
            try:
                role = guild.get_role(int(support_id))
                if role and role in interaction.user.roles:
                    is_support = True
            except ValueError:
                pass

        is_owner = channel.name == f"ticket-{interaction.user.id}"

        if not (
            is_owner
            or is_support
            or interaction.user.guild_permissions.manage_channels
        ):
            return await interaction.response.send_message(
                "ليس لديك صلاحية إغلاق هذه التذكرة.",
                ephemeral=True
            )

        await interaction.response.send_message(
            "سيتم إغلاق التذكرة."
        )

        await send_log(
            guild,
            f"🔒 تم إغلاق تذكرة بواسطة {interaction.user.mention}"
        )

        await channel.delete(reason="L7 ticket closed")


# ================= FLASK =================

app = Flask(__name__)
app.secret_key = DASHBOARD_SECRET

app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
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
*{box-sizing:border-box}
body{
margin:0;background:var(--bg);color:#fff;
font-family:Arial,sans-serif
}
a{color:inherit;text-decoration:none}
.top{
height:72px;border-bottom:1px solid var(--line);
display:flex;align-items:center;justify-content:space-between;
padding:0 5%;background:#0b1222
}
.logo{font-size:29px;font-weight:900;color:var(--gold)}
.wrap{max-width:1120px;margin:35px auto;padding:0 18px}
.muted,.small{color:var(--muted)}
.panel{
background:var(--panel);border:1px solid var(--line);
border-radius:16px;padding:22px;margin:14px 0
}
.grid{
display:grid;grid-template-columns:
repeat(auto-fit,minmax(220px,1fr));gap:14px
}
.card{
background:#0d1628;border:1px solid var(--line);
padding:18px;border-radius:14px;min-height:100px
}
.btn{
display:inline-block;background:#5865f2;color:white;
border:0;border-radius:9px;padding:12px 18px;
cursor:pointer;font-size:15px
}
.btn.gold{background:var(--gold);color:#111}
.btn.gray{background:#28344d}
input,textarea,select{
width:100%;padding:12px;border:1px solid var(--line);
border-radius:9px;background:#080f1e;color:#fff;
margin:7px 0 14px
}
textarea{min-height:110px;resize:vertical}
label{color:#dce3ef;font-size:14px}
.server{display:flex;align-items:center;gap:14px}
.server img{width:52px;height:52px;border-radius:14px}
.layout{display:grid;grid-template-columns:230px 1fr;gap:18px}
.side{
background:var(--panel);border:1px solid var(--line);
border-radius:16px;padding:12px;height:max-content;
position:sticky;top:15px
}
.side a{
display:block;padding:12px;border-radius:9px;color:#dce3ef
}
.side a:hover,.side a.active{
background:#202d46;color:var(--gold)
}
h1,h2{color:var(--gold)}
.alert{
background:#24334c;padding:12px;border-radius:9px;margin:12px 0
}
@media(max-width:720px){
.layout{grid-template-columns:1fr}
.side{position:static;display:grid;grid-template-columns:1fr 1fr}
.top{padding:0 18px}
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
<span>{{user.username}}</span>
<a class="btn gray" href="/logout">خروج</a>
{% endif %}
</div>
</header>
<div class="wrap">
{% with messages=get_flashed_messages() %}
{% for m in messages %}
<div class="alert">{{m}}</div>
{% endfor %}
{% endwith %}
{% block body %}{% endblock %}
</div>
</body>
</html>
"""

app.jinja_loader = DictLoader({"base.html": BASE})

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
<div><b>{{g.name}}</b><div class="small">فتح لوحة التحكم</div></div>
</a>
{% else %}
<p>لا توجد سيرفرات مسموح بها.</p>
{% endfor %}
</div>
</div>
{% endif %}
{% endblock %}
"""

GUILD = """
{% extends "base.html" %}
{% block body %}
<h1>{{guild.name}}</h1>
<p class="muted">إعدادات هذا السيرفر مستقلة.</p>
<div class="layout">
<nav class="side">
<a href="/guild/{{gid}}">الرئيسية</a>
<a href="/guild/{{gid}}/autoreplies">الردود التلقائية</a>
<a href="/guild/{{gid}}/welcome">الترحيب والرتب</a>
<a href="/guild/{{gid}}/embed">صانع الإمبيد</a>
<a href="/guild/{{gid}}/tickets">التذاكر</a>
<a href="/guild/{{gid}}/moderation">الإشراف</a>
<a href="/guild/{{gid}}/logs">السجلات</a>
<a href="/">السيرفرات</a>
</nav>
<section>
<div class="grid">
<div class="card"><h2>الردود التلقائية</h2><a class="btn" href="/guild/{{gid}}/autoreplies">إدارة</a></div>
<div class="card"><h2>الترحيب والرتب</h2><a class="btn" href="/guild/{{gid}}/welcome">إعداد</a></div>
<div class="card"><h2>صانع الإمبيد</h2><a class="btn" href="/guild/{{gid}}/embed">فتح</a></div>
<div class="card"><h2>التذاكر</h2><a class="btn" href="/guild/{{gid}}/tickets">إعداد</a></div>
<div class="card"><h2>الإشراف</h2><a class="btn" href="/guild/{{gid}}/moderation">عرض</a></div>
<div class="card"><h2>السجلات</h2><a class="btn" href="/guild/{{gid}}/logs">إعداد</a></div>
</div>
</section>
</div>
{% endblock %}
"""

FORM_PAGE = """
{% extends "base.html" %}
{% block body %}
<h1>{{title}}</h1>
<p class="muted">{{guild.name}}</p>
<div class="layout">
<nav class="side">
<a href="/guild/{{gid}}">الرئيسية</a>
<a href="/guild/{{gid}}/autoreplies">الردود التلقائية</a>
<a href="/guild/{{gid}}/welcome">الترحيب والرتب</a>
<a href="/guild/{{gid}}/embed">صانع الإمبيد</a>
<a href="/guild/{{gid}}/tickets">التذاكر</a>
<a href="/guild/{{gid}}/moderation">الإشراف</a>
<a href="/guild/{{gid}}/logs">السجلات</a>
<a href="/">السيرفرات</a>
</nav>
<section class="panel">
{{content|safe}}
</section>
</div>
{% endblock %}
"""


def render_page(template, **kwargs):
    return render_template_string(
        template,
        user=session.get("user"),
        **kwargs
    )


# ================= DISCORD DATA HELPERS =================

def get_bot_guild(guild_id):
    if not bot_ready.is_set():
        return None

    return bot.get_guild(int(guild_id))


def channel_options(guild, selected=""):
    if not guild:
        return '<option value="">البوت غير متصل</option>'

    channels = sorted(
        guild.text_channels,
        key=lambda c: c.position
    )

    result = '<option value="">اختر القناة</option>'

    for channel in channels:
        value = str(channel.id)
        chosen = "selected" if value == str(selected) else ""
        name = html.escape(channel.name)
        result += (
            f'<option value="{value}" {chosen}>'
            f'#{name}</option>'
        )

    return result


def role_options(guild, selected=""):
    if not guild:
        return '<option value="">البوت غير متصل</option>'

    roles = sorted(
        [r for r in guild.roles if not r.is_default()],
        key=lambda r: r.position,
        reverse=True
    )

    result = '<option value="">بدون رتبة</option>'

    for role in roles:
        value = str(role.id)
        chosen = "selected" if value == str(selected) else ""
        name = html.escape(role.name)
        result += (
            f'<option value="{value}" {chosen}>'
            f'{name}</option>'
        )

    return result


def valid_channel(guild, value):
    try:
        channel = guild.get_channel(int(value))
        return channel if isinstance(channel, discord.TextChannel) else None
    except (ValueError, TypeError):
        return None


def valid_role(guild, value):
    try:
        return guild.get_role(int(value)) if value else None
    except (ValueError, TypeError):
        return None


# ================= OAUTH =================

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

    row = dict(row)

    if row["expires_at"] < int(time.time()) + 60:
        refresh = row.get("refresh_token")

        if not refresh:
            return None

        try:
            response = requests.post(
                "https://discord.com/api/v10/oauth2/token",
                data={
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh
                },
                timeout=15
            )
            response.raise_for_status()
            data = response.json()

            row["access_token"] = data["access_token"]
            row["refresh_token"] = data.get("refresh_token", refresh)
            row["expires_at"] = int(time.time()) + int(
                data.get("expires_in", 604800)
            )

            with db() as con:
                con.execute("""
                UPDATE oauth_sessions
                SET access_token=?, refresh_token=?, expires_at=?
                WHERE sid=?
                """, (
                    row["access_token"],
                    row["refresh_token"],
                    row["expires_at"],
                    sid
                ))

        except requests.RequestException:
            app.logger.exception("OAuth refresh failed")
            return None

    return row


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

    guild_data = next(
        (g for g in allowed_guilds() if str(g["id"]) == guild_id),
        None
    )

    if not guild_data:
        abort(403)

    auth = current_oauth()

    if not auth:
        session.clear()
        return None, redirect("/login")

    try:
        response = requests.get(
            "https://discord.com/api/v10/users/@me/guilds",
            headers={
                "Authorization": "Bearer " + auth["access_token"]
            },
            timeout=15
        )
        response.raise_for_status()

        fresh = next(
            (x for x in response.json() if str(x["id"]) == guild_id),
            None
        )

        perms = int(fresh.get("permissions", "0")) if fresh else 0

        if not fresh or not (
            fresh.get("owner") or perms & (0x8 | 0x20)
        ):
            abort(403)

    except requests.RequestException:
        abort(502)

    return guild_data, None


# ================= ROUTES =================

@app.route("/")
def home():
    return render_page(HOME, guilds=allowed_guilds())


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
        "https://discord.com/oauth2/authorize?" + urlencode(params)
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
        "https://discord.com/oauth2/authorize?" + urlencode(params)
    )


@app.route("/callback")
def callback():
    if request.args.get("error"):
        return "تم إلغاء العملية. <a href='/'>العودة</a>", 400

    code = request.args.get("code")
    state = request.args.get("state")
    saved = session.pop("oauth_state", None)

    if not code or not state or not saved:
        return "طلب غير صالح. حاول مرة أخرى.", 400

    if not hmac.compare_digest(saved, state):
        return "حالة تسجيل الدخول غير صحيحة.", 400

    try:
        response = requests.post(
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
        response.raise_for_status()
        token_data = response.json()

        headers = {
            "Authorization": "Bearer " + token_data["access_token"]
        }

        user_response = requests.get(
            "https://discord.com/api/v10/users/@me",
            headers=headers,
            timeout=15
        )
        user_response.raise_for_status()

        guild_response = requests.get(
            "https://discord.com/api/v10/users/@me/guilds",
            headers=headers,
            timeout=15
        )
        guild_response.raise_for_status()

        user = user_response.json()
        guilds = []

        for item in guild_response.json():
            permissions = int(item.get("permissions", "0"))

            if item.get("owner") or permissions & (0x8 | 0x20):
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
                    token_data["access_token"],
                    token_data.get("refresh_token"),
                    int(time.time()) + int(
                        token_data.get("expires_in", 604800)
                    ),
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
        return "تعذر الاتصال بديسكورد.", 502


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


# ================= AUTO REPLIES =================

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
            flash("تم حفظ الرد.")

        return redirect(url_for("autoreplies", guild_id=guild_id))

    rows = ""

    for item in settings["auto_replies"]:
        rows += (
            "<li><b>" +
            html.escape(item["trigger"]) +
            "</b> ← " +
            html.escape(item["response"]) +
            "</li>"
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
    <ul>{rows or '<li>لا توجد ردود.</li>'}</ul>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="الردود التلقائية",
        content=content
    )


# ================= WELCOME / AUTOROLE =================

@app.route("/guild/<guild_id>/welcome", methods=["GET", "POST"])
def welcome(guild_id):
    guild_data, error = require_guild(guild_id)

    if error:
        return error

    guild = get_bot_guild(guild_id)
    settings = get_settings(guild_id)

    if request.method == "POST":
        if not guild:
            flash("البوت غير متصل بالسيرفر حالياً.")
            return redirect(url_for("welcome", guild_id=guild_id))

        welcome_channel = request.form.get("welcome_channel", "")
        leave_channel = request.form.get("leave_channel", "")
        autorole = request.form.get("autorole", "")

        for value in [welcome_channel, leave_channel]:
            if value and not valid_channel(guild, value):
                flash("اختر قناة صحيحة من القائمة.")
                return redirect(url_for("welcome", guild_id=guild_id))

        if autorole and not valid_role(guild, autorole):
            flash("اختر رتبة صحيحة من القائمة.")
            return redirect(url_for("welcome", guild_id=guild_id))

        settings["welcome_channel"] = welcome_channel
        settings["leave_channel"] = leave_channel
        settings["autorole"] = autorole
        settings["welcome_message"] = request.form.get(
            "welcome_message", ""
        )[:1500]
        settings["leave_message"] = request.form.get(
            "leave_message", ""
        )[:1500]

        save_settings(guild_id, settings)
        flash("تم حفظ إعدادات الترحيب والرتب.")

        return redirect(url_for("welcome", guild_id=guild_id))

    channels = channel_options(guild, settings["welcome_channel"])
    leave_channels = channel_options(guild, settings["leave_channel"])
    roles = role_options(guild, settings["autorole"])

    content = f"""
    <form method="post">
    <label>قناة الترحيب</label>
    <select name="welcome_channel">{channels}</select>

    <label>رسالة الترحيب</label>
    <textarea name="welcome_message">{html.escape(settings['welcome_message'])}</textarea>

    <label>قناة المغادرة</label>
    <select name="leave_channel">{leave_channels}</select>

    <label>رسالة المغادرة</label>
    <textarea name="leave_message">{html.escape(settings['leave_message'])}</textarea>

    <label>الرتبة التلقائية للأعضاء الجدد</label>
    <select name="autorole">{roles}</select>

    <p class="small">المتغيرات: {{user}} و {{server}}</p>
    <button class="btn">حفظ الإعدادات</button>
    </form>
    """

    return render_page(
        FORM_PAGE,
        guild=guild_data,
        gid=guild_id,
        title="الترحيب والمغادرة والرتب",
        content=content
    )


# ================= EMBED =================

@app.route("/guild/<guild_id>/embed", methods=["GET", "POST"])
def embed_page(guild_id):
    guild_data, error = require_guild(guild_id)

    if error:
        return error

    guild = get_bot_guild(guild_id)

    if request.method == "POST":
        channel_id = request.form.get("channel_id", "")
        title = request.form.get("title", "").strip()[:256]
        description = request.form.get("description", "").strip()[:4000]
        color = request.form.get("color", "#d4b15c").strip().lstrip("#")

        channel = valid_channel(guild, channel_id) if guild else None

        try:
            color_value = int(color, 16)

            if not channel or not (title or description):
                raise ValueError()

            if len(color) != 6:
                raise ValueError()

            schedule_bot_task(
                send_embed(channel.id, title, description, color_value)
            )

            flash("تم إرسال الإمبيد.")

        except (ValueError, TypeError):
            flash("تحقق من القناة واللون والمحتوى.")

        return redirect(url_for("embed_page", guild_id=guild_id))

    channels = channel_options(guild)

    content = f"""
    <form method="post">
    <label>القناة</label>
    <select name="channel_id" required>{channels}</select>
    <label>العنوان</label>
    <input name="title" maxlength="256">
    <label>الوصف</label>
    <textarea name="description" maxlength="4000"></textarea>
    <label>اللون</label>
    <input name="color" value="#d4b15c">
    <button class="btn">إرسال الإمبيد</button>
    </form>
    """

    return render_page(
        FORM_PAGE,
        guild=guild_data,
        gid=guild_id,
        title="صانع الإمبيد",
        content=content
    )


async def send_embed(channel_id, title, description, color):
    channel = bot.get_channel(channel_id)

    if not channel:
        try:
            channel = await bot.fetch_channel(channel_id)
        except discord.HTTPException:
            return

    if isinstance(channel, discord.TextChannel):
        embed = discord.Embed(
            title=title or None,
            description=description or None,
            color=color
        )
        await channel.send(embed=embed)


# ================= TICKETS SETTINGS =================

@app.route("/guild/<guild_id>/tickets", methods=["GET", "POST"])
def tickets(guild_id):
    guild_data, error = require_guild(guild_id)

    if error:
        return error

    guild = get_bot_guild(guild_id)
    settings = get_settings(guild_id)

    if request.method == "POST":
        if not guild:
            flash("البوت غير متصل بالسيرفر.")
            return redirect(url_for("tickets", guild_id=guild_id))

        channel_id = request.form.get("tickets_channel", "")
        role_id = request.form.get("support_role", "")

        if not valid_channel(guild, channel_id):
            flash("اختر قناة صحيحة.")
            return redirect(url_for("tickets", guild_id=guild_id))

        if role_id and not valid_role(guild, role_id):
            flash("اختر رتبة دعم صحيحة.")
            return redirect(url_for("tickets", guild_id=guild_id))

        settings["tickets_channel"] = channel_id
        settings["support_role"] = role_id
        save_settings(guild_id, settings)

        flash("تم حفظ إعدادات التذاكر.")
        return redirect(url_for("tickets", guild_id=guild_id))

    channels = channel_options(guild, settings["tickets_channel"])
    roles = role_options(guild, settings["support_role"])

    content = f"""
    <form method="post">
    <label>قناة لوحة التذاكر</label>
    <select name="tickets_channel" required>{channels}</select>
    <label>رتبة الدعم الفني</label>
    <select name="support_role">{roles}</select>
    <button class="btn">حفظ الإعدادات</button>
    </form>
    <p class="small">بعد الحفظ استخدم الأمر !ticket لنشر لوحة فتح التذاكر.</p>
    """

    return render_page(
        FORM_PAGE,
        guild=guild_data,
        gid=guild_id,
        title="نظام التذاكر",
        content=content
    )


# ================= MODERATION =================

@app.route("/guild/<guild_id>/moderation")
def moderation(guild_id):
    guild, error = require_guild(guild_id)

    if error:
        return error

    content = """
    <h3>أوامر الإشراف</h3>
    <ul>
    <li>!warn @عضو السبب</li>
    <li>!clear عدد</li>
    <li>!kick @عضو السبب</li>
    <li>!ban @عضو السبب</li>
    </ul>
    <p class="small">تتطلب الأوامر صلاحيات Discord المناسبة.</p>
    """

    return render_page(
        FORM_PAGE,
        guild=guild,
        gid=guild_id,
        title="الإشراف والحماية",
        content=content
    )


# ================= LOGS =================

@app.route("/guild/<guild_id>/logs", methods=["GET", "POST"])
def logs(guild_id):
    guild_data, error = require_guild(guild_id)

    if error:
        return error

    guild = get_bot_guild(guild_id)
    settings = get_settings(guild_id)

    if request.method == "POST":
        channel_id = request.form.get("log_channel", "")

        if not guild or not valid_channel(guild, channel_id):
            flash("اختر قناة سجلات صحيحة.")
            return redirect(url_for("logs", guild_id=guild_id))

        settings["log_channel"] = channel_id
        save_settings(guild_id, settings)

        flash("تم حفظ قناة السجلات.")
        return redirect(url_for("logs", guild_id=guild_id))

    channels = channel_options(guild, settings["log_channel"])

    content = f"""
    <form method="post">
    <label>قناة السجلات</label>
    <select name="log_channel" required>{channels}</select>
    <button class="btn">حفظ</button>
    </form>
    <p class="small">تستقبل القناة بعض أحداث السيرفر والبوت.</p>
    """

    return render_page(
        FORM_PAGE,
        guild=guild_data,
        gid=guild_id,
        title="السجلات",
        content=content
    )


# ================= BOT EVENTS =================

@bot.event
async def on_ready():
    if not bot_ready.is_set():
        bot.add_view(TicketView())
        bot.add_view(TicketCloseView())
        bot_ready.set()

    print(f"L7 connected as {bot.user}")


@bot.event
async def on_member_join(member):
    if str(member.guild.id) not in ALLOWED_GUILDS:
        return

    settings = get_settings(member.guild.id)

    role_id = settings.get("autorole")

    if role_id:
        try:
            role = member.guild.get_role(int(role_id))

            if role and member.guild.me.top_role > role:
                await member.add_roles(role, reason="L7 autorole")

        except (ValueError, discord.HTTPException):
            pass

    channel_id = settings.get("welcome_channel")

    if channel_id:
        try:
            channel = member.guild.get_channel(int(channel_id))

            if channel:
                message = settings["welcome_message"]
                message = message.replace("{user}", member.mention)
                message = message.replace("{server}", member.guild.name)
                await channel.send(message)

        except (ValueError, discord.HTTPException):
            pass

    await send_log(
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
                message = settings["leave_message"]
                message = message.replace("{user}", member.display_name)
                message = message.replace("{server}", member.guild.name)
                await channel.send(message)

        except (ValueError, discord.HTTPException):
            pass

    await send_log(
        member.guild,
        f"📤 غادر العضو {member.display_name} السيرفر."
    )


@bot.event
async def on_message_delete(message):
    if not message.guild or message.author.bot:
        return

    if str(message.guild.id) not in ALLOWED_GUILDS:
        return

    await send_log(
        message.guild,
        f"🗑️ حُذفت رسالة في {message.channel.mention}."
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


# ================= COMMAND SECURITY =================

@bot.check
async def allowed_server(ctx):
    return (
        ctx.guild is not None
        and str(ctx.guild.id) in ALLOWED_GUILDS
    )


# ================= COMMANDS =================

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

    channel = valid_channel(ctx.guild, channel_id)

    if not channel:
        return await ctx.reply("القناة المحددة غير موجودة.")

    await channel.send(
        embed=discord.Embed(
            title="الدعم الفني - L7",
            description="اضغط الزر بالأسفل لفتح تذكرة.",
            color=0xd4b15c
        ),
        view=TicketView()
    )

    await ctx.reply("تم نشر لوحة التذاكر.")


@bot.command(name="warn")
@commands.has_guild_permissions(moderate_members=True)
async def warn(ctx, member: discord.Member, *, reason="لم يتم تحديد السبب"):
    await ctx.send(
        f"⚠️ {member.mention} تم تحذيره. السبب: {reason}"
    )

    await send_log(
        ctx.guild,
        f"⚠️ تم تحذير {member.mention} بواسطة {ctx.author.mention}. السبب: {reason}"
    )


@bot.command(name="clear")
@commands.has_guild_permissions(manage_messages=True)
async def clear(ctx, amount: int):
    if amount < 1 or amount > 100:
        return await ctx.reply("اختر رقماً من 1 إلى 100.")

    deleted = await ctx.channel.purge(limit=amount + 1)

    await ctx.send(
        f"تم حذف {len(deleted)-1} رسالة.",
        delete_after=5
    )

    await send_log(
        ctx.guild,
        f"🧹 حذف {ctx.author.mention} رسائل من {ctx.channel.mention}."
    )


@bot.command(name="kick")
@commands.has_guild_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason="لم يتم تحديد السبب"):
    await member.kick(reason=reason)
    await ctx.send(f"تم إخراج {member.mention}. السبب: {reason}")

    await send_log(
        ctx.guild,
        f"👢 تم إخراج {member.mention} بواسطة {ctx.author.mention}."
    )


@bot.command(name="ban")
@commands.has_guild_permissions(ban_members=True)
async def ban(ctx, member: discord.Member, *, reason="لم يتم تحديد السبب"):
    await member.ban(reason=reason)
    await ctx.send(f"تم حظر {member.mention}. السبب: {reason}")

    await send_log(
        ctx.guild,
        f"⛔ تم حظر {member.mention} بواسطة {ctx.author.mention}."
    )


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.reply("ما عندك الصلاحيات المطلوبة.")

    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.reply("ناقصك جزء من الأمر. استخدم !l7help.")

    elif isinstance(error, commands.CommandOnCooldown):
        await ctx.reply("انتظر شوي قبل تكرار الأمر.")

    elif isinstance(error, commands.BadArgument):
        await ctx.reply("تأكد من منشن العضو أو الرقم.")

    elif isinstance(error, commands.CommandNotFound):
        return

    elif isinstance(error, commands.CheckFailure):
        await ctx.reply("هذا الأمر غير متاح في هذا السيرفر.")

    else:
        app.logger.exception(
            "Discord command error",
            exc_info=error
        )
        await ctx.reply("صار خطأ أثناء تنفيذ الأمر.")


# ================= START =================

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
