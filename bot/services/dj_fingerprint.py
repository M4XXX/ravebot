"""A fingerprint of DJ rows (the shape of bot.db.djs.get_dj_match_rows).

The DJ import stores it at the preview and DjAdminService.edit_dj compares it inside the
write transaction, so a DJ changed in between is not overwritten.
"""
import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any


def dj_fingerprint(rows: Sequence[Mapping[str, Any]]) -> str:
    """What the caller saw of these DJs; a changed DJ gives another value."""
    data = [
        [
            int(r["discord_user_id"]), r["dj_name"], r.get("vrchat_name"),
            r.get("stream_url_primary"), r.get("stream_url_backup"), r.get("discord_name"),
            r.get("logo_hash"),
        ]
        for r in rows
    ]
    return hashlib.sha256(json.dumps(data).encode("utf-8")).hexdigest()
