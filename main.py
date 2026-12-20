import os
import threading
import discord
from discord.ext import commands
from flask import Flask

TOKEN = os.getenv("DISCORD_TOKEN")

# Dashboard
app = Flask(__name__)

@app.route("/")
def home():
    return """
    <html>
    <head>
        <title>L7 Dashboard</title>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
            body {
                background: #080d1b;
                color: #d4b15c;
                font-family: Arial;
                text-align: center;
                padding-top: 100px;
            }
            h1 { font-size: 45px; }
            p { color: white; }
        </style>
    </head>
    <body>
        <h1>L7 Dashboard</h1>
        <p>Welcome to L7 Control Panel</p>
        <p>Dashboard is running successfully.</p>
    </body>
    </html>
    """

def run_dashboard():
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, use_reloader=False)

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

if not TOKEN:
    raise RuntimeError("Missing DISCORD_TOKEN")

threading.Thread(target=run_dashboard, daemon=True).start()
bot.run(TOKEN)
