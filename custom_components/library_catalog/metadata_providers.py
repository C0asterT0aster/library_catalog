"""Metadata provider abstraction and fallback strategy for book data sources.

This module provides a unified interface for fetching book metadata from multiple
sources with intelligent fallback and merging logic.

Local patch (2026-12-21): provider chain extended with the free German
SRU catalogs Deutsche Nationalbibliothek (DNB) and GBV/GVK, both before
Google Books, whose unauthenticated API has a hard rate limit. Chain:

    1. Open Library (primary, international coverage)
    2. DNB (German national bibliography, CC0, no key)
    3. GBV / GVK (German library union catalog, no key)
    4. Google Books (last choice: hard rate limiting without API key)

The first sufficient result wins; insufficient partial results are
merged in chain order before the next provider is tried.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Optional

from homeassistant.core import HomeAssistant

from .models import BookData

_LOGGER = logging.getLogger(__name__)


class MetadataProvider(ABC):
    """Abstract base class for metadata providers."""

    @abstractmethod
    async def fetch_book_metadata(self, isbn: str) -> BookData:
        """Fetch book metadata by ISBN.

        Args:
            isbn: ISBN-10 or ISBN-13

        Returns:
            BookData object

        Raises:
            ISBNValidationError: If ISBN is invalid
            BookNotFoundError: If book not found
            NetworkError: If network request fails
        """
        pass

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return the name of this provider."""
        pass


class MetadataFetcher:
    """Fetches book metadata with fallback strategy and intelligent merging.

    Strategy:
    1. Try providers in chain order (Open Library, DNB, GBV, Google Books)
    2. Return the first sufficient result immediately
    3. Keep partial (insufficient) results and merge them along the way
    4. Return the merged partial result if no provider was sufficient
    5. Raise the appropriate error if no provider returned any data
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the metadata fetcher.

        Args:
            hass: Home Assistant instance
        """
        self._hass = hass

        # Lazy import to avoid circular dependencies
        from .api import OpenLibraryClient
        from .dnb import DNBClient
        from .gbv import GBVClient
        from .google_books import GoogleBooksClient

        self._providers = [
            OpenLibraryClient(hass),
            DNBClient(hass),
            GBVClient(hass),
            GoogleBooksClient(hass),
        ]

    async def fetch_book_metadata(self, isbn: str) -> BookData:
        """Fetch book metadata with the provider chain.

        Tries Open Library first, then DNB and GBV, then Google Books.
        Partial results from different providers are merged.

        Args:
            isbn: ISBN-10 or ISBN-13

        Returns:
            BookData object with best available metadata

        Raises:
            ISBNValidationError: If ISBN format is invalid
            BookNotFoundError: If book not found in any provider
            NetworkError: If all providers fail with network errors
        """
        from .api import BookNotFoundError, ISBNValidationError, NetworkError

        best_data: Optional[BookData] = None
        errors: list[tuple[str, Exception]] = []

        for provider in self._providers:
            name = type(provider).__name__
            try:
                _LOGGER.debug("Fetching metadata from %s", name)
                data = await provider.fetch_book_metadata(isbn)
                _LOGGER.info("Successfully fetched metadata from %s", name)

                # Check if data is sufficient
                if self._is_sufficient(data):
                    _LOGGER.debug("%s data is sufficient, returning", name)
                    if best_data is not None:
                        data = self._merge_metadata(best_data, data)
                    return data

                _LOGGER.debug(
                    "%s data is insufficient, merging and trying next provider", name
                )
                if best_data is None:
                    best_data = data
                else:
                    best_data = self._merge_metadata(best_data, data)

            except ISBNValidationError:
                # ISBN validation errors should not trigger fallback
                _LOGGER.error("ISBN validation failed")
                raise

            except BookNotFoundError as err:
                _LOGGER.info("Book not found in %s", name)
                errors.append((name, err))

            except NetworkError as err:
                _LOGGER.warning("Network error with %s: %s", name, err)
                errors.append((name, err))

            except Exception as err:
                _LOGGER.error("Unexpected error with %s: %s", name, err)
                errors.append((name, err))

        # No provider returned a sufficient result
        if best_data is not None:
            _LOGGER.info("Using merged partial metadata from provider chain")
            return best_data

        _LOGGER.error("No metadata found from any provider")

        # All providers failed with BookNotFoundError
        if errors and all(isinstance(err, BookNotFoundError) for _, err in errors):
            raise BookNotFoundError(
                f"Book not found in any provider for ISBN {isbn}"
            )

        # All providers failed with NetworkError
        if errors and all(isinstance(err, NetworkError) for _, err in errors):
            raise NetworkError("All book data providers failed due to network errors")

        # Mixed errors or unexpected - raise generic BookNotFoundError
        raise BookNotFoundError(f"Failed to fetch book metadata for ISBN {isbn}")

    def _is_sufficient(self, data: BookData) -> bool:
        """Check if metadata is sufficient to use without fallback.

        A result is considered sufficient if it has:
        - Title (always present in BookData)
        - At least one real author (not "Unknown Author")
        - At least one additional useful field (publisher, year, description, or cover)

        Args:
            data: BookData object

        Returns:
            True if data is sufficient, False otherwise
        """
        # Title is always present (required in BookData)

        # Check for real authors (not fallback)
        has_real_authors = (
            data.authors
            and len(data.authors) > 0
            and data.authors[0] != "Unknown Author"
        )

        if not has_real_authors:
            return False

        # Check for at least one additional useful field
        has_additional_data = any(
            [
                data.publisher,
                data.year,
                data.description,
                data.cover_url,
                data.pages and data.pages > 0,
            ]
        )

        return has_additional_data

    def _merge_metadata(
        self, primary: BookData, secondary: BookData
    ) -> BookData:
        """Merge metadata from two providers intelligently.

        Strategy:
        - Always use primary ISBN (they should match)
        - Prefer primary title unless it's generic
        - Prefer real authors over "Unknown Author"
        - Fill missing fields from secondary source
        - Prefer longer descriptions
        - Prefer cover URLs that exist

        Args:
            primary: BookData from the earlier provider in the chain
            secondary: BookData from the later provider in the chain

        Returns:
            Merged BookData object
        """
        _LOGGER.debug("Merging metadata from two providers")

        # ISBN (use primary, they should match)
        isbn = primary.isbn

        # Title - prefer primary unless it's generic
        title = primary.title
        if title == "Unknown Title" and secondary.title != "Unknown Title":
            title = secondary.title

        # Subtitle - prefer non-empty
        subtitle = primary.subtitle or secondary.subtitle

        # Authors - prefer real authors over "Unknown Author"
        authors = primary.authors
        if authors == ["Unknown Author"] and secondary.authors != ["Unknown Author"]:
            authors = secondary.authors
        elif not authors:
            authors = secondary.authors

        # Publisher - prefer non-empty
        publisher = primary.publisher or secondary.publisher

        # Year - prefer non-None
        year = primary.year or secondary.year

        # Description - prefer longer description
        description = primary.description
        if secondary.description:
            if not description or len(secondary.description) > len(description):
                description = secondary.description

        # Cover URL - prefer non-empty
        cover_url = primary.cover_url or secondary.cover_url

        # Language - prefer non-empty
        language = primary.language or secondary.language

        # Pages - prefer non-None and non-zero
        pages = primary.pages
        if not pages or pages == 0:
            pages = secondary.pages

        _LOGGER.debug(
            "Merged metadata: title=%s, authors=%s, has_description=%s, has_cover=%s",
            title,
            authors,
            bool(description),
            bool(cover_url),
        )

        return BookData(
            isbn=isbn,
            title=title,
            subtitle=subtitle,
            authors=authors,
            publisher=publisher,
            year=year,
            description=description,
            cover_url=cover_url,
            language=language,
            pages=pages,
        )


async def get_book_metadata(hass: HomeAssistant, isbn: str) -> BookData:
    """Fetch book metadata with intelligent fallback and merging.

    This is the main entry point for fetching book metadata. It tries
    Open Library first, then DNB and GBV, then Google Books, and merges
    partial results intelligently.

    Args:
        hass: Home Assistant instance
        isbn: ISBN-10 or ISBN-13

    Returns:
        BookData object with best available metadata

    Raises:
        ISBNValidationError: If ISBN format is invalid
        BookNotFoundError: If book not found in any provider
        NetworkError: If all providers fail with network errors
    """
    fetcher = MetadataFetcher(hass)
    return await fetcher.fetch_book_metadata(isbn)
