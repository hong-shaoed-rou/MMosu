import discord
from tabulate import tabulate
import math
import osu
import datetime
from zoneinfo import ZoneInfo


class DisplayTable(discord.ui.View):

    def __init__(
        self,
        title: str,
        headers: list[str],
        rows: list[tuple],
        page_size: int,
        description: str | None = None,
        footer: str | None = None
    ):
        super().__init__(timeout=300)

        self.title = title
        self.headers = headers
        self.rows = rows
        self.page_size = page_size
        self.description = description
        self.footer = footer

        self.current_page = 0
        self.total_pages = max(1, math.ceil(len(rows) / page_size))

        self.update_buttons()

    def create_embed(self):
        start_idx = self.current_page * self.page_size
        end_idx = start_idx + self.page_size

        table = tabulate(
            self.rows[start_idx:end_idx],
            headers=self.headers,
            tablefmt="simple"
        )

        description = f"```\n{table}\n```"

        if self.description is not None:
            description = f"{self.description}\n\n{description}"

        embed = discord.Embed(
            title=self.title,
            description=description,
            color=discord.Color.from_str("#0059f1")
        )

        footer = f"Page {self.current_page + 1}/{self.total_pages}"

        if self.footer is not None:
            footer = f"{self.footer} | {footer}"

        embed.set_footer(text=footer)

        return embed

    def update_buttons(self):
        self.previous.disabled = self.current_page == 0
        self.next.disabled = (self.current_page >= self.total_pages - 1)

    async def update(self, interaction:discord.Interaction):
        self.update_buttons()

        await interaction.response.edit_message(
            embed=self.create_embed(),
            view=self
        )

    @discord.ui.button(label="<")
    async def previous(self, interaction:discord.Interaction, button:discord.ui.Button):
        self.current_page = max(0, self.current_page - 1)
        await self.update(interaction)

    @discord.ui.button(label=">")
    async def next(self, interaction:discord.Interaction, button:discord.ui.Button):
        self.current_page = min(self.total_pages - 1, self.current_page + 1)
        await self.update(interaction)

class DisplayBounty(DisplayTable):

    def __init__(self, bounties):
        super().__init__(
            title="Bounty Review",
            headers=["Field", "Value"],
            rows=bounties,
            page_size=1
        )

    def create_embed(self):

        (
            beatmap_id,
            beatmap,
            hd_pref,
            normed_mods,
            opens_at,
            closes_at,
            points,
            pool_order
        ) = self.rows[self.current_page]

        # Remove HD from required mods if HD is optional
        required_mods = (
            normed_mods & ~(1 << 3)
            if hd_pref else normed_mods
        )

        mods = (
            osu.enums.Mods(required_mods).to_readable_string()
            if required_mods else "NM"
        )

        eastern = ZoneInfo("America/New_York")

        opens_at = datetime.datetime.fromisoformat(
            opens_at
        ).astimezone(eastern)

        closes_at = datetime.datetime.fromisoformat(
            closes_at
        ).astimezone(eastern)

        rows = [
            ("Beatmap ID", beatmap_id),
            ("Beatmap", beatmap),
            ("HD Optional", "Yes" if hd_pref else "No"),
            ("Mods", mods),
            ("Opens At", opens_at.strftime("%Y-%m-%d %H:%M:%S %Z")),
            ("Closes At", closes_at.strftime("%Y-%m-%d %H:%M:%S %Z")),
            ("Points", points),
            ("Pool Order", pool_order)
        ]

        table = tabulate(
            rows,
            headers=self.headers,
            tablefmt="simple",
            disable_numparse=True
        )

        embed = discord.Embed(
            title=self.title,
            description=f"```\n{table}\n```",
            color=discord.Color.from_str("#0059f1")
        )

        embed.set_footer(
            text=f"Bounty {self.current_page + 1}/{self.total_pages}"
        )

        return embed
