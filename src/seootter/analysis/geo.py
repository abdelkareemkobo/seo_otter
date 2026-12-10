"""2026 AI Search / GEO readiness audit: AI crawler robots.txt rules, llms.txt, and extractability."""

from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx

from ..adapters.web import DEFAULT_USER_AGENT, WebSource
from ..models import AuditIssue, BotAccessRule, GeoReadinessReport, PageDocument

AI_BOTS: list[tuple[str, str]] = [
    ("OAI-SearchBot", "ChatGPT Search indexing"),
    ("ChatGPT-User", "ChatGPT live browsing"),
    ("GPTBot", "OpenAI model training"),
    ("PerplexityBot", "Perplexity AI search"),
    ("ClaudeBot", "Anthropic Claude crawler"),
    ("Google-Extended", "Google Gemini / AI grounding"),
    ("Googlebot", "Google Search core"),
    ("Bingbot", "Bing & ChatGPT Search index"),
]


def parse_robots_groups(robots_txt: str) -> dict[str, list[tuple[str, str]]]:
    """Parse robots.txt (stripping UTF-8 BOM) into lowercase user-agent -> rules."""
    groups: dict[str, list[tuple[str, str]]] = {}
    current_agents: list[str] = []
    saw_rule = False

    for raw_line in robots_txt.lstrip("\ufeff").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        directive, value = [part.strip() for part in line.split(":", 1)]
        d_low = directive.lower()
        if d_low == "user-agent":
            if saw_rule:
                current_agents = []
                saw_rule = False
            agent = value.lower()
            current_agents.append(agent)
            groups.setdefault(agent, [])
        elif d_low in ("allow", "disallow") and current_agents:
            saw_rule = True
            for agent in current_agents:
                groups.setdefault(agent, []).append((d_low, value))
    return groups


def evaluate_bot_access(
    robots_txt: str, bot_name: str, purpose: str, *, path: str = "/"
) -> BotAccessRule:
    """Evaluate robots.txt access for a specific bot using RFC 9309 longest-match precedence."""
    groups = parse_robots_groups(robots_txt)
    bot_key = bot_name.lower()
    rules = groups.get(bot_key)
    if rules is None:
        rules = groups.get("*", [])

    # Check if root "/" is disallowed or partially restricted
    best_match: tuple[int, str, str] | None = None  # (len, directive, pattern)
    partial_disallows: list[str] = []

    for directive, pattern in rules:
        if directive == "disallow" and pattern == "":
            continue
        if directive == "disallow" and pattern != "/":
            partial_disallows.append(pattern)

        # RFC 9309 wildcard (*) and end-of-URL anchor ($) matching
        end_anchor = pattern.endswith("$")
        core = pattern[:-1] if end_anchor else pattern
        regex = "^" + re.escape(core).replace(r"\*", ".*") + ("$" if end_anchor else "")
        if re.match(regex, path):
            score = len(pattern)
            # On equal length, Allow takes precedence over Disallow (RFC 9309)
            if best_match is None or score > best_match[0] or (
                score == best_match[0] and directive == "allow"
            ):
                best_match = (score, directive, pattern)

    if best_match and best_match[1] == "disallow":
        return BotAccessRule(
            bot=bot_name,
            purpose=purpose,
            status="blocked",
            matched_rule=f"Disallow: {best_match[2]}",
        )
    if partial_disallows and bot_key in groups:
        return BotAccessRule(
            bot=bot_name,
            purpose=purpose,
            status="partial",
            matched_rule=f"Disallow: {partial_disallows[0]}",
        )
    return BotAccessRule(
        bot=bot_name,
        purpose=purpose,
        status="allowed",
        matched_rule=f"Allow: {best_match[2]}" if best_match else None,
    )


def evaluate_geo_readiness(
    doc: PageDocument,
    *,
    robots_txt: str | None,
    llms_txt: str | None = None,
    llms_full_txt: str | None = None,
) -> GeoReadinessReport:
    """Pure GEO readiness evaluator (easy to unit test without network)."""
    parsed = urlparse(doc.final_url or doc.url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path or "/"

    bot_rules = [
        evaluate_bot_access(robots_txt or "", bot, purpose, path=path)
        for bot, purpose in AI_BOTS
    ]

    findings: list[AuditIssue] = []

    if robots_txt is None:
        findings.append(
            AuditIssue(
                severity="info",
                code="missing_robots_txt",
                message="No robots.txt found (crawlers default to allowed, but explicit sitemap + bot policy is cleaner).",
            )
        )

    blocked_search_ai = [
        r.bot for r in bot_rules if r.status == "blocked" and r.bot in ("OAI-SearchBot", "PerplexityBot", "Bingbot", "Googlebot")
    ]
    if blocked_search_ai:
        findings.append(
            AuditIssue(
                severity="error",
                code="ai_search_crawler_blocked",
                message=f"robots.txt blocks search/citation crawlers: {', '.join(blocked_search_ai)}",
            )
        )

    # Validate llms.txt isn't an HTML 200 fallback (common SPA trap!)
    llms_clean = (
        llms_txt is not None
        and len(llms_txt.strip()) > 0
        and "<html" not in llms_txt[:300].lower()
        and "<!doctype html" not in llms_txt[:300].lower()
    )
    llms_full_clean = (
        llms_full_txt is not None
        and len(llms_full_txt.strip()) > 0
        and "<html" not in llms_full_txt[:300].lower()
        and "<!doctype html" not in llms_full_txt[:300].lower()
    )
    if not llms_clean:
        findings.append(
            AuditIssue(
                severity="info",
                code="missing_llms_txt",
                message=f"No plain-text {origin}/llms.txt found (helpful index for AI coding & search agents).",
            )
        )

    snippet_restricted = False
    if doc.meta_robots:
        low = doc.meta_robots.lower()
        if "nosnippet" in low or "max-snippet:0" in low or "noindex" in low:
            snippet_restricted = True
            findings.append(
                AuditIssue(
                    severity="error",
                    code="snippet_or_index_restricted",
                    message=f"meta robots '{doc.meta_robots}' restricts AI/search citations or snippets.",
                )
            )

    has_org_same_as = False
    has_faq = False
    has_primary_entity = False
    for block in doc.jsonld:
        raw_t = block.get("@type")
        if isinstance(raw_t, str):
            types = [raw_t]
        elif isinstance(raw_t, list):
            types = [str(x) for x in raw_t]
        else:
            types = []
        if any(t in ("Organization", "Person", "Store", "LocalBusiness") for t in types) and block.get("sameAs"):
            has_org_same_as = True
        if any(t in ("FAQPage", "QAPage") for t in types):
            has_faq = True
        if any(t in ("Article", "BlogPosting", "NewsArticle", "Product", "ProductGroup", "SoftwareApplication") for t in types):
            has_primary_entity = True

    if not has_org_same_as:
        findings.append(
            AuditIssue(
                severity="info",
                code="missing_entity_same_as",
                message="No Organization/Person JSON-LD with sameAs links (helps AI search engines verify brand identity).",
            )
        )

    if len(doc.h2) < 2 and doc.word_count >= 200:
        findings.append(
            AuditIssue(
                severity="warning",
                code="low_section_structure",
                message=f"Only {len(doc.h2)} <h2> headings across {doc.word_count} words; clear Q&A subheadings improve AI citation extractability.",
            )
        )

    if doc.word_count < 150:
        findings.append(
            AuditIssue(
                severity="warning",
                code="thin_extractable_text",
                message=f"Only {doc.word_count} visible HTML words; AI crawlers rarely execute heavy client JS.",
            )
        )

    return GeoReadinessReport(
        url=doc.final_url or doc.url,
        origin=origin,
        robots_txt_found=robots_txt is not None,
        bot_access=bot_rules,
        llms_txt_found=llms_clean,
        llms_txt_bytes=len(llms_txt.encode("utf-8")) if llms_clean and llms_txt else 0,
        llms_full_txt_found=llms_full_clean,
        has_organization_same_as=has_org_same_as,
        has_faq_or_qa_schema=has_faq,
        has_article_or_product_schema=has_primary_entity,
        snippet_restricted=snippet_restricted,
        h2_count=len(doc.h2),
        word_count=doc.word_count,
        findings=findings,
    )


def run_geo_check(url: str, *, timeout: float = 20.0) -> GeoReadinessReport:
    """Fetch live page, robots.txt, and llms.txt to produce a factual 2026 GEO readiness report."""
    target = url if "://" in url else f"https://{url}"
    ws = WebSource(timeout=timeout)
    doc = ws.fetch_page(target)
    parsed = urlparse(doc.final_url or target)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    robots_txt: str | None = None
    llms_txt: str | None = None
    llms_full_txt: str | None = None

    with httpx.Client(
        timeout=timeout, headers={"User-Agent": DEFAULT_USER_AGENT}, follow_redirects=True
    ) as client:
        for rel, slot in (("/robots.txt", "robots"), ("/llms.txt", "llms"), ("/llms-full.txt", "full")):
            try:
                resp = client.get(f"{origin}{rel}")
                if resp.status_code == 200:
                    if slot == "robots":
                        robots_txt = resp.text
                    elif slot == "llms":
                        llms_txt = resp.text
                    else:
                        llms_full_txt = resp.text
            except httpx.HTTPError:
                continue

    return evaluate_geo_readiness(
        doc, robots_txt=robots_txt, llms_txt=llms_txt, llms_full_txt=llms_full_txt
    )
