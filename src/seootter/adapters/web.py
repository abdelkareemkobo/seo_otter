"""Built-in WebSource adapter: works on any live website or e-commerce store via sitemap + HTML."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup

from ..models import PageDocument

DEFAULT_USER_AGENT = "seootter/2.0 (+https://github.com/abdelkareemkobo/seo_otter)"


def _extract_jsonld(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """Extract and flatten JSON-LD objects (including @graph lists) from HTML."""
    blocks: list[dict[str, Any]] = []
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)}):
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if not isinstance(item, dict):
                continue
            if "@graph" in item and isinstance(item["@graph"], list):
                blocks.extend(g for g in item["@graph"] if isinstance(g, dict))
            else:
                blocks.append(item)
    return blocks


def parse_html_document(
    url: str,
    html: str,
    *,
    status_code: int = 200,
    final_url: str | None = None,
    source: str = "web",
) -> PageDocument:
    """Parse raw HTML into a normalized PageDocument (pure function, easy to unit test)."""
    soup = BeautifulSoup(html, "lxml")
    base_host = urlparse(final_url or url).netloc.lower().removeprefix("www.")

    title = soup.title.get_text(" ", strip=True) if soup.title else ""

    meta_desc = ""
    desc_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.IGNORECASE)})
    if desc_tag and desc_tag.get("content"):
        meta_desc = str(desc_tag["content"]).strip()

    meta_robots: str | None = None
    robots_tag = soup.find("meta", attrs={"name": re.compile(r"^robots$", re.IGNORECASE)})
    if robots_tag and robots_tag.get("content"):
        meta_robots = str(robots_tag["content"]).strip()

    canonical: str | None = None
    canon_tag = soup.find("link", attrs={"rel": lambda v: v and "canonical" in [x.lower() for x in (v if isinstance(v, list) else [v])]})
    if canon_tag and canon_tag.get("href"):
        canonical = urljoin(final_url or url, str(canon_tag["href"]).strip())

    hreflang: list[dict[str, str]] = []
    for tag in soup.find_all("link", attrs={"rel": lambda v: v and "alternate" in [x.lower() for x in (v if isinstance(v, list) else [v])]}):
        if tag.get("hreflang") and tag.get("href"):
            hreflang.append({"lang": str(tag["hreflang"]).strip(), "href": str(tag["href"]).strip()})

    og_tags: dict[str, str] = {}
    for tag in soup.find_all("meta", attrs={"property": re.compile(r"^og:", re.IGNORECASE)}):
        if tag.get("content"):
            og_tags[str(tag["property"]).lower()] = str(tag["content"]).strip()

    h1 = [h.get_text(" ", strip=True) for h in soup.find_all("h1") if h.get_text(strip=True)]
    h2 = [h.get_text(" ", strip=True) for h in soup.find_all("h2") if h.get_text(strip=True)]

    internal_links = 0
    external_links = 0
    internal_targets: list[str] = []
    external_targets: list[str] = []
    seen_int: set[str] = set()
    seen_ext: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        resolved = urljoin(final_url or url, href).split("#", 1)[0]
        host = urlparse(resolved).netloc.lower().removeprefix("www.")
        if not host or host == base_host:
            internal_links += 1
            if resolved not in seen_int:
                seen_int.add(resolved)
                internal_targets.append(resolved)
        else:
            external_links += 1
            if resolved not in seen_ext:
                seen_ext.add(resolved)
                external_targets.append(resolved)

    images = soup.find_all("img")
    images_total = len(images)
    # Distinguish truly missing `alt` attribute from intentional decorative `alt=""` (valid WCAG)
    images_missing_alt = sum(1 for img in images if img.get("alt") is None)
    images_filename_alt = sum(
        1
        for img in images
        if (alt := str(img.get("alt") or "").strip())
        and re.search(r"\.(?:webp|png|jpe?g|gif|svg|avif)$", alt, re.IGNORECASE)
    )

    jsonld = _extract_jsonld(soup)

    # Extract readable body text without scripts/styles/noscript
    body = soup.body or soup
    body_clone = BeautifulSoup(str(body), "lxml")
    for tag in body_clone(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", body_clone.get_text(" ", strip=True)).strip()
    word_count = len(text.split()) if text else 0

    return PageDocument(
        url=url,
        status_code=status_code,
        final_url=final_url or url,
        title=title,
        meta_description=meta_desc,
        canonical=canonical,
        meta_robots=meta_robots,
        h1=h1,
        h2=h2,
        hreflang=hreflang,
        og_tags=og_tags,
        internal_links=internal_links,
        external_links=external_links,
        internal_link_targets=internal_targets,
        external_link_targets=external_targets,
        images_total=images_total,
        images_missing_alt=images_missing_alt,
        images_filename_alt=images_filename_alt,
        word_count=word_count,
        text=text,
        jsonld=jsonld,
        source=source,
    )


class WebSource:
    """Default zero-config SiteSource that discovers pages via sitemap and parses live HTML."""

    name = "web"

    def __init__(self, timeout: float = 20.0, user_agent: str = DEFAULT_USER_AGENT):
        self.timeout = timeout
        self.headers = {"User-Agent": user_agent, "Accept-Language": "en,ar;q=0.9"}

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers=self.headers,
            follow_redirects=True,
        )

    def _discover_sitemaps(self, client: httpx.Client, base_url: str) -> list[str]:
        parsed = urlparse(base_url if "://" in base_url else f"https://{base_url}")
        origin = f"{parsed.scheme}://{parsed.netloc}"
        sitemaps: list[str] = []

        try:
            resp = client.get(f"{origin}/robots.txt")
            if resp.status_code == 200:
                for line in resp.text.splitlines():
                    if line.lower().startswith("sitemap:"):
                        sm = line.split(":", 1)[1].strip()
                        if sm:
                            sitemaps.append(sm)
        except httpx.HTTPError:
            pass

        if not sitemaps:
            sitemaps = [f"{origin}/sitemap.xml", f"{origin}/sitemap_index.xml"]
        return sitemaps

    def _parse_sitemap(
        self, client: httpx.Client, sitemap_url: str, *, limit: int, seen: set[str]
    ) -> list[str]:
        if sitemap_url in seen:
            return []
        seen.add(sitemap_url)
        try:
            resp = client.get(sitemap_url)
            if resp.status_code != 200:
                return []
            root = ElementTree.fromstring(resp.content)
        except (httpx.HTTPError, ElementTree.ParseError):
            return []

        tag_name = root.tag.lower()
        urls: list[str] = []
        if tag_name.endswith("sitemapindex"):
            for loc in root.findall(".//{*}loc"):
                if len(urls) >= limit:
                    break
                if loc.text and loc.text.strip():
                    child_urls = self._parse_sitemap(
                        client, loc.text.strip(), limit=limit - len(urls), seen=seen
                    )
                    urls.extend(child_urls)
        else:
            for loc in root.findall(".//{*}loc"):
                if len(urls) >= limit:
                    break
                if loc.text and loc.text.strip():
                    urls.append(loc.text.strip())
        return urls[:limit]

    def list_urls(self, site_url: str, *, limit: int = 500) -> list[str]:
        with self._client() as client:
            if site_url.endswith(".xml"):
                return self._parse_sitemap(client, site_url, limit=limit, seen=set())
            urls: list[str] = []
            seen: set[str] = set()
            for sm in self._discover_sitemaps(client, site_url):
                urls.extend(self._parse_sitemap(client, sm, limit=limit - len(urls), seen=seen))
                if len(urls) >= limit:
                    break
            return list(dict.fromkeys(urls))[:limit]

    def fetch_page(self, url: str) -> PageDocument:
        target = url if "://" in url else f"https://{url}"
        with self._client() as client:
            resp = client.get(target)
        return parse_html_document(
            target,
            resp.text,
            status_code=resp.status_code,
            final_url=str(resp.url),
            source=self.name,
        )

    async def _fetch_many_async(self, urls: list[str], *, concurrency: int = 8) -> list[PageDocument]:
        sem = asyncio.Semaphore(max(1, concurrency))

        async def _one(client: httpx.AsyncClient, raw_url: str) -> PageDocument:
            target = raw_url if "://" in raw_url else f"https://{raw_url}"
            async with sem:
                try:
                    resp = await client.get(target)
                    return parse_html_document(
                        target,
                        resp.text,
                        status_code=resp.status_code,
                        final_url=str(resp.url),
                        source=self.name,
                    )
                except httpx.HTTPError:
                    return PageDocument(url=target, status_code=599, final_url=target, source=self.name)

        async with httpx.AsyncClient(
            timeout=self.timeout, headers=self.headers, follow_redirects=True
        ) as client:
            return list(await asyncio.gather(*(_one(client, u) for u in urls)))

    def fetch_pages(self, urls: list[str], *, concurrency: int = 8) -> list[PageDocument]:
        """Fetch multiple URLs concurrently using httpx.AsyncClient."""
        if not urls:
            return []
        return asyncio.run(self._fetch_many_async(urls, concurrency=concurrency))

    async def _check_urls_status_async(
        self, urls: list[str], *, concurrency: int = 12
    ) -> dict[str, int]:
        sem = asyncio.Semaphore(max(1, concurrency))

        async def _probe(client: httpx.AsyncClient, u: str) -> tuple[str, int]:
            async with sem:
                try:
                    resp = await client.head(u)
                    if resp.status_code in (405, 403):
                        resp = await client.get(u)
                    return u, resp.status_code
                except httpx.HTTPError:
                    return u, 599

        async with httpx.AsyncClient(
            timeout=min(self.timeout, 10.0), headers=self.headers, follow_redirects=True
        ) as client:
            pairs = await asyncio.gather(*(_probe(client, u) for u in urls))
        return dict(pairs)

    def check_urls_status(self, urls: list[str], *, concurrency: int = 12) -> dict[str, int]:
        """Concurrently HEAD-check (with GET fallback) a deduplicated list of link URLs."""
        unique = list(dict.fromkeys(urls))
        if not unique:
            return {}
        return asyncio.run(self._check_urls_status_async(unique, concurrency=concurrency))
