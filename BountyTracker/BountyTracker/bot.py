# This example requires the 'message_content' intent.
import os
import osu
import sqlite3
import discord
import asyncio
from zoneinfo import ZoneInfo
import math
import db
import datetime
from discord.ext import commands
from osu import Client
from dotenv import find_dotenv, load_dotenv
import display_table

## Invariants
est = ZoneInfo("America/New_York")
competition_start = datetime.datetime(2026, 12, 12, 0, 0, 0, tzinfo=est).astimezone(datetime.timezone.utc)
competition_end = datetime.datetime(2027, 1, 11, 23, 59, 59, 999999, tzinfo=est).astimezone(datetime.timezone.utc)

## Grabbing Keys
dotenv_path = find_dotenv()
load_dotenv(dotenv_path)
client_id = int(os.environ["client_id"])
client_secret = os.environ["client_secret"]
redirect_url = "http://127.0.0.1:8080"
key = os.environ["DISCORD_API_KEY"]

## Discord Bot Things
intents = discord.Intents.default()
intents.message_content = True
description = "Bounty Tracker for the MMosu! Project"
osu_client = Client.from_credentials(client_id, client_secret, redirect_url)
bot = commands.Bot(command_prefix='!', description=description, intents=intents)

## Connect to Local Database
users: db.UserDB = db.UserDB("bounty.db", osu_client=osu_client)
filters: db.ScoreFilter = db.ScoreFilter("bounty.db")
scores: db.BountyTracker = db.BountyTracker("bounty.db",osu_client=osu_client, filter=filters)

@bot.event
async def on_ready():
    assert bot.user is not None

    synced = await bot.tree.sync()

    print(f'Logged in as {bot.user} (ID: {bot.user.id})')
    print(f'Synced {len(synced)} slash commands')

    for command in synced:
        print(f'/{command.name}')

@bot.tree.command(
    name="link",
    description="Link your Discord account to your osu! account"
)
async def link(interaction: discord.Interaction, osu_id: int):
    await interaction.response.defer(ephemeral=True)

    ## TODO: Add username linking option (as the default, osu_id as backup)
    result = await asyncio.to_thread(
        users.add_user,
        interaction.user.id,
        osu_id
    )

    messages = {
        "success": "Successfully linked your osu! account.",
        "invalid": "Invalid osu! user ID.",
        "restricted": "This osu! account is restricted.",
        "not_found": "This osu! account does not exist or is restricted.",
        "already_linked": "This Discord or osu! account is already linked.",
        "api_error": "Could not connect to the osu! API.",
        "internal_failed": "An internal database error occurred."
    }

    if result == "success":
        username = osu_client.get_user(osu_id).username
        await interaction.followup.send(f"Linking to {username}... " + messages[result])
    else:
        await interaction.followup.send(messages[result])

@bot.tree.command(description="Submit a recent osu! score")
@discord.app_commands.describe(
    offset="How many plays back to submit (0 = most recent)"
)
async def submit(
    interaction: discord.Interaction,
    offset: discord.app_commands.Range[int, 0, 49]=0
):
    await interaction.response.defer()

    osu_id = users.get_osu_id(interaction.user.id)

    if osu_id is None:
        await interaction.followup.send(
            "You have not linked your osu! account. Use `/link` first."
        )
        return

    recent_scores = await asyncio.to_thread(
        scores.get_recent_score,
        osu_id,
        offset
    )

    if (not recent_scores or (len(recent_scores) <= offset)):
        await interaction.followup.send(
            f"Could not find a recent score with offset {offset}."
        )
        return

    found_score = recent_scores[offset]

    status = await asyncio.to_thread(
        scores.submit_score,
        found_score
    )

    if status == "success":
        total_points = scores.get_user_total_points(osu_id)

        await interaction.followup.send(
            f"Successfully collected a bounty worth "
            f"{found_score.pp:g} points, bringing you up to {total_points}"
        )
        return

    messages = {
        "already": "You have already collected this bounty.",
        "lazer": "Lazer scores are not accepted in this competition.",
        "beatmap_error": "Could not retrieve the beatmap ID.",
        "not_passed": "You must pass the beatmap to collect its bounty.",
        "mods_error": "Could not process the mods used in your score.",
        "pre_comp_submission": "This score was achieved before the bounty opened.",
        "comp_over": "You cannot submit after the competition deadline. Better luck next time buster.",
        "incorrect_mods": "Your score does not use the required mods for the bounty, see the main sheet for mod information.",
        "wrong_map": "This beatmap is not part of the bounty pool, see the main sheet for possible bounties.",
        "points_failed": "Could not retrieve the bounty's point value, please contact ArmaniDilbo to report the bug.",
        "adding_internal_failed": "An internal error occurred while saving your score, please contact ArmaniDilbo to report the bug."
    }

    await interaction.followup.send(
        messages.get(status, "An unexpected error occurred.")
    )

def truncate(value, max_length):
    if value is None:
        return ""

    if len(value) > max_length:
        return value[:max_length - 3] + "..."

    return value

@bot.tree.command(description="View a player's statistics")
async def stats(
    interaction: discord.Interaction,
    member: discord.Member | None = None
):
    if member is None:
        member = interaction.user

    osu_id = users.get_osu_id(member.id)

    if osu_id is None:
        await interaction.response.send_message(
            "This user has not linked their osu! account."
        )
        return

    stats = scores.show_user_stats(osu_id)

    def format_stats(input_stats):
        return [
            (
                truncate(data["beatmap"], 16),
                beatmap_id,
                "Yes" if data["passed"] else "No",
                # f"{data['score']:,}" if data["score"] is not None else "",
                # f"{math.floor(data['accuracy'] * 1000) / 10:.1f}%" if data["accuracy"] is not None else "",
                # data["combo"] if data["combo"] is not None else "",
                # data["miss_count"] if data["miss_count"] is not None else "",
                # data["submitted_at"][:10] if data["submitted_at"] is not None else "",
                # osu.enums.Mods(data["mods"]).to_readable_string() if data["mods"] is not None else "",
                data["points"] if data["points"] is not None else ""
            )
            for beatmap_id, data in input_stats.items()
        ]

    formatted_rows = format_stats(stats)

    view = display_table.DisplayTable(
        truncate(f"{truncate(member.display_name, 12)}'s Stats - {scores.get_user_total_passes(osu_id)}/{scores.get_total_bounties()} Bounties Cleared",50),
        ["Beatmap", "ID", "Pass", "Pts"],
        formatted_rows,
        11
    )

    await interaction.response.send_message(
        embed=view.create_embed(),
        view=view
    )
    
    
@bot.tree.command(description="View the competition leaderboard")
async def leaderboard(
    interaction: discord.Interaction,
):
    rows = scores.calculate_player_leaderboard()
    table = display_table.DisplayTable('Bounty Leaderboard', ['Player','Passes','Points'],rows,10)
    await interaction.response.send_message(
        embed=table.create_embed(),
        view=table
        )
    return

# overall beatmap stats (for each map, percentage of people collecting the bounty)


# specific beatmap stats (getting player, acc, miss, time, and mods in the details + Beatmap Name + Hyperlink to the map + beatmap id + pass percentage by linked players)
@bot.tree.command(description="View the current results of a specific bounty")
async def bounty_stats(
    interaction: discord.Interaction,
    beatmap_id: int
):
    await interaction.response.defer()

    beatmap_stats = scores.show_beatmap_stats(beatmap_id=beatmap_id)

    if beatmap_stats is None:
        await interaction.followup.send(
            "Beatmap ID inputted is not listed as a bounty."
        )
        return

    else:
        beatmap_name = scores.get_beatmap_display_name(beatmap_id)

        def format_stats(input_stats):
            return [
                (
                    data[2],
                    f"{math.floor(data[3] * 1000) / 10:.1f}%",
                    data[4],
                    data[5][:10],
                    osu.enums.Mods(data[6]).to_readable_string()
                        if data[6] else ""
                )
                for data in input_stats
            ]

        formatted_rows = format_stats(beatmap_stats)

        total_passes = len(beatmap_stats)
        total_players = users.get_total_playeres()

        clear_rate = (
            f"{total_passes / total_players:.1%}"
            if total_players > 0 else "N/A"
        )

        view = display_table.DisplayTable(
            truncate(beatmap_name, 50),
            ["Player", "Acc", "Misses", "Date", "Mods"],
            formatted_rows,
            10,
            description=f"**Clear Rate: {clear_rate} ({total_passes}/{total_players})**",
            footer=f"Beatmap ID: {beatmap_id}"
        )

        await interaction.followup.send(
            embed=view.create_embed(),
            view=view
        )
        return

        
def parse_competition_time(
    value: str | None,
    default: datetime.datetime
) -> datetime.datetime:

    if value is None:
        return default

    parsed = datetime.datetime.fromisoformat(value)

    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=ZoneInfo("America/New_York")
        )

    return parsed.astimezone(datetime.timezone.utc)

@bot.tree.command(description="Add a bounty to the competition")
@discord.app_commands.default_permissions(administrator=True)
@discord.app_commands.checks.has_permissions(administrator=True)
async def add_bounty(
    interaction: discord.Interaction,
    beatmap_id: int,
    points: int,
    pool_order: int,
    mods: str = "NM",
    hd_pref: bool = False,
    start_time: str | None = None,
    end_time: str | None = None
):
    await interaction.response.defer(ephemeral=True)

    # Validate competition times
    try:
        starts_at = parse_competition_time(
            start_time, competition_start
        )

        closes_at = parse_competition_time(
            end_time, competition_end
        )

    except ValueError:
        await interaction.followup.send(
            "Invalid date format. Use YYYY-MM-DD HH:MM."
        )
        return

    if starts_at >= closes_at:
        await interaction.followup.send(
            "The start time must be before the end time."
        )
        return

    # Validate points and pool order
    if points <= 0 or pool_order < 0:
        await interaction.followup.send(
            "Invalid points or pool order."
        )
        return

    # Convert readable mods into an integer
    mods = "".join(mods.upper().split())

    try:
        if mods in ("NM", ""):
            mods_int = 0
        else:
            if len(mods) % 2 != 0:
                raise ValueError("Invalid mod string")

            mod_list = [mods[i:i + 2] for i in range(0, len(mods), 2)] # converts to list of string (to be read by the parser)

            mods_int = int(
                osu.enums.Mods.parse_any_list(mod_list)
            )

    except (KeyError, ValueError, TypeError, IndexError):
        await interaction.followup.send(
            "Invalid or unsupported mods. Bounty was not added to the database"
        )
        return

    # Retrieve and cache beatmap metadata
    metadata_added = await asyncio.to_thread(
        scores.add_beatmap_to_beatmap_metadata,
        beatmap_id
    )

    if not metadata_added:
        await interaction.followup.send(
            "Could not retrieve beatmap metadata. Bounty was not added to the database"
        )
        return

    beatmap_name = scores.get_beatmap_display_name(beatmap_id)

    # Add bounty
    success = scores.filter.create_bounty(
        beatmap_id=beatmap_id,
        beatmap=beatmap_name,
        hd_pref=hd_pref,
        mods=mods_int,
        start_time=starts_at.isoformat(timespec="microseconds"),
        end_time=closes_at.isoformat(timespec="microseconds"),
        points=points,
        pool_order=pool_order
    )

    if not success:
        await interaction.followup.send(
            "Could not add bounty. It may already exist, use the /view_all_bounties command to see if your bounty is already in there!"
        )
        return

    await interaction.followup.send(
        f"Successfully added bounty!\n"
        f"**Beatmap:** {beatmap_name}\n"
        f"**Beatmap ID:** {beatmap_id}\n"
        f"**Points:** {points}\n"
        f"**Mods:** {mods or 'NM'}\n"
        f"**HD Optional:** {hd_pref}\n"
        f"**Pool Order:** {pool_order}\n"
        f"**Opens:** <t:{int(starts_at.timestamp())}:F>\n"
        f"**Closes:** <t:{int(closes_at.timestamp())}:F>"
    )



@bot.tree.command(description="Remove a bounty from the competition")
@discord.app_commands.default_permissions(administrator=True)
@discord.app_commands.checks.has_permissions(administrator=True)
async def remove_bounty(
    interaction: discord.Interaction,
    beatmap_id: int
):
    success = scores.filter.remove_bounty(beatmap_id)

    if success:
        await interaction.response.send_message(
            f"Successfully removed bounty {beatmap_id}.",
            ephemeral=True
        )
    else:
        await interaction.response.send_message(
            f"Could not remove bounty {beatmap_id}.",
            ephemeral=True
        )

@bot.tree.command(description="Review all configured bounties")
@discord.app_commands.default_permissions(administrator=True)
@discord.app_commands.checks.has_permissions(administrator=True)
async def review_bounties(interaction: discord.Interaction):

    bounties = scores.filter.get_bounties()

    if bounties is False:
        await interaction.response.send_message(
            "Could not retrieve bounties.",
            ephemeral=True
        )
        return

    if not bounties:
        await interaction.response.send_message(
            "No bounties have been added.",
            ephemeral=True
        )
        return

    view = display_table.DisplayBounty(bounties)

    await interaction.response.send_message(
        embed=view.create_embed(),
        view=view,
        ephemeral=True
    )


bot.run(key)








# @bot.command()
# async def clear_users(ctx):
#     success = users.clear_records()
#     if success:
#         await ctx.send("User database was cleared")
#     else:
#         await ctx.send("User database could not be cleared")

# @bot.command()
# async def clear_scores(ctx):
#     success = scores.clear_records()
#     if success:
#         await ctx.send("Score database was cleared")
#     else:
#         await ctx.send("Score database could not be cleared")


# @bot.command()
# async def submit(ctx):
#     osu_id = users.get_osu_id(ctx.author.id)

#     if osu_id is None:
#         await ctx.send("You have not linked an osu! account yet. Use `!link <osu_id>` first.")
#         return

#     recent_scores = scores.get_recent_score(osu_id)

#     if not recent_scores:
#         await ctx.send("Could not find a recent score.")
#         return

#     found_score = recent_scores[0]
#     display_name = scores.get_beatmap_display_name(found_score)

#     success = scores.add_score(found_score)

#     if success:
#         await ctx.send(
#             f"Successfully submitted score on {display_name} worth {found_score.pp}pp!"
#         )
#     else:
#         await ctx.send(
#             f"Failed to submit score on {display_name} worth {found_score.pp}pp..."
#         )


# @bot.command()
# async def display_leaderboard(ctx):
#     leaderboard = str(scores)
#     if len(leaderboard) == 0:
#         await ctx.send("leaderboard is empty right now")
#         return
#     await ctx.send(str(scores))

# @bot.command()
# async def display_leaderboard_pp(ctx):
#     await ctx.send(f"The leaderboard has {scores.calculate_leaderboard_pp(0.95)} currently")






# # @bot.command()
# # async def check_recent(ctx):
# #     connection = sqlite3.connect("user.db")
# #     cur = connection.cursor()
# #     res = cur.execute(f"""
# #     SELECT osu_id
# #     FROM users
# #     WHERE {ctx.author.id}=discord_id
# #     """
# #     )
# #     found_osu_id = res.fetchone()[0]
# #     print(found_osu_id)
    

# #     events = client.get_user_recent_activity(found_osu_id, limit=1)
# #     print(events[0])
# #     await ctx.send(str(events[0]))
