"""Persistent buttons of the DJ application: Apply as DJ, Accept, Decline, Clear decline."""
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


async def _call(
    ctx: "BotContext",
    inter: disnake.MessageInteraction,
    call: Callable[[Any], Awaitable[str]],
    record: tuple[str, str] | None = None,
) -> None:
    """Defer, run the service call and answer privately; never raises.

    `record` is the history action key and the summary start of an admin decision; it is
    recorded only when the service says whom the decision was about (it was really made).
    """
    service = getattr(ctx, "dj_application_service", None)
    if service is None:
        await _reply(inter, texts.DJ_APPLY_UNAVAILABLE)
        return
    # Role changes and Discord edits can take longer than the 3 s an interaction allows
    await inter.response.defer(ephemeral=True)
    try:
        text = await call(service)
    except Exception:
        logger.exception("DJ application: button failed")
        text = texts.DJ_APPLY_FAILED
    subject = getattr(text, "subject", None)
    if record is not None and subject:
        await record_for_user(ctx, inter.author, record[0], f"{record[1]} {subject}")
    try:
        await inter.followup.send(text, ephemeral=True)
    except disnake.HTTPException:
        logger.info("DJ application: the reply could not be sent")


class ApplyView(GatedView):
    """Public: anyone on the server may apply."""

    def __init__(self, ctx: "BotContext") -> None:
        super().__init__(timeout=None)
        self.ctx = ctx

    @disnake.ui.button(
        label=texts.DJ_APPLY_BUTTON, style=disnake.ButtonStyle.success, custom_id="djapply:apply"
    )
    async def apply(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        if await refuse_in_maintenance(inter, self.ctx):
            return
        member = inter.author
        if not isinstance(member, disnake.Member):
            await _reply(inter, texts.DJ_APPLY_UNAVAILABLE)
            return
        await _call(self.ctx, inter, lambda s: s.apply(member))


class ApplicationReviewView(GatedView):
    """Admins with the review right; the service finds the application by the message id."""

    def __init__(self, ctx: "BotContext") -> None:
        super().__init__(timeout=None)
        self.ctx = ctx

    async def _run(self, inter: disnake.MessageInteraction, accept: bool) -> None:
        if await refuse_in_maintenance(inter, self.ctx):
            return
        if not await require_right(
            self.ctx, inter, "button:dj-application-review",
            non_admin_text=texts.DJ_APPLY_ADMINS_ONLY,
        ):
            return
        verb = "accepted" if accept else "declined"
        await _call(
            self.ctx,
            inter,
            lambda s: s.decide(inter.message.id, inter.author.id, accept),
            ("button:dj-application-review", f"{verb} the DJ application of"),
        )

    @disnake.ui.button(
        label="Accept", style=disnake.ButtonStyle.success, custom_id="djapply:accept"
    )
    async def accept(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        await self._run(inter, True)

    @disnake.ui.button(
        label="Decline", style=disnake.ButtonStyle.danger, custom_id="djapply:decline"
    )
    async def decline(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        await self._run(inter, False)


class ClearDeclineView(GatedView):
    """Admins with the clear right; lifts a decline so the person may apply again."""

    def __init__(self, ctx: "BotContext") -> None:
        super().__init__(timeout=None)
        self.ctx = ctx

    @disnake.ui.button(
        label="Clear decline", style=disnake.ButtonStyle.secondary, custom_id="djapply:clear"
    )
    async def clear(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        if await refuse_in_maintenance(inter, self.ctx):
            return
        if not await require_right(
            self.ctx, inter, "button:dj-application-clear",
            non_admin_text=texts.DJ_APPLY_ADMINS_ONLY,
        ):
            return
        await _call(
            self.ctx,
            inter,
            lambda s: s.clear(inter.message.id, inter.author.id),
            ("button:dj-application-clear", "cleared the decline of"),
        )
