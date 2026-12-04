from insta_save.destinations.biz_research_log.blocks import FROM_SAVES, from_saves_heading, save_entry
from insta_save.destinations.biz_research_log.cells import Entity

LINK = "https://www.instagram.com/reel/A/"


def _entity(lead="Puff coaster", points=(), steps=(), watch=False, kind="lesson"):
    return Entity(
        kind, "Puff coaster — sewing tutorial", None, None, (), steps, lead, points, watch
    )


def _text(block):
    kind = block["type"]
    return "".join(s["text"]["content"] for s in block[kind]["rich_text"])


def test_entry_is_a_bold_lead_then_the_saves_link():
    block = save_entry(_entity(), "Puff Coaster Sewing Tutorial", LINK)
    spans = block["bulleted_list_item"]["rich_text"]
    assert spans[0]["text"]["content"] == "Puff coaster" and spans[0]["annotations"]["bold"]
    assert spans[-1]["text"] == {"content": "Puff Coaster Sewing Tutorial", "link": {"url": LINK}}
    assert "🔗" in _text(block)


def test_entry_nests_what_then_steps_then_tip():
    points = (("Tip", "Use high-loft batting"), ("What", "A padded fabric coaster"))
    block = save_entry(_entity(points=points, steps=("Cut", "Sew")), "t", LINK)
    children = block["bulleted_list_item"]["children"]
    assert [_text(c) for c in children] == [
        "What: A padded fabric coaster",
        "Steps:",
        "Tip: Use high-loft batting",
    ]
    steps = children[1]["bulleted_list_item"]["children"]
    assert [_text(s) for s in steps] == ["Cut", "Sew"]
    assert steps[0]["type"] == "numbered_list_item"
    assert "children" not in block and "children" not in children[1]


def test_entry_without_a_lead_uses_the_row_name():
    block = save_entry(_entity(lead=None), "t", LINK)
    assert (
        block["bulleted_list_item"]["rich_text"][0]["text"]["content"]
        == "Puff coaster — sewing tutorial"
    )


def test_a_watch_entry_links_as_watch():
    assert "Watch:" in _text(save_entry(_entity(watch=True), "t", LINK))


def test_from_saves_heading_is_an_h2():
    block = from_saves_heading()
    assert block["type"] == "heading_2" and _text(block) == FROM_SAVES
