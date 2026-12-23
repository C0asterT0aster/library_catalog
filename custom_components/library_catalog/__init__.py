"""Library Catalog integration for Home Assistant."""
import logging
import shutil
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.components.webhook import async_register, async_unregister

from .const import DOMAIN, WEBHOOK_ID
from .coordinator import LibraryCatalogCoordinator
from .database import LibraryCatalogDatabase
from .book_service import LibraryBookService
from .entity_state import EntityStateStore
from .webhook import WebhookHandler

_LOGGER = logging.getLogger(__name__)

# Eigene Entitaeten am Library-Device (Werte im HA-Store, DB-Schema
# bleibt unveraendert)
PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.TEXT,
    Platform.NUMBER,
    Platform.DATETIME,
]

# Name der mitgelieferten Package-Datei (im Component-Verzeichnis)
PACKAGE_FILENAME = "package.yaml"
# Ziel im HA-Konfigurationsverzeichnis
PACKAGE_TARGET = "packages/library_catalog.yaml"


def _ensure_package_deployed(hass: HomeAssistant) -> None:
    """Kopiere die mitgelieferte package.yaml nach <config>/packages/.

    HACS installiert nur custom_components/library_catalog/. Damit die
    Helpers, Skripte und Automationen aus der package.yaml automatisch
    geladen werden, wird sie beim ersten Start in das packages/-Verzeichnis
    kopiert (sofern configuration.yaml "!include_dir_merge_named packages"
    enthaelt). Eine bereits vorhandene Datei wird nicht überschrieben —
    bei Abweichung zur mitgelieferten Version wird eine persistente
    Benachrichtigung ausgegeben.
    """
    source = Path(__file__).parent / PACKAGE_FILENAME
    target = Path(hass.config.path(PACKAGE_TARGET))

    if not source.exists():
        _LOGGER.warning("Bundled %s not found in component directory", PACKAGE_FILENAME)
        return

    if target.exists():
        # Vorhandene Datei nicht überschreiben, aber auf Abweichung prüfen
        try:
            if source.read_text(encoding="utf-8") != target.read_text(encoding="utf-8"):
                _LOGGER.info(
                    "Bundled package.yaml differs from %s — manual update recommended",
                    target,
                )
                hass.async_create_task(
                    hass.components.persistent_notification.async_create(
                        "Die mitgelieferte library_catalog package.yaml wurde "
                        "aktualisiert. Bitte vergleiche "
                        "`custom_components/library_catalog/package.yaml` mit "
                        "`packages/library_catalog.yaml` und übernimm die "
                        "Änderungen manuell.",
                        title="Library Catalog: Package-Update verfügbar",
                        notification_id="library_catalog_package_update",
                    )
                )
        except OSError as err:
            _LOGGER.warning("Could not compare package.yaml versions: %s", err)
        return

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        _LOGGER.info(
            "Deployed %s to %s — restart Home Assistant to load the package",
            PACKAGE_FILENAME,
            target,
        )
    except OSError as err:
        _LOGGER.error("Failed to deploy package.yaml: %s", err)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Library Catalog integration."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Library Catalog from a config entry."""
    _LOGGER.info("Setting up Library Catalog integration")

    # Package-YAML (Helpers/Skripte/Automationen) nach packages/ deployen
    _ensure_package_deployed(hass)

    # Initialize database
    try:
        db_path = Path(hass.config.path())
        database = LibraryCatalogDatabase(db_path)
        await database.async_initialize()
    except Exception as err:
        _LOGGER.error("Failed to initialize database: %s", err)
        raise ConfigEntryNotReady(f"Database initialization failed: {err}") from err

    # Create book service (business logic layer)
    book_service = LibraryBookService(hass, database)

    # Create coordinator
    coordinator = LibraryCatalogCoordinator(hass, entry, database)
    await coordinator.async_config_entry_first_refresh()

    # Store coordinator, database, and book service
    hass.data[DOMAIN][entry.entry_id] = {
        "coordinator": coordinator,
        "database": database,
        "book_service": book_service,
    }

    # Persistenter Zustand der eigenen Entitaeten (HA Store - das Schema
    # von library_catalog.db bleibt dadurch unveraendert)
    entity_state = EntityStateStore(hass)
    await entity_state.async_load()
    hass.data[DOMAIN][entry.entry_id]["entity_state"] = entity_state

    # Eigene Entitaeten (Sensor/Text/Number/DateTime) am Library-Device
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Register services (only once, not per entry)
    if len(hass.data[DOMAIN]) == 1:
        from .services import async_setup_services
        await async_setup_services(hass)
        _LOGGER.info("Services registered")

        # Register auto-setup service
        from .setup_service import async_setup_automation_service
        await async_setup_automation_service(hass)
        _LOGGER.info("Auto-setup service registered")

    # Set up webhook for barcode scanning
    webhook_handler = WebhookHandler(hass)
    async_register(
        hass,
        DOMAIN,
        "Library Catalog Scanner",
        WEBHOOK_ID,
        webhook_handler.handle_barcode,
    )
    _LOGGER.info("Webhook registered at /api/webhook/%s", WEBHOOK_ID)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.info("Unloading Library Catalog integration")

    # Eigene Entitaeten entladen
    await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Unregister webhook
    async_unregister(hass, WEBHOOK_ID)

    # Close database
    data = hass.data[DOMAIN].pop(entry.entry_id)
    database = data["database"]
    await database.async_close()

    # Unregister services if this was the last entry
    if not hass.data[DOMAIN]:
        from .services import async_unload_services
        await async_unload_services(hass)
        _LOGGER.info("Services unregistered")

    return True
