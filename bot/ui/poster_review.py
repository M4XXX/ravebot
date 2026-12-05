"""Persistent Accept, Block and New background buttons under a poster review."""
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import disnake

from bot.services.history import record_for_user
from bot.ui import texts
from bot.ui.gates import GatedView, _reply, refuse_in_maintenance, require_right

if TYPE_CHECKING:
    from bot.context import BotContext

logger = logging.getLogger(__name__)


class PosterReviewView(GatedView):
    """Admins only; the service finds the poster by the message id."""

    def __init__(self, ctx: "BotContext") -> None:
        super().__init__(timeout=None)
        self.ctx = ctx

    async def _run(
        self,
        inter: disnake.MessageInteraction,
        call: Callable[[Any], Awaitable[str]],
        done: str,
    ) -> None:
        """`done` is the history summary start; the event name is added when it was done."""
        if await refuse_in_maintenance(inter, self.ctx):
            return
        if not await require_right(
            self.ctx, inter, "button:poster-review", non_admin_text=texts.POSTER_ADMINS_ONLY
        ):
            return
        service = getattr(self.ctx, "poster_service", None)
        if service is None:
            await _reply(inter, texts.POSTER_REVIEW_OFF)
            return
        # Rendering and Discord edits can take longer than the 3 s an interaction allows
        await inter.response.defer(ephemeral=True)
        try:
            text = await call(service)
        except Exception:
            logger.exception("Poster review: button failed")
            text = texts.POSTER_ACTION_FAILED
        subject = getattr(text, "subject", None)  # set only when the action was really done
        if subject:
            await record_for_user(
                self.ctx, inter.author, "button:poster-review", f"{done} {subject}"
            )
        try:
            await inter.followup.send(text, ephemeral=True)
        except disnake.HTTPException:
            logger.info("Poster review: the reply could not be sent")

    @disnake.ui.button(
        label="Accept", style=disnake.ButtonStyle.success, custom_id="poster:accept"
    )
    async def accept(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        await self._run(
            inter,
            lambda s: s.vote(inter.message.id, inter.author.id, "accept"),
            "accepted the poster of",
        )

    @disnake.ui.button(label="Block", style=disnake.ButtonStyle.danger, custom_id="poster:block")
    async def block(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        await self._run(
            inter,
            lambda s: s.vote(inter.message.id, inter.author.id, "block"),
            "blocked the poster of",
        )

    @disnake.ui.button(
        label="New background", style=disnake.ButtonStyle.secondary, custom_id="poster:new"
    )
    async def new(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        await self._run(
            inter,
            lambda s: s.new_background(inter.message.id, inter.author.id),
            "requested a new background for the poster of",
        )
