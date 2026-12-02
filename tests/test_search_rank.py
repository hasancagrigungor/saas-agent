from app import search_rank as sr


def test_queries_include_category_with_size_and_branded():
    q = sr.queries_for({"category": "Termos", "product": {"name": "Stanley Classic 1 L Vakumlu Termos", "brand": "Stanley"}})
    assert q[0] == ("genel", "Termos 1 l") and q[1][0] == "marka" and q[1][1].startswith("Stanley")


def test_summarize_rank_brands_officials_prices():
    items = [
        {"rank": 1, "title": "Thermos King", "brand": "Thermos", "price": 1900, "official_seller": "yes", "sponsored": True, "is_reference": "no", "seller": "Thermos Resmi"},
        {"rank": 2, "title": "Stanley Adventure", "brand": "Stanley", "price": 2200, "official_seller": "no", "sponsored": False, "is_reference": "no"},
        {"rank": 3, "title": "Stanley Classic 1 L", "brand": "Stanley", "price": 2649, "official_seller": "unknown", "sponsored": False, "is_reference": "yes"},
        {"rank": 4, "title": "Contigo", "brand": "Contigo", "price": None, "official_seller": "unknown", "sponsored": False, "is_reference": "no"},
    ]
    s = sr.summarize(items, "Stanley")
    assert s["our_rank"] == 3 and s["shown"] == 4 and s["sponsored"] == 1
    assert s["brands"][0] == {"brand": "Stanley", "count": 2, "ours": True}
    assert s["competitor_brands"] == ["Thermos", "Contigo"]
    assert s["official_sellers"] == [{"rank": 1, "brand": "Thermos", "seller": "Thermos Resmi"}]
    assert s["price"] == {"min": 1900, "median": 2200, "max": 2649}
    assert s["our_brand_share"] == 50


def test_summarize_not_found():
    s = sr.summarize([{"rank": 1, "brand": "X", "is_reference": "no"}], "Stanley")
    assert s["our_rank"] is None and s["price"] is None


def test_ranking_tab_renders_items_list():
    # Jinja'da srch.items dict.items metoduna çözülüyordu ve kit sayfası 500 veriyordu
    from app.main import templates
    k = {"ok": True, "ranking": {"platform": "Hepsiburada", "errors": {}, "comparison": None, "searches": [
        {"platform": "Hepsiburada", "kind": "marka", "query": "Stanley", "url": "https://x", "total_results": 204,
         "shown": 1, "our_rank": 1, "brands": [{"brand": "Stanley", "count": 1, "ours": True}], "official_sellers": [],
         "sponsored": 0, "price": None, "items": [{"rank": 1, "title": "Stanley Classic", "is_reference": "yes"}]}]}}
    html = templates.get_template("_panes.html").render(k=k, media=None)
    assert "Stanley Classic" in html and "#1" in html
