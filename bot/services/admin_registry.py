"""AdminRegistry: owners (environment) plus admins added at runtime (database)."""
import asyncio
import logging
from typing import Any

from bot.db.admin_rights import clear_custom, load_custom, load_defaults, save_custom, save_defaults
from bot.db.web_admins import add_web_admin, list_web_admins, remove_web_admin
from bot.services.admin_rights import resolve

logger = logging.getLogger(__name__)


class AdminRegistry:
    def __init__(self, owners: frozenset[int], db: Any) -> None:
        self._owners = frozenset(owners)
        self._db = db
        self._added: list[int] = []
        self._loaded = False
        self._rights_loaded = False
        self._defaults: dict[str, bool] = {}
        self._custom: dict[int, dict[str, bool]] = {}
        # Serializes load, add and remove so a slow load cannot overwrite newer data.
        self._lock = asyncio.Lock()

    @property
    def loaded(self) -> bool:
        return self._loaded

    @property
    def rights_loaded(self) -> bool:
        return self._rights_loaded

    @property
    def owners(self) -> frozenset[int]:
        return self._owners

    @property
    def added(self) -> frozenset[int]:
        return frozenset(self._added)

    def is_owner(self, user_id: int) -> bool:
        return user_id in self._owners

    def is_admin(self, user_id: int) -> bool:
        return user_id in self._owners or user_id in self._added

    def all_ids(self) -> list[int]:
        return sorted(self._owners) + list(self._added)

    def defaults(self) -> dict[str, bool]:
        return dict(self._defaults)

    def custom(self, user_id: int) -> dict[str, bool] | None:
        values = self._custom.get(user_id)
        return None if values is None else dict(values)

    def can(self, user_id: int, key: str) -> bool:
        """Cache only: owners always, admins by their custom set or the defaults.

        Admins are denied until the rights have loaded.
        """
        if user_id in self._owners:
            return True
        if not self._rights_loaded:
            return False
        return resolve(
            is_owner=False,
            is_admin=user_id in self._added,
            custom=self._custom.get(user_id),
            defaults=self._defaults,
            key=key,
        )

    async def load(self) -> None:
        async with self._lock:
            await self._load_locked()

    async def _load_locked(self) -> None:
        """Load the admin list and the rights separately.

        Each part is committed on its own success. A failed part keeps its previous cache and
        leaves its loaded flag as it was (False on a first load), so ensure_loaded() retries.
        """
        try:
            ids = await list_web_admins(self._db)
        except Exception:
            logger.warning("Could not load the added admins; keeping the cache", exc_info=True)
        else:
            self._added = [i for i in dict.fromkeys(ids) if i not in self._owners]
            self._loaded = True
        try:
            defaults = await load_defaults(self._db)
            custom = await load_custom(self._db)
        except Exception:
            logger.warning("Could not load the admin rights; keeping the cache", exc_info=True)
        else:
            self._defaults = dict(defaults)
            self._custom = {u: dict(v) for u, v in custom.items()}
            self._rights_loaded = True

    async def ensure_loaded(self) -> None:
        """Retry load() while the admins or the rights have never loaded. Never raises."""
        async with self._lock:
            if not (self._loaded and self._rights_loaded):
                await self._load_locked()

    async def add(self, user_id: int) -> bool:
        async with self._lock:
            if user_id in self._owners or user_id in self._added:
                return False
            inserted = await add_web_admin(self._db, user_id)
            # An existing row means the id is an admin in the database: cache it either way.
            self._added = [*self._added, user_id]
            if inserted:
                self._custom.pop(user_id, None)
            return inserted

    async def remove(self, user_id: int) -> bool:
        async with self._lock:
            if user_id in self._owners or user_id not in self._added:
                return False
            deleted = await remove_web_admin(self._db, user_id)
            self._added = [i for i in self._added if i != user_id]
            self._custom.pop(user_id, None)
            return deleted

    async def set_defaults(self, values: dict[str, bool]) -> None:
        async with self._lock:
            await save_defaults(self._db, values)
            self._defaults = dict(values)

    async def set_custom(self, user_id: int, values: dict[str, bool]) -> bool:
        async with self._lock:
            saved = await save_custom(self._db, user_id, values)
            if saved:
                self._custom[user_id] = dict(values)
            return saved

    async def clear_custom(self, user_id: int) -> None:
        async with self._lock:
            await clear_custom(self._db, user_id)
            self._custom.pop(user_id, None)
