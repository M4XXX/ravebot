"""Idle, maintenance and admin-right gates shared by the views and the admin check."""
import logging
from typing import Any

import disnake

from bot.services import activation
from bot.ui import texts

logger = logging.getLogger(__name__)

IDLE_REPLY = "I can't answer right now. Please try again later."
ADMIN_IDLE_REPLY = "The bot is not active yet. Run /setup to finish the setup."
STARTUP_ADMIN_DM = "RaveBot is not set up yet. Run /setup in the channel where you want to do it."


NOT_YOUR_MENU = "This menu belongs to someone else."


async def _reply(
    interaction: disnake.MessageInteraction | disnake.ModalInteraction, text: str
) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except disnake.HTTPException:
        pass


async def refuse_in_maintenance(inter: Any, ctx: Any) -> bool:
    """While an import replaces the data: answer MAINTENANCE privately and return True."""
    if not getattr(ctx, "maintenance", None):
        return False
    await _reply(inter, texts.MAINTENANCE)
    return True


async def has_right(ctx: Any, user_id: int, key: str, *, retry: bool = True) -> bool:
    """The admin right `key` from the registry cache; no answer is sent.

    With `retry`, an admin whose rights have not loaded yet (database hiccup) triggers a
    retry load first. Owners always pass; non-admins never do.
    """
    admins = getattr(ctx, "admins", None)
    if retry and admins is not None and admins.is_admin(user_id) and not admins.rights_loaded:
        try:
            await admins.ensure_loaded()
        except Exception:
            logger.warning("Loading the admin rights failed", exc_info=True)
    return bool(ctx.can(user_id, key))


async def require_right(
    ctx: Any,
    inter: Any,
    key: str | tuple[str, ...],
    *,
    retry: bool = True,
    non_admin_text: str | None = None,
) -> bool:
    """The one gate for admin rights (commands, views, popups): True if the author may.

    `key` is one right or a tuple of rights that must all be on. Otherwise the author gets
    one private answer and False: a blocked admin the RIGHT_DENIED text (logged at INFO
    with user id and key), anyone else `non_admin_text` (default: the plain permission
    text). `retry=False` skips the retry load (the caller has just run it). Views call it
    at click or submit time, so a right switched off after the view was sent applies.
    """
    user_id = inter.author.id
    keys = (key,) if isinstance(key, str) else key
    if not keys:
        raise ValueError("require_right needs at least one right")
    one = keys[0]
    for one in keys:
        if not await has_right(ctx, user_id, one, retry=retry):
            break
        retry = False  # loaded once is enough
    else:
        return True
    if ctx.is_admin(user_id):
        logger.info("Admin %s was refused: the right %r is off", user_id, one)
        await _reply(inter, texts.RIGHT_DENIED)
    else:
        await _reply(inter, non_admin_text or texts.SETUP_NO_PERMISSION)
    return False


class GatedView(disnake.ui.View):
    """A view whose controls only work while the bot is active.

    While idle every interaction gets IDLE_REPLY privately and is blocked. The view
    finds the database through its `ctx` or `_ctx` attribute.
    """

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        # A per-user view (booking, cancelling, an invite) answers its owner only
        owner = getattr(self, "_user_id", None) or getattr(self, "_discord_user_id", None)
        author = getattr(getattr(interaction, "author", None), "id", None)
        if isinstance(owner, int) and isinstance(author, int) and author != owner:
            await _reply(interaction, NOT_YOUR_MENU)
            return False
        ctx = getattr(self, "ctx", None) or getattr(self, "_ctx", None)
        db = getattr(ctx, "db", None)
        bot = getattr(interaction, "bot", None) or getattr(interaction, "client", None)
        try:
            if await activation.bot_is_active(bot, db):
                return True
        except Exception:
            logger.warning("GatedView: could not read the activation state", exc_info=True)
        # Blocked: a flow held by this view ends here, so the user is not stuck with it
        release = getattr(self, "_release_flow", None)
        if callable(release):
            release()
        await _reply(interaction, IDLE_REPLY)
        return False
