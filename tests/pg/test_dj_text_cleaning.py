"""Real-SQL check that DJ text with characters PostgreSQL refuses is cleaned and saved."""
from unittest.mock import AsyncMock, MagicMock, patch

from bot.db import djs
from bot.services import dj_admin as mod
from bot.services.dj_admin import DjAdminService
from tests.conftest import make_real_ctx

MIRA = 333333333333333333


async def test_edit_with_control_characters_saves_the_cleaned_text(pool) -> None:
    await djs.insert_dj(
        pool, discord_user_id=MIRA, dj_name="Mira", vrchat_name=None, logo_url=None,
        stream_url_primary="https://twitch.tv/mira", stream_url_backup=None,
    )
    ctx = make_real_ctx(db=pool)
    ctx.log_service = MagicMock(log_dj_list_change=AsyncMock())
    ctx.management_lineup_service = MagicMock()
    service = DjAdminService(ctx, MagicMock())
    fields = {
        "name": "Mi\x00ra\u202e Two", "vrchat": "V\ud800R\x00", "link": "twitch.tv/\x00two",
    }
    with patch.object(mod, "sync_dj", new=AsyncMock(return_value=True)):
        result = await service.edit_dj(admin_name="A", dj_id=MIRA, fields=fields)
    assert result.ok, result
    row = await djs.get_dj_row(pool, MIRA)
    assert row is not None
    assert (row["dj_name"], row["vrchat_name"], row["stream_url_primary"]) == (
        "Mira Two", "VR", "https://twitch.tv/two"
    )
