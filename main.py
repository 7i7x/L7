import os
import discord
from discord.ext import commands

TOKEN = os.getenv("DISCORD_TOKEN")

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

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
    await ctx.reply(
        "للطلب افتح تذكرة الدعم واتبع تعليمات المتجر. "
        "تأكد من مراجعة تفاصيل المنتج والسعر قبل الدفع."
    )

@bot.command(name="store")
async def store_command(ctx):
    await ctx.reply(
        "**L7 Store**\n"
        "للاستفسار عن المنتجات والأسعار والتوفر، افتح تذكرة."
    )

@bot.command(name="support")
async def support_command(ctx):
    await ctx.reply("اكتب استفسارك هنا أو افتح تذكرة من روم الدعم.")

if not TOKEN:
    raise RuntimeError("Missing DISCORD_TOKEN environment variable")

bot.run(TOKEN)
