
import os
import threading
import secrets
import hmac
import requests
import discord

from flask import Flask, redirect, request, session, render_template_string
from discord.ext import commands

TOKEN = os.getenv("DISCORD_TOKEN")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET")
DASHBOARD_SECRET = os.getenv("DASHBOARD_SECRET")

REDIRECT_URI = "https://app-4b63e7c8.fadehost.app/callback"

app = Flask(__name__)
app.config.update(
    SECRET_KEY=DASHBOARD_SECRET,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax"
)

PAGE = """
<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>L7 Dashboard</title>
<style>
* {box-sizing:border-box}
body {
    margin:0;
    background:#080d1b;
    color:#fff;
    font-family:Arial,sans-serif;
}
header {
    padding:22px 8%;
    border-bottom:1px solid #263047;
    display:flex;
    justify-content:space-between;
    align-items:center;
}
.logo {font-size:32px;color:#d4b15c;font-weight:bold}
main {
    max-width:900px;
    margin:65px auto;
    padding:20px;
    text-align:center;
}
h1 {color:#d4b15c;font-size:38px}
.subtitle {color:#aab2c2}
.card {
    background:#111a2d;
    border:1px solid #28344d;
    border-radius:16px;
    padding:24px;
    margin:20px 0;
}
button,.login {
    background:#5865f2;
    color:white;
    border:0;
    border-radius:9px;
    padding:14px 24px;
    cursor:pointer;
    text-decoration:none;
    display:inline-block;
    font-size:16px;
}
.logout {background:#28344d}
.server {
    display:flex;
    align-items:center;
    gap:15px;
    text-align:right;
    margin:12px 0;
}
.server img {
    width:48px;
    height:48px;
    border-radius:14px;
}
.server-name {font-weight:bold}
.small {color:#9ca8bc;font-size:13px}
</style>
</head>
<body>
<header>
    <div class="logo">L7</div>
    {% if user %}
    <div>{{ user.username }}</div>
    {% endif %}
</header>
<main>
<h1>L7 Dashboard</h1>
<p class="subtitle">Your server. Your control.</p>

{% if user %}
<div class="card">
    <h2>مرحباً {{ user.username }}</h2>
    <p class="subtitle">تم تسجيل دخولك بنجاح عبر Discord</p>
    <h3>السيرفرات التي تستطيع إدارتها</h3>

    {% for guild in guilds %}
    <div class="card server">
        <img src="{{ guild.icon }}" alt="">
        <div>
            <div class="server-name">{{ guild.name }}</div>
            <div class="small">Server ID: {{ guild.id }}</div>
        </div>
    </div>
    {% else %}
    <p>لم نجد سيرفرات تملك صلاحية إدارتها.</p>
    {% endfor %}

    <a class="login logout" href="/logout">تسجيل الخروج</a>
</div>
{% else %}
<div class="card">
    <h2>لوحة التحكم الرئيسية</h2>
    <p class="subtitle">سجل دخولك لإدارة سيرفراتك</p>
    <a class="login" href="/login">Login with Discord</a>
</div>
{% endif %}

<p class="small">L7 Bot © 2026</p>
</main>
</body>
</html>
"""

@app.route("/")
def home():
    return render_template_string(
        PAGE,
        user=session.get("user"),
        guilds=session.get("guilds", [])
    )


@app.route("/login")
def login():
    if not CLIENT_ID or not CLIENT_SECRET:
        return "Discord OAuth settings are missing.", 500

    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state

    from urllib.parse import urlencode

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
    if request.args.get("error"):
        return "Discord login was cancelled.", 400

    code = request.args.get("code")
    state = request.args.get("state")
    saved_state = session.pop("oauth_state", None)

    if not code or not saved_state or not state:
        return "Invalid login request.", 400

    if not hmac.compare_digest(saved_state, state):
        return "Invalid security state.", 400

    try:
        token_response = requests.post(
            "https://discord.com/api/v10/oauth2/token",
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

        token_response.raise_for_status()
        access_token = token_response.json()["access_token"]

        headers = {
            "Authorization": f"Bearer {access_token}"
        }

        user_response = requests.get(
            "https://discord.com/api/v10/users/@me",
            headers=headers,
            timeout=15
        )
        user_response.raise_for_status()
        user = user_response.json()

        guild_response = requests.get(
            "https://discord.com/api/v10/users/@me/guilds",
            headers=headers,
            timeout=15
        )
        guild_response.raise_for_status()

        manageable_guilds = []

        for guild in guild_response.json():
            permissions = int(guild.get("permissions", "0"))

            if guild.get("owner") or permissions & (0x8 | 0x20):
                icon = guild.get("icon")

                if icon:
                    icon_url = (
                        f"https://cdn.discordapp.com/icons/"
                        f"{guild['id']}/{icon}.png"
                    )
                else:
                    icon_url = (
                        "https://cdn.discordapp.com/embed/avatars/0.png"
                    )

                manageable_guilds.append({
                    "id": guild["id"],
                    "name": guild["name"],
                    "icon": icon_url
                })

        session.clear()
        session["user"] = {
            "id": user["id"],
            "username": user["username"]
        }
        session["guilds"] = manageable_guilds

        return redirect("/")

    except requests.RequestException:
        app.logger.exception("Discord OAuth request failed")
        return "Could not connect to Discord. Please try again.", 502

    except (KeyError, ValueError):
        app.logger.exception("Invalid Discord OAuth response")
        return "Invalid response from Discord.", 502


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


def run_dashboard():
    port = int(os.environ.get("PORT", 8080))
    app.run(
        host="0.0.0.0",
        port=port,
        use_reloader=False
    )


# Discord Bot

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(
    command_prefix="!",
    intents=intents,
    help_command=None
)

@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")

@bot.command(name="l7help")
async def help_command(ctx):
    await ctx.reply(
        "**L7 Assistant**\n"
        "`!buy` — طريقة الشراء\n"
        "`!store` — معلومات المتجر\n"
        "`!support` — طلب المساعدة"
    )

@bot.command(name="buy")
async def buy_command(ctx):
    await ctx.reply("افتح تذكرة الدعم واتبع تعليمات المتجر.")

@bot.command(name="store")
async def store_command(ctx):
    await ctx.reply("للاستفسار عن المنتجات والأسعار افتح تذكرة.")

@bot.command(name="support")
async def support_command(ctx):
    await ctx.reply("اكتب استفسارك هنا أو افتح تذكرة الدعم.")


if __name__ == "__main__":
    required = [
        TOKEN,
        CLIENT_ID,
        CLIENT_SECRET,
        DASHBOARD_SECRET
    ]

    if not all(required):
        raise RuntimeError("Missing required environment variables")

    threading.Thread(
        target=run_dashboard,
        daemon=True
    ).start()

    bot.run(TOKEN)
