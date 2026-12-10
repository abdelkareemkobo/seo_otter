"""Zero-ML, GSC-powered internal linking suggestions (English & Arabic normalized)."""

from __future__ import annotations

from urllib.parse import urlparse

from ..db import Database
from ..models import InternalLinkSuggestion, PageDocument
from .gaps import normalize_text
from .search import get_quick_wins, resolve_analysis_window


def _norm_page(url: str) -> str:
    p = urlparse(url)
    path = p.path.rstrip("/") or "/"
    return f"{p.scheme.lower()}://{p.netloc.lower()}{path}"


def suggest_internal_links(
    db: Database,
    site_url: str,
    docs: list[PageDocument],
    *,
    days: int = 28,
    min_impressions: int = 30,
    limit: int = 20,
) -> list[InternalLinkSuggestion]:
    """Find crawled pages whose copy mentions a striking-distance target's query without linking to it."""
    s_date, e_date = resolve_analysis_window(db, site_url, days=days)
    wins = get_quick_wins(
        db,
        site_url,
        s_date,
        e_date,
        min_impressions=min_impressions,
        min_position=5.0,
        max_position=35.0,
        limit=60,
    )
    if not wins or not docs:
        return []

    # Map each target URL (from GSC wins) to its highest-impression striking-distance query
    target_best: dict[str, tuple[str, int, float, str]] = {}
    for w in wins:
        if not w.page:
            continue
        clean_target = w.page.split("#", 1)[0]
        t_key = _norm_page(clean_target)
        if t_key not in target_best:
            target_best[t_key] = (w.query, w.impressions, w.position, clean_target)

    # Pre-normalize source docs & existing outbound link sets
    prepared_sources = []
    for doc in docs:
        src_url = doc.final_url or doc.url
        src_key = _norm_page(src_url)
        existing_links = {_norm_page(u) for u in doc.internal_link_targets}
        norm_body = normalize_text(f"{doc.title} {' '.join(doc.h2)} {doc.text}")
        prepared_sources.append((src_url, src_key, existing_links, norm_body))

    suggestions: list[InternalLinkSuggestion] = []
    seen_pairs: set[tuple[str, str]] = set()

    for t_key, (query, imp, pos, target_url) in target_best.items():
        norm_q = normalize_text(query).strip()
        if len(norm_q) < 4:
            continue
        q_tokens = [t for t in norm_q.split() if len(t) > 2]
        if not q_tokens:
            continue

        for src_url, src_key, existing_links, norm_body in prepared_sources:
            if src_key == t_key or t_key in existing_links:
                continue
            if (src_key, t_key) in seen_pairs:
                continue

            # Exact normalized phrase match, or all significant words appear in source body
            exact = norm_q in norm_body
            all_words = len(q_tokens) >= 2 and all(tok in norm_body for tok in q_tokens)
            if exact or all_words:
                seen_pairs.add((src_key, t_key))
                match_kind = "exact phrase" if exact else "all query terms"
                suggestions.append(
                    InternalLinkSuggestion(
                        source_url=src_url,
                        target_url=target_url,
                        anchor_query=query,
                        target_impressions=imp,
                        target_position=pos,
                        reason=f"Source mentions {match_kind} '{query}' but does not link to target (pos {pos:.1f}, {imp:,} imp).",
                    )
                )

    suggestions.sort(key=lambda s: s.target_impressions, reverse=True)
    return suggestions[:limit]
