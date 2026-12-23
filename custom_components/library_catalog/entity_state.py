"""Persistenter Zustand der Library-Catalog-Entitaeten.

Bewusst NICHT in library_catalog.db gespeichert: Das bestehende DB-Schema
bleibt dadurch unveraendert. Die Werte liegen im Home-Assistant-Store
(.storage/library_catalog_entity_state).
"""
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
STORE_KEY = "library_catalog_entity_state"


class EntityStateStore:
    """Haelt die Werte der Integrations-Entitaeten persistent (HA Store)."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store = Store(hass, STORE_VERSION, STORE_KEY)
        self._data: dict[str, Any] = {}

    async def async_load(self) -> None:
        """Gespeicherte Werte laden."""
        data = await self._store.async_load()
        self._data = data if isinstance(data, dict) else {}

    def get(self, key: str, default: Any = None) -> Any:
        """Wert lesen."""
        return self._data.get(key, default)

    async def async_set(self, key: str, value: Any) -> None:
        """Wert speichern."""
        self._data[key] = value
        await self._store.async_save(self._data)
