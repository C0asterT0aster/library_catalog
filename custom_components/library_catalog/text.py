"""Text-Plattform der Library-Catalog-Integration.

Ersetzt die bisher freischwebenden input_text-Helper fuer Notify-Ziel und
Standort (Raum/Regal/Fach) durch Entitaeten am Library-Device. Bewusst als
Freitext (wie die bisherigen Helper), da die tatsaechlich genutzten Werte
(z. B. "1vonOben") nicht in feste Optionslisten passen. Werte werden im
HA-Store persistiert, nicht in library_catalog.db.

Bei der ersten Einrichtung werden vorhandene Werte der alten Helper
einmalig uebernommen (Migration), solange diese noch existieren.
"""
from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity_state import EntityStateStore

# (key, name, suggested_object_id, icon, default, legacy_helper)
TEXT_ENTITIES = (
    (
        "notify_target",
        "Notify Target",
        "library_catalog_notify_target",
        "mdi:book-arrow-right",
        "",
        "input_text.book_notify_target",
    ),
    (
        "scan_room",
        "Location Room",
        "library_catalog_room",
        "mdi:home",
        "Living Room",
        "input_text.book_scan_room",
    ),
    (
        "scan_shelf",
        "Location Shelf",
        "library_catalog_shelf",
        "mdi:bookshelf",
        "Shelf 1",
        "input_text.book_scan_shelf",
    ),
    (
        "scan_compartment",
        "Location Compartment",
        "library_catalog_compartment",
        "mdi:book-open-variant",
        "Top",
        "input_text.book_scan_compartment",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Text-Entitaeten des Config Entries erzeugen."""
    state: EntityStateStore = hass.data[DOMAIN][entry.entry_id]["entity_state"]
    entities = []
    for key, name, suggested_id, icon, default, legacy_helper in TEXT_ENTITIES:
        # Einmalige Migration: Wert aus dem alten Helper uebernehmen,
        # solange dieser noch existiert und noch kein eigener Wert vorliegt.
        if state.get(key) is None:
            legacy = hass.states.get(legacy_helper)
            if legacy is not None and legacy.state not in (
                "",
                "unknown",
                "unavailable",
            ):
                await state.async_set(key, legacy.state)
        entities.append(
            LibraryTextEntity(entry, state, key, name, suggested_id, icon, default)
        )
    async_add_entities(entities)


class LibraryTextEntity(TextEntity):
    """Freitext-Entitaet am Library-Device (Notify-Ziel, Standort)."""

    _attr_has_entity_name = True
    _attr_native_max = 255

    def __init__(
        self,
        entry: ConfigEntry,
        state: EntityStateStore,
        key: str,
        name: str,
        suggested_object_id: str,
        icon: str,
        default: str,
    ) -> None:
        self._state = state
        self._key = key
        self._default = default
        self._attr_name = name
        self._attr_suggested_object_id = suggested_object_id
        self._attr_icon = icon
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
        )

    @property
    def native_value(self) -> str:
        """Aktueller Wert (Default, wenn noch nichts gespeichert)."""
        value = self._state.get(self._key)
        return self._default if value is None else str(value)

    async def async_set_value(self, value: str) -> None:
        """Wert setzen (Service text.set_value)."""
        await self._state.async_set(self._key, value)
        self.async_write_ha_state()
