"""Config — loads all environment variables at startup.

Fails fast with a descriptive message if any required variable is missing.
All secrets (token, API key, DB URL) come exclusively from env vars — never from files.
[Source: architecture.md#Secrets: Environment Variables Only]
"""
import os
import sys
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Config:
    """Immutable configuration loaded from environment variables.

    All required fields are validated at construction time via from_env().
    Optional fields use safe defaults.
    """

    discord_bot_token: str = field(repr=False)
    postgres_url: str = field(repr=False)
    notion_api_key: str = field(repr=False)  # "" = Notion off
    notion_parent_page_id: str  # "" = Notion off
    admin_user_ids: frozenset[int]
    log_level: str
    db_pool_min: int
    db_pool_max: int
    admin_page_password: str = field(default="", repr=False)
    admin_page_port: str = "8080"
    admin_page_https: str = ""
    guild_id: int | None = None  # GUILD_ID: the one server the bot works on (bot/guild.py)

    @property
    def notion_enabled(self) -> bool:
        """True when both Notion settings are present; otherwise the bot runs on Postgres alone."""
        return bool(self.notion_api_key and self.notion_parent_page_id)

    @classmethod
    def from_env(cls) -> "Config":
        """Load config from environment variables.

        Exits immediately with a descriptive message if any required variable is absent.
        All missing variables are reported together so the user can fix all at once.
        """
        missing: list[str] = []

        def require(key: str) -> str:
            val = os.getenv(key, "").strip()
            if not val:
                missing.append(key)
                return ""
            return val

        discord_bot_token = require("DISCORD_BOT_TOKEN")
        postgres_url = require("POSTGRES_URL")
        raw_admin_ids = require("ADMIN_USER_IDS")

        if missing:
            sys.exit(f"Missing required environment variables: {', '.join(missing)}")

        notion_api_key = os.getenv("NOTION_API_KEY", "").strip()
        notion_parent_page_id = os.getenv("NOTION_PARENT_PAGE_ID", "").strip()
        if bool(notion_api_key) != bool(notion_parent_page_id):
            sys.exit("Set both NOTION_API_KEY and NOTION_PARENT_PAGE_ID, or neither")

        try:
            admin_ids = frozenset(
                int(uid.strip()) for uid in raw_admin_ids.split(",") if uid.strip()
            )
        except ValueError:
            sys.exit("ADMIN_USER_IDS must be a comma-separated list of Discord user IDs")
        if not admin_ids:
            sys.exit("ADMIN_USER_IDS must contain at least one valid integer Discord user ID")

        raw_guild_id = os.getenv("GUILD_ID", "").strip()
        if raw_guild_id and not (
            raw_guild_id.isascii() and raw_guild_id.isdigit() and 17 <= len(raw_guild_id) <= 20
        ):
            sys.exit(
                "GUILD_ID must be the ID of your Discord server (17 to 20 digits; in Discord: "
                "right-click the server icon, Copy Server ID), or empty"
            )

        return cls(
            discord_bot_token=discord_bot_token,
            postgres_url=postgres_url,
            notion_api_key=notion_api_key,
            notion_parent_page_id=notion_parent_page_id,
            admin_user_ids=admin_ids,
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            db_pool_min=int(os.getenv("DB_POOL_MIN", "5")),
            db_pool_max=int(os.getenv("DB_POOL_MAX", "20")),
            admin_page_password=os.getenv("ADMIN_PAGE_PASSWORD", "").strip(),
            admin_page_port=os.getenv("ADMIN_PAGE_PORT", "").strip() or "8080",
            admin_page_https=os.getenv("ADMIN_PAGE_HTTPS", "").strip(),
            guild_id=int(raw_guild_id) if raw_guild_id else None,
        )
