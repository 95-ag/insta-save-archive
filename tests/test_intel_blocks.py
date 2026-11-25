from insta_save.intel_blocks import from_saves_heading, lesson_body, save_bullet


def _plain(block):
    return "".join(s["text"]["content"] for s in block[block["type"]]["rich_text"])


def test_save_bullet_links_the_title():
    block = save_bullet("Block print tee", "A small brand.", "https://instagram.com/reel/A/", [])
    spans = block["bulleted_list_item"]["rich_text"]
    assert _plain(block) == "A small brand. 🔗 Block print tee"
    assert spans[-1]["text"]["link"] == {"url": "https://instagram.com/reel/A/"}
    assert "children" not in block["bulleted_list_item"]


def test_save_bullet_nests_steps_as_numbered_items():
    block = save_bullet("t", None, "https://i/", ["Carve.", "Ink."])
    children = block["bulleted_list_item"]["children"]
    assert [c["type"] for c in children] == ["numbered_list_item"] * 2
    assert _plain(block) == "🔗 t"


def test_from_saves_heading_is_an_h2():
    block = from_saves_heading()
    assert block["type"] == "heading_2" and _plain(block) == "From saves"


def test_lesson_body_ends_with_the_link():
    blocks = lesson_body(["Cut.", "Sew."], "Make a bag", "https://i/x")
    assert [b["type"] for b in blocks] == ["numbered_list_item", "numbered_list_item", "paragraph"]
    assert blocks[-1]["paragraph"]["rich_text"][-1]["text"]["link"] == {"url": "https://i/x"}
