from insta_save.intel_match import (
    IdbRow,
    Match,
    match_brand,
    normalise_domain,
    normalise_handle,
    normalise_name,
)


def _row(page_id, name=None, handle=None, domain=None, brand_type=("Competitor",), isa_made=False):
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
        _row("other", name="Mimekori", isa_made=True),
        _row("mk", name="Something Else", handle="instagram.com/mimekori/?g=5"),
    ]
    assert match_brand("Mimekori", "@MimeKori", None, rows, {}) == Match("row", "mk")


def test_domain_match_when_no_handle():
    rows = [_row("m", name="Merakhi", domain="https://www.shopmerakhi.com/?utm_source=ig")]
    assert match_brand("Merakhi", None, "shopmerakhi.com/x", rows, {}) == Match("row", "m")


def test_instagram_url_is_not_a_shop_domain():
    assert normalise_domain("https://www.instagram.com/mimekori/") is None
    rows = [_row("a", name="A", domain="https://instagram.com/foo")]
    assert match_brand("Zed", None, "https://instagram.com/foo", rows, {}) == Match("new", None)


def test_name_only_match_to_a_user_row_is_proposed_not_merged():
    rows = [_row("pf", name="POPFLEX®")]
    assert match_brand("Popflex", None, None, rows, {}) == Match("possible", "pf")


def test_exact_name_merges_into_an_isa_made_row():
    rows = [_row("made", name="Tulipán Originals", isa_made=True)]
    assert match_brand("tulipan originals", None, None, rows, {}) == Match("row", "made")


def test_two_saves_of_one_new_brand_share_the_new_key():
    new_names = {normalise_name("Okhai"): "new-1"}
    assert match_brand("OKHAI", None, None, [], new_names) == Match("new", "new-1")
    assert match_brand("Another", None, None, [], new_names) == Match("new", None)


def test_learning_only_rows_are_never_candidates():
    rows = [_row("lesson", name="Lino how-to", handle="x", brand_type=("Learning",))]
    assert match_brand("Brand", "x", None, rows, {}) == Match("new", None)
    assert match_brand("Lino how-to", None, None, rows, {}) == Match("new", None)


def test_normalise_name_folds_accents():
    assert normalise_name("Tulipán Originals") == normalise_name("tulipan originals")
    assert normalise_name("  POPFLEX® ") == "popflex"
    assert normalise_name(None) is None
