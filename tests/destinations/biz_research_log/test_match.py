from insta_save.destinations.biz_research_log.match import (
    IdbRow,
    Match,
    brand_keys,
    match_brand,
    normalise_domain,
    normalise_handle,
    normalise_name,
)


def _row(page_id, name=None, handle=None, domain=None, brand_type=("Rival",), isa_made=False):
    return IdbRow(
        page_id=page_id,
        name=name,
        handle=normalise_handle(handle),
        domain=normalise_domain(domain),
        brand_type=brand_type,
        research_status=None,
        filled=frozenset(),
        isa_made=isa_made,
        body_links=frozenset(),
    )


def test_handle_match_beats_name():
    rows = [
        _row("other", name="Kalinto", isa_made=True),
        _row("mk", name="Something Else", handle="instagram.com/kalinto/?g=5"),
    ]
    assert match_brand("Kalinto", "@KaLinto", None, rows, {}) == Match("row", "mk")


def test_domain_match_when_no_handle():
    rows = [_row("m", name="Velunna", domain="https://www.shopvelunna.com/?utm_source=ig")]
    assert match_brand("Velunna", None, "shopvelunna.com/x", rows, {}) == Match("row", "m")


def test_instagram_url_is_not_a_shop_domain():
    assert normalise_domain("https://www.instagram.com/kalinto/") is None
    rows = [_row("a", name="A", domain="https://instagram.com/foo")]
    assert match_brand("Zed", None, "https://instagram.com/foo", rows, {}) == Match("new", None)


def test_name_only_match_to_a_user_row_is_proposed_not_merged():
    rows = [_row("pf", name="ZORVEX®")]
    assert match_brand("Zorvex", None, None, rows, {}) == Match("possible", "pf")


def test_exact_name_merges_into_an_isa_made_row():
    rows = [_row("made", name="Morané Originals", isa_made=True)]
    assert match_brand("morane originals", None, None, rows, {}) == Match("row", "made")


def test_two_saves_of_one_new_brand_share_the_new_key():
    new_names = {normalise_name("Okhai"): "new-1"}
    assert match_brand("OKHAI", None, None, [], new_names) == Match("new", "new-1")
    assert match_brand("Another", None, None, [], new_names) == Match("new", None)


def test_learning_only_rows_are_never_candidates():
    rows = [_row("lesson", name="Lino how-to", handle="x", brand_type=("Lesson",))]
    assert match_brand("Brand", "x", None, rows, {}, "Lesson") == Match("new", None)
    assert match_brand("Lino how-to", None, None, rows, {}, "Lesson") == Match("new", None)


def test_normalise_name_folds_accents():
    assert normalise_name("Morané Originals") == normalise_name("morane originals")
    assert normalise_name("  ZORVEX® ") == "zorvex"
    assert normalise_name(None) is None


def test_normalise_name_ignores_spaces_and_punctuation():
    key = normalise_name("BRISKO JEANS")
    assert key == normalise_name("briskojeans") == normalise_name("Brisko-Jeans") == "briskojeans"


def test_a_name_written_as_the_handle_proposes_the_users_row():
    rows = [_row("tj", name="BRISKO JEANS", domain="briskojeans.com")]
    assert match_brand("briskojeans", "briskojeans", None, rows, {}) == Match("possible", "tj")


def test_a_handle_equal_to_a_rows_domain_stem_proposes_the_row():
    rows = [_row("tj", name="Brisko Denim Co", domain="https://www.briskojeans.com/")]
    assert match_brand("Brisko", "@briskojeans", None, rows, {}) == Match("possible", "tj")


def test_a_save_named_differently_reaches_the_same_new_row_by_its_handle():
    keys = brand_keys("Delo Hart Artwork", None, None)
    new_names = {key: "new-1" for key in keys}
    assert match_brand("delohartartwork", None, None, [], new_names) == Match("new", "new-1")
    assert match_brand("DHA", "@delohartartwork", None, [], new_names) == Match("new", "new-1")


def test_brand_keys_skip_a_generic_shop_subdomain():
    assert brand_keys(None, None, "shop.quirra.ca") == {"quirra"}
    assert brand_keys("Quirra", "quirra.ca", None) == {"quirra", "quirraca"}


def test_a_shared_link_in_bio_host_does_not_merge_two_brands():
    rows = [_row("a", name="Alpha Label", domain="https://linktr.ee/alphalabel", isa_made=True)]
    assert match_brand("Beta Studio", None, "https://linktr.ee/betastudio", rows, {}) == Match(
        "new", None
    )


def test_a_shared_host_matches_its_subdomains_too():
    rows = [_row("a", name="Alpha Label", domain="https://api.whatsapp.com/send?phone=1")]
    assert match_brand("Beta Studio", None, "https://api.whatsapp.com/send?phone=2", rows, {}) == (
        Match("new", None)
    )


def test_a_shared_host_yields_no_brand_key():
    assert brand_keys(None, None, "https://wa.me/919999999999") == set()
    assert brand_keys("Alpha", None, "https://linktr.ee/alpha") == {"alpha"}
    assert brand_keys(None, None, "https://www.etsy.com/shop/Alpha") == set()


def test_two_linktree_brands_in_one_run_get_two_rows():
    first_keys = brand_keys("Alpha Label", None, "https://linktr.ee/alphalabel")
    new_names = {key: "new-1" for key in first_keys}
    assert match_brand("Beta Studio", None, "https://linktr.ee/betastudio", [], new_names) == (
        Match("new", None)
    )


def test_a_per_shop_subdomain_host_still_keys_its_shop():
    assert brand_keys(None, None, "https://brandx.myshopify.com/") == {"brandx"}
    rows = [_row("x", name="Brand X", domain="https://brandx.myshopify.com/")]
    assert match_brand("Other", None, "brandx.myshopify.com", rows, {}) == Match("row", "x")


def test_an_own_shop_domain_still_matches():
    rows = [_row("o", name="Own Label", domain="https://ownlabel.in/")]
    assert match_brand("Anything", None, "https://www.ownlabel.in/products/a", rows, {}) == Match(
        "row", "o"
    )


def test_two_google_sites_brands_do_not_share_a_key_or_a_row():
    assert brand_keys(None, None, "https://sites.google.com/view/alphalabel") == set()
    rows = [_row("a", name="Alpha", domain="https://sites.google.com/view/alpha", isa_made=True)]
    assert match_brand("Beta", None, "https://sites.google.com/view/beta", rows, {}) == Match(
        "new", None
    )
