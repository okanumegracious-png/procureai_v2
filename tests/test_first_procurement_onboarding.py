from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_first_procurement_assets_are_wired_into_the_app_shell():
    html = (ROOT / "static/index.html").read_text()
    sw = (ROOT / "static/sw.js").read_text()
    assert 'id="firstProcurement"' in html
    assert 'first-procurement.js?v=20261218-onboarding' in html
    assert 'first-procurement.js?v=20261218-onboarding' in sw
    assert 'first-procurement.css?v=20261218-onboarding' in sw


def test_progress_is_derived_from_real_workspace_data_and_scoped_per_user():
    js = (ROOT / "static/first-procurement.js").read_text()
    assert 'procureai:first-procurement-dismissed:' in js
    assert 'tenantId' in js and 'userId' in js
    assert 'procureai:dashboard-ready' in js
    assert 'procureai:workspace-ready' in js
    assert 'projects.length>0' in js
    assert 'snapshot?.requests' in js
    assert 'snapshot?.quotes' in js


def test_onboarding_actions_use_existing_product_workflows():
    js = (ROOT / "static/first-procurement.js").read_text()
    for selector in ['projectModal', 'requestModal', 'data-page="suppliers"', 'data-page="quotes"', 'data-page="orders"']:
        assert selector in js
    assert 'localStorage' in js
    assert 'fetch("/api/projects"' in js
