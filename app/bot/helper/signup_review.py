import asyncio
import logging
import os
import sqlite3
from contextlib import closing

import discord
from discord.ext import tasks

log = logging.getLogger(__name__)
DATABASE = "app/config/signup-reviews.db"
ROLE_ID = os.getenv("JELLYFIN_SIGNUP_REVIEW_ROLE_ID", "").strip()
review_lock = asyncio.Lock()


def queue():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    connection.execute("""CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL, member_id INTEGER NOT NULL,
        username TEXT NOT NULL, message_id INTEGER UNIQUE, decision TEXT
    )""")
    return connection


def approval_role(guild):
    role = guild.get_role(int(ROLE_ID)) if ROLE_ID.isdecimal() else None
    if (role is None or role.is_default() or role.managed
            or role.permissions.administrator or role.permissions.manage_roles):
        return None
    return role


def record_signup(member, username):
    if approval_role(member.guild) is None:
        return
    try:
        with closing(queue()) as connection, connection:
            connection.execute(
                "INSERT INTO reviews (guild_id, member_id, username) VALUES (?, ?, ?)",
                (member.guild.id, member.id, username),
            )
    except sqlite3.Error:
        log.warning("Could not queue the Jellyfin signup review.")



async def notify_member(client, member_id, text):
    try:
        member = await client.fetch_user(member_id)
        await member.send(text, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        log.warning("Could not send a Jellyfin signup review update.")
        return False
    return True


async def grant_role(guild, row):
    from app.bot.helper.db import get_jellyfin_username

    if get_jellyfin_username(row["member_id"]) != row["username"]:
        return "The member’s Jellyfin account link changed."
    role = approval_role(guild)
    if role is None:
        return "Check the configured approval role."
    try:
        member = await guild.fetch_member(row["member_id"])
    except discord.NotFound:
        return "This member left the server."
    if role not in member.roles:
        bot = guild.me
        if not bot.guild_permissions.manage_roles or bot.top_role <= role:
            return "Give the bot Manage Roles and move its role above the approval role."
        try:
            await member.add_roles(role, reason="Server owner approved a Jellyfin signup")
        except discord.Forbidden:
            return "Discord refused the role change. Check the bot’s role permissions."
    return None


class SignupReview(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, custom_id="jellyfin-signup:approve")
    async def approve(self, interaction, button):
        await self.review(interaction, True)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.secondary, custom_id="jellyfin-signup:deny")
    async def deny(self, interaction, button):
        await self.review(interaction, False)

    async def review(self, interaction, approved):
        await interaction.response.defer(thinking=True, ephemeral=True)
        async with review_lock:
            with closing(queue()) as connection:
                row = connection.execute(
                    "SELECT * FROM reviews WHERE message_id = ?", (interaction.message.id,)
                ).fetchone()
                guild = interaction.client.get_guild(row["guild_id"]) if row else None
                if interaction.guild_id is not None or guild is None or guild.owner_id != interaction.user.id:
                    await interaction.followup.send("Only the server owner can review this signup.", ephemeral=True)
                    return
                if row["decision"]:
                    await interaction.followup.send("This signup has already been reviewed.", ephemeral=True)
                    return
                if approved:
                    error = await grant_role(guild, row)
                    if error:
                        await interaction.followup.send(error, ephemeral=True)
                        return
                decision = "Approved" if approved else "Denied"
                with connection:
                    connection.execute("UPDATE reviews SET decision = ? WHERE id = ?", (decision, row["id"]))
        delivered = await notify_member(
            interaction.client, row["member_id"],
            "Your extra Discord role was approved." if approved else
            "Your extra Discord role was declined. You can still use your Jellyfin account.",
        )
        await interaction.message.edit(content=f"{interaction.message.content}\n\n{decision}.", view=None,
                                       allowed_mentions=discord.AllowedMentions.none())
        result = f"{decision}." if delivered else f"{decision}. The member’s DM could not be delivered."
        await interaction.followup.send(result, ephemeral=True)


async def send_reviews(bot):
    async with review_lock:
        with closing(queue()) as connection:
            pending = connection.execute(
                "SELECT * FROM reviews WHERE message_id IS NULL ORDER BY id LIMIT 10"
            ).fetchall()
            for row in pending:
                guild = bot.get_guild(row["guild_id"])
                if guild is None or guild.unavailable:
                    continue
                role = approval_role(guild)
                if role is None:
                    continue
                owner = await bot.fetch_user(guild.owner_id)
                username = discord.utils.escape_markdown(row["username"])[:150]
                message = await owner.send(
                    f"<@{row['member_id']}> created Jellyfin account **{username}**. "
                    f"Approve to grant **{discord.utils.escape_markdown(role.name)}**.",
                    view=SignupReview(), allowed_mentions=discord.AllowedMentions.none(),
                )
                with connection:
                    connection.execute("UPDATE reviews SET message_id = ? WHERE id = ?", (message.id, row["id"]))
                await notify_member(
                    bot, row["member_id"],
                    "I sent the server owner a request to review your extra Discord role. "
                    "You can use your Jellyfin account while you wait.",
                )


def start(bot):
    if not ROLE_ID.isdecimal():
        return
    bot.add_view(SignupReview())

    @tasks.loop(seconds=30)
    async def worker():
        try:
            await send_reviews(bot)
        except (discord.HTTPException, sqlite3.Error):
            log.warning("Jellyfin signup review delivery failed. Retrying on the next check.")

    @worker.before_loop
    async def ready():
        await bot.wait_until_ready()

    worker.start()
