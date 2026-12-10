"""SiteSource and SiteWriter plugin protocols for connecting seootter to any website or store."""

from __future__ import annotations

import logging
from importlib.metadata import entry_points
from typing import Any, Protocol, runtime_checkable

from ..models import PageDocument

logger = logging.getLogger(__name__)
ADAPTER_ENTRYPOINT_GROUP = "seootter.adapters"


@runtime_checkable
class SiteSource(Protocol):
    """Read-only adapter that discovers and fetches pages from any website or CMS."""

    name: str

    def list_urls(self, site_url: str, *, limit: int = 500) -> list[str]:
        """Return canonical page URLs for the site (e.g. from sitemap, API, or local files)."""
        ...

    def fetch_page(self, url: str) -> PageDocument:
        """Return normalized HTML/text/metadata/JSON-LD for a single URL."""
        ...


@runtime_checkable
class SiteWriter(Protocol):
    """Optional write adapter for CMS/e-commerce plugins (e.g. openwuilt, Shopify, Salla, Astro)."""

    name: str

    def update_metadata(
        self,
        url: str,
        *,
        title: str | None = None,
        meta_description: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Apply approved SEO metadata updates back to the target store or repository."""
        ...


def discover_adapters() -> dict[str, type[Any]]:
    """Discover built-in and third-party adapters registered via Python entry points."""
    found: dict[str, type[Any]] = {}
    for ep in entry_points(group=ADAPTER_ENTRYPOINT_GROUP):
        try:
            found[ep.name] = ep.load()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to load seootter adapter %r: %s", ep.name, exc)
    return found


def get_source(name: str = "web", **kwargs: Any) -> SiteSource:
    """Instantiate a SiteSource adapter by name (defaults to built-in WebSource)."""
    adapters = discover_adapters()
    if name not in adapters:
        if name == "web":
            from .web import WebSource

            return WebSource(**kwargs)
        available = ", ".join(sorted(adapters)) or "web"
        raise KeyError(f"Unknown adapter {name!r}. Available: {available}")
    return adapters[name](**kwargs)
