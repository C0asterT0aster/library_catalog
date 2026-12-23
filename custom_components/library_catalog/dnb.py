"""Deutsche Nationalbibliothek (DNB) SRU client for fetching book metadata.

Queries the free SRU interface of the Deutsche Nationalbibliothek
(https://services.dnb.de/sru/dnb). No API key required, data is mostly
CC0-licensed. This is the best source for German-language books that
are not known to Open Library.

Uses Home Assistant's shared aiohttp session. Failures raise the same
exception types as the other providers (ISBNValidationError,
BookNotFoundError, NetworkError, APIError from .api), so the metadata
provider chain can simply fall through to the next provider.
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
DNB_API_URL = "https://services.dnb.de/sru/dnb"
DNB_TIMEOUT = 10  # seconds
DNB_RETRIES = 2
DNB_RETRY_DELAY = 1  # seconds

# XML namespaces used by the SRU response (oai_dc record schema)
NS = {
    "srw": "http://www.loc.gov/zing/srw/",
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


class DNBClient:
    """Async client for the DNB SRU interface.

    The oai_dc record schema provides Dublin Core data:
    dc:title ("Title : Subtitle / Author statement"),
    dc:creator ("Boie, Kirsten [Verfasser]"), dc:publisher ("Hamburg : Oetinger"),
    dc:date ("2015"), dc:language ("ger"), dc:format ("318 S.").
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the DNB client with the shared aiohttp session."""
        self._hass = hass
        self._session = async_get_clientsession(hass)

    async def fetch_book_metadata(self, isbn_input: str) -> BookData:
        """Fetch book metadata from DNB by ISBN.

        Args:
            isbn_input: ISBN-10 or ISBN-13 (with or without hyphens/spaces)

        Returns:
            BookData object with normalized metadata

        Raises:
            ISBNValidationError: If ISBN format is invalid
            BookNotFoundError: If book is not found in DNB
            NetworkError: If network request fails after retries
            APIError: If the response cannot be parsed
        """
        try:
            isbn = ISBNValidator.validate(isbn_input)
        except ValidationError as err:
            _LOGGER.warning("Invalid ISBN provided to DNB: %s", isbn_input)
            from .api import ISBNValidationError
            raise ISBNValidationError(f"Invalid ISBN: {err}") from err

        raw_xml = await self._fetch_with_retry(isbn)

        if raw_xml is None:
            from .api import BookNotFoundError
            raise BookNotFoundError(f"Book not found in DNB for ISBN {isbn}")

        try:
            book_data = self._normalize_response(raw_xml, isbn)
            _LOGGER.info(
                "Successfully fetched book from DNB: '%s' (ISBN: %s)",
                book_data.title,
                isbn,
            )
            return book_data
        except Exception as err:
            _LOGGER.error("Error normalizing DNB response: %s", err)
            from .api import APIError
            raise APIError(f"Failed to parse DNB SRU response: {err}") from err

    async def _fetch_with_retry(self, isbn: str, retry_count: int = 0) -> str | None:
        """Fetch the oai_dc record from DNB SRU.

        Returns the raw XML string, or None if the ISBN is not known.
        Raises NetworkError after all retries fail.
        """
        url = (
            f"{DNB_API_URL}?version=1.1&operation=searchRetrieve"
            f"&query=ISBN%3D{isbn}&maximumRecords=1&recordSchema=oai_dc"
        )
        timeout = ClientTimeout(total=DNB_TIMEOUT)

        try:
            async with self._session.get(url, timeout=timeout) as response:
                if response.status == 200:
                    text = await response.text()
                    try:
                        root = ET.fromstring(text)
                    except ET.ParseError as err:
                        _LOGGER.warning("Unparsable XML from DNB: %s", err)
                        return None
                    count = root.findtext(".//srw:numberOfRecords", "0", NS)
                    if not count or int(count) == 0:
                        return None
                    return text

                _LOGGER.warning("DNB SRU returned HTTP %s", response.status)

        except (ClientError, asyncio.TimeoutError) as err:
            _LOGGER.warning("Network error with DNB: %s", err)

        if retry_count < DNB_RETRIES:
            await asyncio.sleep(DNB_RETRY_DELAY * (retry_count + 1))
            return await self._fetch_with_retry(isbn, retry_count + 1)

        from .api import NetworkError
        raise NetworkError(f"DNB SRU request failed for ISBN {isbn}")

    def _normalize_response(self, xml_text: str, isbn: str) -> BookData:
        """Normalize an oai_dc SRU record into BookData."""
        root = ET.fromstring(xml_text)
        record = root.find(".//oai_dc:dc", NS)
        if record is None:
            raise ValueError("no oai_dc record in SRU response")

        # dc:title: "Der Titel : Untertitel / Kirsten Boie. Mit Bildern ..."
        title_raw = record.findtext("dc:title", "", NS) or ""
        title_part = title_raw.split(" / ")[0].strip()
        title = title_part
        subtitle = None
        if " : " in title_part:
            title, _, subtitle = title_part.partition(" : ")
            title = title.strip()
            subtitle = subtitle.strip() or None
        if not title:
            raise ValueError("empty title in DNB record")

        # dc:creator: "Boie, Kirsten [Verfasser]" -> "Kirsten Boie"
        authors: list[str] = []
        for creator in record.findall("dc:creator", NS):
            name = (creator.text or "").strip()
            name = re.sub(r"\[[^\]]*\]", "", name).strip()
            if ", " in name:
                last, _, first = name.partition(", ")
                name = f"{first.strip()} {last.strip()}".strip()
            if name:
                authors.append(name)
        if not authors:
            authors = ["Unknown Author"]

        # dc:publisher: "Hamburg : Oetinger-Taschenbuch"
        publisher_raw = record.findtext("dc:publisher", "", NS) or ""
        publisher = publisher_raw.split(" : ")[-1].strip() or None

        # dc:date: "2015"
        year = None
        match = re.search(r"\d{4}", record.findtext("dc:date", "", NS) or "")
        if match:
            year = int(match.group(0))

        # dc:language: "ger" -> "de"
        language_raw = (record.findtext("dc:language", "", NS) or "").strip()
        language = LANGUAGE_MAP.get(language_raw, language_raw or None)

        # dc:format: "318 S."
        pages = None
        match = re.search(r"(\d+)", record.findtext("dc:format", "", NS) or "")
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
