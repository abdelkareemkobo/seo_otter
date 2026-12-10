# Building an External Store or CMS Adapter for seootter v2

`seootter` core stays lean (~10 dependencies) and works on **any live website** via its built-in `WebSource` (sitemap + HTML).
When you want deep catalog reads or safe metadata writes for a specific platform (Wuilt, Shopify, Salla, Zid, WordPress, or local Astro/Quarto Markdown), ship a tiny external Python package that plugs into `seootter` via entry points.

## 1. Implement `SiteSource` and (optionally) `SiteWriter`

```python
from typing import Any
from seootter.models import PageDocument


class ShopifyAdapter:
    name = "shopify"

    def list_urls(self, site_url: str, *, limit: int = 500) -> list[str]:
        # Fetch products/pages from Admin GraphQL API and return live URLs
        ...

    def fetch_page(self, url: str) -> PageDocument:
        # Return a normalized PageDocument for auditing & gap analysis
        ...

    def update_metadata(
        self,
        url: str,
        *,
        title: str | None = None,
        meta_description: str | None = None,
        extra: dict[str, Any] | None = None,
        apply: bool = False,
    ) -> dict[str, Any]:
        # ALWAYS preview a before/after diff by default; mutate only when apply=True!
        ...
```

## 2. Register the Entry Point in Your Plugin's `pyproject.toml`

```toml
[project.entry-points."seootter.adapters"]
shopify = "seootter_shopify.adapter:ShopifyAdapter"
```

## 3. Install & Verify Automatic Discovery

```bash
uv tool install --with-editable ./seootter-shopify --editable ./seootter
seootter adapters
# web -> seootter.adapters.web.WebSource
# shopify -> seootter_shopify.adapter.ShopifyAdapter
```

## Reference Implementation

See `seootter-wuilt` for a complete, tested, production reference plugin with rate limiting, GraphQL queries, and a `--apply` write guard.
