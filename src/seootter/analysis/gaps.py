"""Content gap analysis: find real GSC queries (EN & Arabic) a page ranks for but barely covers."""

from __future__ import annotations

import re

from ..models import ContentGap, PageDocument, QueryMetric

ARABIC_DIACRITICS = re.compile(r"[\u0617-\u061A\u064B-\u0652\u0670\u0640]")
TOKEN_RE = re.compile(r"[a-zA-Z0-9\u0621-\u064A]+")

STOPWORDS = {
    # English
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is", "it",
    "of", "on", "or", "that", "the", "to", "with", "this", "your", "you", "my",
    # Arabic (normalized)
    "في", "من", "الي", "علي", "عن", "مع", "او", "و", "ان", "ما", "لا", "لم", "لن",
    "هذا", "هذه", "ذلك", "تلك", "التي", "الذي", "كان", "بعد", "قبل", "بين", "كل",
}

QUESTION_STARTERS = {
    "how", "what", "why", "when", "where", "which", "who", "can", "does", "is", "vs",
    "best", "price", "cost", "review",
    "كيف", "ما", "ماذا", "لماذا", "متي", "اين", "هل", "افضل", "سعر", "اسعار", "مقارنه", "الفرق",
}


def normalize_text(text: str) -> str:
    """Normalize English and Arabic text (strip tashkeel, unify alef/teh marbuta/alef maksura)."""
    text = text.lower()
    text = ARABIC_DIACRITICS.sub("", text)
    text = (
        text.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ة", "ه")
        .replace("ى", "ي")
    )
    return text


def tokenize(text: str) -> list[str]:
    norm = normalize_text(text)
    tokens = []
    for tok in TOKEN_RE.findall(norm):
        if len(tok) <= 1 or tok in STOPWORDS:
            continue
        # Strip leading Arabic definite article "ال" for better root/stem matching
        if len(tok) > 4 and tok.startswith("ال"):
            tokens.append(tok[2:])
        tokens.append(tok)
    return tokens


def is_question_query(query: str) -> bool:
    if "?" in query or "؟" in query:
        return True
    words = TOKEN_RE.findall(normalize_text(query))
    return any(w in QUESTION_STARTERS for w in words[:3])


def find_content_gaps(
    page: PageDocument,
    queries: list[QueryMetric],
    *,
    min_impressions: int = 20,
    max_coverage: float = 0.7,
    limit: int = 25,
) -> list[ContentGap]:
    """Identify GSC queries the page ranks for whose core terms are missing from visible copy."""
    corpus = " ".join([page.title, page.meta_description, *page.h1, *page.h2, page.text])
    page_tokens = set(tokenize(corpus))
    norm_corpus = normalize_text(corpus)

    gaps: list[ContentGap] = []
    for q in queries:
        if q.impressions < min_impressions:
            continue
        raw_terms = [t for t in TOKEN_RE.findall(normalize_text(q.query)) if len(t) > 1 and t not in STOPWORDS]
        if not raw_terms:
            continue

        missing: list[str] = []
        matched = 0
        for term in dict.fromkeys(raw_terms):
            stem = term[2:] if len(term) > 4 and term.startswith("ال") else term
            if term in page_tokens or stem in page_tokens or stem in norm_corpus:
                matched += 1
            else:
                missing.append(term)

        unique_count = len(dict.fromkeys(raw_terms))
        coverage = matched / unique_count if unique_count else 1.0
        if coverage < max_coverage and missing:
            gaps.append(
                ContentGap(
                    query=q.query,
                    impressions=q.impressions,
                    clicks=q.clicks,
                    position=q.position,
                    ctr=q.ctr,
                    missing_terms=missing,
                    coverage_ratio=round(coverage, 2),
                    is_question=is_question_query(q.query),
                )
            )

    gaps.sort(key=lambda g: (g.is_question, g.impressions), reverse=True)
    return gaps[:limit]
