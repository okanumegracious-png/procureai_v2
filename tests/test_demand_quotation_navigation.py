from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_demand_management_opens_the_only_quotation_directly():
    source = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert 'const availableQuotes = (rfqData.quotes || []).filter(quote => quote && quote.quote_id);' in source
    assert 'window.openQuote(availableQuotes[0].quote_id);' in source
    assert 'quoteSearch.value = r.code || "";' in source
    assert 'No quotations have been received for this purchase request yet.' in source


def test_public_account_creation_keeps_the_admin_login_available():
    page = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    auth = (ROOT / "static" / "auth.js").read_text(encoding="utf-8")
    assert 'id="loginForm"' in page
    assert 'id="registerForm"' in page
    assert 'id="showRegisterBtn">Create an account</button>' in page
    assert '<h2>Create your account</h2>' in page
    assert 'name="company_name"' in page
    assert 'name="email"' in page
    assert 'name="registration_number"' in page
    assert 'name="industry"' in page
    assert 'submitMagicRequest(registerForm, "register"' in auth
