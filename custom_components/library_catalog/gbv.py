"""GBV / K10plus SRU client for fetching book metadata.

Queries the free SRU interface of the Gemeinsamer Verbundkatalog (GVK)
at the K10plus SRU server: https://sru.k10plus.de/gvk (documented in the
K10plus wiki; the older sru.gbv.de address from 2018-era VZG docs is
outdated). No API key required. The GVK aggregates the catalogs of
German academic and national libraries and is a good second
German-language source behind the DNB.

Robustness: since SRU index names and record schemas differ between
K10plus databases, the client tries the documented ISBN search keys
(pica.isb first, pica.isn as fallback) and record schemas (mods first,
oai_dc as fallback). The first attempt that returns a record wins.

Uses Home Assistant's shared aiohttp session. Failures raise the same
exception types as the other providers, so the metadata provider chain
can simply fall through to the next provider.
"""
from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET

from aiohttp import ClientError, ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .models import BookData
from .validation import ISBNValidator, ValidationError

_LOGGER = logging.getLogger(__name__)

# Endpoint and behavior settings (kept local to avoid patching const.py;
# move these to const.py when contributing upstream).
GBV_API_URL = "https://sru.k10plus.de/gvk"
GBV_TIMEOUT = 10  # seconds
GBV_RETRIES = 2
GBV_RETRY_DELAY = 1  # seconds

# Search keys (documented: pica.isb for ISBN, e.g. K10plus SRU examples;
# pica.isn from the older VZG introduction as fallback)
GBV_ISBN_INDEXES = ("pica.isb", "pica.isn")
# Record schemas to try, in order
GBV_RECORD_SCHEMAS = ("mods", "oai_dc")

# XML namespaces used by the SRU response
NS = {
    "srw": "http://www.loc.gov/zing/srw/",
    "mods": "http://www.loc.gov/mods/v3",
    "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/",
    "dc": "http://purl.org/dc/elements/1.1/",
}

# ISO 639-2 (bibliographic) -> ISO 639-1
LANGUAGE_MAP = {
    "ger": "de",
    "eng": "en",
    "fre": "fr",
    "fra": "fr",
    "spa": "es",
    "ita": "it",
    "nld": "nl",
    "por": "pt",
    "pol": "pl",
    "rus": "ru",
    "swe": "sv",
    "dan": "da",
    "nor": "no",
    "fin": "fi",
    "tur": "tr",
    "gre": "el",
}


def _has_diagnostics(root: ET.Element) -> bool:
    """Check whether an SRU response contains a diagnostic message."""
    for el in root.iter():
        if el.tag.endswith("}diagnostics") or el.tag.endswith("}diagnostic"):
            return True
    return False


class GBVClient:
    """Async client for the K10plus GVK SRU interface (MODS with fallbacks)."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the GBV client with the shared aiohttp session."""
        self._hass = hass
        self._session = async_get_clientsession(hass)

    async def fetch_book_metadata(self, isbn_input: str) -> BookData:
        """Fetch book metadata from GVK by ISBN.

        Args:
            isbn_input: ISBN-10 or ISBN-13 (with or without hyphens/spaces)

        Returns:
            BookData object with normalized metadata

        Raises:
            ISBNValidationError: If ISBN format is invalid
            BookNotFoundError: If book is not found in GVK
            NetworkError: If network request fails after retries
            APIError: If the response cannot be parsed
        """
        try:
            isbn = ISBNValidator.validate(isbn_input)
        except ValidationError as err:
            _LOGGER.warning("Invalid ISBN provided to GBV: %s", isbn_input)
            from .api import ISBNValidationError
            raise ISBNValidationError(f"Invalid ISBN: {err}") from err

        result = await self._fetch_with_retry(isbn)

        if result is None:
            from .api import BookNotFoundError
            raise BookNotFoundError(f"Book not found in GBV for ISBN {isbn}")

        raw_xml, schema = result
        try:
            book_data = self._normalize_response(raw_xml, isbn, schema)
            _LOGGER.info(
                "Successfully fetched book from GBV (%s): '%s' (ISBN: %s)",
                schema,
                book_data.title,
                isbn,
            )
            return book_data
        except Exception as err:
            _LOGGER.error("Error normalizing GBV response: %s", err)
            from .api import APIError
            raise APIError(f"Failed to parse GBV SRU response: {err}") from err

    async def _fetch_with_retry(
        self, isbn: str, retry_count: int = 0
    ) -> tuple[str, str] | None:
        """Fetch the first matching record from GVK SRU.

        Tries all (search key, record schema) combinations until one
        returns a record. Returns (xml_text, schema) or None if the ISBN
        is not known. Raises NetworkError after all retries fail.
        """
        timeout = ClientTimeout(total=GBV_TIMEOUT)
        network_failed = False

        for index in GBV_ISBN_INDEXES:
            for schema in GBV_RECORD_SCHEMAS:
                url = (
                    f"{GBV_API_URL}?version=1.1&operation=searchRetrieve"
                    f"&query={index}%3D{isbn}&maximumRecords=1"
                    f"&recordSchema={schema}"
                )
                try:
                    async with self._session.get(url, timeout=timeout) as response:
                        if response.status == 200:
                            text = await response.text()
                            try:
                                root = ET.fromstring(text)
                            except ET.ParseError as err:
                                _LOGGER.warning("Unparsable XML from GBV: %s", err)
                                return None
                            if _has_diagnostics(root):
                                # Unsupported index or schema - try the next one
                                continue
                            count = root.findtext(".//srw:numberOfRecords", "0", NS)
                            if not count or int(count) == 0:
                                # Not found with this search key - no point
                                # trying further schemas, but try the other key
                                break
                            return text, schema

                        _LOGGER.warning(
                            "GBV SRU returned HTTP %s (index=%s, schema=%s)",
                            response.status,
                            index,
                            schema,
                        )
                        network_failed = True

                except (ClientError, asyncio.TimeoutError) as err:
                    _LOGGER.warning("Network error with GBV: %s", err)
                    network_failed = True

        if network_failed:
            if retry_count < GBV_RETRIES:
                await asyncio.sleep(GBV_RETRY_DELAY * (retry_count + 1))
                return await self._fetch_with_retry(isbn, retry_count + 1)
            from .api import NetworkError
            raise NetworkError(f"GBV SRU request failed for ISBN {isbn}")

        # No combination produced a record
        return None

    def _normalize_response(self, xml_text: str, isbn: str, schema: str) -> BookData:
        """Dispatch to the parser matching the record schema."""
        if schema == "mods":
            return self._normalize_mods(xml_text, isbn)
        return self._normalize_dc(xml_text, isbn)

    def _normalize_mods(self, xml_text: str, isbn: str) -> BookData:
        """Normalize a MODS SRU record into BookData."""
        root = ET.fromstring(xml_text)
        mods = root.find(".//mods:mods", NS)
        if mods is None:
            raise ValueError("no MODS record in SRU response")

        # Title and subtitle
        title = ""
        subtitle = None
        for title_info in mods.findall("mods:titleInfo", NS):
            if title_info.get("type") in ("alternative", "abbreviated", "translated"):
                continue
            t = (title_info.findtext("mods:title", "", NS) or "").strip()
            non_sort = (title_info.findtext("mods:nonSort", "", NS) or "").strip()
            if non_sort and t:
                t = f"{non_sort} {t}"
            s = (title_info.findtext("mods:subTitle", "", NS) or "").strip()
            if t and not title:
                title = t
                subtitle = s or None
        if not title:
            raise ValueError("empty title in GBV record")

        # Authors: prefer names with an "aut" role, otherwise all personal names
        aut_names: list[str] = []
        other_names: list[str] = []
        for name_el in mods.findall("mods:name", NS):
            if name_el.get("type") not in (None, "personal"):
                continue
            given = (name_el.findtext("mods:namePart[@type='given']", "", NS) or "").strip()
            family = (name_el.findtext("mods:namePart[@type='family']", "", NS) or "").strip()
            plain = (name_el.findtext("mods:namePart", "", NS) or "").strip()
            if given and family:
                name = f"{given} {family}"
            elif ", " in plain:
                last, _, first = plain.partition(", ")
                name = f"{first.strip()} {last.strip()}".strip()
            else:
                name = plain
            if not name:
                continue
            roles = [
                (el.text or "").strip()
                for el in name_el.findall("mods:role/mods:roleTerm", NS)
            ]
            if not roles or "aut" in roles or "creator" in roles:
                aut_names.append(name)
            else:
                other_names.append(name)
        authors = aut_names or other_names or ["Unknown Author"]

        # Publisher and year from originInfo
        publisher = None
        year = None
        for origin in mods.findall("mods:originInfo", NS):
            if publisher is None:
                publisher = (origin.findtext("mods:publisher", "", NS) or "").strip() or None
                if publisher is None:
                    # MODS 3.x often stores the publisher as
                    # originInfo/agent/namePart with a "publisher" role
                    # instead of a dedicated <publisher> element.
                    for agent in origin.findall("mods:agent", NS):
                        agent_roles = [
                            (el.text or "").strip().lower()
                            for el in agent.findall("mods:role/mods:roleTerm", NS)
                        ]
                        if not agent_roles or "publisher" in agent_roles or "pbl" in agent_roles:
                            publisher = (
                                agent.findtext("mods:namePart", "", NS) or ""
                            ).strip() or None
                            if publisher:
                                break
            if year is None:
                match = re.search(
                    r"\d{4}", origin.findtext("mods:dateIssued", "", NS) or ""
                )
                if match:
                    year = int(match.group(0))

        # Language
        language_raw = (
            mods.findtext("mods:language/mods:languageTerm", "", NS) or ""
        ).strip()
        language = LANGUAGE_MAP.get(language_raw, language_raw or None)

        # Pages from physicalDescription/extent
        pages = None
        match = re.search(
            r"(\d+)", mods.findtext("mods:physicalDescription/mods:extent", "", NS) or ""
        )
        if match:
            pages = int(match.group(1))

        return BookData(
            isbn=isbn,
            title=title,
            subtitle=subtitle,
            authors=authors,
            publisher=publisher,
            year=year,
            description=None,
            cover_url=None,
            language=language,
            pages=pages,
        )

    def _normalize_dc(self, xml_text: str, isbn: str) -> BookData:
        """Normalize a Dublin Core SRU record into BookData.

        Handles oai_dc/srw-dc style records: dc:title, dc:creator,
        dc:publisher, dc:date, dc:language, dc:format.
        """
        root = ET.fromstring(xml_text)
        record = root.find(".//oai_dc:dc", NS)
        if record is None:
            # srw-dc style: find any element whose tag ends with "dc"
            for el in root.iter():
                if el.tag.split("}")[-1].lower() in ("dc", "dcx"):
                    record = el
                    break
        if record is None:
            raise ValueError("no Dublin Core record in SRU response")

        def dc_text(tag: str) -> str:
            value = record.findtext(f"dc:{tag}", "", NS)
            if value:
                return value
            # tolerate other namespace prefixes on the same URI
            for child in record:
                if child.tag.split("}")[-1] == tag:
                    return child.text or ""
            return ""

        # dc.title: "Der Titel : Untertitel / Autorangabe"
        title_raw = dc_text("title")
        title_part = title_raw.split(" / ")[0].strip()
        title = title_part
        subtitle = None
        if " : " in title_part:
            title, _, subtitle = title_part.partition(" : ")
            title = title.strip()
            subtitle = subtitle.strip() or None
        if not title:
            raise ValueError("empty title in GBV record")

        # dc.creator: "Boie, Kirsten" or "Kirsten Boie"
        authors: list[str] = []
        for child in record:
            if child.tag.split("}")[-1] != "creator":
                continue
            name = re.sub(r"\[[^\]]*\]", "", (child.text or "")).strip()
            if ", " in name:
                last, _, first = name.partition(", ")
                name = f"{first.strip()} {last.strip()}".strip()
            if name:
                authors.append(name)
        if not authors:
            authors = ["Unknown Author"]

        # dc.publisher: "Hamburg : Oetinger-Taschenbuch"
        publisher_raw = dc_text("publisher")
        publisher = publisher_raw.split(" : ")[-1].strip() or None

        # dc.date: "2015"
        year = None
        match = re.search(r"\d{4}", dc_text("date"))
        if match:
            year = int(match.group(0))

        # dc.language: "ger" -> "de"
        language_raw = dc_text("language").strip()
        language = LANGUAGE_MAP.get(language_raw, language_raw or None)

        # dc.format: "318 S."
        pages = None
        match = re.search(r"(\d+)", dc_text("format"))
        if match:
            pages = int(match.group(1))

        return BookData(
            isbn=isbn,
            title=title,
            subtitle=subtitle,
            authors=authors,
            publisher=publisher,
            year=year,
            description=None,
            cover_url=None,
            language=language,
            pages=pages,
        )
