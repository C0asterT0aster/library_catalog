"""DateTime-Plattform der Library-Catalog-Integration.

Zeitpunkt des zuletzt angelegten Buchs als Entitaet am Library-Device
(ersetzt den freischwebenden input_datetime-Helper). Persistenz im
HA-Store, nicht in library_catalog.db.

Bei der ersten Einrichtung wird ein vorhandener Wert des alten Helpers
einmalig uebernommen (Migration).
"""
from datetime import datetime

from homeassistant.components.datetime import DateTimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .entity_state import EntityStateStore

STATE_KEY = "last_book_added"
LEGACY_HELPER = "input_datetime.last_book_scan_time"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """DateTime-Entitaet des Config Entries erzeugen."""
    state: EntityStateStore = hass.data[DOMAIN][entry.entry_id]["entity_state"]

    # Einmalige Migration aus dem alten Helper.
    if state.get(STATE_KEY) is None:
        legacy = hass.states.get(LEGACY_HELPER)
        if legacy is not None and legacy.state not in ("unknown", "unavailable"):
            parsed = dt_util.parse_datetime(legacy.state)
            if parsed is not None:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
                await state.async_set(STATE_KEY, parsed.isoformat())

    async_add_entities([LibraryLastBookAddedDatetime(entry, state)])


class LibraryLastBookAddedDatetime(DateTimeEntity):
    """Zeitpunkt des letzten Adds (datetime.library_catalog_last_book_added)."""

    _attr_has_entity_name = True
    _attr_name = "Last Book Added"
    _attr_suggested_object_id = "library_catalog_last_book_added"
    _attr_icon = "mdi:clock-outline"

    def __init__(self, entry: ConfigEntry, state: EntityStateStore) -> None:
        self._state = state
        self._attr_unique_id = f"{entry.entry_id}_{STATE_KEY}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
        )

    @property
    def native_value(self) -> datetime | None:
        """Gespeicherter Zeitpunkt (tz-aware) oder None."""
        raw = self._state.get(STATE_KEY)
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None

    async def async_set_datetime(self, value: datetime) -> None:
        """Zeitpunkt setzen (Service datetime.set_datetime)."""
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt_util.get_default_time_zone())
        await self._state.async_set(STATE_KEY, value.isoformat())
        self.async_write_ha_state()
