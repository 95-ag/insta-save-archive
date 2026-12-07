import pytest
from notion_client.errors import APIResponseError

from insta_save.setup.help import HELP_PAGE_TITLE
from insta_save.setup.workspace import (
    ARCHIVE_SECTION,
    DatabaseSpec,
    Section,
    apply_workspace,
    parse_page_id,
    plan_workspace,
)

PAGE = "0123456789abcdef0123456789abcdef"
DASHED = "01234567-89ab-cdef-0123-456789abcdef"
KNOWLEDGE = Section(
    "knowledge",
    "Knowledge Extract",
    "(Tier 2)",
    "Topic pages.",
    (DatabaseSpec("NOTION_KNOWLEDGE_DATABASE_ID", "Knowledge Extract"),),
)
SECTIONS = [ARCHIVE_SECTION, KNOWLEDGE]


class _NotFound(APIResponseError):
    def __init__(self, code="object_not_found"):
        self.code = code
        self.status = 404
        self.message = code
        self.args = (code,)


class _Namespace:
    def __init__(self, **members):
        self.__dict__.update(members)


class FakeClient:
    def __init__(self, blocks=None, fail_on_create=None, unreadable=None, trashed=()):
        self.calls = []
        self.blocks_on_page = blocks or []
        self.fail_on_create = fail_on_create
        self.unreadable = dict(unreadable or {})
        self.parent_code = None
        self.trashed = set(trashed)
        self.created = 0
        self.paragraphs = []
        self.blocks = _Namespace(
            children=_Namespace(list=self._list, append=self._append),
        )
        self.pages = _Namespace(retrieve=self._retrieve, create=self._page_create)
        self.databases = _Namespace(create=self._db_create, retrieve=self._db_retrieve)

    def _retrieve(self, page_id):
        if self.parent_code:
            raise _NotFound(self.parent_code)
        return {
            "id": page_id,
            "in_trash": page_id in self.trashed,
            "properties": {"title": {"type": "title", "title": [{"plain_text": "ISA Test"}]}},
        }

    def _list(self, **kwargs):
        return {"results": self.blocks_on_page, "has_more": False}

    def _append(self, block_id, children):
        self.calls.append(("append", [c["type"] for c in children]))
        self.paragraphs += [
            c["paragraph"]["rich_text"][0]["text"]["content"]
            for c in children
            if c["type"] == "paragraph"
        ]
        for child in children:
            if child["type"] == "heading_1":
                text = child["heading_1"]["rich_text"][0]["text"]["content"]
                self.blocks_on_page.append(_h1(text))

    def _page_create(self, **kwargs):
        self.calls.append(("page", kwargs["properties"]["title"]["title"][0]["text"]["content"]))
        self.blocks_on_page.append({"type": "child_page", "child_page": {"title": HELP_PAGE_TITLE}})
        return {"id": "page-id"}

    def _db_create(self, **kwargs):
        title = kwargs["title"][0]["text"]["content"]
        if title == self.fail_on_create:
            raise RuntimeError("boom")
        self.created += 1
        self.calls.append(("database", title, kwargs))
        return {"id": f"aaaaaaaa-bbbb-cccc-dddd-{self.created:012d}"}

    def _db_retrieve(self, database_id):
        if database_id in self.unreadable:
            raise _NotFound(self.unreadable[database_id])
        return {"id": database_id, "in_trash": database_id in self.trashed}


def _h1(text):
    return {"type": "heading_1", "heading_1": {"rich_text": [{"plain_text": text}]}}


@pytest.mark.parametrize(
    "value",
    [
        PAGE,
        DASHED,
        PAGE.upper(),
        f"https://www.notion.so/{PAGE}",
        f"https://www.notion.so/My-Workspace/Setup-Page-{PAGE}",
        f"https://www.notion.so/Setup-Page-{PAGE}?v=ffffffffffffffffffffffffffffffff&pvs=4",
        f"https://www.notion.so/Setup-Page-{PAGE}#ffffffffffffffffffffffffffffffff",
        f"https://team.notion.site/Setup-Page-{PAGE}",
    ],
)
def test_parse_page_id(value):
    assert parse_page_id(value) == PAGE


@pytest.mark.parametrize(
    "value",
    [
        "",
        "junk",
        "https://example.com/" + PAGE,
        "https://www.notion.so/Page?x=" + PAGE,
        "https://www.notion.so/Page-" + PAGE[:30],
        PAGE + "0",
    ],
)
def test_parse_page_id_rejects(value):
    with pytest.raises(ValueError):
        parse_page_id(value)


def test_fresh_parent_builds_in_order_and_records_ids(tmp_path):
    env = tmp_path / ".env"
    env.write_text("A=1\n")
    client = FakeClient()
    plan = plan_workspace(client, PAGE, SECTIONS, env)
    assert plan == {
        "page_title": "ISA Test",
        "intro": True,
        "sections": ["archive", "knowledge"],
        "databases": ["NOTION_DATABASE_ID", "NOTION_KNOWLEDGE_DATABASE_ID"],
    }
    created, help_page_id = apply_workspace(client, PAGE, plan, SECTIONS, env)
    assert help_page_id == "page-id"
    kinds = [call[0] if call[0] != "append" else call[1] for call in client.calls]
    assert kinds == [
        ["paragraph"],
        "page",
        ["heading_1", "paragraph"],
        "database",
        ["heading_1", "paragraph"],
        "database",
    ]
    create_call = client.calls[3][2]
    assert create_call["is_inline"] is False
    assert create_call["parent"] == {"type": "page_id", "page_id": PAGE}
    assert create_call["initial_data_source"] == {"properties": {"Name": {"title": {}}}}
    assert created["NOTION_DATABASE_ID"] == "aaaaaaaabbbbccccdddd000000000001"
    assert "NOTION_DATABASE_ID=aaaaaaaabbbbccccdddd000000000001" in env.read_text()
    assert env.read_text().startswith("A=1\n")


def test_section_paragraph_carries_line_and_one_tier_label(tmp_path):
    client = FakeClient(blocks=[{"type": "child_page", "child_page": {"title": HELP_PAGE_TITLE}}])
    env = tmp_path / ".env"
    plan = plan_workspace(client, PAGE, SECTIONS, env)
    apply_workspace(client, PAGE, plan, SECTIONS, env)
    assert client.paragraphs == [
        f"{ARCHIVE_SECTION.line} (Tier 1)",
        "Topic pages. (Tier 2)",
    ]
    for text in client.paragraphs:
        assert text.count("(") == 1 and text.count(")") == 1


def test_refused_token_on_parent_names_the_token(tmp_path):
    client = FakeClient()
    client.parent_code = "unauthorized"
    with pytest.raises(RuntimeError, match="NOTION_TOKEN"):
        plan_workspace(client, PAGE, SECTIONS, tmp_path / ".env")


def test_refused_token_on_set_id_names_the_token(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"NOTION_DATABASE_ID={PAGE}\n")
    client = FakeClient(unreadable={PAGE: "unauthorized"})
    with pytest.raises(RuntimeError, match="NOTION_TOKEN"):
        plan_workspace(client, PAGE, SECTIONS, env)


def test_crash_then_rerun_creates_only_what_is_missing(tmp_path):
    env = tmp_path / ".env"
    client = FakeClient(fail_on_create="Knowledge Extract")
    plan = plan_workspace(client, PAGE, SECTIONS, env)
    with pytest.raises(RuntimeError, match="boom"):
        apply_workspace(client, PAGE, plan, SECTIONS, env)
    assert "NOTION_DATABASE_ID=" in env.read_text()
    assert "NOTION_KNOWLEDGE_DATABASE_ID" not in env.read_text()

    client.fail_on_create = None
    replan = plan_workspace(client, PAGE, SECTIONS, env)
    assert replan == {
        "page_title": "ISA Test",
        "intro": False,
        "sections": [],
        "databases": ["NOTION_KNOWLEDGE_DATABASE_ID"],
    }
    before = client.created
    created, help_page_id = apply_workspace(client, PAGE, replan, SECTIONS, env)
    assert help_page_id is None
    assert list(created) == ["NOTION_KNOWLEDGE_DATABASE_ID"]
    assert client.created == before + 1


def test_set_key_is_not_created_again(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"NOTION_DATABASE_ID={PAGE}\n")
    client = FakeClient()
    plan = plan_workspace(client, PAGE, SECTIONS, env)
    assert plan["databases"] == ["NOTION_KNOWLEDGE_DATABASE_ID"]
    apply_workspace(client, PAGE, plan, SECTIONS, env)
    assert all(call[1] != "Insta Saves" for call in client.calls if call[0] == "database")


def test_unreadable_set_id_names_the_key(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"NOTION_DATABASE_ID={PAGE}\n")
    client = FakeClient(unreadable={PAGE: "object_not_found"})
    with pytest.raises(RuntimeError, match="NOTION_DATABASE_ID.*shared with the integration"):
        plan_workspace(client, PAGE, SECTIONS, env)


def test_unreadable_parent(tmp_path):
    client = FakeClient()
    client.parent_code = "object_not_found"
    with pytest.raises(RuntimeError, match="connect the integration to this page"):
        plan_workspace(client, PAGE, SECTIONS, tmp_path / ".env")


def test_existing_heading_gets_no_new_heading_but_database_is_still_made(tmp_path):
    client = FakeClient(blocks=[_h1("Archive")])
    env = tmp_path / ".env"
    plan = plan_workspace(client, PAGE, [ARCHIVE_SECTION], env)
    assert plan["sections"] == []
    assert plan["databases"] == ["NOTION_DATABASE_ID"]
    apply_workspace(client, PAGE, plan, [ARCHIVE_SECTION], env)
    assert not any(c[0] == "append" and "heading_1" in c[1] for c in client.calls)
    assert client.created == 1


def test_help_page_present_means_no_intro(tmp_path):
    client = FakeClient(blocks=[{"type": "child_page", "child_page": {"title": HELP_PAGE_TITLE}}])
    plan = plan_workspace(client, PAGE, [ARCHIVE_SECTION], tmp_path / ".env")
    assert plan["intro"] is False


def test_trashed_database_is_refused_naming_the_key(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"NOTION_DATABASE_ID={PAGE}\n")
    client = FakeClient(trashed={PAGE})
    with pytest.raises(RuntimeError, match="NOTION_DATABASE_ID.*in the Notion trash.*restore it"):
        plan_workspace(client, "f" * 32, SECTIONS, env)


def test_archived_flag_counts_as_trash(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"NOTION_DATABASE_ID={PAGE}\n")
    client = FakeClient()
    client._db_retrieve = lambda database_id: {"id": database_id, "archived": True}
    client.databases.retrieve = client._db_retrieve
    with pytest.raises(RuntimeError, match="in the Notion trash"):
        plan_workspace(client, "f" * 32, SECTIONS, env)


def test_trashed_parent_is_refused(tmp_path):
    client = FakeClient(trashed={PAGE})
    with pytest.raises(RuntimeError, match="in the trash.*pass another --page"):
        plan_workspace(client, PAGE, SECTIONS, tmp_path / ".env")


def test_heading_is_planned_only_when_one_of_its_databases_is_created(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"NOTION_KNOWLEDGE_DATABASE_ID={PAGE}\n")
    client = FakeClient()
    plan = plan_workspace(client, "f" * 32, SECTIONS, env)
    assert plan["sections"] == ["archive"]
    apply_workspace(client, "f" * 32, plan, SECTIONS, env)
    headings = [c for c in client.calls if c[0] == "append" and "heading_1" in c[1]]
    assert len(headings) == 1


def test_missing_database_under_present_heading_adds_no_second_heading(tmp_path):
    env = tmp_path / ".env"
    client = FakeClient(blocks=[_h1("Archive"), _h1("Knowledge Extract")])
    plan = plan_workspace(client, PAGE, SECTIONS, env)
    assert plan["sections"] == []
    assert plan["databases"] == ["NOTION_DATABASE_ID", "NOTION_KNOWLEDGE_DATABASE_ID"]


@pytest.mark.parametrize("host", ["notion.com", "www.notion.com"])
def test_parse_page_id_accepts_notion_com(host):
    assert parse_page_id(f"https://{host}/Setup-{PAGE}") == PAGE


def test_parse_page_id_accepts_app_notion_com_links():
    link = "https://app.notion.com/p/ISA-Test-0123456789abcdef0123456789abcdef?source=copy_link"
    assert parse_page_id(link) == "0123456789abcdef0123456789abcdef"


def test_parse_page_id_error_shows_what_a_link_looks_like():
    with pytest.raises(ValueError) as exc:
        parse_page_id("https://example.com/x")
    assert "notion.com/p/" in str(exc.value) and "Copy link" in str(exc.value)


def test_the_plan_carries_the_page_title_or_untitled(tmp_path):
    client = FakeClient()
    assert plan_workspace(client, PAGE, [ARCHIVE_SECTION], tmp_path / ".env")["page_title"] == (
        "ISA Test"
    )
    client.pages.retrieve = lambda page_id: {"id": page_id, "properties": {}}
    assert plan_workspace(client, PAGE, [ARCHIVE_SECTION], tmp_path / ".env")["page_title"] == (
        "Untitled"
    )
