"""Number-Plattform der Library-Catalog-Integration.

"Heute angelegt"-Zaehler als Entitaet am Library-Device (ersetzt den
freischwebenden input_number-Helper). Die Zaehl-Logik (Reset bei
Session-Start, Inkrement beim Event library_catalog_book_added) bleibt
wie bisher in Skript/Automation im Package und setzt diesen Wert ueber
den Service number.set_value. Persistenz im HA-Store, nicht in
library_catalog.db.

Bei der ersten Einrichtung wird ein vorhandener Wert des alten Helpers
einmalig uebernommen (Migration).
"""
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity_state import EntityStateStore

STATE_KEY = "books_added_today"
LEGACY_HELPER = "input_number.books_scanned_today"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Number-Entitaet des Config Entries erzeugen."""
    state: EntityStateStore = hass.data[DOMAIN][entry.entry_id]["entity_state"]

    # Einmalige Migration aus dem alten Helper.
    if state.get(STATE_KEY) is None:
        legacy = hass.states.get(LEGACY_HELPER)
        if legacy is not None and legacy.state not in ("unknown", "unavailable"):
            try:
                await state.async_set(STATE_KEY, int(float(legacy.state)))
            except (ValueError, TypeError):
                pass

    async_add_entities([LibraryBooksAddedTodayNumber(entry, state)])


class LibraryBooksAddedTodayNumber(NumberEntity):
    """Zaehler 'Heute angelegt' (number.library_catalog_books_added_today)."""

    _attr_has_entity_name = True
    _attr_name = "Books Added Today"
    _attr_suggested_object_id = "library_catalog_books_added_today"
    _attr_icon = "mdi:counter"
    _attr_native_min_value = 0
    _attr_native_max_value = 1000
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, entry: ConfigEntry, state: EntityStateStore) -> None:
        self._state = state
        self._attr_unique_id = f"{entry.entry_id}_{STATE_KEY}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
        )

    @property
    def native_value(self) -> float:
        """Aktueller Zaehlerstand."""
        value = self._state.get(STATE_KEY)
        return float(value) if value is not None else 0.0

    async def async_set_native_value(self, value: float) -> None:
        """Zaehlerstand setzen (Service number.set_value)."""
        await self._state.async_set(STATE_KEY, int(value))
        self.async_write_ha_state()
