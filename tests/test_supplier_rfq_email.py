import pytest
from email.message import EmailMessage

import main as procureai_main
import supplier_portal


def test_rfq_email_uses_shared_delivery_and_supports_multiple_addresses(monkeypatch):
    captured = {}

    def fake_delivery(message, recipients, text_body, html_body):
        captured["message"] = message
        captured["recipients"] = recipients
        captured["text"] = text_body
        captured["html"] = html_body

    monkeypatch.setattr(procureai_main, "_deliver_supplier_email", fake_delivery)
    supplier_portal._send_email(
        "first@supplier.example; second@supplier.example",
        "RFQ test", "Quotation requested", "<p>Quotation requested</p>",
    )
    assert captured["recipients"] == ["first@supplier.example", "second@supplier.example"]
    assert captured["message"]["To"] == "first@supplier.example, second@supplier.example"


def test_rfq_email_rejects_invalid_recipient_before_delivery(monkeypatch):
    called = False

    def fake_delivery(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(procureai_main, "_deliver_supplier_email", fake_delivery)
    with pytest.raises(RuntimeError, match="missing or invalid"):
        supplier_portal._send_email(
            "valid@supplier.example; not-an-email", "RFQ test", "Body", "<p>Body</p>"
        )
    assert called is False


def test_shared_delivery_rejects_empty_recipient_list():
    message = EmailMessage()
    message["Subject"] = "RFQ test"
    with pytest.raises(Exception, match="At least one valid supplier email"):
        procureai_main._deliver_supplier_email(message, [], "Body", "<p>Body</p>")


def test_shared_delivery_replaces_existing_to_header_without_duplicating_it(monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def ehlo(self):
            pass

        def starttls(self, **kwargs):
            pass

        def login(self, username, password):
            pass

        def send_message(self, message, *args, **kwargs):
            sent["message"] = message

    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_USERNAME", "sender@example.test")
    monkeypatch.setenv("SMTP_PASSWORD", "test-password")
    monkeypatch.setenv("SMTP_FROM_EMAIL", "sender@example.test")
    monkeypatch.setenv("SMTP_USE_TLS", "false")
    monkeypatch.setattr(procureai_main.smtplib, "SMTP", FakeSMTP)

    message = EmailMessage()
    message["To"] = "old@example.test"
    message["Subject"] = "RFQ test"
    message.set_content("Body")

    procureai_main._deliver_supplier_email(
        message, ["one@supplier.test", "two@supplier.test"], "Body", "<p>Body</p>"
    )

    assert sent["message"].get_all("To") == ["one@supplier.test, two@supplier.test"]


def test_manual_rfq_email_uses_shared_configured_provider(monkeypatch):
    captured = {}

    def fake_delivery(message, recipients, text_body, html_body):
        captured["message"] = message
        captured["recipients"] = recipients
        captured["text"] = text_body
        captured["html"] = html_body

    monkeypatch.setattr(procureai_main, "_deliver_supplier_email", fake_delivery)
    procureai_main._send_supplier_request_email({
        "supplier_email": "buyer@supplier.example",
        "supplier_name": "Test Supplier",
        "request_code": "PR-0200",
        "material": "Industrial pump",
        "category": "Mechanical",
        "quantity": 2,
        "unit": "ea",
        "site": "Port Harcourt",
        "required_by": "2026-12-20",
        "additional_information": "415V, 3-phase, IP55",
    })

    assert captured["recipients"] == "buyer@supplier.example"
    assert captured["message"]["To"] == "buyer@supplier.example"
    assert "PR-0200" in captured["text"]
    assert "\\n" not in captured["text"]
    assert captured["text"].splitlines()[0] == "Dear Test Supplier,"
    assert "415V" in captured["html"]
