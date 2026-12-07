import pytest

from insta_save.destinations.biz_research_log import config as intel_config
from insta_save.destinations.biz_research_log.config import DerivedCell, IntelConfig, TeachRule

LEADS = IntelConfig(
    target="Leads",
    columns={
        "Name": "title",
        "Category": "multi_select",
        "Reason": "multi_select",
        "Instagram URL": "url",
        "Website": "url",
        "Region": "select",
        "City": "rich_text",
        "Method": "multi_select",
        "Products": "multi_select",
        "Research Status": "select",
        "Source": "multi_select",
    },
    kind_column=None,
    type_column="Category",
    constant_cells={"Source": ["Feed"]},
    derived_cells=(DerivedCell("Category", "Rival", "Region", "Narnia"),),
    teach_rule=TeachRule("Category", "Lesson"),
    priority_values=("Rival", "Vendor"),
)


@pytest.fixture(autouse=True)
def _leads_config(monkeypatch):
    """Entry points called without a config read the default file; these tests never depend on
    whatever `config/research.json` a checkout holds."""
    monkeypatch.setattr(intel_config, "load_intel_config", lambda *args, **kwargs: LEADS)


@pytest.fixture
def leads():
    return LEADS
