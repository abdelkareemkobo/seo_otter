"""Live HTML technical SEO and 2026 e-commerce JSON-LD audit for any website."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from ..models import (
    AuditIssue,
    BrokenLink,
    DuplicateGroup,
    PageAudit,
    PageDocument,
    SchemaFinding,
    SiteAuditSummary,
)

# Google Rich Results + 2026 Merchant Listing schema requirements
SCHEMA_SPEC: dict[str, dict[str, list[str]]] = {
    "Product": {
        "required": ["name", "image", "offers"],
        "recommended": [
            "description",
            "brand",
            "sku",
            "offers.price",
            "offers.priceCurrency",
            "offers.availability",
            "offers.hasMerchantReturnPolicy",
            "offers.shippingDetails",
            "aggregateRating",
        ],
    },
    "Offer": {
        "required": ["price", "priceCurrency", "availability"],
        "recommended": ["url", "priceValidUntil", "hasMerchantReturnPolicy", "shippingDetails"],
    },
    "Article": {
        "required": ["headline", "image", "datePublished", "author"],
        "recommended": ["dateModified", "publisher"],
    },
    "BlogPosting": {
        "required": ["headline", "image", "datePublished", "author"],
        "recommended": ["dateModified", "publisher"],
    },
    "FAQPage": {
        "required": ["mainEntity"],
        "recommended": [],
    },
    "BreadcrumbList": {
        "required": ["itemListElement"],
        "recommended": [],
    },
    "LocalBusiness": {
        "required": ["name", "address"],
        "recommended": ["telephone", "url", "openingHours", "priceRange"],
    },
    "Organization": {
        "required": ["name", "url"],
        "recommended": ["logo", "sameAs"],
    },
    "NewsArticle": {
        "required": ["headline", "image", "datePublished", "author"],
        "recommended": ["dateModified", "publisher"],
    },
    "Course": {
        "required": ["name", "description", "provider"],
        "recommended": ["url", "hasCourseInstance"],
    },
    "Dataset": {
        "required": ["name", "description"],
        "recommended": ["url", "sameAs", "creator", "license"],
    },
    "DiscussionForumPosting": {
        "required": ["headline", "url", "author"],
        "recommended": ["datePublished", "text"],
    },
    "Event": {
        "required": ["name", "startDate", "location"],
        "recommended": ["endDate", "description", "image", "offers"],
    },
    "JobPosting": {
        "required": ["title", "description", "hiringOrganization", "jobLocation", "datePosted"],
        "recommended": ["validThrough", "employmentType", "baseSalary"],
    },
    "Recipe": {
        "required": ["name", "image"],
        "recommended": ["author", "prepTime", "cookTime", "recipeIngredient", "recipeInstructions"],
    },
    "Review": {
        "required": ["itemReviewed", "author", "reviewRating"],
        "recommended": ["datePublished", "reviewBody"],
    },
    "SoftwareApplication": {
        "required": ["name", "offers"],
        "recommended": ["operatingSystem", "applicationCategory", "aggregateRating"],
    },
    "VideoObject": {
        "required": ["name", "description", "thumbnailUrl", "uploadDate"],
        "recommended": ["duration", "contentUrl", "embedUrl"],
    },
    "HowTo": {
        "required": ["name", "step"],
        "recommended": ["totalTime", "supply", "tool"],
    },
    "ProfilePage": {
        "required": ["mainEntity"],
        "recommended": ["dateCreated", "dateModified"],
    },
}

ECOMMERCE_PATH_SEGMENTS = {"product", "products", "item", "shop", "store", "p", "منتج", "متجر"}


def _has_path(obj: Any, dotted_path: str) -> bool:
    """Check whether a dotted field path exists (handling nested dicts and lists of dicts)."""
    parts = dotted_path.split(".")
    current: Any = obj
    for part in parts:
        if isinstance(current, list):
            return any(_has_path(item, ".".join(parts[parts.index(part) :])) for item in current)
        if not isinstance(current, dict) or part not in current or current[part] in (None, "", []):
            return False
        current = current[part]
    return True


def _normalize_schema_types(block: dict[str, Any]) -> list[str]:
    raw = block.get("@type")
    if isinstance(raw, list):
        return [str(t) for t in raw]
    if isinstance(raw, str):
        return [raw]
    return []


def validate_jsonld(blocks: list[dict[str, Any]]) -> tuple[list[str], list[SchemaFinding]]:
    """Validate extracted JSON-LD blocks against Google Rich Results & Merchant specs."""
    types_seen: list[str] = []
    findings: list[SchemaFinding] = []
    for block in blocks:
        for stype in _normalize_schema_types(block):
            if stype not in types_seen:
                types_seen.append(stype)
            spec = SCHEMA_SPEC.get(stype)
            if not spec:
                continue
            missing_req = [f for f in spec["required"] if not _has_path(block, f)]
            missing_rec = [f for f in spec["recommended"] if not _has_path(block, f)]
            findings.append(
                SchemaFinding(
                    schema_type=stype,
                    valid=len(missing_req) == 0,
                    missing_required=missing_req,
                    missing_recommended=missing_rec,
                )
            )
    return types_seen, findings


def _looks_like_ecommerce(doc: PageDocument, schema_types: list[str]) -> bool:
    if any(t in ("Product", "Offer", "ProductGroup") for t in schema_types):
        return True
    if any(t in ("Article", "BlogPosting", "NewsArticle") for t in schema_types):
        return False
    segments = [seg for seg in urlparse(doc.final_url or doc.url).path.lower().split("/") if seg]
    return any(seg in ECOMMERCE_PATH_SEGMENTS for seg in segments)


def audit_page(doc: PageDocument) -> PageAudit:
    """Run high-signal 2026 technical, content, and e-commerce checks on any PageDocument."""
    issues: list[AuditIssue] = []

    if doc.status_code >= 400:
        issues.append(
            AuditIssue(severity="error", code="http_error", message=f"HTTP status {doc.status_code}")
        )

    if doc.meta_robots and "noindex" in doc.meta_robots.lower():
        issues.append(
            AuditIssue(
                severity="error",
                code="noindex",
                message=f"Page has meta robots '{doc.meta_robots}' (blocked from indexing)",
            )
        )

    title_len = len(doc.title)
    if title_len == 0:
        issues.append(AuditIssue(severity="error", code="missing_title", message="Missing <title> tag"))
    elif title_len < 25:
        issues.append(
            AuditIssue(severity="warning", code="short_title", message=f"Title is short ({title_len} chars; aim for 30–65)")
        )
    elif title_len > 65:
        issues.append(
            AuditIssue(severity="warning", code="long_title", message=f"Title may truncate in SERP ({title_len} chars; aim for <= 65)")
        )

    desc_len = len(doc.meta_description)
    if desc_len == 0:
        issues.append(
            AuditIssue(severity="warning", code="missing_meta_description", message="Missing meta description")
        )
    elif desc_len < 70 or desc_len > 165:
        issues.append(
            AuditIssue(
                severity="info",
                code="meta_description_length",
                message=f"Meta description is {desc_len} chars (typical sweet spot: 70–160)",
            )
        )

    if len(doc.h1) == 0:
        issues.append(AuditIssue(severity="error", code="missing_h1", message="Missing <h1> heading"))
    elif len(doc.h1) > 1:
        issues.append(
            AuditIssue(severity="warning", code="multiple_h1", message=f"Found {len(doc.h1)} <h1> tags; keep one clear main heading")
        )

    if not doc.canonical:
        issues.append(
            AuditIssue(severity="warning", code="missing_canonical", message="Missing <link rel='canonical'> tag")
        )
    elif doc.final_url and doc.canonical.rstrip("/") != doc.final_url.rstrip("/"):
        issues.append(
            AuditIssue(
                severity="info",
                code="canonical_mismatch",
                message=f"Canonical points elsewhere: {doc.canonical}",
            )
        )

    if doc.word_count < 150:
        issues.append(
            AuditIssue(
                severity="warning",
                code="thin_content",
                message=f"Low visible word count ({doc.word_count} words); risk of thin page or JS-only rendering",
            )
        )

    if doc.internal_links < 3:
        issues.append(
            AuditIssue(
                severity="warning",
                code="low_internal_links",
                message=f"Only {doc.internal_links} internal links found (aim for >= 3)",
            )
        )

    if doc.images_missing_alt > 0:
        issues.append(
            AuditIssue(
                severity="warning",
                code="missing_image_alt",
                message=f"{doc.images_missing_alt} of {doc.images_total} images are missing an alt attribute",
            )
        )

    if doc.images_filename_alt > 0:
        issues.append(
            AuditIssue(
                severity="info",
                code="filename_image_alt",
                message=f"{doc.images_filename_alt} of {doc.images_total} images use raw filenames as alt text",
            )
        )

    schema_types, schema_findings = validate_jsonld(doc.jsonld)
    is_ecom = _looks_like_ecommerce(doc, schema_types)

    if is_ecom and "Product" not in schema_types and "ProductGroup" not in schema_types:
        issues.append(
            AuditIssue(
                severity="error",
                code="missing_product_schema",
                message="URL looks like an e-commerce product page but has no Product JSON-LD schema",
            )
        )

    for finding in schema_findings:
        if finding.missing_required:
            issues.append(
                AuditIssue(
                    severity="error",
                    code=f"schema_{finding.schema_type.lower()}_required",
                    message=f"{finding.schema_type} JSON-LD missing required fields: {', '.join(finding.missing_required)}",
                )
            )
        elif finding.schema_type == "Product" and finding.missing_recommended:
            issues.append(
                AuditIssue(
                    severity="info",
                    code="schema_product_merchant_fields",
                    message=f"Product JSON-LD missing recommended 2026 merchant fields: {', '.join(finding.missing_recommended)}",
                )
            )

    return PageAudit(
        url=doc.final_url or doc.url,
        status_code=doc.status_code,
        is_ecommerce_page=is_ecom,
        title=doc.title,
        title_length=title_len,
        meta_description_length=desc_len,
        canonical=doc.canonical,
        meta_robots=doc.meta_robots,
        h1_count=len(doc.h1),
        word_count=doc.word_count,
        internal_links=doc.internal_links,
        images_missing_alt=doc.images_missing_alt,
        schema_types=schema_types,
        schema_findings=schema_findings,
        issues=issues,
    )


def _norm_url_key(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") or "/"
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


def audit_site_documents(
    site_url: str,
    docs: list[PageDocument],
    *,
    link_statuses: dict[str, int] | None = None,
) -> SiteAuditSummary:
    """Aggregate per-page audits: 4xx/5xx, noindex-in-sitemap, duplicates, orphan pages & broken links."""
    pages = [audit_page(doc) for doc in docs]
    http_errors: list[dict[str, Any]] = []
    noindex_in_sitemap: list[str] = []
    titles_map: dict[str, list[str]] = {}
    descs_map: dict[str, list[str]] = {}
    issue_counts: dict[str, int] = {}

    crawled_keys = {_norm_url_key(doc.final_url or doc.url): (doc.final_url or doc.url) for doc in docs}
    inbound_counts: dict[str, int] = {url: 0 for url in crawled_keys.values()}
    broken_links: list[BrokenLink] = []

    for doc, audit in zip(docs, pages, strict=True):
        src_url = doc.final_url or doc.url
        src_key = _norm_url_key(src_url)

        if audit.status_code >= 400:
            http_errors.append({"url": audit.url, "status_code": audit.status_code})
        if audit.meta_robots and "noindex" in audit.meta_robots.lower():
            noindex_in_sitemap.append(audit.url)

        norm_title = doc.title.strip()
        if norm_title:
            titles_map.setdefault(norm_title, []).append(audit.url)
        norm_desc = doc.meta_description.strip()
        if norm_desc:
            descs_map.setdefault(norm_desc, []).append(audit.url)

        for target in doc.internal_link_targets:
            t_key = _norm_url_key(target)
            if t_key != src_key and t_key in crawled_keys:
                inbound_counts[crawled_keys[t_key]] += 1
            if link_statuses and link_statuses.get(target, 200) >= 400:
                broken_links.append(
                    BrokenLink(
                        source_url=src_url,
                        target_url=target,
                        status_code=link_statuses[target],
                        is_internal=True,
                    )
                )

        if link_statuses:
            for target in doc.external_link_targets:
                if link_statuses.get(target, 200) >= 400:
                    broken_links.append(
                        BrokenLink(
                            source_url=src_url,
                            target_url=target,
                            status_code=link_statuses[target],
                            is_internal=False,
                        )
                    )

        for issue in audit.issues:
            issue_counts[issue.code] = issue_counts.get(issue.code, 0) + 1

    # Exclude homepage "/" from orphan detection (homepages are entry points)
    orphan_pages = sorted(
        url
        for url, count in inbound_counts.items()
        if count == 0 and (urlparse(url).path.rstrip("/") or "/") != "/"
    )

    dup_titles = [
        DuplicateGroup(value=val, urls=urls)
        for val, urls in titles_map.items()
        if len(urls) > 1
    ]
    dup_descs = [
        DuplicateGroup(value=val, urls=urls)
        for val, urls in descs_map.items()
        if len(urls) > 1
    ]
    dup_titles.sort(key=lambda g: len(g.urls), reverse=True)
    dup_descs.sort(key=lambda g: len(g.urls), reverse=True)

    return SiteAuditSummary(
        site_url=site_url,
        pages_audited=len(pages),
        http_errors=http_errors,
        noindex_in_sitemap=noindex_in_sitemap,
        orphan_pages=orphan_pages,
        broken_links=broken_links,
        inbound_link_counts=dict(sorted(inbound_counts.items(), key=lambda kv: kv[1], reverse=True)),
        duplicate_titles=dup_titles,
        duplicate_descriptions=dup_descs,
        issue_counts=dict(sorted(issue_counts.items(), key=lambda kv: kv[1], reverse=True)),
        pages=pages,
    )
