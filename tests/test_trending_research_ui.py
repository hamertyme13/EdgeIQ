from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_trending_props_has_one_prominent_research_tab_and_one_loader() -> None:
    html = (ROOT / "web/static/index.html").read_text()
    app = (ROOT / "web/static/app.js").read_text()

    assert html.count('id="trending-props-list"') == 1
    assert html.count('data-workspace-tab="trending"') == 1
    assert html.index('id="analysis"') < html.index('data-workspace-pane="trending"')
    assert '"research-workspace:trending": [loadTrendingProps]' in app
    assert '"decision-desk:value": [loadSportsbookSync]' in app


def test_trending_grade_and_confidence_are_distinct_and_mobile_details_remain_visible() -> None:
    app = (ROOT / "web/static/app.js").read_text()
    css = (ROOT / "web/static/styles.css").read_text()

    trending = app[app.index("async function loadTrendingProps()"):
                   app.index("function updateTrendingSelectionActions()")]
    assert "Research grade ${escapeHtml(prop.grade" in trending
    assert "confidenceLabel(prop.confidence)" in trending
    assert "EdgeIQ score ${Number(prop.grade_score" not in trending
    assert "research-only-market" in trending
    assert "renderTrendingGradeDetails(prop)" in trending
    assert "Why this grade?" in app
    assert ".research-trending-panel .trending-prop-row .trending-stat { display: block" in css
    assert ".research-trending-panel .trending-prop-row .trending-count { display: block" in css
