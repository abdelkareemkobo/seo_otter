"""Focused test suite for seootter v2 core (DB parity, 2026 AIO drops, EN+AR gaps, e-commerce audit)."""

from __future__ import annotations

from pathlib import Path

from seootter.adapters.web import parse_html_document
from seootter.analysis.audit import audit_page
from seootter.analysis.gaps import find_content_gaps
from seootter.analysis.search import (
    get_aio_drops,
    get_cannibalization,
    get_quick_wins,
    get_stored_totals,
)
from seootter.db import Database
from seootter.models import QueryMetric


def _seed_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test.db")
    db.ensure_schema()
    db.add_website("https://example.com", "Example", lang="en")

    # Previous period: 2026-10-01 .. 2026-10-02
    db.store_gsc_day(
        "sc-domain:example.com",
        "2026-10-01",
        rows=[
            {
                "keys": ["best running shoes", "https://example.com/shoes", "usa", "mobile"],
                "clicks": 50,
                "impressions": 500,
                "ctr": 0.10,
                "position": 3.0,
            },
            {
                "keys": ["cheap running shoes", "https://example.com/shoes", "usa", "mobile"],
                "clicks": 10,
                "impressions": 400,
                "ctr": 0.025,
                "position": 12.0,
            },
        ],
        totals={"clicks": 70, "impressions": 1000, "ctr": 0.07, "position": 6.5},
    )
    # Current period: 2026-10-02 .. 2026-10-02 (impressions UP, position steady, CTR crushed -> AIO drop!)
    db.store_gsc_day(
        "sc-domain:example.com",
        "2026-10-02",
        rows=[
            {
                "keys": ["best running shoes", "https://example.com/shoes", "usa", "mobile"],
                "clicks": 18,
                "impressions": 600,
                "ctr": 0.03,
                "position": 3.2,
            },
            {
                "keys": ["cheap running shoes", "https://example.com/shoes", "usa", "mobile"],
                "clicks": 8,
                "impressions": 300,
                "ctr": 0.0267,
                "position": 11.0,
            },
            {
                "keys": ["cheap running shoes", "https://example.com/blog/budget-shoes", "usa", "mobile"],
                "clicks": 4,
                "impressions": 200,
                "ctr": 0.02,
                "position": 14.0,
            },
        ],
        totals={"clicks": 35, "impressions": 1200, "ctr": 0.029, "position": 7.1},
    )
    return db


def test_stored_totals_and_wins_and_aio_drops(tmp_path: Path) -> None:
    db = _seed_db(tmp_path)

    totals = get_stored_totals(db, "sc-domain:example.com", "2026-10-02", "2026-10-02")
    assert totals.source == "local_ungrouped_totals"
    assert totals.clicks == 35
    assert totals.impressions == 1200

    wins = get_quick_wins(db, "sc-domain:example.com", "2026-10-02", "2026-10-02", min_impressions=100)
    assert len(wins) == 1
    assert wins[0].query == "cheap running shoes"
    # Impression-weighted position: (11*300 + 14*200) / 500 = 12.2
    assert wins[0].position == 12.2

    drops = get_aio_drops(db, "sc-domain:example.com", "2026-10-02", "2026-10-02", min_impressions=200)
    assert len(drops) == 1
    assert drops[0].target == "best running shoes"
    assert drops[0].ctr_drop_pct == 70.0

    canob = get_cannibalization(db, "sc-domain:example.com", "2026-10-02", "2026-10-02", min_impressions=100)
    assert len(canob) == 1
    assert canob[0].page_count == 2


def test_arabic_and_english_content_gaps() -> None:
    html = """
    <html lang="ar"><head><title>دليل عزل الأسطح بالفوم</title></head>
    <body><h1>عزل الاسطح بالفوم</h1><p>نشرح هنا مميزات عزل الفوم الحراري والمائي للمباني.</p></body></html>
    """
    doc = parse_html_document("https://awazly.com/foam", html)
    queries = [
        QueryMetric(query="عزل الأسطح بالفوم", clicks=20, impressions=500, ctr=0.04, position=4.0),
        QueryMetric(query="كم سعر متر عزل الفوم", clicks=5, impressions=300, ctr=0.016, position=9.0),
    ]
    gaps = find_content_gaps(doc, queries, min_impressions=20)
    assert len(gaps) == 1
    assert gaps[0].query == "كم سعر متر عزل الفوم"
    assert gaps[0].is_question is True
    assert "سعر" in gaps[0].missing_terms


def test_ecommerce_product_audit() -> None:
    html = """
    <html>
      <head>
        <title>Organic Whey Protein 2kg — Fast Shipping</title>
        <meta name="description" content="Clean whey protein powder with 25g protein per scoop and verified lab tests." />
        <link rel="canonical" href="https://store.example.com/products/whey-2kg" />
        <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Organic Whey Protein 2kg",
            "image": "https://store.example.com/whey.jpg",
            "offers": {
              "@type": "Offer",
              "price": "49.99",
              "priceCurrency": "USD"
            }
          }
        </script>
      </head>
      <body>
        <h1>Organic Whey Protein 2kg</h1>
        <p>Detailed product overview with lab results and usage guide.</p>
        <a href="/shipping">Shipping</a><a href="/returns">Returns</a><a href="/faq">FAQ</a>
        <img src="/whey.jpg" />
        <img src="/icon.svg" alt="" />
        <img src="/hash.webp" alt="cmpnhf2wv036k_whey.webp" />
      </body>
    </html>
    """
    doc = parse_html_document("https://store.example.com/products/whey-2kg", html)
    audit = audit_page(doc)

    assert audit.is_ecommerce_page is True
    assert "Product" in audit.schema_types
    codes = {i.code for i in audit.issues}
    assert "missing_image_alt" in codes
    assert "filename_image_alt" in codes
    assert audit.images_missing_alt == 1  # alt="" decorative icon is NOT counted as missing
    assert "schema_product_merchant_fields" in codes
    # Missing offers.availability, offers.hasMerchantReturnPolicy, offers.shippingDetails
    product_finding = next(f for f in audit.schema_findings if f.schema_type == "Product")
    assert "offers.availability" in product_finding.missing_recommended
    assert "offers.hasMerchantReturnPolicy" in product_finding.missing_recommended


def test_editorial_product_review_and_aggregate_rating_without_offers() -> None:
    # Editorial review page (modeled on protienai.com/reviews/yava-labs-creatine-pure-300-g)
    editorial_review_html = """
    <html lang="ar">
      <head>
        <title>مراجعة يافا لابز كرياتين بيور 60 جرعة — 87/100</title>
        <meta name="description" content="تحليل المكونات والجرعة والقيمة مقابل السعر والمميزات والعيوب لمنتج يافا لابز كرياتين بيور." />
        <link rel="canonical" href="https://www.protienai.com/reviews/yava-labs-creatine-pure-300-g" />
        <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": "مراجعة يافا لابز كرياتين بيور",
            "image": "https://www.protienai.com/images/yava-labs-creatine-pure-300-g.webp",
            "datePublished": "2026-04-21",
            "author": {"@type": "Person", "name": "Abdelkareem Elkhateb"}
          }
        </script>
        <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@id": "https://www.protienai.com/reviews/yava-labs-creatine-pure-300-g#product",
            "@type": "Product",
            "name": "Yava Labs Creatine Pure",
            "description": "Creatine monohydrate 300g, 60 servings.",
            "image": "https://www.protienai.com/images/yava-labs-creatine-pure-300-g.webp",
            "brand": {"@type": "Brand", "name": "YAVA LABS"},
            "review": {
              "@type": "Review",
              "name": "مراجعة يافا لابز كرياتين بيور",
              "author": {"@type": "Organization", "name": "بروتين ايه آي"},
              "reviewBody": "تحليل كامل للمكونات والملصق الغذائي.",
              "positiveNotes": {
                "@type": "ItemList",
                "itemListElement": [
                  {"@type": "ListItem", "position": 1, "name": "5g serving size"},
                  {"@type": "ListItem", "position": 2, "name": "5000mg creatine monohydrate"}
                ]
              },
              "negativeNotes": {
                "@type": "ItemList",
                "itemListElement": [
                  {"@type": "ListItem", "position": 1, "name": "No independent lab purity test"}
                ]
              },
              "reviewRating": {
                "@type": "Rating",
                "ratingValue": 87,
                "bestRating": 100,
                "worstRating": 0
              }
            }
          }
        </script>
      </head>
      <body>
        <h1>مراجعة يافا لابز كرياتين بيور</h1>
        <p>Editorial review content explaining ingredients, dosage, and pros and cons.</p>
        <a href="/reviews">Reviews</a><a href="/about">About</a><a href="/compare">Compare</a>
      </body>
    </html>
    """
    doc = parse_html_document(
        "https://www.protienai.com/reviews/yava-labs-creatine-pure-300-g", editorial_review_html
    )
    audit = audit_page(doc)

    assert audit.is_ecommerce_page is False
    product_finding = next(f for f in audit.schema_findings if f.schema_type == "Product")
    assert product_finding.valid is True
    assert product_finding.missing_required == []
    assert product_finding.missing_recommended == []
    codes = {i.code for i in audit.issues}
    assert "schema_product_required" not in codes
    assert "schema_product_merchant_fields" not in codes
    assert "missing_product_schema" not in codes

    # Editorial pros/cons Product review without reviewRating, image, or offers (Google Product snippet spec)
    pros_cons_html = """
    <html>
      <head>
        <title>Cheese Knife Pro Editorial Review — Full Test</title>
        <meta name="description" content="Hands-on editorial review of Cheese Knife Pro covering cutting performance and ergonomics." />
        <link rel="canonical" href="https://reviews.example.com/reviews/cheese-knife-pro" />
        <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Cheese Grater Pro",
            "review": {
              "@type": "Review",
              "author": {"@type": "Person", "name": "Pascal Van Cleeff"},
              "positiveNotes": {
                "@type": "ItemList",
                "itemListElement": [
                  {"@type": "ListItem", "position": 1, "name": "Consistent results"},
                  {"@type": "ListItem", "position": 2, "name": "Still sharp after many uses"}
                ]
              }
            }
          }
        </script>
      </head>
      <body><h1>Cheese Grater Pro Review</h1><a href="/a">A</a><a href="/b">B</a><a href="/c">C</a></body>
    </html>
    """
    pros_doc = parse_html_document("https://reviews.example.com/reviews/cheese-knife-pro", pros_cons_html)
    pros_audit = audit_page(pros_doc)
    assert pros_audit.is_ecommerce_page is False
    pros_finding = next(f for f in pros_audit.schema_findings if f.schema_type == "Product")
    assert pros_finding.valid is True
    assert pros_finding.missing_required == []
    assert all(not f.startswith("offers.") for f in pros_finding.missing_recommended)
    assert "schema_product_merchant_fields" not in {i.code for i in pros_audit.issues}

    # Editorial Product with valid aggregateRating and no offers
    agg_html = """
    <html>
      <head>
        <title>Executive Anvil Community Rating & Breakdown</title>
        <meta name="description" content="Aggregated community rating and durability notes for the Executive Anvil." />
        <link rel="canonical" href="https://reviews.example.com/ratings/executive-anvil" />
        <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Executive Anvil",
            "aggregateRating": {
              "@type": "AggregateRating",
              "ratingValue": 4.4,
              "reviewCount": 89
            }
          }
        </script>
      </head>
      <body><h1>Executive Anvil</h1><a href="/a">A</a><a href="/b">B</a><a href="/c">C</a></body>
    </html>
    """
    agg_doc = parse_html_document("https://reviews.example.com/ratings/executive-anvil", agg_html)
    agg_audit = audit_page(agg_doc)
    assert agg_audit.is_ecommerce_page is False
    agg_finding = next(f for f in agg_audit.schema_findings if f.schema_type == "Product")
    assert agg_finding.valid is True
    assert agg_finding.missing_required == []
    assert "schema_product_required" not in {i.code for i in agg_audit.issues}
    assert "schema_product_merchant_fields" not in {i.code for i in agg_audit.issues}


def test_product_validation_rejects_missing_data_bogus_reviews_and_broken_offers() -> None:
    from seootter.analysis.audit import validate_jsonld

    # 1. Missing all of offers, review, aggregateRating
    _, findings = validate_jsonld([{"@type": "Product", "name": "Bare Product"}])
    assert findings[0].valid is False
    assert "offers|review|aggregateRating" in findings[0].missing_required

    # 2. Bogus / placeholder / empty reviews must NOT satisfy Product snippet eligibility
    bad_reviews = [
        {},
        [],
        {"@type": "Review"},
        {
            "@type": "Review",
            "author": {"@type": "Person", "name": "TBD"},
            "reviewRating": {"@type": "Rating", "ratingValue": 5},
        },
        {
            "@type": "Review",
            "author": {"@type": "Person", "name": "Jane Doe"},
            "reviewBody": "Lorem ipsum dolor sit amet",
            "reviewRating": {"@type": "Rating", "ratingValue": 4},
        },
        {
            "@type": "Review",
            "author": {"@type": "Person", "name": "Jane Doe"},
            "reviewRating": {"@type": "Rating", "ratingValue": 0},
        },
        {
            "@type": "Review",
            "author": {"@type": "Person", "name": "Jane Doe"},
            "reviewRating": {"@type": "Rating", "ratingValue": 87},  # >5 without bestRating
        },
        {
            "@type": "Review",
            "author": {"@type": "Person", "name": "Jane Doe"},
            "positiveNotes": {
                "@type": "ItemList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "TODO"},
                    {"@type": "ListItem", "position": 2, "name": "Placeholder"},
                ],
            },
        },
        {
            "@type": "Review",
            "author": {"@type": "Person", "name": "Jane Doe"},
            "positiveNotes": {
                "@type": "ItemList",
                "itemListElement": [{"@type": "ListItem", "position": 1, "name": "Only one note"}],
            },
        },
    ]
    for bad_review in bad_reviews:
        _, f = validate_jsonld([{"@type": "Product", "name": "Creatine Pure", "review": bad_review}])
        assert f[0].valid is False, f"Expected bogus review to fail: {bad_review!r}"
        assert f[0].missing_required

    # 3. Invalid aggregateRating must NOT satisfy eligibility
    bad_aggs = [
        {},
        {"@type": "AggregateRating", "ratingValue": 4.5},  # missing count
        {"@type": "AggregateRating", "ratingValue": 4.5, "ratingCount": 0},  # zero count
        {"@type": "AggregateRating", "ratingValue": "N/A", "reviewCount": 10},
        {"@type": "AggregateRating", "ratingValue": 6.5, "reviewCount": 10},  # >5 without bestRating
    ]
    for bad_agg in bad_aggs:
        _, f = validate_jsonld([{"@type": "Product", "name": "Creatine Pure", "aggregateRating": bad_agg}])
        assert f[0].valid is False, f"Expected invalid aggregateRating to fail: {bad_agg!r}"

    # 4. Actual Offer checks preserved: missing price/currency/image or broken offers alongside valid review
    _, f_no_price = validate_jsonld(
        [
            {
                "@type": "Product",
                "name": "Whey 2kg",
                "image": "https://store.example.com/whey.jpg",
                "offers": {"@type": "Offer", "availability": "https://schema.org/InStock"},
            }
        ]
    )
    assert f_no_price[0].valid is False
    assert "offers.price" in f_no_price[0].missing_required
    assert "offers.priceCurrency" in f_no_price[0].missing_required

    _, f_no_image = validate_jsonld(
        [
            {
                "@type": "Product",
                "name": "Whey 2kg",
                "offers": {"@type": "Offer", "price": "49.99", "priceCurrency": "USD"},
            }
        ]
    )
    assert f_no_image[0].valid is False
    assert "image" in f_no_image[0].missing_required

    _, f_mixed_broken_offer = validate_jsonld(
        [
            {
                "@type": "Product",
                "name": "Whey 2kg",
                "image": "https://store.example.com/whey.jpg",
                "review": {
                    "@type": "Review",
                    "author": {"@type": "Person", "name": "Jane Doe"},
                    "reviewRating": {"@type": "Rating", "ratingValue": 4.5},
                },
                "offers": {"@type": "Offer"},
            }
        ]
    )
    assert f_mixed_broken_offer[0].valid is False
    assert "offers.price" in f_mixed_broken_offer[0].missing_required

    # 5. Valid AggregateOffer and priceSpecification Offer + @id graph author resolution
    _, f_agg_offer = validate_jsonld(
        [
            {
                "@type": "Product",
                "name": "Anvil",
                "image": "https://example.com/anvil.jpg",
                "offers": {"@type": "AggregateOffer", "lowPrice": 119.99, "priceCurrency": "USD"},
            }
        ]
    )
    assert f_agg_offer[0].valid is True
    assert "offers.hasMerchantReturnPolicy" not in f_agg_offer[0].missing_recommended

    _, f_spec_offer = validate_jsonld(
        [
            {
                "@type": "Product",
                "name": "Anvil",
                "image": "https://example.com/anvil.jpg",
                "offers": {
                    "@type": "Offer",
                    "priceSpecification": {"@type": "PriceSpecification", "price": 9.99, "priceCurrency": "AUD"},
                },
            }
        ]
    )
    assert f_spec_offer[0].valid is True
    assert "offers.price" not in f_spec_offer[0].missing_recommended
    assert "offers.priceCurrency" not in f_spec_offer[0].missing_recommended

    _, f_graph_ref = validate_jsonld(
        [
            {"@id": "https://example.com/#org", "@type": "Organization", "name": "Lab Reviews", "url": "https://example.com/"},
            {
                "@type": "Product",
                "name": "Creatine Pure",
                "review": {
                    "@type": "Review",
                    "author": {"@id": "https://example.com/#org"},
                    "reviewRating": {"@type": "Rating", "ratingValue": "87%"},
                },
            },
        ]
    )
    product_graph = next(f for f in f_graph_ref if f.schema_type == "Product")
    assert product_graph.valid is True

    # 6. Standalone Offer still enforces required fields
    _, f_standalone_offer = validate_jsonld([{"@type": "Offer", "price": "19.99"}])
    assert f_standalone_offer[0].valid is False
    assert "priceCurrency" in f_standalone_offer[0].missing_required
    assert "availability" in f_standalone_offer[0].missing_required


def test_mcp_server_registers_tools(tmp_path: Path) -> None:
    from seootter.mcp_server import create_mcp_server

    db = _seed_db(tmp_path)
    server = create_mcp_server(db_path=str(db.path))
    tools = {t.name for t in server._tool_manager.list_tools()}
    assert {
        "list_websites",
        "query_search",
        "db_schema",
        "query_sql",
        "get_visibility",
        "quick_wins",
        "aio_ctr_drops",
        "audit_url",
        "audit_site",
        "bing_overview",
        "index_report",
        "compare_engines",
        "geo_check",
        "anomaly_digest",
        "page_brief",
        "pagespeed_check",
        "tracked_keywords_rank",
        "rising_and_yoy",
        "internal_link_suggestions",
        "ai_search_performance",
    }.issubset(tools)
    # IndexNow must stay CLI-only (MCP stays strictly read-only)
    assert all("indexnow" not in name for name in tools)


def test_bing_provider_parsing_and_storage(tmp_path: Path, monkeypatch) -> None:
    from seootter.providers.bing import BingWebmasterProvider, clean_bing_position, parse_ms_date

    assert parse_ms_date("/Date(1727740800000-0700)/") == "2024-10-01"
    assert clean_bing_position(-1) is None
    assert clean_bing_position(4.567) == 4.57

    db = Database(tmp_path / "bing.db")
    db.ensure_schema()
    db.add_website("https://store.example.com", "Store", lang="en")

    provider = BingWebmasterProvider(api_key="test-key")

    def fake_get(self, method: str, site_url: str) -> list[dict]:
        if method == "GetQueryStats":
            return [
                {
                    "Date": "/Date(1759276800000-0700)/",
                    "Query": "organic whey protein",
                    "Clicks": 14,
                    "Impressions": 320,
                    "AvgClickPosition": 3.4,
                    "AvgImpressionPosition": 5.2,
                },
                {
                    "Date": "/Date(1759276800000-0700)/",
                    "Query": "whey protein price",
                    "Clicks": 0,
                    "Impressions": 90,
                    "AvgClickPosition": -1,
                    "AvgImpressionPosition": 11.5,
                },
            ]
        return [
            {
                "Date": "/Date(1759276800000-0700)/",
                "Query": "https://store.example.com/products/whey",
                "Clicks": 14,
                "Impressions": 410,
                "AvgClickPosition": 3.4,
                "AvgImpressionPosition": 6.6,
            }
        ]

    monkeypatch.setattr(BingWebmasterProvider, "_get", fake_get)

    sync_res = provider.sync(db, "store.example.com")
    assert sync_res.site_url == "https://store.example.com/"
    assert sync_res.query_rows == 2
    assert sync_res.page_rows == 1

    overview = db.get_bing_overview("https://store.example.com/")
    assert overview.total_clicks == 14
    assert overview.total_impressions == 410
    assert overview.top_queries[0].query == "organic whey protein"
    assert overview.top_pages[0].page == "https://store.example.com/products/whey"


def test_indexnow_dry_run_and_validation() -> None:
    import pytest

    from seootter.providers.bing import IndexNowClient, generate_indexnow_key

    key = generate_indexnow_key()
    assert len(key) == 32

    client = IndexNowClient()
    res = client.submit(
        ["https://example.com/a", "https://example.com/b", "https://example.com/a"],
        key=key,
        dry_run=True,
    )
    assert res.ok is True
    assert res.dry_run is True
    assert res.submitted_count == 2
    assert res.key_location == f"https://example.com/{key}.txt"

    with pytest.raises(ValueError, match="share host"):
        client.submit(["https://example.com/a", "https://other.com/b"], key=key, dry_run=True)


def test_site_audit_duplicates_and_noindex_in_sitemap() -> None:
    from seootter.analysis.audit import audit_site_documents

    doc1 = parse_html_document(
        "https://example.com/a",
        "<html><head><title>Shared Title</title><meta name='description' content='Same description text for both pages.' /></head><body><h1>Page A</h1></body></html>",
    )
    doc2 = parse_html_document(
        "https://example.com/b",
        "<html><head><title>Shared Title</title><meta name='robots' content='noindex, follow' /><meta name='description' content='Same description text for both pages.' /></head><body><h1>Page B</h1></body></html>",
    )
    doc3 = parse_html_document("https://example.com/broken", "Not found", status_code=404)

    summary = audit_site_documents("https://example.com", [doc1, doc2, doc3])
    assert summary.pages_audited == 3
    assert len(summary.http_errors) == 1
    assert summary.noindex_in_sitemap == ["https://example.com/b"]
    assert len(summary.duplicate_titles) == 1
    assert len(summary.duplicate_descriptions) == 1


def test_index_report_and_engine_comparison(tmp_path: Path) -> None:
    from seootter.analysis.search import compare_google_vs_bing
    from seootter.models import BingPageStat, BingQueryStat, IndexStatusRecord

    db = _seed_db(tmp_path)
    db.store_index_status(
        IndexStatusRecord(
            site_url="sc-domain:example.com",
            page_url="https://example.com/shoes",
            verdict="PASS",
            coverage_state="Submitted and indexed",
        )
    )
    db.store_index_status(
        IndexStatusRecord(
            site_url="sc-domain:example.com",
            page_url="https://example.com/old",
            verdict="NEUTRAL",
            coverage_state="Not found (404)",
        )
    )
    report = db.get_index_report("sc-domain:example.com")
    assert report.total_urls == 2
    assert report.indexed_count == 1
    assert report.not_indexed_count == 1
    assert report.by_coverage_state["Not found (404)"] == 1

    db.store_bing_query_stats(
        "https://example.com/",
        [
            BingQueryStat(
                date="2026-10-02",
                query="best running shoes",
                clicks=12,
                impressions=200,
                avg_impression_position=4.0,
            ),
            BingQueryStat(
                date="2026-10-02",
                query="trail running shoes bing",
                clicks=8,
                impressions=350,
                avg_impression_position=3.5,
            ),
        ],
    )
    db.store_bing_page_stats(
        "https://example.com/",
        [BingPageStat(date="2026-10-02", page="https://example.com/shoes", clicks=20, impressions=550)],
    )

    comp = compare_google_vs_bing(db, "sc-domain:example.com", "https://example.com/", days=30)
    assert len(comp.shared_queries) == 1
    assert comp.shared_queries[0].query == "best running shoes"
    assert len(comp.bing_strong_google_weak) == 1
    assert comp.bing_strong_google_weak[0].query == "trail running shoes bing"


def test_composable_query_search_and_readonly_sql_safety(tmp_path: Path) -> None:
    import pytest

    from seootter.analysis.search import query_search

    db = _seed_db(tmp_path)

    res = query_search(
        db,
        "sc-domain:example.com",
        group_by="query",
        start_date="2026-10-01",
        end_date="2026-10-02",
        query_contains="cheap",
        country="usa",
        device="mobile",
    )
    assert res["columns"] == ["query", "impr", "clicks", "ctr", "pos"]
    assert res["row_count"] == 1
    assert res["rows"][0][0] == "cheap running shoes"  # type: ignore[index]

    by_date = query_search(
        db, "sc-domain:example.com", group_by="date", start_date="2026-10-01", end_date="2026-10-02"
    )
    assert by_date["row_count"] == 2

    with pytest.raises(ValueError, match="Invalid group_by"):
        query_search(db, "sc-domain:example.com", group_by="drop table")

    # Read-only SQL allows SELECT / WITH and blocks any mutation or multi-statement injection
    sql_ok = db.run_readonly_sql("SELECT date, COUNT(*) AS cnt FROM gscanalytics GROUP BY date", max_rows=1)
    assert sql_ok["row_count"] == 1
    assert sql_ok["truncated"] is True

    for bad_sql in (
        "DELETE FROM gscanalytics",
        "DROP TABLE website",
        "SELECT 1; DELETE FROM website",
        "INSERT INTO website VALUES (99, 'x', 'x', '', 'en', '2026-01-01', 'web', '')",
    ):
        with pytest.raises(ValueError):
            db.run_readonly_sql(bad_sql)


def test_geo_readiness_robots_and_llms_spa_guard() -> None:
    from seootter.analysis.geo import evaluate_geo_readiness

    html = """
    <html>
      <head>
        <title>GPU Pricing Guide 2026</title>
        <script type="application/ld+json">
          {"@type": "Organization", "name": "GPUvec", "url": "https://gpuvec.com", "sameAs": ["https://github.com/gpuvec"]}
        </script>
      </head>
      <body>
        <h1>GPU Pricing</h1><h2>H100 Rates</h2><h2>A100 Rates</h2>
        <p>Detailed benchmark and pricing breakdown for cloud GPUs across providers.</p>
      </body>
    </html>
    """
    doc = parse_html_document("https://gpuvec.com/pricing", html)
    robots = """
    User-agent: *
    Allow: /

    User-agent: OAI-SearchBot
    Disallow: /
    """
    # Simulate an SPA 200 HTML fallback for /llms.txt (must NOT be counted as a valid llms.txt)
    fake_llms = "<!DOCTYPE html><html><body>Not found</body></html>"

    rep = evaluate_geo_readiness(doc, robots_txt=robots, llms_txt=fake_llms)
    bots = {b.bot: b.status for b in rep.bot_access}
    assert bots["OAI-SearchBot"] == "blocked"
    assert bots["Googlebot"] == "allowed"
    assert rep.llms_txt_found is False
    assert rep.has_organization_same_as is True
    codes = {f.code for f in rep.findings}
    assert "ai_search_crawler_blocked" in codes
    assert "missing_llms_txt" in codes


def test_anomaly_digest_detects_cliff_and_stale_sync(tmp_path: Path) -> None:
    from datetime import date

    from seootter.analysis.digest import build_anomaly_digest

    db = _seed_db(tmp_path)
    # Seed a sharp 1-day cliff on 2026-10-03 vs 2026-10-02 (1200 -> 200 impressions)
    db.store_gsc_day(
        "sc-domain:example.com",
        "2026-10-03",
        rows=[
            {
                "keys": ["best running shoes", "https://example.com/shoes", "usa", "mobile"],
                "clicks": 2,
                "impressions": 200,
                "ctr": 0.01,
                "position": 18.0,
            }
        ],
        totals={"clicks": 2, "impressions": 200, "ctr": 0.01, "position": 18.0},
    )

    rep = build_anomaly_digest(
        db, days=1, cliff_drop_pct=35.0, min_baseline_impressions=300, today=date(2026, 10, 20)
    )
    assert rep.sites_scanned == 1
    codes = {a.code for a in rep.alerts}
    assert "stale_gsc_sync" in codes
    assert "impression_cliff" in codes
    assert "click_cliff" in codes
    assert "rank_collapse" in codes


def test_orphan_pages_broken_links_and_page_brief(tmp_path: Path, monkeypatch) -> None:
    from seootter.analysis.audit import audit_site_documents
    from seootter.analysis.brief import build_page_brief

    home = parse_html_document(
        "https://example.com/",
        "<html><head><title>Home</title></head><body><h1>Home</h1><a href='/linked'>Linked</a><a href='/dead'>Dead</a></body></html>",
    )
    linked = parse_html_document(
        "https://example.com/linked",
        "<html><head><title>Linked</title></head><body><h1>Linked</h1><a href='/'>Home</a></body></html>",
    )
    orphan = parse_html_document(
        "https://example.com/orphan",
        "<html><head><title>Orphan</title></head><body><h1>Orphan</h1><a href='/'>Home</a></body></html>",
    )

    summary = audit_site_documents(
        "https://example.com",
        [home, linked, orphan],
        link_statuses={"https://example.com/dead": 404, "https://example.com/linked": 200},
    )
    assert summary.orphan_pages == ["https://example.com/orphan"]
    assert len(summary.broken_links) == 1
    assert summary.broken_links[0].target_url == "https://example.com/dead"
    assert summary.broken_links[0].status_code == 404

    db = _seed_db(tmp_path)
    fake_doc = parse_html_document(
        "https://example.com/shoes",
        "<html><head><title>Running Shoes</title></head><body><h1>Running Shoes</h1><p>Comfort shoes for daily runs.</p></body></html>",
    )

    class _FakeSource:
        name = "web"

        def fetch_page(self, url: str):
            return fake_doc

    monkeypatch.setattr("seootter.analysis.brief.get_source", lambda name="web": _FakeSource())
    dossier = build_page_brief(db, "example.com", "https://example.com/shoes", days=1)
    assert dossier.google_impressions == 900
    assert dossier.google_clicks == 26
    assert len(dossier.priorities) >= 1
    assert any("CTR SQUEEZE" in p or "missing_meta_description" in p for p in dossier.priorities)


def test_pagespeed_crux_inp_tracked_ignored_rising_yoy_and_links(tmp_path: Path) -> None:
    from seootter.analysis.links import suggest_internal_links
    from seootter.analysis.search import (
        get_rising_queries,
        get_tracked_keyword_ranks,
        get_yoy_comparison,
    )
    from seootter.providers.pagespeed import parse_pagespeed_response

    # 1. PageSpeed Lab + 2026 CrUX Field INP parsing
    raw_psi = {
        "lighthouseResult": {
            "categories": {
                "performance": {"score": 0.94},
                "accessibility": {"score": 0.98},
                "best-practices": {"score": 1.0},
                "seo": {"score": 1.0},
            },
            "audits": {
                "first-contentful-paint": {"numericValue": 820.4},
                "largest-contentful-paint": {"numericValue": 1410.2},
                "total-blocking-time": {"numericValue": 45.0},
                "cumulative-layout-shift": {"numericValue": 0.012},
                "speed-index": {"numericValue": 1150.0},
            },
        },
        "loadingExperience": {
            "overall_category": "FAST",
            "metrics": {
                "INTERACTION_TO_NEXT_PAINT": {"percentile": 112},
                "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 1650},
                "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 2},
            },
        },
    }
    ps = parse_pagespeed_response("https://example.com/", raw_psi, strategy="mobile")
    assert ps.performance_score == 94
    assert ps.field_inp_ms == 112
    assert ps.field_cwv_status == "FAST"
    assert ps.field_cls == 0.02

    # 2. Store PageSpeed + Tracked & Ignored keywords
    db = _seed_db(tmp_path)
    site = db.resolve_website("example.com")
    assert site is not None
    db.store_pagespeed_result(site.id, ps)
    latest_ps = db.get_latest_pagespeed(site.id)
    assert len(latest_ps) == 1
    assert latest_ps[0].performance_score == 94

    db.add_tracked_keyword(site.id, "best running shoes")
    _, _, tracked = get_tracked_keyword_ranks(db, "example.com", days=1)
    assert len(tracked) == 1
    assert tracked[0].curr_position == 3.2
    assert tracked[0].prev_position == 3.0

    # 3. Rising breakout + Ignored filter
    _, rising_before = get_rising_queries(db, "sc-domain:example.com", days=1, min_impressions=50, min_gain=50)
    assert any(r.query == "best running shoes" for r in rising_before)
    db.add_ignored_keyword(site.id, "best running shoes", reason="test ignore")
    _, rising_after = get_rising_queries(db, "sc-domain:example.com", days=1, min_impressions=50, min_gain=50)
    assert all(r.query != "best running shoes" for r in rising_after)

    # 4. YoY comparison
    db.store_gsc_day(
        "sc-domain:example.com",
        "2025-10-02",
        rows=[],
        totals={"clicks": 10, "impressions": 400, "ctr": 0.025, "position": 9.0},
    )
    yoy = get_yoy_comparison(db, "sc-domain:example.com", days=1)
    assert yoy.has_last_year_data is True
    assert yoy.impression_change_pct == 200.0

    # 5. Zero-ML GSC-powered internal link suggestions
    source_doc = parse_html_document(
        "https://example.com/guide",
        "<html><head><title>Marathon Guide</title></head><body><h1>Guide</h1><p>If you want cheap running shoes for daily training, pick cushioned soles.</p></body></html>",
    )
    target_doc = parse_html_document(
        "https://example.com/shoes",
        "<html><head><title>Shoes</title></head><body><h1>Shoes</h1></body></html>",
    )
    suggestions = suggest_internal_links(
        db, "sc-domain:example.com", [source_doc, target_doc], days=1, min_impressions=100
    )
    assert len(suggestions) == 1
    assert suggestions[0].source_url == "https://example.com/guide"
    assert suggestions[0].target_url == "https://example.com/shoes"
    assert suggestions[0].anchor_query == "cheap running shoes"


def test_sonnet_security_and_edge_case_regressions(tmp_path: Path, monkeypatch) -> None:
    import pytest
    from typer.testing import CliRunner

    from seootter.adapters.web import validate_public_url
    from seootter.analysis.geo import evaluate_geo_readiness
    from seootter.cli import app
    from seootter.providers.gsc import GSCProvider

    # 1. Fresh-install `seootter init` must succeed without FileNotFoundError
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setattr("seootter.config.CONFIG_DIR", cfg_dir)
    fresh_db = tmp_path / "fresh" / "seo.db"
    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "init",
            "--non-interactive",
            "--url",
            "https://fresh.example.com",
            "--name",
            "Fresh",
            "--db",
            str(fresh_db),
        ],
    )
    assert res.exit_code == 0, res.output
    assert fresh_db.exists()

    # 2. SSRF guard blocks localhost & private IPs
    for bad_url in ("http://127.0.0.1:8080/admin", "http://localhost/secret", "http://169.254.169.254/latest"):
        with pytest.raises(ValueError, match="Refusing"):
            validate_public_url(bad_url)

    # 3. Untrusted cwd token.pickle MUST be rejected (no pickle RCE)
    untrusted_pickle = tmp_path / "evil.pickle"
    untrusted_pickle.write_bytes(b"not-safe")
    provider = GSCProvider(tmp_path / "secrets.json", untrusted_pickle)
    with pytest.raises(ValueError, match="Refusing to unpickle"):
        provider.get_credentials(interactive=False)

    # 4. robots.txt UTF-8 BOM, `$` end anchor, and numeric JSON-LD @type
    doc = parse_html_document(
        "https://example.com/",
        '<html><head><title>Home</title><script type="application/ld+json">{"@type": 123}</script></head><body><h1>Hi</h1></body></html>',
    )
    rep = evaluate_geo_readiness(
        doc,
        robots_txt="\ufeffUser-agent: OAI-SearchBot\nDisallow: /$\n",
    )
    bots = {b.bot: b.status for b in rep.bot_access}
    assert bots["OAI-SearchBot"] == "blocked"








