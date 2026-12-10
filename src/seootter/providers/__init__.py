"""SearchProvider protocol so Google Search Console, Bing Webmaster, etc. share one contract."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..models import PropertyTotal


@runtime_checkable
class SearchProvider(Protocol):
    name: str

    def fetch_rows(
        self,
        site_url: str,
        start_date: str,
        end_date: str,
        *,
        dimensions: list[str] | None = None,
        page_url: str | None = None,
    ) -> list[dict]: ...

    def fetch_totals(
        self,
        site_url: str,
        start_date: str,
        end_date: str,
        *,
        page_url: str | None = None,
    ) -> PropertyTotal: ...
