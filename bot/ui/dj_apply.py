"""Persistent buttons of the DJ application: Apply as DJ, Accept, Decline, Clear decline."""
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

import disnake

from bot.services.dj_apply_settings import QUESTIONS, ApplyQuestion
from bot.services.history import record_for_user
from bot.ui import texts
from bot.ui.gates import GatedView, _reply, refuse_in_maintenance, require_right

if TYPE_CHECKING:
    from bot.context import BotContext

logger = logging.getLogger(__name__)

FORM_TIMEOUT = 3600  # seconds to write the application


async def _call(
    ctx: "BotContext",
    inter: disnake.MessageInteraction | disnake.ModalInteraction,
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


def _field(question: ApplyQuestion) -> disnake.ui.TextInput | disnake.ui.StringSelect:
    if question.choices:
        return disnake.ui.StringSelect(custom_id=question.key, options=list(question.choices))
    return disnake.ui.TextInput(
        custom_id=question.key,
        style=disnake.TextInputStyle.paragraph if question.long else disnake.TextInputStyle.short,
        max_length=question.max_length,
        required=True,
    )


def _answer(value: str | Sequence[Any] | None) -> str:
    """A submitted value as text; a dropdown gives a list of the chosen options."""
    if isinstance(value, str):
        return value
    return str(value[0]) if value else ""


class ApplyModal(disnake.ui.Modal):
    """The questions for the applicant; acts only for the member who submits it. The
    service checks everything again, the form may have been open for a while."""

    def __init__(self, ctx: "BotContext") -> None:
        self._ctx = ctx
        super().__init__(
            title=texts.DJ_APPLY_FORM_TITLE,
            custom_id="djapply:form",
            timeout=FORM_TIMEOUT,
            components=[
                disnake.ui.TextDisplay(texts.DJ_APPLY_FORM_INTRO),
                *(
                    disnake.ui.Label(
                        question.label, _field(question), description=question.hint
                    )
                    for question in QUESTIONS
                ),
            ],
        )

    async def callback(self, inter: disnake.ModalInteraction) -> None:
        if await refuse_in_maintenance(inter, self._ctx):
            return
        member = inter.author
        if not isinstance(member, disnake.Member):
            await _reply(inter, texts.DJ_APPLY_UNAVAILABLE)
            return
        answers = {q.key: _answer(inter.values.get(q.key)) for q in QUESTIONS}
        await _call(self._ctx, inter, lambda s: s.apply(member, answers))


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
        service = getattr(self.ctx, "dj_application_service", None)
        # A popup must be the first answer to the press, so this check runs before the defer
        if service is not None and await service.wants_text(member):
            await inter.response.send_modal(ApplyModal(self.ctx))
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
