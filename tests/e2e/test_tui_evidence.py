"""Verify the static E2E index links to published TUI screenshots."""
from . import evidence


def test_tui_screenshot_links_only_when_present(tmp_path):
    evidence.render(tmp_path)
    index = tmp_path / "index.html"
    for filename in ("tui-overview.svg", "tui-diff.svg"):
        assert filename not in index.read_text(encoding="utf-8")
        (tmp_path / filename).write_text("<svg/>", encoding="utf-8")
    evidence.render(tmp_path)
    page = index.read_text(encoding="utf-8")
    assert "href='tui-overview.svg'" in page
    assert "href='tui-diff.svg'" in page
