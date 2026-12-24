"""Outreach service — gap detection and sequence lifecycle management.

Handles: FR25–30 — DJ queue logic, cooldown checks, contact sequencing.
Story 5.1 scope: gap detection, sequence upsert/complete, cooldown gating.
Story 5.2 scope: DJ selection and DM delivery (extend this service).

[Source: architecture.md#Scheduled Work: disnake tasks.loop]
[Source: architecture.md#Stateless Services: All Per-User State in PostgreSQL]
[Source: architecture.md#Cog Responsibility Boundary]
"""
import datetime
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import disnake

from bot.db import events as db_events
from bot.db.config import get_value
from bot.db.djs import get_active_booking_djs, get_dj_by_discord_id
from bot.db.djs import update_last_contacted_at as update_dj_last_contacted_at
from bot.db.outreach import (
    claim_outreach_contact,
    get_contacted_discord_ids,
    get_sequence,
    get_waiting_discord_ids,
    mark_sequence_complete,
    mark_sequence_exhausted,
    reactivate_sequence,
    record_outreach_contact,
    update_last_contact_at,
    update_outreach_contact_status,
    upsert_sequence,
)
from bot.notion.models import FINISHED_STATUSES, EventInfo
from bot.services.lineup import future_events
from bot.timezone import local_today
from bot.ui import texts

if TYPE_CHECKING:
    from bot.log import AdminLogService

logger = logging.getLogger(__name__)

_DEFAULT_OUTREACH_DAYS = 14
_DEFAULT_COOLDOWN_HOURS = 12
_INVITE_LIFETIME_HOURS = 12  # matches the OutreachView timeout

OUTREACH_ENABLED_KEY = "outreach_enabled"


def parse_outreach_enabled(raw: str | None) -> bool:
    """Missing or anything other than "false" means on."""
    return raw is None or raw.strip().lower() != "false"


async def outreach_enabled(db: Any, guild_id: int) -> bool:
    """Global switch for automatic invite DMs. Read fresh on every call; default on."""
    return parse_outreach_enabled(await get_value(db, guild_id, OUTREACH_ENABLED_KEY))


@dataclass(frozen=True)
class InviteResult:
    """The private reply to the organizer; `summary` is the history line of an invite that
    was made (None: refused, nothing changed)."""

    reply: str
    summary: str | None = None


class OutreachService:
    """Stateless outreach logic — gap detection, sequence lifecycle, cooldown enforcement.

    Constructor mirrors LineupService: bot, db, log_service.
    All per-event state is stored in the outreach_sequences table — never in instance vars.

    [Source: bot/services/lineup.py — constructor pattern]
    [Source: architecture.md#Stateless Services: All Per-User State in PostgreSQL]
    """

    def __init__(
        self,
        bot: Any,
        db: Any,
        log_service: "AdminLogService",
    ) -> None:
        self.bot = bot
        self.db = db
        self.log_service = log_service

    @staticmethod
    def _open_slots(event: EventInfo) -> int:
        """Open slots among 1..slot_count (a DJ with two slots counts two).

        Uses resolved_slots like the booking views: a duplicate row or a row above
        slot_count never counts as a filled slot.
        """
        rows = event.resolved_slots()
        filled = sum(
            1
            for number in range(1, event.slot_count + 1)
            if rows.get(number) is not None and rows[number].dj_page_id is not None
        )
        return event.slot_count - filled

    async def run_gap_detection(self, guild_id: int) -> list[EventInfo]:
        """Detect events with open slots within the outreach window.

        Returns a list of typed events that are ready for outreach:
          - event is within the outreach window (now <= event_date <= now + outreach_days)
          - event has at least one open slot (slot_count - filled slot rows > 0)
          - outreach sequence is active (status == 'active')
          - cooldown has elapsed (last_contact_at is NULL or > cooldown_hours ago)

        Story 5.2 iterates this list to select DJs and send outreach DMs.

        Open slot formula is identical to _filter_events_with_open_slots() in views.py
        to ensure consistent slot counting across the codebase.

        [Source: epics.md#Story 5.1 AC1–AC4]
        [Source: bot/ui/views.py:728 — _filter_events_with_open_slots formula]
        [Source: architecture.md#Cog Responsibility Boundary]
        """
        # Read config from DB with integer defaults
        try:
            days_raw = await get_value(self.db, guild_id, "outreach_days_before")
            outreach_days = int(days_raw) if days_raw is not None else _DEFAULT_OUTREACH_DAYS
        except Exception:  # a bad value or a database error: use the default
            outreach_days = _DEFAULT_OUTREACH_DAYS

        try:
            hours_raw = await get_value(self.db, guild_id, "outreach_cooldown_hours")
            cooldown_hours = int(hours_raw) if hours_raw is not None else _DEFAULT_COOLDOWN_HOURS
        except Exception:  # a bad value or a database error: use the default
            cooldown_hours = _DEFAULT_COOLDOWN_HOURS

        # Fetch all future events (AC1)
        try:
            events = await db_events.list_events(self.db)
        except Exception as exc:
            logger.warning("OutreachService.run_gap_detection: list_events failed: %s", exc)
            return []

        now_utc = datetime.datetime.now(datetime.UTC)
        window_end = now_utc + datetime.timedelta(days=outreach_days)
        ready: list[EventInfo] = []

        for event in events:
            event_id = event.page_id
            if not event_id:
                continue

            # A done or canceled event needs no DJs: stop its outreach, start none
            if event.status in FINISHED_STATUSES:
                try:
                    seq = await get_sequence(self.db, event_id)
                    if seq is not None and seq["status"] == "active":
                        await mark_sequence_complete(self.db, event_id)
                except Exception as exc:
                    logger.warning(
                        "OutreachService: error closing the sequence of %s: %s", event_id, exc
                    )
                continue

            # Event time = start of the first slot — skip if outside window (AC1)
            event_dt = event.slot_start(0)
            if not (now_utc <= event_dt <= window_end):
                continue

            open_slots = self._open_slots(event)

            # AC4: all slots filled — mark active sequence complete
            if open_slots <= 0:
                try:
                    seq = await get_sequence(self.db, event_id)
                    if seq is not None and seq["status"] == "active":
                        await mark_sequence_complete(self.db, event_id)
                        logger.info(
                            "OutreachService: event %s fully booked — sequence marked complete",
                            event_id,
                        )
                except Exception as exc:
                    logger.warning(
                        "OutreachService: error marking sequence complete for %s: %s",
                        event_id,
                        exc,
                    )
                continue

            # AC2: open slots — ensure sequence row exists (idempotent)
            try:
                await upsert_sequence(self.db, event_id)
                seq = await get_sequence(self.db, event_id)
            except Exception as exc:
                logger.warning(
                    "OutreachService: DB error for event %s: %s", event_id, exc
                )
                continue

            if seq is None:
                # Should not happen after upsert; guard defensively
                continue

            # Skip complete sequences — no open slots, nothing to do
            if seq["status"] == "complete":
                continue

            # AC3: for exhausted sequences, check if new DJs joined since exhaustion
            if seq["status"] == "exhausted":
                try:
                    all_active = await get_active_booking_djs(self.db)
                    already_contacted = set(
                        await get_contacted_discord_ids(self.db, event_id)
                    )
                    new_eligible = await self._not_yet_asked(
                        event, all_active, already_contacted
                    )
                except Exception as exc:
                    logger.warning(
                        "OutreachService.run_gap_detection: AC3 check failed for %s: %s",
                        event_id,
                        exc,
                    )
                    continue

                if not new_eligible:
                    continue  # No new DJs — stay exhausted

                # New DJs available — reactivate and fall through to cooldown check
                try:
                    await reactivate_sequence(self.db, event_id)
                    seq = await get_sequence(self.db, event_id)
                    if seq is None:
                        continue
                except Exception as exc:
                    logger.warning(
                        "OutreachService.run_gap_detection: failed to reactivate %s: %s",
                        event_id,
                        exc,
                    )
                    continue
                logger.info(
                    "OutreachService.run_gap_detection: exhausted sequence %s reactivated"
                    " — %d new eligible DJ(s)",
                    event_id,
                    len(new_eligible),
                )
                # Fall through to cooldown check with refreshed seq

            # AC3: cooldown check — skip if last_contact_at is within cooldown window
            last_contact = seq.get("last_contact_at")
            if last_contact is not None:
                if last_contact.tzinfo is None:
                    last_contact = last_contact.replace(tzinfo=datetime.UTC)
                elapsed = now_utc - last_contact
                if elapsed < datetime.timedelta(hours=cooldown_hours):
                    continue  # within cooldown — skip this cycle

            # Event is ready: new sequence (last_contact_at NULL) or past cooldown
            ready.append(event)

        logger.info(
            "OutreachService.run_gap_detection: %d event(s) ready for outreach"
            " (window=%dd, cooldown=%dh)",
            len(ready),
            outreach_days,
            cooldown_hours,
        )
        return ready

    async def _not_yet_asked(
        self, event: EventInfo, djs: list, contacted: set
    ) -> list:
        """DJs who can still be invited to this event.

        Reactivation and inviting must use the same rule, or an exhausted sequence
        is reactivated and reported again on every cycle.
        """
        from bot.policy import at_slot_limit, current_rules

        # DJs already playing at this event are not invited to it again
        booked_here = {slot.discord_id for slot in event.slots if slot.discord_id is not None}
        rules = await current_rules(self.db, self.bot)
        # DJs at the slot limit for this event would be refused: skip them
        return [
            dj for dj in djs
            if dj["discord_user_id"] not in contacted
            and dj["discord_user_id"] not in booked_here
            and not at_slot_limit(event, dj["discord_user_id"], rules)
        ]

    async def contact_next_dj(self, event: EventInfo, guild_id: int, ctx: "Any") -> bool:
        """Select next eligible DJ and send proactive outreach DM.

        Returns True if a DJ was selected (regardless of DM success/failure), or if
        the remaining DJs are all waiting on another invite (retried next cycle).
        Returns False if no eligible DJs remain (all active DJs contacted in
        this sequence) — caller should check exhaustion for Story 5.3.

        A DJ gets one invite at a time: while an invite to any event is unanswered
        (status 'sent', younger than the button lifetime), they are skipped.

        DJ selection: active_booking=true, not yet in outreach_contacts for
        this event, ordered by last_contacted_at ASC NULLS FIRST (cross-sequence
        fairness — DJs never contacted anywhere get priority).

        ctx: BotContext — passed from OutreachCog for user lock access.

        [Source: epics.md#Story 5.2 AC1–AC5]
        [Source: architecture.md#Stateless Services: All Per-User State in PostgreSQL]
        """
        from bot.ui.embeds import LineupUpdateEmbed
        from bot.ui.views import OutreachView

        event_id = event.page_id
        if not event_id:
            return False

        # Fetch active DJs (ordered by last_contacted_at ASC NULLS FIRST)
        try:
            all_active = await get_active_booking_djs(self.db)
            already_contacted = set(await get_contacted_discord_ids(self.db, event_id))
            waiting = set(await get_waiting_discord_ids(self.db, _INVITE_LIFETIME_HOURS))
        except Exception as exc:
            logger.warning("OutreachService.contact_next_dj: DB error: %s", exc)
            return False

        not_yet_asked = await self._not_yet_asked(event, all_active, already_contacted)
        if not not_yet_asked:
            logger.info(
                "OutreachService.contact_next_dj: no eligible DJs for event %s — all contacted",
                event_id,
            )
            return False
        eligible = [dj for dj in not_yet_asked if dj["discord_user_id"] not in waiting]
        if not eligible:
            logger.info(
                "OutreachService.contact_next_dj: event %s waits, the remaining DJs have an"
                " unanswered invite",
                event_id,
            )
            return True

        dj = eligible[0]
        discord_user_id = dj["discord_user_id"]
        dj_name = dj.get("dj_name", str(discord_user_id))

        # Record contact attempt BEFORE sending (idempotent if this cycle retries)
        try:
            await record_outreach_contact(self.db, event_id, discord_user_id)
        except Exception as exc:
            logger.warning(
                "OutreachService.contact_next_dj: failed to record contact for %s: %s",
                discord_user_id,
                exc,
            )
            return False

        # Get Discord User object
        user = self.bot.get_user(discord_user_id)
        if user is None:
            logger.warning(
                "OutreachService.contact_next_dj: user %s not found in cache — marking unreachable",
                discord_user_id,
            )
            await self._mark_unreachable(
                event_id, discord_user_id, dj_name, reason="User not in bot cache",
                event_name=event.event_id, blocked=False,
            )
            return True

        embed = LineupUpdateEmbed(event)
        view = OutreachView(ctx=ctx, event=event, discord_user_id=discord_user_id)
        opener = texts.invite_opener(texts.event_name(event))

        # Send DM
        try:
            await user.send(content=opener, embed=embed, view=view)
        except disnake.Forbidden:
            await self._mark_unreachable(
                event_id, discord_user_id, dj_name, reason="DMs blocked",
                event_name=event.event_id, blocked=True,
            )
            return True
        except Exception as exc:
            logger.warning(
                "OutreachService.contact_next_dj: DM send failed for %s: %s",
                discord_user_id,
                exc,
            )
            return True

        # DM sent — update timestamps
        try:
            await update_last_contact_at(self.db, event_id)
            await update_dj_last_contacted_at(self.db, discord_user_id)
        except Exception as exc:
            logger.warning(
                "OutreachService.contact_next_dj: timestamp update failed: %s", exc
            )

        logger.info(
            "OutreachService.contact_next_dj: DM sent to DJ %s (%s) for event %s",
            dj_name,
            discord_user_id,
            event_id,
        )
        return True

    async def invite_dj(
        self, event_name: str, member: Any, invited_by: str, ctx: "Any"
    ) -> InviteResult:
        """/invite dj: send one DJ the slot invite for one event, on an organizer's order.

        The contact counts as "already asked", so automatic invites leave this DJ alone for
        the event. The automatic queue and the time of the next automatic invite stay as
        they are, and the switch for automatic invites does not apply.
        """
        from bot.policy import at_slot_limit, current_rules
        from bot.ui.embeds import LineupUpdateEmbed
        from bot.ui.views import OutreachView

        row = await get_dj_by_discord_id(self.db, member.id)
        if row is None:
            return InviteResult(texts.invite_not_a_dj(member.display_name))
        name = row["dj_name"]
        wanted = event_name.strip().casefold()
        events = future_events(await db_events.list_events(self.db), local_today())
        event = next((e for e in events if e.event_id.casefold() == wanted), None)
        if event is None or not event.page_id:
            return InviteResult(texts.INVITE_NO_EVENT)
        if self._open_slots(event) <= 0:
            return InviteResult(texts.invite_event_full(event.event_id))
        if any(slot.discord_id == member.id for slot in event.slots):
            return InviteResult(texts.invite_already_playing(name, event.event_id))
        if at_slot_limit(event, member.id, await current_rules(self.db, self.bot)):
            return InviteResult(texts.invite_at_limit(name))

        await upsert_sequence(self.db, event.page_id)
        if not await claim_outreach_contact(self.db, event.page_id, member.id):
            return InviteResult(texts.invite_already_asked(name, event.event_id))

        summary = f"invited {name} to {event.event_id}"
        view = OutreachView(
            ctx=ctx, event=event, discord_user_id=member.id,
            invited_by=invited_by, dj_name=name,
        )
        try:
            await member.send(
                content=texts.invite_opener(texts.event_name(event)),
                embed=LineupUpdateEmbed(event),
                view=view,
            )
        except Exception:
            logger.warning("OutreachService.invite_dj: DM to %s failed", member.id, exc_info=True)
            view.stop()
            await update_outreach_contact_status(
                self.db, event.page_id, member.id, "unreachable"
            )
            return InviteResult(
                texts.invite_not_delivered(name), f"{summary} (DM not delivered)"
            )
        return InviteResult(texts.invite_sent(name, event.event_id), summary)

    async def handle_exhaustion(self, event: EventInfo, guild_id: int) -> None:  # noqa: ARG002
        """Check outreach exhaustion and post ERR_OUTREACH_EXHAUSTED if warranted.

        guild_id is accepted for API consistency with other service methods and
        future config-driven behaviour (per-guild outreach settings).

        Called by OutreachCog._outreach_check() when contact_next_dj() returns False
        (no eligible DJs remain for this event's sequence).

        Guards against duplicate alerts: only acts when sequence status == 'active'.
        After marking exhausted, run_gap_detection() will skip this sequence on
        subsequent cycles unless a new DJ opts in (AC3 reactivation in run_gap_detection).

        [Source: epics.md#Story 5.3 AC1, AC2]
        [Source: architecture.md#Error Routing: Centralized AdminLogService]
        [Source: architecture.md#Stateless Services: All Per-User State in PostgreSQL]
        """
        from bot.ui.embeds import ErrorCode

        event_id = event.page_id
        if not event_id:
            return

        # AC2: only proceed if sequence is still 'active' — prevents duplicate alert
        try:
            seq = await get_sequence(self.db, event_id)
        except Exception as exc:
            logger.warning(
                "OutreachService.handle_exhaustion: DB error fetching seq: %s", exc
            )
            return

        if seq is None or seq["status"] != "active":
            return  # Already exhausted, complete, or no sequence

        open_slots = self._open_slots(event)

        if open_slots <= 0:
            # Race: slots filled between contact_next_dj call and here — no alert needed
            return

        # Count DJs contacted in this sequence for the alert message
        try:
            contacted_ids = await get_contacted_discord_ids(self.db, event_id)
            djs_contacted_count = len(contacted_ids)
        except Exception as exc:
            logger.warning(
                "OutreachService.handle_exhaustion: DB error counting contacts: %s", exc
            )
            djs_contacted_count = 0

        # Mark sequence exhausted BEFORE alerting (prevents race on rapid task cycles)
        try:
            await mark_sequence_exhausted(self.db, event_id)
        except Exception as exc:
            logger.warning(
                "OutreachService.handle_exhaustion: failed to mark exhausted: %s", exc
            )
            return

        # Build alert context from event
        event_name = event.event_id or event_id

        if djs_contacted_count == 0:
            asked = "No DJ in the pool can be asked"
        elif djs_contacted_count == 1:
            asked = "The only DJ in the pool was asked"
        else:
            asked = f"All {djs_contacted_count} DJs in the pool were asked"

        # Post ERR_OUTREACH_EXHAUSTED to admin log (AC1)
        if self.log_service is not None:
            try:
                await self.log_service.post_error(
                    error_code=ErrorCode.ERR_OUTREACH_EXHAUSTED,
                    trigger=(
                        f"{asked} about "
                        f"{event_name}, and {open_slots} "
                        f"{'slot is' if open_slots == 1 else 'slots are'} still open."
                    ),
                    action_taken="The bot will not ask again for this event.",
                    manual_action=(
                        "Ask DJs yourself or add new DJs to the pool. A new DJ joining "
                        "the pool starts another round of invites."
                    ),
                )
            except Exception as exc:
                logger.warning(
                    "OutreachService.handle_exhaustion: post_error failed: %s", exc
                )

        logger.info(
            "OutreachService.handle_exhaustion: event %s exhausted — "
            "%d open slot(s), %d DJ(s) contacted",
            event_id,
            open_slots,
            djs_contacted_count,
        )

    async def _mark_unreachable(
        self,
        event_id: str,
        discord_user_id: int,
        dj_name: str,
        reason: str,
        event_name: str | None = None,
        blocked: bool = True,
    ) -> None:
        """Mark a DJ as unreachable and post ERR_DM_FAILED to admin log."""
        from bot.ui.embeds import ErrorCode

        try:
            await update_outreach_contact_status(
                self.db, event_id, discord_user_id, "unreachable"
            )
        except Exception as exc:
            logger.warning("_mark_unreachable: DB update failed: %s", exc)

        if self.log_service is not None:
            logger.warning(
                "Outreach DM to %s (%s) for event %s failed: %s",
                dj_name, discord_user_id, event_id, reason,
            )
            what = event_name or "an event"
            if blocked:
                trigger = (
                    f"The invite to {dj_name} for {what} could not be delivered "
                    "because their DMs are closed."
                )
                todo = texts.dm_failed_todo(dj_name)
            else:
                trigger = (
                    f"The invite to {dj_name} for {what} could not be delivered "
                    "because the bot cannot find them on the server."
                )
                todo = f"Check that {texts.escape_text(dj_name)} is still on the server."
            await self.log_service.post_error(
                error_code=ErrorCode.ERR_DM_FAILED,
                trigger=trigger,
                action_taken="The bot skips them and asks the next DJ.",
                manual_action=todo,
            )
