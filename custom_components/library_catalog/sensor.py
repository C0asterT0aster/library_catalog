"""Sensor-Plattform der Library-Catalog-Integration.

Gesamtzahl der Buecher im Katalog. Die Zahl kommt aus der bestehenden
Datenbank (async_get_book_count) ueber den Coordinator - das DB-Schema
wird nicht veraendert.
"""
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import LibraryCatalogCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Sensor-Entitaeten des Config Entries erzeugen."""
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([LibraryBookCountSensor(data["coordinator"], entry)])


class LibraryBookCountSensor(CoordinatorEntity[LibraryCatalogCoordinator], SensorEntity):
    """Gesamtzahl der Buecher (sensor.library_catalog_book_count)."""

    _attr_has_entity_name = True
    _attr_name = "Book Count"
    _attr_suggested_object_id = "library_catalog_book_count"
    _attr_icon = "mdi:bookshelf"
    _attr_native_unit_of_measurement = "Bücher"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: LibraryCatalogCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_book_count"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
        )

    @property
    def native_value(self) -> int | None:
        """Aktuelle Buchzahl aus dem Coordinator."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.get("book_count")
