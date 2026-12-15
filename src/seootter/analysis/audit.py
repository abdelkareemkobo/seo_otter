"""Live HTML technical SEO and 2026 e-commerce JSON-LD audit for any website."""

from __future__ import annotations

import math
import re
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
        "required": ["name"],
        "recommended": ["image", "description", "brand"],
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

_PLACEHOLDER = re.compile(r"^(?:lorem ipsum\b|(?:todo|tbd|placeholder|n/a)(?:$|:))", re.IGNORECASE)


def _is_present(value: Any) -> bool:
    """Return True when a JSON-LD value is meaningfully populated (0 and False count as present)."""
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return len(value) > 0
    if isinstance(value, list):
        return any(_is_present(item) for item in value)
    return True


def _has_path(obj: Any, dotted_path: str) -> bool:
    """Check whether a dotted field path exists (handling nested dicts and lists of dicts)."""
    parts = dotted_path.split(".")
    current: Any = obj
    for idx, part in enumerate(parts):
        if isinstance(current, list):
            rest = ".".join(parts[idx:])
            return any(_has_path(item, rest) for item in current)
        if not isinstance(current, dict) or part not in current or not _is_present(current[part]):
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


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not _PLACEHOLDER.match(value.strip())


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        num = float(value)
    except (ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


def _nodes(value: Any, refs: dict[str, dict[str, Any]]):
    """JSON-LD properties may be single nodes, lists, or references into the graph."""
    for item in value if isinstance(value, list) else (value,):
        if not isinstance(item, dict):
            yield {}
            continue
        key = item.get("@id")
        target = refs.get(key) if isinstance(key, str) else None
        yield {**target, **item} if target and target is not item else item


def _valid_rating(rating: dict[str, Any]) -> bool:
    value = rating.get("ratingValue")
    if isinstance(value, str):
        value = value.strip()
        if value.endswith("%"):
            pct = _number(value[:-1])
            return pct is not None and 0 <= pct <= 100
        if "/" in value:
            score, scale = map(_number, value.split("/", 1))
            return score is not None and scale is not None and scale > 0 and 0 <= score <= scale
    score = _number(value)
    best = _number(rating.get("bestRating", 5))
    worst = _number(rating.get("worstRating", 1))
    return score is not None and best is not None and worst is not None and worst <= score <= best


def _review_errors(review: dict[str, Any], refs: dict[str, dict[str, Any]]):
    author = review.get("author")
    if not _has_text(author) and not any(_has_text(a.get("name")) for a in _nodes(author, refs)):
        yield "review.author"
    if "reviewBody" in review and not _has_text(review["reviewBody"]):
        yield "review.reviewBody"
    if "reviewRating" in review:
        if not any(_valid_rating(r) for r in _nodes(review["reviewRating"], refs)):
            yield "review.reviewRating"
    else:
        # Editorial pros/cons can replace a score with at least two statements.
        notes = sum(
            _has_text(item.get("name"))
            for field in ("positiveNotes", "negativeNotes")
            for group in _nodes(review.get(field), refs)
            for item in _nodes(group.get("itemListElement"), refs)
        )
        if notes < 2:
            yield "review.reviewRating"


def _product_finding(block: dict[str, Any], refs: dict[str, dict[str, Any]]) -> SchemaFinding:
    spec = SCHEMA_SPEC["Product"]
    required = [key for key in spec["required"] if not _has_text(block.get(key))]
    recommended = [key for key in spec["recommended"] if not _has_path(block, key)]
    if not any(_is_present(block.get(k)) for k in ("offers", "review", "aggregateRating")):
        required.append("offers|review|aggregateRating")

    if block.get("review") is not None:
        for review in _nodes(block["review"], refs):
            required.extend(_review_errors(review, refs))
    if block.get("aggregateRating") is not None:
        for rating in _nodes(block["aggregateRating"], refs):
            if not _valid_rating(rating):
                required.append("aggregateRating.ratingValue")
            counts = (_number(rating.get(key)) for key in ("reviewCount", "ratingCount"))
            if not any(n and n > 0 and n.is_integer() for n in counts):
                required.append("aggregateRating.ratingCount|reviewCount")

    # Only declared offers need merchant checks, even on a page that also has a review.
    if block.get("offers") is not None:
        if block["offers"] == []:
            required.append("offers")
        if "image" in recommended:
            recommended.remove("image")
            required.append("image")
        recommended.extend(k for k in ("sku", "aggregateRating") if not _has_path(block, k))
        for offer in _nodes(block["offers"], refs):
            aggregate = "AggregateOffer" in _normalize_schema_types(offer)
            price_key = "lowPrice" if aggregate else "price"
            prices = [offer]
            if not aggregate and "priceSpecification" in offer:
                prices.extend(_nodes(offer["priceSpecification"], refs))
            if not any((n := _number(p.get(price_key))) is not None and n >= 0 for p in prices):
                required.append(f"offers.{price_key}")
            if not any(_has_text(p.get("priceCurrency")) for p in prices):
                required.append("offers.priceCurrency")
            fields = ("highPrice", "offerCount") if aggregate else (
                "availability", "hasMerchantReturnPolicy", "shippingDetails"
            )
            recommended.extend(f"offers.{k}" for k in fields if not _has_path(offer, k))
    return SchemaFinding(
        schema_type="Product",
        valid=not required,
        missing_required=list(dict.fromkeys(required)),
        missing_recommended=list(dict.fromkeys(recommended)),
    )


def _validate_jsonld_detailed(
    blocks: list[dict[str, Any]],
) -> tuple[list[str], list[SchemaFinding], list[bool]]:
    """Validate JSON-LD blocks and track which findings represent merchant Product offers."""
    id_index = {
        block["@id"]: block
        for block in blocks
        if isinstance(block, dict) and isinstance(block.get("@id"), str) and block["@id"].strip()
    }
    types_seen: list[str] = []
    findings: list[SchemaFinding] = []
    merchant_flags: list[bool] = []
    for block in blocks:
        for stype in _normalize_schema_types(block):
            if stype not in types_seen:
                types_seen.append(stype)
            if stype == "Product":
                findings.append(_product_finding(block, id_index))
                merchant_flags.append(block.get("offers") is not None)
                continue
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
            merchant_flags.append(False)
    return types_seen, findings, merchant_flags


def validate_jsonld(blocks: list[dict[str, Any]]) -> tuple[list[str], list[SchemaFinding]]:
    """Validate extracted JSON-LD blocks against Google Rich Results & Merchant specs."""
    types_seen, findings, _ = _validate_jsonld_detailed(blocks)
    return types_seen, findings


def _looks_like_ecommerce(doc: PageDocument, schema_types: list[str]) -> bool:
    if any(t in ("Offer", "AggregateOffer", "ProductGroup") for t in schema_types):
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

    schema_types, schema_findings, merchant_flags = _validate_jsonld_detailed(doc.jsonld)
    is_ecom = any(merchant_flags) or _looks_like_ecommerce(doc, schema_types)

    if is_ecom and "Product" not in schema_types and "ProductGroup" not in schema_types:
        issues.append(
            AuditIssue(
                severity="error",
                code="missing_product_schema",
                message="URL looks like an e-commerce product page but has no Product JSON-LD schema",
            )
        )

    for finding, is_merchant_product in zip(schema_findings, merchant_flags, strict=True):
        if finding.missing_required:
            issues.append(
                AuditIssue(
                    severity="error",
                    code=f"schema_{finding.schema_type.lower()}_required",
                    message=f"{finding.schema_type} JSON-LD missing required fields: {', '.join(finding.missing_required)}",
                )
            )
        elif finding.schema_type == "Product" and is_merchant_product and finding.missing_recommended:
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
