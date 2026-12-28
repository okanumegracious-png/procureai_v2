"""Unified ProcureAI API.

Dashboard, BOQ extraction and agentic intake share one SQLite database.
External supplier contact and purchase commitments are deliberately gated.
"""
from __future__ import annotations

import json
import asyncio
import sqlite3
import shutil
import tempfile
import html
import os
import uuid
import smtplib
import ssl
import urllib.request
import urllib.error
import urllib.parse
from email.message import EmailMessage
from email.utils import parseaddr
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional

import pypdf
import io
import base64
import hashlib
import hmac
import re
import secrets
import time
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, Security, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security.api_key import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import app as dashboard_module
from supplier_portal import router as supplier_portal_router, dispatch_request_rfq
from procureai_store import (
    connect, connect_master, get_default_database_path, get_database_path,
    init_store, reset_database_path, set_database_path,
)
from agentic.intake import IntakeAgent, SQLiteRequestStore
from mlops.api import router as mlops_router
from mlops.customer_data import router as customer_data_router
from billing import (router as billing_router, init_billing_store, create_trial_in_transaction,
                    consume_invoice_credit, release_invoice_credit)
from procurement_lifecycle import router as procurement_lifecycle_router, init_lifecycle_store
from database_export import router as database_export_router

API_KEY_NAME = "X-API-Key"
api_key_header = APIKeyHeader(name=API_KEY_NAME, auto_error=False)
EXPECTED_API_KEY = os.getenv("PROCUREAI_WEBHOOK_SECRET", "").strip()
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
BASE_DIR = Path(__file__).resolve().parent

API_DOCS_ENABLED = os.getenv("PROCUREAI_ENABLE_API_DOCS", "false").strip().lower() == "true"
app = FastAPI(
    title="ProcureAI Unified API", version="3.0.0", debug=False,
    docs_url="/docs" if API_DOCS_ENABLED else None,
    redoc_url="/redoc" if API_DOCS_ENABLED else None,
    openapi_url="/openapi.json" if API_DOCS_ENABLED else None,
)
app.include_router(supplier_portal_router)
app.include_router(billing_router)
app.include_router(mlops_router)
app.include_router(customer_data_router)
app.include_router(procurement_lifecycle_router)
app.include_router(database_export_router)
allowed_origins = [v.strip().rstrip("/") for v in os.getenv("FRONTEND_URL", "http://localhost:3000,http://127.0.0.1:3000").split(",") if v.strip()]
SESSION_COOKIE = "procureai_session"
CSRF_COOKIE = "procureai_csrf"
SESSION_TTL_SECONDS = 12 * 60 * 60
COOKIE_SECURE = (os.getenv("RAILWAY_ENVIRONMENT", "").strip().lower() == "production" or os.getenv("PROCUREAI_COOKIE_SECURE", "true").strip().lower() == "true")
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", API_KEY_NAME, "X-CSRF-Token"],
)

def _database_file() -> Path:
    return get_database_path()


def _backup_directory(source_path: Path) -> Path:
    default_path = get_default_database_path().resolve()
    if source_path.resolve() == default_path:
        configured = os.getenv("PROCUREAI_BACKUP_DIR", "").strip()
        return Path(configured).expanduser().resolve() if configured else source_path.parent / "backups"
    # Each tenant gets a private backup directory; never list or restore another
    # company's snapshots through the shared workspaces directory.
    return source_path.parent / "backups" / source_path.stem


def _create_database_backup() -> dict:
    """Create a consistent SQLite online backup and retain the newest seven copies."""
    source_path = _database_file()
    if not source_path.is_file():
        raise RuntimeError("ProcureAI database file is not available for backup")
    backup_dir = _backup_directory(source_path)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%S%fZ")
    final_path = backup_dir / f"procureai-{stamp}.sqlite3"
    temp_path = backup_dir / f".{final_path.name}.tmp"
    try:
        with sqlite3.connect(str(source_path), timeout=30) as source_db:
            with sqlite3.connect(str(temp_path), timeout=30) as backup_db:
                source_db.backup(backup_db)
                integrity = backup_db.execute("PRAGMA integrity_check").fetchone()
                if not integrity or integrity[0] != "ok":
                    raise RuntimeError("Database backup failed its SQLite integrity check")
        os.replace(temp_path, final_path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    backups = sorted(backup_dir.glob("procureai-*.sqlite3"), key=lambda path: path.stat().st_mtime, reverse=True)
    for old_backup in backups[7:]:
        old_backup.unlink(missing_ok=True)
    return {"filename": final_path.name, "size_bytes": final_path.stat().st_size,
            "created_at": datetime.utcfromtimestamp(final_path.stat().st_mtime).isoformat(timespec="seconds") + "Z",
            "integrity": "ok"}


def _list_database_backups() -> list[dict]:
    source_path = _database_file()
    backup_dir = _backup_directory(source_path)
    if not backup_dir.is_dir():
        return []
    files = sorted(backup_dir.glob("procureai-*.sqlite3"), key=lambda path: path.stat().st_mtime, reverse=True)
    return [{"filename": path.name, "size_bytes": path.stat().st_size,
             "created_at": datetime.utcfromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds") + "Z"}
            for path in files[:7]]


async def _scheduled_database_backups():
    """Check hourly and create one integrity-checked backup every 24 hours."""
    while True:
        try:
            backups = _list_database_backups()
            latest = datetime.fromisoformat(backups[0]["created_at"].replace("Z", "+00:00")) if backups else None
            due = latest is None or (datetime.now(latest.tzinfo) - latest).total_seconds() >= 24 * 60 * 60
            if due:
                result = await asyncio.to_thread(_create_database_backup)
                print("ProcureAI database backup completed:", result["filename"], result["integrity"])
        except Exception as exc:
            print("ProcureAI database backup failed:", type(exc).__name__)
        await asyncio.sleep(60 * 60)


def _init_auth_store():
    with connect_master() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS auth_sessions (
            token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, csrf_hash TEXT NOT NULL,
            expires_at INTEGER NOT NULL, created_at TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT 'default'
        )""")
        session_columns = {row["name"] for row in db.execute("PRAGMA table_info(auth_sessions)").fetchall()}
        if "tenant_id" not in session_columns:
            db.execute("ALTER TABLE auth_sessions ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default'")
        db.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (int(time.time()),))
        db.execute("""CREATE TABLE IF NOT EXISTS auth_login_attempts (
            ip_hash TEXT PRIMARY KEY, attempts INTEGER NOT NULL, window_started INTEGER NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS procureai_tenants (
            tenant_id TEXT PRIMARY KEY, company_name TEXT NOT NULL,
            database_path TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS procureai_workspace_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL,
            email TEXT NOT NULL, full_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'admin', created_at TEXT NOT NULL,
            FOREIGN KEY(tenant_id) REFERENCES procureai_tenants(tenant_id),
            UNIQUE(tenant_id,email)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS procureai_magic_links (
            token_hash TEXT PRIMARY KEY, email TEXT NOT NULL, purpose TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}', expires_at INTEGER NOT NULL,
            consumed_at INTEGER, created_at TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS procureai_magic_attempts (
            ip_hash TEXT PRIMARY KEY, attempts INTEGER NOT NULL, window_started INTEGER NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS procureai_supplier_portal_tenants (
            token_hash TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, expires_at TEXT NOT NULL
        )""")
        default_path = str(get_default_database_path().resolve())
        profile = db.execute("SELECT company_name FROM company_profile WHERE id=1").fetchone()
        default_name = (profile["company_name"] if profile else "") or "Existing ProcureAI workspace"
        db.execute("""INSERT OR IGNORE INTO procureai_tenants(tenant_id,company_name,database_path,status,created_at)
            VALUES('default',?,?, 'active', ?)""", (default_name, default_path, _now()))
        admin_email = os.getenv("PROCUREAI_ADMIN_EMAIL", "").strip().lower()
        if admin_email and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", admin_email):
            db.execute("""INSERT OR IGNORE INTO procureai_workspace_users(tenant_id,email,full_name,role,created_at)
                VALUES('default',?,'Workspace administrator','admin',?)""", (admin_email, _now()))

def _password_matches(password: str) -> bool:
    encoded = os.getenv("PROCUREAI_ADMIN_PASSWORD_HASH", "")
    try:
        algorithm, rounds, salt_text, digest_text = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(rounds))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False

def _ensure_supplier_request_email_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS supplier_request_emails (id INTEGER PRIMARY KEY AUTOINCREMENT, quote_id INTEGER NOT NULL UNIQUE, supplier_id INTEGER NOT NULL, request_id INTEGER NOT NULL, recipient TEXT NOT NULL, sent_by TEXT NOT NULL DEFAULT '', sent_at TEXT NOT NULL)""")


def _deliver_supplier_email(message: EmailMessage, recipient, body_text: str, html_body: str):
    """Deliver supplier communications through the configured HTTPS or SMTP provider.

    Accept one recipient or a list so RFQs can reach every valid address on a supplier record.
    """
    recipients = [recipient] if isinstance(recipient, str) else list(recipient or [])
    recipients = [str(address).strip() for address in recipients if str(address).strip()]
    if not recipients:
        raise HTTPException(status_code=400, detail="At least one valid supplier email address is required.")
    # EmailMessage permits only one To header. RFQ and magic-link builders may
    # already set it, so replace the existing header instead of appending a duplicate.
    if "To" in message:
        message.replace_header("To", ", ".join(recipients))
    else:
        message["To"] = ", ".join(recipients)
    host = os.getenv("SMTP_HOST", "").strip()
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("SMTP_FROM_EMAIL", username).strip()
    # Gmail API uses HTTPS, avoiding Railway's restricted outbound SMTP ports.
    if os.getenv("EMAIL_PROVIDER", "").strip().lower() == "gmail":
        client_id = os.getenv("GMAIL_CLIENT_ID", "").strip()
        client_secret = os.getenv("GMAIL_CLIENT_SECRET", "").strip()
        refresh_token = os.getenv("GMAIL_REFRESH_TOKEN", "").strip()
        gmail_sender = os.getenv("GMAIL_SENDER_EMAIL", "").strip()
        if not all((client_id, client_secret, refresh_token, gmail_sender)):
            raise HTTPException(status_code=503, detail="Gmail delivery is selected but its OAuth credentials are incomplete. Configure GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN and GMAIL_SENDER_EMAIL in Railway.")
        message["From"] = gmail_sender
        token_payload = urllib.parse.urlencode({
            "client_id": client_id, "client_secret": client_secret,
            "refresh_token": refresh_token, "grant_type": "refresh_token",
        }).encode("utf-8")
        token_request = urllib.request.Request(
            "https://oauth2.googleapis.com/token", data=token_payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST",
        )
        stage = "OAuth refresh-token exchange"
        try:
            with urllib.request.urlopen(token_request, timeout=25) as response:
                token_data = json.loads(response.read().decode("utf-8"))
            access_token = token_data.get("access_token", "")
            if not access_token:
                raise HTTPException(status_code=502, detail="Google OAuth token refresh succeeded without an access token. Reconnect the Gmail account.")
            raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii").rstrip("=")
            gmail_request = urllib.request.Request(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                data=json.dumps({"raw": raw_message}).encode("utf-8"),
                headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
                method="POST",
            )
            stage = "Gmail API send"
            with urllib.request.urlopen(gmail_request, timeout=25) as response:
                if response.status < 200 or response.status >= 300:
                    raise HTTPException(status_code=502, detail=f"Gmail API returned HTTP {response.status}.")
            return
        except urllib.error.HTTPError as exc:
            try:
                error_body = json.loads(exc.read().decode("utf-8", "replace"))
            except Exception:
                error_body = {}
            error_info = error_body.get("error", {}) if isinstance(error_body, dict) else {}
            if isinstance(error_info, str):
                error_code, error_description = error_info, error_body.get("error_description", "")
            elif isinstance(error_info, dict):
                error_code = error_info.get("status") or error_info.get("code") or error_info.get("error", "")
                error_description = error_info.get("message", "")
            else:
                error_code, error_description = "", ""
            if error_code == "invalid_grant":
                raise HTTPException(status_code=503, detail="The Gmail authorization for outgoing email has expired or was revoked. An administrator must reconnect it: generate a new OAuth refresh token and update GMAIL_REFRESH_TOKEN in Railway (see docs/GMAIL_API_SETUP.md).")
            diagnostic = f"{stage} failed with HTTP {exc.code}"
            if error_code: diagnostic += f" ({str(error_code)[:80]})"
            if error_description: diagnostic += f": {' '.join(str(error_description).split())[:240]}"
            raise HTTPException(status_code=502, detail=diagnostic)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise HTTPException(status_code=502, detail="Could not reach Google Gmail over HTTPS. Check Railway outbound connectivity and try again.")

    if os.getenv("EMAIL_PROVIDER", "").strip().lower() == "resend" or (not os.getenv("EMAIL_PROVIDER", "").strip() and os.getenv("RESEND_API_KEY", "").strip()):
        resend_key = os.getenv("RESEND_API_KEY", "").strip()
        resend_sender = os.getenv("RESEND_FROM_EMAIL", "").strip()
        if not resend_key or not resend_sender:
            raise HTTPException(status_code=503, detail="Resend delivery is selected but its API key or verified sender is missing.")
        payload = json.dumps({"from": resend_sender, "to": recipients,
            "subject": str(message["Subject"]), "text": body_text, "html": html_body}).encode("utf-8")
        request = urllib.request.Request("https://api.resend.com/emails", data=payload,
            headers={"Authorization": f"Bearer {resend_key}", "Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                if response.status < 200 or response.status >= 300:
                    raise HTTPException(status_code=502, detail=f"Email provider returned HTTP {response.status}. Check the Resend API key and verified sender.")
            return
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                detail = "Resend rejected the API key. Check RESEND_API_KEY in Railway Variables."
            elif exc.code == 422:
                detail = "Resend rejected the sender or recipient. Verify RESEND_FROM_EMAIL and the sending domain in Resend."
            else:
                detail = f"Resend email request failed with HTTP {exc.code}. Check the Resend dashboard."
            raise HTTPException(status_code=502, detail=detail)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise HTTPException(status_code=502, detail="Could not reach the email provider over HTTPS. Check Railway outbound connectivity and try again.")

    if not all((host, username, password, sender)):
        raise HTTPException(status_code=503, detail="Supplier email is not configured. Select EMAIL_PROVIDER=gmail and add Gmail OAuth credentials, or configure another supported email provider.")
    message["From"] = sender
    port = int(os.getenv("SMTP_PORT", "587"))
    use_ssl = os.getenv("SMTP_USE_SSL", "false").lower() == "true"
    use_tls = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
    try:
        if use_ssl:
            with smtplib.SMTP_SSL(host, port, timeout=25, context=ssl.create_default_context()) as server:
                server.login(username, password)
                server.send_message(message, to_addrs=recipients)
        else:
            with smtplib.SMTP(host, port, timeout=25) as server:
                server.ehlo()
                if use_tls:
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
                server.login(username, password)
                server.send_message(message)
    except smtplib.SMTPAuthenticationError:
        raise HTTPException(status_code=502, detail="SMTP authentication failed. Check the mailbox username and app password.")
    except smtplib.SMTPResponseException as exc:
        raise HTTPException(status_code=502, detail=f"SMTP server rejected the request with code {exc.smtp_code}. Check the SMTP account and sender settings.")
    except (smtplib.SMTPException, OSError, ValueError):
        raise HTTPException(status_code=502, detail="SMTP connection failed before the email could be sent. Your hosting provider may restrict outbound SMTP; use Gmail API or another HTTPS email provider.")


def _ensure_supplier_po_overview_email_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS supplier_po_overview_emails (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL UNIQUE,
        supplier_id INTEGER NOT NULL,
        recipient TEXT NOT NULL,
        sent_by TEXT NOT NULL DEFAULT '',
        sent_at TEXT NOT NULL
    )""")


def _send_supplier_po_overview_email(order: dict):
    recipient = (order.get("supplier_email") or "").strip()
    parsed = parseaddr(recipient)[1]
    if not parsed or parsed != recipient or "@" not in parsed:
        raise HTTPException(status_code=409, detail="This seller has no valid email address. Update the seller record before sending the PO overview.")
    supplier_name = str(order.get("supplier") or "Supplier")
    status = str(order.get("status") or "Pending approval")
    pending = status.casefold() == "pending approval"
    esc = lambda value: html.escape(str(value if value not in (None, "") else "—"), quote=True)
    money = lambda value: "₦" + format(Decimal(str(value or 0)), ",.2f")
    subtotal = Decimal(str(order.get("quantity") or 0)) * Decimal(str(order.get("unit_price") or 0))
    status_notice = (
        "This is a preliminary purchase-order overview awaiting internal approval. It is not an approved purchase order, award notice, contract, authority to supply, or commitment to pay. Do not dispatch goods or commence work until Gestro Global Consult Ltd issues the formally approved purchase order."
        if pending else
        "This overview reflects the internally approved purchase order. Confirm acceptance and delivery arrangements with Gestro Global Consult Ltd before dispatch."
        if status.casefold() == "approved" else
        "This purchase order has been rejected and is not valid for supply. Do not dispatch goods or commence work."
    )
    body_text = "\n".join([
        f"Dear {supplier_name},", "",
        f"Please find the purchase-order overview for {order.get('code')}.",
        "", "PURCHASE ORDER OVERVIEW",
        f"PO reference: {order.get('code')}",
        f"Status: {status}",
        f"Purchase request: {order.get('request_code')}",
        f"Item / material: {order.get('material')}",
        f"Category: {order.get('category')}",
        f"Quantity: {order.get('quantity')} {order.get('unit') or ''}".strip(),
        f"Delivery location: {order.get('site')}",
        f"Required delivery date: {order.get('required_by')}",
        f"Unit price: {money(order.get('unit_price'))}",
        f"Subtotal: {money(subtotal)}",
        f"Tax: {money(order.get('tax'))}",
        f"Freight / delivery: {money(order.get('freight'))}",
        f"Commercial total: {money(order.get('total'))}",
        f"Delivery lead time: {order.get('lead_days')} days",
        f"Payment terms: Net {order.get('payment_days')} days",
        "", "IMPORTANT", status_notice, "",
        "Kind regards,", "Procurement Team", "Gestro Global Consult Ltd",
    ])
    rows = [
        ("PO reference", order.get("code")), ("Status", status),
        ("Purchase request", order.get("request_code")), ("Item / material", order.get("material")),
        ("Category", order.get("category")),
        ("Quantity", f"{order.get('quantity')} {order.get('unit') or ''}".strip()),
        ("Delivery location", order.get("site")), ("Required delivery date", order.get("required_by")),
        ("Unit price", money(order.get("unit_price"))), ("Subtotal", money(subtotal)),
        ("Tax", money(order.get("tax"))), ("Freight / delivery", money(order.get("freight"))),
        ("Commercial total", money(order.get("total"))),
        ("Delivery lead time", f"{order.get('lead_days')} days"),
        ("Payment terms", f"Net {order.get('payment_days')} days"),
    ]
    html_rows = "".join(
        f"<tr><td style='padding:10px 12px;border-bottom:1px solid #e5eaf0;color:#64748b;width:38%'>{esc(label)}</td>"
        f"<td style='padding:10px 12px;border-bottom:1px solid #e5eaf0;font-weight:600'>{esc(value)}</td></tr>"
        for label, value in rows
    )
    html_body = f"""<!doctype html><html lang="en"><body style="margin:0;padding:24px 12px;background:#f3f5f8;font-family:Arial,sans-serif;color:#243044">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:680px;margin:auto;background:#fff;border:1px solid #e3e8ef;border-radius:10px;overflow:hidden">
    <tr><td style="padding:24px 30px;background:#172b4d;color:#fff"><div style="font-size:12px;letter-spacing:1.5px;font-weight:bold;color:#f5a623">GESTRO GLOBAL CONSULT LTD</div><div style="font-size:22px;font-weight:bold;margin-top:8px">Purchase Order Overview</div><div style="font-size:13px;color:#dce5f2;margin-top:6px">{esc(order.get('code'))}</div></td></tr>
    <tr><td style="padding:26px 30px"><p>Dear <b>{esc(supplier_name)}</b>,</p><p style="line-height:1.7;color:#526174">Please review the proposed procurement details below and contact our procurement team if any detail requires clarification.</p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:14px;border:1px solid #e2e8f0">{html_rows}</table>
    <div style="margin-top:22px;padding:15px 16px;background:#fff8e8;border-left:4px solid #e5a12a;color:#624b22;line-height:1.6"><b>IMPORTANT PROCUREMENT NOTICE</b><br>{esc(status_notice)}</div>
    <p style="margin-top:22px">Kind regards,<br><b>Procurement Team<br>Gestro Global Consult Ltd</b></p></td></tr>
    <tr><td style="padding:14px 30px;background:#f7f9fc;border-top:1px solid #e8edf3;font-size:11px;color:#8793a3">Generated by ProcureAI for procurement communication.</td></tr>
    </table></body></html>"""
    message = EmailMessage()
    message["Subject"] = f"Purchase Order Overview {order.get('code')} – {order.get('material')}"
    message["To"] = recipient
    message.set_content(body_text)
    message.add_alternative(html_body, subtype="html")
    _deliver_supplier_email(message, recipient, body_text, html_body)

def _send_supplier_request_email(quote):
    """Build the manual RFQ email and use the same provider adapter as portal mail."""
    recipient = (quote["supplier_email"] or "").strip()
    parsed = parseaddr(recipient)[1]
    if not parsed or parsed != recipient or "@" not in parsed:
        raise HTTPException(status_code=409, detail="This seller has no valid email address. Update the seller record before sending the request.")

    supplier_name = str(quote["supplier_name"] or "Supplier")
    request_code = str(quote["request_code"] or "—")
    material = str(quote["material"] or "—")
    category = str(quote["category"] or "—")
    quantity = f"{quote['quantity']} {quote['unit'] or ''}".strip()
    site = str(quote["site"] or "To be confirmed")
    required_by = str(quote["required_by"] or "To be confirmed")
    additional_information = str(quote["additional_information"] or "").strip()
    esc = lambda value: html.escape(str(value), quote=True)

    body_text = "\n".join([
        f"Dear {supplier_name},",
        "",
        "Gestro Global Consult Ltd invites you to review the procurement requirement below and submit or confirm your quotation.",
        "",
        "REQUEST SUMMARY",
        f"RFQ reference: {request_code}",
        f"Item / material: {material}",
        f"Category: {category}",
        f"Required quantity: {quantity}",
        f"Delivery location: {site}",
        f"Required delivery date: {required_by}",
        *(["", "ADDITIONAL INFORMATION / TECHNICAL SPECIFICATIONS", additional_information] if additional_information else []),
        "",
        "Please reply with your unit price, total price, applicable taxes and charges, delivery lead time, payment terms, and quotation validity. Clearly state any exclusions or deviations from the requirement.",
        "",
        "IMPORTANT: This RFQ is an invitation to submit or confirm a quotation only. It is not a purchase order, award notice, contract, or authority to commence work or supply goods.",
        "",
        "Kind regards,",
        "Procurement Team",
        "Gestro Global Consult Ltd",
    ])
    technical_html = (
        f"<h3>Additional information / technical specifications</h3><p style='white-space:pre-wrap'>{esc(additional_information)}</p>"
        if additional_information else ""
    )
    html_body = f"""<!doctype html><html lang="en"><body style="margin:0;padding:24px;background:#f3f5f8;font-family:Arial,sans-serif;color:#243044">
    <main style="max-width:680px;margin:auto;background:#fff;padding:28px">
      <h2>Request for Quotation</h2>
      <p>Dear <b>{esc(supplier_name)}</b>,</p>
      <p>Gestro Global Consult Ltd invites you to review this procurement requirement and submit or confirm your quotation.</p>
      <table role="presentation" style="width:100%;border-collapse:collapse">
        <tr><td>RFQ reference</td><td>{esc(request_code)}</td></tr>
        <tr><td>Item / material</td><td>{esc(material)}</td></tr>
        <tr><td>Category</td><td>{esc(category)}</td></tr>
        <tr><td>Required quantity</td><td>{esc(quantity)}</td></tr>
        <tr><td>Delivery location</td><td>{esc(site)}</td></tr>
        <tr><td>Required delivery date</td><td>{esc(required_by)}</td></tr>
      </table>
      {technical_html}
      <p>Please reply with your unit price, total price, applicable taxes and charges, delivery lead time, payment terms, and quotation validity. Clearly state any exclusions or deviations.</p>
      <p><b>Important:</b> This RFQ is an invitation to quote only. It is not a purchase order, award, contract or authority to supply.</p>
      <p>Kind regards,<br><b>Procurement Team<br>Gestro Global Consult Ltd</b></p>
    </main></body></html>"""

    message = EmailMessage()
    message["Subject"] = f"Request for Quotation (RFQ) {request_code} – {material}"
    message["To"] = recipient
    message.set_content(body_text)
    message.add_alternative(html_body, subtype="html")
    _deliver_supplier_email(message, recipient, body_text, html_body)
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

def _session_record(token: str):
    if not token:
        return None
    with connect_master() as db:
        return db.execute(
            """SELECT s.username,s.csrf_hash,s.expires_at,s.tenant_id,
                COALESCE(u.role,CASE WHEN s.tenant_id='default' THEN 'admin' ELSE '' END) AS role
                FROM auth_sessions s
                LEFT JOIN procureai_workspace_users u
                  ON u.tenant_id=s.tenant_id AND lower(u.email)=lower(s.username)
                WHERE s.token_hash=? AND s.expires_at>?""",
            (_token_hash(token), int(time.time())),
        ).fetchone()


def _workspace_directory() -> Path:
    configured = os.getenv("PROCUREAI_WORKSPACES_DIR", "").strip()
    return Path(configured).expanduser().resolve() if configured else (get_default_database_path().parent / "workspaces").resolve()


def _tenant_database_path(tenant_id: str) -> Path:
    if tenant_id == "default":
        return get_default_database_path().resolve()
    with connect_master() as db:
        tenant = db.execute("SELECT database_path,status FROM procureai_tenants WHERE tenant_id=?", (tenant_id,)).fetchone()
    if not tenant or tenant["status"] != "active":
        raise HTTPException(status_code=401, detail="Workspace is unavailable. Request a new sign-in link.")
    path = Path(tenant["database_path"]).expanduser().resolve()
    root = _workspace_directory()
    if root not in path.parents or path.suffix not in (".db", ".sqlite3"):
        raise HTTPException(status_code=500, detail="Workspace storage configuration is invalid.")
    return path


def _initialize_workspace_database(path: Path, profile: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    context_token = set_database_path(path)
    try:
        dashboard_module.init_db()
        init_store()
        init_lifecycle_store()
        # Ensure the agentic intake table exists in this company's own database.
        SQLiteRequestStore()
        # These are the application-level relationship and audit tables normally
        # created during startup, now initialized inside the new company's database.
        with connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_quotations (
                project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                quote_id INTEGER NOT NULL, linked_by TEXT NOT NULL DEFAULT '',
                linked_at TEXT NOT NULL, PRIMARY KEY(project_id,quote_id))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_project_quotations_quote ON project_quotations(quote_id)")
            db.execute("""CREATE TABLE IF NOT EXISTS project_purchase_requests (
                project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
                linked_by TEXT NOT NULL DEFAULT '', linked_at TEXT NOT NULL,
                PRIMARY KEY(project_id,request_id), UNIQUE(request_id))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_project_purchase_requests_project ON project_purchase_requests(project_id)")
            db.execute("""CREATE TABLE IF NOT EXISTS project_closures (
                project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
                completed_at TEXT NOT NULL, closed_by TEXT NOT NULL DEFAULT '',
                completion_note TEXT NOT NULL DEFAULT '', progress_at_close REAL NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
                entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
            # New workspaces start clean: do not copy seeded sample suppliers or demo records.
            db.execute("DELETE FROM suppliers")
            db.execute("""INSERT INTO company_profile
                (id,company_name,registration_number,industry,services_json,service_modes_json,
                 client_segments_json,currency,updated_at)
                VALUES(1,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET company_name=excluded.company_name,
                registration_number=excluded.registration_number,industry=excluded.industry,
                services_json=excluded.services_json,service_modes_json=excluded.service_modes_json,
                client_segments_json=excluded.client_segments_json,currency=excluded.currency,
                updated_at=excluded.updated_at""",
                (profile["company_name"], profile.get("registration_number",""), profile.get("industry",""),
                 "[]","[]","[]",profile.get("currency","NGN"),_now()))
    finally:
        reset_database_path(context_token)

def _origin_allowed(origin: str | None) -> bool:
    if not origin:
        return True
    normalized = origin.rstrip("/")
    return normalized in allowed_origins

@app.middleware("http")
async def require_browser_session(request: Request, call_next):
    path = request.url.path
    public_auth = {
        "/api/auth/login", "/api/auth/magic/request", "/api/auth/magic/verify",
        "/api/auth/google/start", "/api/auth/google/callback",
        # Provider webhooks authenticate with their own signed raw-body secret,
        # not a browser session or CSRF cookie.
        "/api/billing/webhooks/bachs",
    }
    tenant_context = None
    public_supplier_portal = path.startswith("/supplier-portal/") or path.startswith("/api/supplier-portal/")
    if public_supplier_portal:
        supplier_token = path.rsplit("/", 1)[-1]
        with connect_master() as master:
            mapped = master.execute("SELECT tenant_id,expires_at FROM procureai_supplier_portal_tenants WHERE token_hash=?", (_token_hash(supplier_token),)).fetchone()
        tenant_id = "default"
        if mapped:
            try:
                if datetime.fromisoformat(mapped["expires_at"].replace("Z","+00:00")).timestamp() > time.time():
                    tenant_id = mapped["tenant_id"]
            except (TypeError,ValueError):
                tenant_id = "default"
        try:
            tenant_context = set_database_path(_tenant_database_path(tenant_id))
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers={"Cache-Control":"no-store"})
    elif path.startswith("/api/") and not path.startswith("/api/v1/") and path not in public_auth and not path.startswith("/api/supplier-portal/") and request.method != "OPTIONS":
        session = _session_record(request.cookies.get(SESSION_COOKIE, ""))
        if not session:
            return JSONResponse({"detail": "Authentication required"}, status_code=401, headers={"Cache-Control": "no-store"})
        role = str(session["role"] or "").strip().casefold()
        # Until the product's role/permission matrix is implemented, fail closed:
        # only explicitly provisioned administrators may use workspace APIs.
        if role != "admin":
            return JSONResponse(
                {"detail": "This workspace role does not yet have an enabled permission policy. Contact your workspace administrator."},
                status_code=403, headers={"Cache-Control": "no-store"},
            )
        tenant_id = session["tenant_id"] or "default"
        try:
            tenant_context = set_database_path(_tenant_database_path(tenant_id))
            with connect_master() as master:
                tenant = master.execute("SELECT company_name FROM procureai_tenants WHERE tenant_id=? AND status='active'", (tenant_id,)).fetchone()
            if not tenant:
                reset_database_path(tenant_context)
                return JSONResponse({"detail": "Workspace is unavailable"}, status_code=401, headers={"Cache-Control": "no-store"})
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers={"Cache-Control": "no-store"})
        request.state.auth_user = session["username"]
        request.state.auth_role = role
        request.state.auth_tenant_id = tenant_id
        request.state.auth_company_name = tenant["company_name"]
        if request.method not in ("GET", "HEAD"):
            csrf_cookie = request.cookies.get(CSRF_COOKIE, "")
            csrf_header = request.headers.get("X-CSRF-Token", "")
            if not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
                reset_database_path(tenant_context)
                return JSONResponse({"detail": "CSRF validation failed"}, status_code=403, headers={"Cache-Control": "no-store"})
            supplied_hash = hashlib.sha256(csrf_header.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(supplied_hash, session["csrf_hash"]):
                reset_database_path(tenant_context)
                return JSONResponse({"detail": "CSRF validation failed"}, status_code=403, headers={"Cache-Control": "no-store"})
    elif path in ("/api/auth/login", "/api/auth/magic/request", "/api/auth/magic/verify") and request.method == "POST":
        if not _origin_allowed(request.headers.get("origin")):
            return JSONResponse({"detail": "Origin not allowed"}, status_code=403)
    try:
        response = await call_next(request)
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        if tenant_context is not None:
            reset_database_path(tenant_context)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Apply baseline browser security headers to every response, including auth failures."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    if request.url.scheme == "https" or forwarded_proto == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


async def verify_api_key(api_key: Optional[str] = Security(api_key_header)):
    if not EXPECTED_API_KEY:
        raise HTTPException(status_code=503, detail="Server authentication is not configured")
    if not api_key or not hmac.compare_digest(api_key, EXPECTED_API_KEY):
        raise HTTPException(status_code=403, detail="Unauthorized")
    return True


@app.on_event("startup")
def startup():
    dashboard_module.init_db()
    init_store()
    init_lifecycle_store()
    _init_auth_store()
    init_billing_store()
    if os.getenv("PROCUREAI_AUTO_BACKUP", "true").strip().lower() in ("1", "true", "yes", "on"):
        app.state.database_backup_task = asyncio.create_task(_scheduled_database_backups())
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS project_quotations (
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            quote_id INTEGER NOT NULL,
            linked_by TEXT NOT NULL DEFAULT '',
            linked_at TEXT NOT NULL,
            PRIMARY KEY(project_id, quote_id)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_project_quotations_quote ON project_quotations(quote_id)")
        db.execute("""CREATE TABLE IF NOT EXISTS project_purchase_requests (
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
            linked_by TEXT NOT NULL DEFAULT '',
            linked_at TEXT NOT NULL,
            PRIMARY KEY(project_id, request_id),
            UNIQUE(request_id)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_project_purchase_requests_project ON project_purchase_requests(project_id)")
        db.execute("""CREATE TABLE IF NOT EXISTS project_closures (
            project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
            completed_at TEXT NOT NULL,
            closed_by TEXT NOT NULL DEFAULT '',
            completion_note TEXT NOT NULL DEFAULT '',
            progress_at_close REAL NOT NULL DEFAULT 0
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
        )""")


class BOQItem(BaseModel):
    item_code: str = ""
    item_name: str = Field(min_length=1)
    specification: str = ""
    quantity: float = Field(ge=0)
    unit: str = ""
    category: str = "General"


class BOQExtractionResponse(BaseModel):
    success: bool
    project_id: str
    project_summary: str
    items: List[BOQItem]


class SupplierCreate(BaseModel):
    supplier_id: Optional[str] = None
    name: str = Field(min_length=2, max_length=200)
    email: Optional[str] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    address: Optional[str] = None
    categories: List[str] = Field(default_factory=list)


class SupplierRequest(BaseModel):
    project_id: str
    categories: List[str]
    dispatch_rfq: bool = False

class SupplierVerificationPayload(BaseModel):
    status: str = Field(pattern="^(verified|rejected|pending)$")
    notes: str = ""


class QuotationLineItem(BaseModel):
    item_code: str
    unit_price: float = Field(gt=0)
    total_price: float = Field(ge=0)


class QuotationSubmission(BaseModel):
    project_id: str
    supplier_id: str
    delivery_days: int = Field(ge=0)
    currency: str = "NGN"
    line_items: List[QuotationLineItem] = Field(min_length=1)

class WorkflowTechnicalReviewPayload(BaseModel):
    status: str = Field(pattern="^(pending|compliant|deviation|non_compliant)$")
    notes: str = Field(default="", max_length=5000)


class RecommendationRequest(BaseModel):
    project_id: str
    weights: Dict[str, float] = {"price": 0.6, "delivery": 0.2, "rating": 0.2}


class AwardApprovalRequest(BaseModel):
    action: str = Field(pattern="^(approve|reject)$")
    decided_by: str = Field(min_length=2, max_length=160)
    note: str = ""


class ProjectCreatePayload(BaseModel):
    title: str = Field(min_length=2, max_length=220)
    client_name: str = Field(default="", max_length=200)
    agency_details: str = Field(default="", max_length=1200)
    executive_summary: str = Field(default="", max_length=5000)
    procurement_lead: str = Field(default="", max_length=160)
    deliverables: List[str] = Field(default_factory=list)
    start_date: str
    due_date: str
    status: str = Field(default="active", pattern="^(active|on_hold|completed|cancelled)$")
    project_location: str = Field(default="", max_length=240)
    project_category: str = Field(default="", max_length=120)
    estimated_budget: float = Field(default=0, ge=0)
    expected_duration_days: int = Field(default=30, ge=1, le=3650)
    priority: str = Field(default="medium", pattern="^(low|medium|high|urgent)$")
    planned_purchase_requests: int = Field(default=1, ge=0, le=500)


class ProjectDailyUpdatePayload(BaseModel):
    update_type: str = Field(default="daily", pattern="^(daily|field_note|blocker|milestone)$")
    status: str = Field(default="In progress", max_length=80)
    progress_percent: float = Field(default=0, ge=0, le=100)
    field_notes: str = Field(default="", max_length=8000)
    blockers: str = Field(default="", max_length=4000)
    next_steps: str = Field(default="", max_length=4000)
    completed_milestones: List[str] = Field(default_factory=list)


class ProjectCompletionPayload(BaseModel):
    completion_note: str = Field(default="", max_length=3000)

class ProjectTerminationPayload(BaseModel):
    termination_note: str = Field(default="", max_length=3000)


class BuyerConfirmationPayload(BaseModel):
    buyer_name: str = Field(min_length=2, max_length=200)
    organisation: str = Field(default="", max_length=200)
    channel: str = Field(pattern="^(email|whatsapp|phone)$")
    status: str = Field(pattern="^(confirmed|changes_requested|rejected)$")
    requirements_confirmed: str = Field(min_length=2, max_length=5000)
    budget_delivery_accepted: str = Field(pattern="^(yes|no|conditional|not_discussed)$")
    comments: str = Field(default="", max_length=5000)


def _require_buyer_confirmation(db, project_id: str):
    project = db.execute("SELECT status FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if str(project["status"] or "").strip().casefold() in ("completed", "terminated", "cancelled", "canceled", "archived"):
        raise HTTPException(status_code=409, detail="This project is closed or archived. Procurement actions are read-only.")
    table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='buyer_confirmations'").fetchone()
    if not table:
        raise HTTPException(status_code=409, detail="Buyer confirmation is required before AI bid analysis or PO creation.")
    latest = db.execute("SELECT status,budget_delivery_accepted FROM buyer_confirmations WHERE project_id=? ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
    if not latest or latest["status"] != "confirmed" or latest["budget_delivery_accepted"] != "yes":
        raise HTTPException(status_code=409, detail="Explicit buyer confirmation of the requirements, budget and delivery is required. Record a confirmed decision and select Yes for budget and delivery acceptance in the Project Workspace.")


def _require_verified_workflow_supplier(db, supplier_id: str):
    supplier = db.execute("SELECT verification_status FROM workflow_suppliers WHERE supplier_id=?", (supplier_id,)).fetchone()
    if not supplier or supplier["verification_status"] != "verified":
        raise HTTPException(status_code=409, detail="Supplier must be verified at the point of purchase-order proposal.")
    return supplier




def _require_request_buyer_confirmation(db, request_id: int) -> str:
    """Resolve a dashboard request to its project and enforce the buyer gate."""
    linked = db.execute("""SELECT p.project_id,p.status FROM project_purchase_requests pr
        JOIN projects p ON p.project_id=pr.project_id WHERE pr.request_id=?""", (request_id,)).fetchone()
    if not linked:
        raise HTTPException(status_code=409, detail="This purchase request is not linked to a managed project. Link it to a project before analysis or purchase-order creation.")
    if linked["status"] in ("completed", "terminated", "cancelled"):
        raise HTTPException(status_code=409, detail="This project is closed or archived. Procurement actions are read-only.")
    _require_buyer_confirmation(db, linked["project_id"])
    return linked["project_id"]


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


PROJECT_MILESTONE_TEMPLATE = [
    {"key": "boq_extraction", "label": "BOQ extraction", "weight": 12},
    {"key": "rfq_dispatch", "label": "RFQ dispatch", "weight": 12},
    {"key": "buyer_confirmation", "label": "Buyer confirmation", "weight": 12},
    {"key": "bid_evaluation", "label": "Bid evaluation", "weight": 12},
    {"key": "po_award", "label": "PO award", "weight": 12},
]


def _project_milestones(raw: str) -> list:
    try:
        saved = json.loads(raw or "[]")
    except (TypeError, ValueError):
        saved = []
    by_key = {item.get("key"): item for item in saved if isinstance(item, dict)}
    result = []
    for template in PROJECT_MILESTONE_TEMPLATE:
        item = {**template, **by_key.get(template["key"], {})}
        item["weight"] = template["weight"]
        item["completed"] = bool(item.get("completed", False))
        result.append(item)
    return result


def _set_project_milestone(db, project_id: str, key: str, completed: bool, source: str = "workflow") -> None:
    row = db.execute("SELECT milestones_json FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not row:
        return
    milestones = _project_milestones(row["milestones_json"])
    changed = False
    for item in milestones:
        if item["key"] != key:
            continue
        if completed and not item["completed"]:
            item.update({"completed": True, "completed_at": _now(), "source": source})
            changed = True
        elif not completed and item["completed"]:
            item.update({"completed": False, "completed_at": None, "source": source})
            changed = True
    if changed:
        db.execute("UPDATE projects SET milestones_json=?,updated_at=? WHERE project_id=?",
                   (json.dumps(milestones), _now(), project_id))


def _complete_project_milestone(db, project_id: str, key: str, source: str = "workflow") -> None:
    _set_project_milestone(db, project_id, key, True, source)


def _sync_project_milestones(db, project_id: str) -> None:
    """Reconcile timeline milestones against saved procurement records."""
    project = db.execute("SELECT project_id FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not project:
        return
    boq_count = db.execute("SELECT COUNT(*) FROM workflow_boq_items WHERE project_id=?", (project_id,)).fetchone()[0]
    if boq_count:
        _complete_project_milestone(db, project_id, "boq_extraction", "Saved BOQ records")

    table_names = {row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "supplier_request_emails" in table_names:
        sent_count = db.execute("""SELECT COUNT(*) FROM supplier_request_emails e
            JOIN project_purchase_requests pr ON pr.request_id=e.request_id
            WHERE pr.project_id=?""", (project_id,)).fetchone()[0]
        if sent_count:
            _complete_project_milestone(db, project_id, "rfq_dispatch", "Successfully sent supplier request")

    if "buyer_confirmations" in table_names:
        confirmation = db.execute("""SELECT status,budget_delivery_accepted FROM buyer_confirmations
            WHERE project_id=? ORDER BY id DESC LIMIT 1""", (project_id,)).fetchone()
        confirmed = bool(confirmation and confirmation["status"] == "confirmed"
                         and confirmation["budget_delivery_accepted"] == "yes")
        _set_project_milestone(db, project_id, "buyer_confirmation", confirmed,
                               "Current buyer confirmation" if confirmed else "Buyer confirmation not accepted")

    if "workflow_purchase_orders" in table_names:
        workflow_approved = db.execute("""SELECT COUNT(*) FROM workflow_purchase_orders
            WHERE project_id=? AND status='approved'""", (project_id,)).fetchone()[0]
    else:
        workflow_approved = 0
    dashboard_approved = db.execute("""SELECT COUNT(*) FROM orders o
        JOIN project_purchase_requests pr ON pr.request_id=o.request_id
        WHERE pr.project_id=? AND lower(o.status)='approved'""", (project_id,)).fetchone()[0]
    if workflow_approved or dashboard_approved:
        _complete_project_milestone(db, project_id, "po_award", "Approved purchase order")


def _recalculate_project(db, project_id: str) -> dict:
    project = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    _sync_project_milestones(db, project_id)
    project = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    milestones = _project_milestones(project["milestones_json"])
    if project["status"] == "terminated":
        latest = db.execute("SELECT progress_percent FROM project_updates WHERE project_id=? ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
        daily_progress = float(latest["progress_percent"]) if latest else 0.0
        milestone_progress = sum(float(item["weight"]) for item in milestones if item["completed"])
        overall = float(project["progress_percent"] or 0)
        return {"progress_percent": overall, "milestone_progress": round(milestone_progress, 1),
                "daily_progress": daily_progress, "milestones": milestones}
    boq_count = db.execute("SELECT COUNT(*) FROM workflow_boq_items WHERE project_id=?", (project_id,)).fetchone()[0]
    approved_po_count = db.execute("SELECT COUNT(*) FROM workflow_purchase_orders WHERE project_id=? AND status='approved'", (project_id,)).fetchone()[0]
    if boq_count:
        for item in milestones:
            if item["key"] == "boq_extraction" and not item["completed"]:
                item.update({"completed": True, "completed_at": _now(), "source": "BOQ records"})
    if approved_po_count:
        for item in milestones:
            if item["key"] == "po_award" and not item["completed"]:
                item.update({"completed": True, "completed_at": _now(), "source": "Approved purchase order"})
    latest = db.execute("SELECT progress_percent FROM project_updates WHERE project_id=? ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
    daily_progress = float(latest["progress_percent"]) if latest else 0.0
    milestone_progress = sum(float(item["weight"]) for item in milestones if item["completed"])
    overall = 100.0 if project["status"] == "completed" else round(min(100.0, milestone_progress + daily_progress * 0.4), 1)
    db.execute("UPDATE projects SET milestones_json=?,progress_percent=?,updated_at=? WHERE project_id=?",
               (json.dumps(milestones), overall, _now(), project_id))
    return {"progress_percent": overall, "milestone_progress": round(milestone_progress, 1),
            "daily_progress": daily_progress, "milestones": milestones}


def _project_due_status(project: dict) -> dict:
    if project.get("status") == "completed":
        return {"due_status": "complete", "days_remaining": 0, "due_label": "Completed"}
    if project.get("status") == "terminated":
        return {"due_status": "terminated", "days_remaining": None, "due_label": "Terminated / archived"}
    if not project.get("due_date"):
        return {"due_status": "unscheduled", "days_remaining": None, "due_label": "No due date"}
    try:
        days = (date.fromisoformat(project["due_date"]) - date.today()).days
    except ValueError:
        return {"due_status": "unscheduled", "days_remaining": None, "due_label": "Check due date"}
    if days < 0:
        return {"due_status": "overdue", "days_remaining": days, "due_label": f"{abs(days)} days overdue"}
    if days == 0:
        return {"due_status": "due_today", "days_remaining": 0, "due_label": "Due today"}
    if days <= 7:
        return {"due_status": "due_soon", "days_remaining": days, "due_label": f"{days} days remaining"}
    return {"due_status": "on_track", "days_remaining": days, "due_label": f"{days} days remaining"}


def _project_overview(db, project_id: str) -> dict:
    row = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Project not found")
    project = dict(row)
    progress = _recalculate_project(db, project_id)
    project = dict(db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone())
    project["deliverables"] = json.loads(project.pop("deliverables_json") or "[]")
    try:
        intake = db.execute("SELECT project_location,project_category,estimated_budget,expected_duration_days,priority,planned_purchase_requests FROM project_intake WHERE project_id=?", (project_id,)).fetchone()
    except Exception:
        intake = None
    project["project_location"] = intake["project_location"] if intake else ""
    project["project_category"] = intake["project_category"] if intake else ""
    project["estimated_budget"] = intake["estimated_budget"] if intake else 0
    project["expected_duration_days"] = intake["expected_duration_days"] if intake else 30
    project["priority"] = intake["priority"] if intake else "medium"
    project["planned_purchase_requests"] = intake["planned_purchase_requests"] if intake else 0
    project["milestones"] = progress["milestones"]
    project["progress_percent"] = progress["progress_percent"]
    project["progress_breakdown"] = {"milestones": progress["milestone_progress"], "daily_updates": round(progress["daily_progress"] * 0.4, 1)}
    project.update(_project_due_status(project))
    closure = db.execute("SELECT completed_at,closed_by,completion_note,progress_at_close FROM project_closures WHERE project_id=?", (project_id,)).fetchone()
    project["completed_at"] = closure["completed_at"] if closure else None
    project["closed_by"] = closure["closed_by"] if closure else None
    project["completion_note"] = closure["completion_note"] if closure else ""
    project["progress_at_close"] = closure["progress_at_close"] if closure else None
    termination = db.execute("SELECT terminated_at,terminated_by,termination_note FROM project_terminations WHERE project_id=?", (project_id,)).fetchone() if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_terminations'").fetchone() else None
    project["terminated_at"] = termination["terminated_at"] if termination else None
    project["terminated_by"] = termination["terminated_by"] if termination else None
    project["termination_note"] = termination["termination_note"] if termination else ""
    project["boq_items_count"] = db.execute("SELECT COUNT(*) FROM workflow_boq_items WHERE project_id=?", (project_id,)).fetchone()[0]
    project["quotations_count"] = db.execute("SELECT COUNT(*) FROM workflow_quotations WHERE project_id=?", (project_id,)).fetchone()[0]
    project["purchase_orders_count"] = db.execute("SELECT COUNT(*) FROM workflow_purchase_orders WHERE project_id=?", (project_id,)).fetchone()[0]
    project["purchase_requests"] = [dict(item) for item in db.execute("""SELECT r.id,r.code,r.material,r.category,r.quantity,r.unit,r.site,r.required_by,r.priority,r.status,r.created_at
        FROM project_purchase_requests pr JOIN requests r ON r.id=pr.request_id
        WHERE pr.project_id=? ORDER BY pr.linked_at DESC""", (project_id,)).fetchall()]
    project["purchase_requests_count"] = len(project["purchase_requests"])
    linked_quotes = db.execute("""SELECT q.id,q.unit_price,q.freight,q.tax_rate,q.lead_days,q.payment_days,q.note,q.created_at,
        s.name AS supplier,s.email AS supplier_email,r.code AS request_code,r.material,r.category,r.quantity,r.unit
        FROM project_quotations pq JOIN quotes q ON q.id=pq.quote_id
        JOIN suppliers s ON s.id=q.supplier_id JOIN requests r ON r.id=q.request_id
        WHERE pq.project_id=? ORDER BY pq.linked_at DESC""", (project_id,)).fetchall()
    project["linked_quotations"] = []
    for quote in linked_quotes:
        item = dict(quote)
        subtotal = Decimal(str(item["quantity"])) * Decimal(str(item["unit_price"]))
        tax = subtotal * Decimal(str(item["tax_rate"])) / Decimal("100")
        item["total_landed"] = float(subtotal + tax + Decimal(str(item["freight"])))
        project["linked_quotations"].append(item)
    updates = db.execute("""SELECT id,author,update_type,status,progress_percent,field_notes,blockers,next_steps,
        completed_milestones_json,created_at FROM project_updates
        WHERE project_id=? ORDER BY id DESC LIMIT 40""", (project_id,)).fetchall()
    project["updates"] = []
    for update in updates:
        item = dict(update)
        item["completed_milestones"] = json.loads(item.pop("completed_milestones_json") or "[]")
        project["updates"].append(item)
    return project


def _extract_pdf_text(raw: bytes) -> str:
    reader = pypdf.PdfReader(io.BytesIO(raw))
    return "\n".join(page.extract_text() or "" for page in reader.pages).strip()


def _parse_boq(raw_text: str) -> dict:
    if not raw_text.strip():
        raise HTTPException(status_code=422, detail="No readable text found in the uploaded document")
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="BOQ extraction is not configured. Set OPENAI_API_KEY; no sample items will be substituted.")
    from openai import OpenAI
    from pydantic import create_model
    class StructuredBOQ(BaseModel):
        project_summary: str
        items: List[BOQItem]
    client = OpenAI(api_key=key)
    result = client.beta.chat.completions.parse(
        model=os.getenv("PROCUREAI_BOQ_MODEL", "gpt-4o-mini"),
        messages=[
            {"role": "system", "content": "Extract every BOQ line item from the supplied text. Preserve source wording, item codes, specifications, quantities and units. Never invent missing values. Use an empty string for missing text and zero only when quantity is explicitly absent. Do not omit line items."},
            {"role": "user", "content": raw_text[:100000]},
        ],
        response_format=StructuredBOQ,
    )
    parsed = result.choices[0].message.parsed
    if parsed is None:
        raise HTTPException(status_code=422, detail="The document could not be converted into structured BOQ data")
    return parsed.model_dump()


class LoginPayload(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=256)


class MagicLinkRequestPayload(BaseModel):
    action: str = Field(pattern="^(register|signin)$")
    email: str = Field(min_length=5, max_length=254)
    full_name: str = Field(default="", max_length=160)
    company_name: str = Field(default="", max_length=200)
    registration_number: str = Field(default="", max_length=80)
    industry: str = Field(default="", max_length=160)
    currency: str = Field(default="NGN", pattern="^(NGN|USD|GBP|EUR)$")


class MagicLinkVerifyPayload(BaseModel):
    token: str = Field(min_length=20, max_length=200)

class GoogleAuthStartPayload(BaseModel):
    intent: str = Field(pattern="^(register|signin)$")
    email: str = Field(default="", max_length=254)
    full_name: str = Field(default="", max_length=160)
    company_name: str = Field(default="", max_length=200)
    registration_number: str = Field(default="", max_length=80)
    industry: str = Field(default="", max_length=160)
    currency: str = Field(default="NGN", pattern="^(NGN|USD|GBP|EUR)$")


def _google_oauth_config(request: Request) -> tuple[str, str, str]:
    client_id = os.getenv("PROCUREAI_GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("PROCUREAI_GOOGLE_CLIENT_SECRET", "").strip()
    redirect_uri = os.getenv("PROCUREAI_GOOGLE_REDIRECT_URI", "").strip()
    if not redirect_uri:
        base = (os.getenv("PROCUREAI_PUBLIC_URL") or os.getenv("APP_BASE_URL") or str(request.base_url)).split(",")[0].strip().rstrip("/")
        redirect_uri = base + "/api/auth/google/callback"
    if not client_id or not client_secret:
        raise HTTPException(status_code=503, detail="Google sign-in is not configured yet. Add the ProcureAI Google OAuth client ID and secret to the production environment.")
    return client_id, client_secret, redirect_uri


def _google_http_json(url: str, *, data: bytes | None = None, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=401, detail="Google could not complete sign-in. Please try again.") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Google sign-in could not reach the identity provider. Please try again.") from exc


def _google_user_from_code(code: str, verifier: str, nonce: str, request: Request) -> tuple[str, str]:
    client_id, client_secret, redirect_uri = _google_oauth_config(request)
    token_body = urllib.parse.urlencode({
        "code": code, "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
        "code_verifier": verifier,
    }).encode("utf-8")
    tokens = _google_http_json("https://oauth2.googleapis.com/token", data=token_body,
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    id_token = str(tokens.get("id_token") or "")
    if not id_token:
        raise HTTPException(status_code=401, detail="Google did not return a verified identity. Please try again.")
    claims = _google_http_json("https://oauth2.googleapis.com/tokeninfo?id_token=" + urllib.parse.quote(id_token, safe=""))
    issuer = str(claims.get("iss") or "")
    if (claims.get("aud") != client_id or issuer not in ("accounts.google.com", "https://accounts.google.com")
            or int(claims.get("exp") or 0) <= int(time.time())
            or not hmac.compare_digest(str(claims.get("nonce") or ""), nonce)
            or str(claims.get("email_verified") or "").lower() not in ("true", "1")):
        raise HTTPException(status_code=401, detail="Google identity verification failed. Please try again.")
    email = str(claims.get("email") or "").strip().lower()
    subject = str(claims.get("sub") or "").strip()
    if not subject or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(status_code=401, detail="Google did not provide a verified email address.")
    return email, str(claims.get("name") or "").strip()


def _google_auth_error_redirect(message: str) -> Response:
    query = urllib.parse.urlencode({"signin": "1", "google_error": message[:180]})
    response = Response(status_code=302, headers={"Location": "/?" + query, "Cache-Control": "no-store"})
    response.delete_cookie("procureai_google_state", path="/", secure=COOKIE_SECURE, httponly=True, samesite="lax")
    return response


@app.post("/api/auth/google/start")
def start_google_auth(payload: GoogleAuthStartPayload, request: Request, response: Response):
    if not _origin_allowed(request.headers.get("origin")):
        raise HTTPException(status_code=403, detail="Origin not allowed")
    client_id, _client_secret, redirect_uri = _google_oauth_config(request)
    if payload.intent == "register" and len(payload.company_name.strip()) < 2:
        raise HTTPException(status_code=422, detail="Enter your company or organisation name before continuing with Google.")
    if payload.intent == "signin" and payload.email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", payload.email.strip()):
        raise HTTPException(status_code=422, detail="Enter a valid work email address.")
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    pending = {
        "intent": payload.intent, "email_hint": payload.email.strip().lower(),
        "full_name": payload.full_name.strip(), "company_name": payload.company_name.strip(),
        "registration_number": payload.registration_number.strip(), "industry": payload.industry.strip(),
        "currency": payload.currency,
    }
    with connect_master() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS procureai_google_oauth_states (
            state_hash TEXT PRIMARY KEY, nonce TEXT NOT NULL, verifier TEXT NOT NULL,
            payload_json TEXT NOT NULL, expires_at INTEGER NOT NULL,
            consumed_at TEXT, created_at TEXT NOT NULL
        )""")
        db.execute("INSERT INTO procureai_google_oauth_states(state_hash,nonce,verifier,payload_json,expires_at,created_at) VALUES(?,?,?,?,?,?)",
            (_token_hash(state), nonce, verifier, json.dumps(pending), int(time.time()) + 600, _now()))
        db.execute("DELETE FROM procureai_google_oauth_states WHERE expires_at<=?", (int(time.time()),))
    response.set_cookie("procureai_google_state", state, max_age=600, httponly=True,
        secure=COOKIE_SECURE, samesite="lax", path="/")
    params = urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256",
        "prompt": "select_account",
    })
    return {"authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?" + params}


@app.get("/api/auth/google/callback")
def google_auth_callback(request: Request):
    if request.query_params.get("error"):
        return _google_auth_error_redirect("Google sign-in was cancelled or could not be completed.")
    state, code = request.query_params.get("state", ""), request.query_params.get("code", "")
    browser_state = request.cookies.get("procureai_google_state", "")
    if not state or not code or not browser_state or not hmac.compare_digest(state, browser_state):
        return _google_auth_error_redirect("Google sign-in response could not be matched to this browser. Please try again.")
    digest, now_epoch = _token_hash(state), int(time.time())
    with connect_master() as db:
        saved = db.execute("SELECT * FROM procureai_google_oauth_states WHERE state_hash=?", (digest,)).fetchone()
        if not saved or saved["consumed_at"] is not None or int(saved["expires_at"]) <= now_epoch:
            return _google_auth_error_redirect("Your Google sign-in session expired. Please try again.")
        changed = db.execute("UPDATE procureai_google_oauth_states SET consumed_at=? WHERE state_hash=? AND consumed_at IS NULL AND expires_at>?",
            (_now(), digest, now_epoch))
        if changed.rowcount != 1:
            return _google_auth_error_redirect("Your Google sign-in session has already been used. Please try again.")
        oauth = dict(saved)
    try:
        email, google_name = _google_user_from_code(code, oauth["verifier"], oauth["nonce"], request)
        pending = json.loads(oauth["payload_json"] or "{}")
        if pending.get("email_hint") and pending["email_hint"] != email:
            return _google_auth_error_redirect("Choose the Google account matching the work email you entered.")
        tenant_id, company_name = "", ""
        if pending.get("intent") == "register":
            if len(str(pending.get("company_name") or "").strip()) < 2:
                return _google_auth_error_redirect("Company details were missing. Start registration again.")
            tenant_id = "org_" + uuid.uuid4().hex
            database_path = (_workspace_directory() / (tenant_id + ".sqlite3")).resolve()
            profile = {"company_name":pending["company_name"], "registration_number":pending.get("registration_number",""),
                "industry":pending.get("industry",""), "currency":pending.get("currency","NGN")}
            _initialize_workspace_database(database_path, profile)
            try:
                with connect_master() as db:
                    db.execute("INSERT INTO procureai_tenants(tenant_id,company_name,database_path,status,created_at) VALUES(?,?,?,'active',?)",
                        (tenant_id,profile["company_name"],str(database_path),_now()))
                    create_trial_in_transaction(db, tenant_id, profile.get("currency","NGN"))
                    db.execute("INSERT INTO procureai_workspace_users(tenant_id,email,full_name,role,created_at) VALUES(?,?,?,'admin',?)",
                        (tenant_id,email,(pending.get("full_name") or google_name).strip(),_now()))
                    company_name = profile["company_name"]
            except Exception:
                database_path.unlink(missing_ok=True)
                raise
        else:
            with connect_master() as db:
                memberships = db.execute("""SELECT u.tenant_id,t.company_name FROM procureai_workspace_users u
                    JOIN procureai_tenants t ON t.tenant_id=u.tenant_id
                    WHERE lower(u.email)=? AND t.status='active' ORDER BY t.created_at DESC""", (email,)).fetchall()
            if not memberships:
                return _google_auth_error_redirect("No ProcureAI workspace is linked to this Google account. Create an account first.")
            if len(memberships) > 1:
                return _google_auth_error_redirect("This Google account belongs to multiple workspaces. Use email sign-in to choose the workspace.")
            tenant_id, company_name = memberships[0]["tenant_id"], memberships[0]["company_name"]
        session_token, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
        expires = int(time.time()) + SESSION_TTL_SECONDS
        with connect_master() as db:
            db.execute("INSERT INTO auth_sessions(token_hash,username,csrf_hash,expires_at,created_at,tenant_id) VALUES(?,?,?,?,?,?)",
                (_token_hash(session_token),email,hashlib.sha256(csrf.encode()).hexdigest(),expires,_now(),tenant_id))
        redirect = Response(status_code=302, headers={"Location": "/", "Cache-Control": "no-store"})
        redirect.set_cookie(SESSION_COOKIE,session_token,max_age=SESSION_TTL_SECONDS,httponly=True,
            secure=COOKIE_SECURE,samesite="lax",path="/")
        redirect.set_cookie(CSRF_COOKIE,csrf,max_age=SESSION_TTL_SECONDS,httponly=False,
            secure=COOKIE_SECURE,samesite="lax",path="/")
        redirect.delete_cookie("procureai_google_state", path="/", secure=COOKIE_SECURE, httponly=True, samesite="lax")
        if pending.get("intent") == "register":
            try:
                _send_account_activation_welcome_email(email,pending.get("full_name") or google_name,company_name,request)
            except Exception as exc:
                print("ProcureAI Google activation welcome email delivery failed:",type(exc).__name__)
        return redirect
    except HTTPException as exc:
        return _google_auth_error_redirect(str(exc.detail))
    except Exception as exc:
        print("ProcureAI Google sign-in failed:", type(exc).__name__)
        return _google_auth_error_redirect("Google sign-in could not be completed. Please try again.")




def _send_workspace_magic_link(email: str, raw_token: str | None, request: Request, purpose: str, workspace_options: list[dict] | None = None) -> None:
    base = (os.getenv("PROCUREAI_PUBLIC_URL") or os.getenv("APP_BASE_URL") or str(request.base_url)).split(",")[0].strip().rstrip("/")
    options = workspace_options or [{"company_name":"your ProcureAI workspace","token":raw_token or ""}]
    links = [(str(item.get("company_name") or "ProcureAI workspace"),
              base + "/?magic_token=" + urllib.parse.quote(str(item.get("token") or ""), safe=""))
             for item in options]
    is_registration = purpose == "register"
    if is_registration:
        intro = "Your ProcureAI workspace is almost ready. Verify your email address to activate your company workspace and get started."
        heading = "Welcome to ProcureAI"
        eyebrow = "YOUR PROCUREMENT WORKSPACE STARTS HERE"
        button_label = "Verify email & activate workspace"
        subject = "Welcome to ProcureAI — verify your email"
    elif len(links) > 1:
        intro = "Choose the company workspace you want to open. Each secure link verifies your email and signs you into that workspace."
        heading = "Choose your workspace"
        eyebrow = "SECURE WORKSPACE ACCESS"
        button_label = "Open workspace"
        subject = "Your ProcureAI secure sign-in link"
    else:
        intro = "Use the secure link below to sign in to your ProcureAI workspace."
        heading = "Your secure sign-in link"
        eyebrow = "SECURE WORKSPACE ACCESS"
        button_label = "Sign in to ProcureAI"
        subject = "Your ProcureAI secure sign-in link"
    text_body = ("Welcome to ProcureAI.\n\n" if is_registration else "Hello,\n\n") + intro + "\n\n" + "\n".join(
        company + ": " + link for company, link in links
    ) + "\n\nEach link expires in 15 minutes and can be used only once. If you did not request it, ignore this email.\n\nProcureAI"
    html_links = "".join(
        '<p style="margin:22px 0 18px"><a href="' + html.escape(link, quote=True) +
        '" style="display:inline-block;background:#22a879;color:#071b16;text-decoration:none;padding:15px 25px;border-radius:9px;font-weight:700;font-size:14px;line-height:1.2;box-shadow:0 5px 14px rgba(34,168,121,.22)">' +
        html.escape(button_label if is_registration or len(links) == 1 else company) + '</a></p>'
        for company, link in links
    )
    company_label = html.escape(links[0][0]) if is_registration and links else "your company workspace"
    logo_url = base + "/static/procureai-logo-light.png"
    html_body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"></head>
<body style="margin:0;padding:36px 16px;background:#f3f6f5;font-family:Arial,Helvetica,sans-serif;color:#182b27;-webkit-text-size-adjust:100%">
  <div style="display:none;max-height:0;overflow:hidden;opacity:0">Your ProcureAI workspace is one step away. Verify your email to get started.</div>
  <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="border-collapse:collapse">
    <tr><td align="center">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="max-width:580px;border-collapse:separate;border-spacing:0;background:#ffffff;border:1px solid #e3ebe7;border-radius:18px;overflow:hidden">
        <tr><td align="center" style="padding:18px 30px 16px;background:#ffffff;border-bottom:3px solid #22a879">
          <img src="{html.escape(logo_url, quote=True)}" width="132" alt="ProcureAI" style="display:block;width:132px;max-width:55%;height:auto;margin:0 auto;border:0;outline:none;text-decoration:none">
        </td></tr>
        <tr><td style="padding:36px 34px 12px">
          <p style="margin:0 0 12px;font-size:11px;line-height:1.4;letter-spacing:1.8px;font-weight:700;color:#16845f">{eyebrow}</p>
          <h1 style="margin:0 0 14px;color:#142b25;font-size:30px;line-height:1.18;letter-spacing:-.7px;font-weight:700">{heading}</h1>
          <p style="margin:0;color:#53645e;font-size:15px;line-height:1.8">{html.escape(intro)}</p>
          {f'<div style="margin-top:22px;padding:14px 16px;background:#f1f7f4;border:1px solid #e0eee7;border-radius:10px"><span style="display:block;margin-bottom:5px;color:#718079;font-size:10px;letter-spacing:1.2px;font-weight:700">WORKSPACE</span><strong style="font-size:14px;color:#183c30">{company_label}</strong></div>' if is_registration else ''}
          {html_links}
          <p style="margin:0 0 28px;color:#7a8982;font-size:12px;line-height:1.7">This secure link expires in <strong>15 minutes</strong> and can only be used once. If you did not request this email, you can safely ignore it.</p>
        </td></tr>
        <tr><td style="padding:22px 34px;background:#f7faf8;border-top:1px solid #e9efec">
          <p style="margin:0 0 7px;color:#385047;font-size:12px;line-height:1.6;font-weight:700">Procurement, brought into focus.</p>
          <p style="margin:0;color:#89968f;font-size:11px;line-height:1.7">This is an automated message from ProcureAI. Please do not reply directly to this email.</p>
        </td></tr>
      </table>
      <p style="margin:18px 0 0;color:#9aa59f;font-size:10px;line-height:1.6;text-align:center">© {datetime.utcnow().year} ProcureAI</p>
    </td></tr>
  </table>
</body></html>"""
    message = EmailMessage()
    message["Subject"] = subject
    message["To"] = email
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    _deliver_supplier_email(message, email, text_body, html_body)


def _send_account_activation_welcome_email(email: str, full_name: str, company_name: str, request: Request) -> None:
    """Send the post-activation welcome email only after an active workspace is committed."""
    base = (os.getenv("PROCUREAI_PUBLIC_URL") or os.getenv("APP_BASE_URL") or str(request.base_url)).split(",")[0].strip().rstrip("/")
    first_name = (full_name.strip().split()[0] if full_name.strip() else "there")
    support_email = os.getenv("PROCUREAI_SUPPORT_EMAIL", "").strip() or "Support email to be provided"
    support_phone = os.getenv("PROCUREAI_SUPPORT_PHONE", "").strip() or "Support phone to be provided"
    login_url = base + "/?signin=1"
    safe_first = html.escape(first_name)
    safe_company = html.escape(company_name or "your organisation")
    safe_email = html.escape(support_email)
    safe_phone = html.escape(support_phone)
    safe_login = html.escape(login_url, quote=True)
    subject = "Welcome to ProcureAI — Your account is active"
    text_body = f"""Hello {first_name},

Your ProcureAI account has been successfully activated. Welcome to your ProcureAI Procurement Account for {company_name or 'your organisation'}.

ProcureAI helps procurement teams organise requirements, manage supplier engagement, compare quotations and keep purchasing activity moving with clearer visibility.

Here are three useful next steps:
1. Sign in and complete your organisation and user profile.
2. Add your procurement requirements and preferences.
3. Explore supplier records and invite relevant team members to collaborate.

Get started: {login_url}

Need help? Email: {support_email} | Phone: {support_phone}

Welcome aboard,
The ProcureAI Team"""
    html_body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"></head>
<body style="margin:0;padding:32px 14px;background:#f3f6f5;font-family:Arial,Helvetica,sans-serif;color:#182b27;-webkit-text-size-adjust:100%">
  <div style="display:none;max-height:0;overflow:hidden;opacity:0">Your ProcureAI account is active. Welcome aboard.</div>
  <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="border-collapse:collapse"><tr><td align="center">
    <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="max-width:580px;border-collapse:separate;border-spacing:0;background:#fff;border:1px solid #e3ebe7;border-radius:18px;overflow:hidden">
      <tr><td align="center" style="padding:16px 28px 14px;background:#ffffff;border-bottom:3px solid #22a879"><img src="{html.escape(base + '/static/procureai-logo-light.png', quote=True)}" width="132" alt="ProcureAI" style="display:block;width:132px;max-width:55%;height:auto;margin:0 auto;border:0"></td></tr>
      <tr><td style="padding:34px 32px 12px">
        <p style="margin:0 0 12px;font-size:11px;letter-spacing:1.7px;font-weight:700;color:#16845f">ACCOUNT ACTIVATED</p>
        <h1 style="margin:0 0 14px;color:#142b25;font-size:28px;line-height:1.2">Welcome to ProcureAI, {safe_first}.</h1>
        <p style="margin:0;color:#53645e;font-size:15px;line-height:1.8">Your account has been successfully activated. Welcome to your ProcureAI Procurement Account for <strong>{safe_company}</strong>.</p>
        <p style="margin:18px 0 8px;color:#53645e;font-size:14px;line-height:1.8">ProcureAI helps procurement teams organise requirements, manage supplier engagement, compare quotations and keep purchasing activity moving with clearer visibility.</p>
        <p style="margin:22px 0 8px;color:#183c30;font-size:14px;font-weight:700">A few good first steps</p>
        <ol style="margin:0;padding-left:22px;color:#53645e;font-size:14px;line-height:1.9"><li>Sign in and complete your organisation and user profile.</li><li>Add your procurement requirements and preferences.</li><li>Explore supplier records and invite relevant team members to collaborate.</li></ol>
        <p style="margin:26px 0 24px"><a href="{safe_login}" style="display:inline-block;background:#22a879;color:#071b16;text-decoration:none;padding:15px 26px;border-radius:9px;font-weight:700;font-size:14px;line-height:1.2;box-shadow:0 5px 14px rgba(34,168,121,.22)">Get started with ProcureAI</a></p>
        <p style="margin:0 0 8px;color:#53645e;font-size:13px;line-height:1.8">Need a hand? Reach our support team at <a href="mailto:{safe_email}" style="color:#16845f">{safe_email}</a> or {safe_phone}.</p>
      </td></tr>
      <tr><td style="padding:22px 32px;background:#f7faf8;border-top:1px solid #e9efec"><p style="margin:0 0 7px;color:#385047;font-size:12px;font-weight:700">Procurement, brought into focus.</p><p style="margin:0;color:#89968f;font-size:11px;line-height:1.7">Welcome aboard,<br><strong>The ProcureAI Team</strong></p></td></tr>
    </table><p style="margin:18px 0 0;color:#9aa59f;font-size:10px">© {datetime.utcnow().year} ProcureAI</p>
  </td></tr></table>
</body></html>"""
    message = EmailMessage()
    message["Subject"] = subject
    message["To"] = email
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    _deliver_supplier_email(message, email, text_body, html_body)

@app.post("/api/auth/magic/request")
def request_workspace_magic_link(payload: MagicLinkRequestPayload, request: Request):
    email = payload.email.strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    client_ip = request.client.host if request.client else "unknown"
    ip_hash = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()
    now_epoch = int(time.time())
    token_digests = []
    workspace_options = []
    raw_token = None
    with connect_master() as db:
        attempt = db.execute("SELECT attempts,window_started FROM procureai_magic_attempts WHERE ip_hash=?", (ip_hash,)).fetchone()
        if attempt and now_epoch - attempt["window_started"] < 900 and attempt["attempts"] >= 5:
            raise HTTPException(status_code=429, detail="Too many email-link requests. Wait 15 minutes and try again.")
        if not attempt or now_epoch - attempt["window_started"] >= 900:
            db.execute("INSERT INTO procureai_magic_attempts(ip_hash,attempts,window_started) VALUES(?,0,?) ON CONFLICT(ip_hash) DO UPDATE SET attempts=0,window_started=excluded.window_started", (ip_hash, now_epoch))
        db.execute("UPDATE procureai_magic_attempts SET attempts=attempts+1 WHERE ip_hash=?", (ip_hash,))
        if payload.action == "register":
            if len(payload.company_name.strip()) < 2:
                raise HTTPException(status_code=422, detail="Enter your company or organisation name.")
            pending = {
                "full_name": payload.full_name.strip(), "company_name": payload.company_name.strip(),
                "registration_number": payload.registration_number.strip(),
                "industry": payload.industry.strip(), "currency": payload.currency,
            }
            raw_token = secrets.token_urlsafe(40)
            digest = _token_hash(raw_token)
            token_digests.append(digest)
            db.execute("""INSERT INTO procureai_magic_links(token_hash,email,purpose,payload_json,expires_at,created_at)
                VALUES(?,?,?,?,?,?)""",
                (digest,email,"register",json.dumps(pending),now_epoch+900,_now()))
            workspace_options = [{"company_name":pending["company_name"],"token":raw_token}]
        else:
            memberships = db.execute("""SELECT u.tenant_id,t.company_name FROM procureai_workspace_users u
                JOIN procureai_tenants t ON t.tenant_id=u.tenant_id
                WHERE u.email=? AND t.status='active' ORDER BY t.created_at DESC""", (email,)).fetchall()
            if not memberships:
                # Do not reveal whether an email address has a ProcureAI account.
                return {"success": True, "message": "If this email has a ProcureAI workspace, a secure sign-in link will arrive shortly."}
            for membership in memberships:
                token = secrets.token_urlsafe(40)
                digest = _token_hash(token)
                token_digests.append(digest)
                db.execute("""INSERT INTO procureai_magic_links(token_hash,email,purpose,payload_json,expires_at,created_at)
                    VALUES(?,?,?,?,?,?)""",
                    (digest,email,"signin",json.dumps({"tenant_id":membership["tenant_id"]}),now_epoch+900,_now()))
                workspace_options.append({"company_name":membership["company_name"],"token":token})
    try:
        _send_workspace_magic_link(email, raw_token, request, payload.action, workspace_options)
    except HTTPException:
        with connect_master() as db:
            db.executemany("DELETE FROM procureai_magic_links WHERE token_hash=? AND consumed_at IS NULL",
                [(digest,) for digest in token_digests])
        raise
    return {"success": True, "message": "A one-time sign-in link has been sent. Check your inbox."}

@app.post("/api/auth/magic/verify")
def verify_workspace_magic_link(payload: MagicLinkVerifyPayload, request: Request, response: Response):
    digest = _token_hash(payload.token)
    now_epoch = int(time.time())
    with connect_master() as db:
        magic = db.execute("SELECT * FROM procureai_magic_links WHERE token_hash=?", (digest,)).fetchone()
    if not magic or magic["consumed_at"] is not None or int(magic["expires_at"]) <= now_epoch:
        raise HTTPException(status_code=410, detail="This sign-in link is invalid, expired or already used. Request a new link.")
    email = magic["email"]
    purpose = magic["purpose"]
    pending = json.loads(magic["payload_json"] or "{}")
    if purpose == "register":
        tenant_id = "org_" + uuid.uuid4().hex
        database_path = (_workspace_directory() / (tenant_id + ".sqlite3")).resolve()
        profile = {
            "company_name": pending["company_name"],
            "registration_number": pending.get("registration_number", ""),
            "industry": pending.get("industry", ""),
            "currency": pending.get("currency", "NGN"),
        }
        _initialize_workspace_database(database_path, profile)
    else:
        tenant_id = pending.get("tenant_id", "")
        profile = None
    session_token = secrets.token_urlsafe(48)
    csrf = secrets.token_urlsafe(32)
    expires = now_epoch + SESSION_TTL_SECONDS
    try:
        with connect_master() as db:
            current = db.execute("SELECT consumed_at,expires_at FROM procureai_magic_links WHERE token_hash=?", (digest,)).fetchone()
            if not current or current["consumed_at"] is not None or int(current["expires_at"]) <= now_epoch:
                raise HTTPException(status_code=410, detail="This sign-in link has already been used or expired.")
            if purpose == "register":
                db.execute("INSERT INTO procureai_tenants(tenant_id,company_name,database_path,status,created_at) VALUES(?,?,?,'active',?)",
                    (tenant_id,profile["company_name"],str(database_path),_now()))
                # Create the 14-day trial in the same master-DB transaction as the
                # tenant and first admin user. Registration cannot commit partially.
                create_trial_in_transaction(db, tenant_id, profile.get("currency", "NGN"))
                db.execute("INSERT INTO procureai_workspace_users(tenant_id,email,full_name,role,created_at) VALUES(?,?,?,'admin',?)",
                    (tenant_id,email,pending.get("full_name",""),_now()))
            user = db.execute("""SELECT u.tenant_id,t.company_name FROM procureai_workspace_users u
                JOIN procureai_tenants t ON t.tenant_id=u.tenant_id
                WHERE u.email=? AND u.tenant_id=? AND t.status='active'""", (email,tenant_id)).fetchone()
            if not user:
                raise HTTPException(status_code=401, detail="Workspace access could not be verified. Request a new sign-in link.")
            consumed = db.execute("UPDATE procureai_magic_links SET consumed_at=? WHERE token_hash=? AND consumed_at IS NULL",
                (_now(),digest))
            if consumed.rowcount != 1:
                raise HTTPException(status_code=410, detail="This sign-in link has already been used.")
            db.execute("INSERT INTO auth_sessions(token_hash,username,csrf_hash,expires_at,created_at,tenant_id) VALUES(?,?,?,?,?,?)",
                (_token_hash(session_token),email,hashlib.sha256(csrf.encode()).hexdigest(),expires,_now(),tenant_id))
    except Exception:
        if purpose == "register" and database_path.exists():
            database_path.unlink(missing_ok=True)
        raise
    response.set_cookie(SESSION_COOKIE,session_token,max_age=SESSION_TTL_SECONDS,httponly=True,
        secure=COOKIE_SECURE,samesite="lax",path="/")
    response.set_cookie(CSRF_COOKIE,csrf,max_age=SESSION_TTL_SECONDS,httponly=False,
        secure=COOKIE_SECURE,samesite="lax",path="/")
    if purpose == "register" and user["tenant_id"] == tenant_id:
        # The tenant/user transaction has committed and the joined tenant status was
        # verified as active above. Email failure must not undo successful activation.
        try:
            _send_account_activation_welcome_email(email, pending.get("full_name", ""), user["company_name"], request)
        except Exception as exc:
            print("ProcureAI activation welcome email delivery failed:", type(exc).__name__)
    return {"success":True,"username":email,"tenant_id":tenant_id,"company_name":user["company_name"],"expires_in":SESSION_TTL_SECONDS}


@app.post("/api/auth/login")
async def login(request: Request, response: Response):
    # Accept both the normal JSON/AJAX request and a safe POST form fallback.
    # Never allow browser-native form submission to put credentials in the URL.
    content_type = request.headers.get("content-type", "").lower()
    is_form_submission = "application/json" not in content_type
    try:
        if not is_form_submission:
            submitted = await request.json()
        else:
            raw_form = (await request.body()).decode("utf-8", errors="replace")
            submitted = {key: values[-1] for key, values in urllib.parse.parse_qs(raw_form, keep_blank_values=True).items()}
        payload = LoginPayload(**submitted)
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Enter your username and password, then try again.")
    configured_username = os.getenv("PROCUREAI_ADMIN_USERNAME", "").strip()
    if not configured_username or not os.getenv("PROCUREAI_ADMIN_PASSWORD_HASH"):
        raise HTTPException(status_code=503, detail="Administrator login is not configured")
    client_ip = request.client.host if request.client else "unknown"
    ip_hash = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()
    now_epoch = int(time.time())
    with connect_master() as db:
        attempt = db.execute("SELECT attempts,window_started FROM auth_login_attempts WHERE ip_hash=?", (ip_hash,)).fetchone()
        if attempt and now_epoch - attempt["window_started"] < 900 and attempt["attempts"] >= 5:
            raise HTTPException(status_code=429, detail="Too many sign-in attempts. Wait 15 minutes and try again.")
        if not attempt or now_epoch - attempt["window_started"] >= 900:
            db.execute("INSERT INTO auth_login_attempts(ip_hash,attempts,window_started) VALUES(?,0,?) ON CONFLICT(ip_hash) DO UPDATE SET attempts=0,window_started=excluded.window_started", (ip_hash, now_epoch))
    if not hmac.compare_digest(payload.username, configured_username) or not _password_matches(payload.password):
        with connect_master() as db:
            db.execute("INSERT INTO auth_login_attempts(ip_hash,attempts,window_started) VALUES(?,1,?) ON CONFLICT(ip_hash) DO UPDATE SET attempts=attempts+1", (ip_hash, now_epoch))
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    with connect_master() as db:
        db.execute("DELETE FROM auth_login_attempts WHERE ip_hash=?", (ip_hash,))
    token = secrets.token_urlsafe(48)
    csrf = secrets.token_urlsafe(32)
    expires = int(time.time()) + SESSION_TTL_SECONDS
    with connect_master() as db:
        db.execute("INSERT INTO auth_sessions(token_hash,username,csrf_hash,expires_at,created_at,tenant_id) VALUES(?,?,?,?,?,'default')",
                   (_token_hash(token), configured_username, hashlib.sha256(csrf.encode()).hexdigest(), expires, _now()))
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL_SECONDS, httponly=True,
                        secure=COOKIE_SECURE, samesite="lax", path="/")
    response.set_cookie(CSRF_COOKIE, csrf, max_age=SESSION_TTL_SECONDS, httponly=False,
                        secure=COOKIE_SECURE, samesite="lax", path="/")
    if is_form_submission:
        response.status_code = 303
        response.headers["Location"] = "/"
        return response
    return {"success": True, "username": configured_username, "expires_in": SESSION_TTL_SECONDS}

@app.get("/api/auth/me")
def auth_me(request: Request):
    registration_number = ""
    try:
        with connect() as db:
            profile = db.execute("SELECT registration_number FROM company_profile WHERE id=1").fetchone()
            if profile:
                registration_number = profile["registration_number"] or ""
    except Exception:
        # Workspace identity must not prevent an otherwise valid sign-in.
        registration_number = ""
    return {
        "authenticated": True,
        "username": getattr(request.state, "auth_user", ""),
        "tenant_id": getattr(request.state, "auth_tenant_id", "default"),
        "company_name": getattr(request.state, "auth_company_name", ""),
        "registration_number": registration_number,
    }

@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE, "")
    if token:
        with connect_master() as db:
            db.execute("DELETE FROM auth_sessions WHERE token_hash=?", (_token_hash(token),))
    response.delete_cookie(SESSION_COOKIE, path="/", secure=COOKIE_SECURE, httponly=True, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=COOKIE_SECURE, httponly=False, samesite="lax")
    return {"success": True}

@app.get("/health")
def health():
    return {"status": "ok", "service": "ProcureAI Unified API"}


@app.post("/api/v1/workflows/upload-boq", response_model=BOQExtractionResponse, dependencies=[Depends(verify_api_key)])
async def upload_boq(project_id: str = Form(...), file: UploadFile = File(...)):
    if not project_id.strip():
        raise HTTPException(status_code=422, detail="project_id is required")
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="BOQ file exceeds the 15 MB limit")
    filename = (file.filename or "").lower()
    if filename.endswith(".pdf") or file.content_type == "application/pdf":
        text = _extract_pdf_text(raw)
    elif filename.endswith((".txt", ".csv")) or file.content_type in ("text/plain", "text/csv"):
        text = raw.decode("utf-8-sig", errors="replace")
    else:
        raise HTTPException(status_code=415, detail="Upload a text-based PDF, TXT or CSV BOQ file")
    extracted = _parse_boq(text)
    now = _now()
    with connect() as db:
        db.execute("""INSERT INTO workflow_projects(project_id,summary,status,source_filename,created_at,updated_at)
            VALUES(?,?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET
            summary=excluded.summary,status='boq_extracted',source_filename=excluded.source_filename,updated_at=excluded.updated_at""",
            (project_id, extracted["project_summary"], "boq_extracted", file.filename, now, now))
        db.execute("""INSERT OR IGNORE INTO projects
            (project_id,title,executive_summary,status,created_at,updated_at)
            VALUES(?,?,?,'active',?,?)""",
            (project_id, project_id, extracted["project_summary"], now, now))
        db.execute("DELETE FROM workflow_boq_items WHERE project_id=?", (project_id,))
        for item in extracted["items"]:
            db.execute("""INSERT INTO workflow_boq_items(project_id,item_code,item_name,specification,quantity,unit,category,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (project_id, item.get("item_code",""), item["item_name"], item.get("specification",""),
                 item["quantity"], item.get("unit",""), item.get("category","General"), now))
        if db.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone():
            _complete_project_milestone(db, project_id, "boq_extraction", "BOQ extraction workflow")
            _recalculate_project(db, project_id)
    return {"success": True, "project_id": project_id, "project_summary": extracted["project_summary"], "items": extracted["items"]}


@app.get("/api/v1/workflows/projects/{project_id}/boq", dependencies=[Depends(verify_api_key)])
def get_project_boq(project_id: str):
    with connect() as db:
        project = db.execute("SELECT * FROM workflow_projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        items = db.execute("SELECT item_code,item_name,specification,quantity,unit,category,source_page FROM workflow_boq_items WHERE project_id=? ORDER BY id", (project_id,)).fetchall()
    return {"project": dict(project), "items": [dict(row) for row in items]}


@app.post("/api/v1/suppliers", dependencies=[Depends(verify_api_key)])
def add_supplier(payload: SupplierCreate):
    now = _now()
    sid = payload.supplier_id or "sup_" + uuid.uuid4().hex[:12]
    with connect() as db:
        db.execute("""INSERT INTO workflow_suppliers
            (supplier_id,name,email,phone,website,address,categories_json,verification_status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,'unverified',?,?)""",
            (sid,payload.name,payload.email,payload.phone,payload.website,payload.address,json.dumps(payload.categories),now,now))
    return {"success": True, "supplier_id": sid, "verification_status": "unverified"}


@app.post("/api/v1/suppliers/{supplier_id}/verification", dependencies=[Depends(verify_api_key)])
def set_supplier_verification(supplier_id: str, payload: SupplierVerificationPayload):
    with connect() as db:
        cur = db.execute("""UPDATE workflow_suppliers SET verification_status=?,verification_notes=?,updated_at=?
            WHERE supplier_id=?""", (payload.status,payload.notes,_now(),supplier_id))
        if cur.rowcount != 1:
            raise HTTPException(status_code=404, detail="Supplier not found")
        row = db.execute("SELECT supplier_id,name,verification_status,verification_notes FROM workflow_suppliers WHERE supplier_id=?", (supplier_id,)).fetchone()
    return {"success":True,"supplier":dict(row)}


@app.get("/api/v1/suppliers", dependencies=[Depends(verify_api_key)])
def list_suppliers():
    with connect() as db:
        records = db.execute("SELECT * FROM workflow_suppliers ORDER BY name").fetchall()
    return {"suppliers": [{**dict(row), "categories": json.loads(row["categories_json"])} for row in records]}


@app.post("/api/v1/workflows/request-suppliers", dependencies=[Depends(verify_api_key)])
def request_suppliers(payload: SupplierRequest):
    with connect() as db:
        project = db.execute("SELECT project_id FROM workflow_projects WHERE project_id=?", (payload.project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        rows = db.execute("SELECT * FROM workflow_suppliers WHERE verification_status='verified' ORDER BY name").fetchall()
    wanted = {c.strip().casefold() for c in payload.categories}
    shortlist = []
    for row in rows:
        categories = json.loads(row["categories_json"])
        if not wanted or any(c.casefold() in wanted for c in categories):
            shortlist.append({"supplier_id": row["supplier_id"], "name": row["name"], "email": row["email"], "categories": categories, "verification_status": row["verification_status"]})
    if payload.dispatch_rfq:
        raise HTTPException(status_code=409, detail="RFQ dispatch is not enabled. Connect and configure an approved email provider before sending supplier messages.")
    return {"success": True, "project_id": payload.project_id, "shortlisted_suppliers": shortlist, "rfq_dispatch": [], "note": "Only manually verified supplier records are included."}


@app.post("/api/v1/workflows/upload-quotation", dependencies=[Depends(verify_api_key)])
def upload_quotation(payload: QuotationSubmission):
    total = round(sum(item.total_price for item in payload.line_items), 2)
    qid, now = "qt_" + uuid.uuid4().hex[:12], _now()
    with connect() as db:
        if not db.execute("SELECT 1 FROM workflow_projects WHERE project_id=?", (payload.project_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Project not found")
        supplier = db.execute("SELECT verification_status FROM workflow_suppliers WHERE supplier_id=?", (payload.supplier_id,)).fetchone()
        if not supplier or supplier["verification_status"] != "verified":
            raise HTTPException(status_code=409, detail="Quotation supplier must exist and be verified")
        db.execute("""INSERT INTO workflow_quotations
            (quotation_id,project_id,supplier_id,currency,delivery_days,line_items_json,total_amount,status,created_at)
            VALUES(?,?,?,?,?,?,?,'submitted',?)""",
            (qid,payload.project_id,payload.supplier_id,payload.currency,json.dumps([i.model_dump() for i in payload.line_items]),payload.delivery_days,total,now))
    return {"success": True, "quotation_id": qid, "total_amount": total, "currency": payload.currency}


@app.post("/api/v1/workflows/quotations/{quotation_id}/technical-review", dependencies=[Depends(verify_api_key)])
def review_workflow_quotation_technical_compliance(quotation_id: str, payload: WorkflowTechnicalReviewPayload):
    now = _now()
    notes = payload.notes.strip()
    if payload.status in ("compliant", "deviation", "non_compliant") and len(notes) < 10:
        raise HTTPException(status_code=422, detail="Record at least 10 characters describing specification checks, evidence or deviations.")
    with connect() as db:
        quote = db.execute("SELECT quotation_id FROM workflow_quotations WHERE quotation_id=?", (quotation_id,)).fetchone()
        if not quote:
            raise HTTPException(status_code=404, detail="Quotation not found")
        if db.execute("SELECT 1 FROM workflow_purchase_orders WHERE quotation_id=? LIMIT 1", (quotation_id,)).fetchone():
            raise HTTPException(status_code=409, detail="This quotation is locked by a purchase-order proposal.")
        db.execute("""UPDATE workflow_quotations SET technical_status=?,technical_notes=?,technical_reviewed_by=?,technical_reviewed_at=?
            WHERE quotation_id=?""",
            (payload.status, notes, "API administrator", now if payload.status != "pending" else None, quotation_id))
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            ("API administrator", "technical_review", "workflow_quotation", quotation_id,
             json.dumps({"status": payload.status, "notes": notes}), now))
    return {"success": True, "quotation_id": quotation_id, "technical_status": payload.status,
            "reviewed_by": "API administrator", "reviewed_at": now if payload.status != "pending" else None}


@app.get("/api/v1/workflows/compare-offers/{project_id}", dependencies=[Depends(verify_api_key)])
def compare_offers(project_id: str):
    with connect() as db:
        rows = db.execute("""SELECT q.*,s.name supplier_name,s.verification_status
            FROM workflow_quotations q JOIN workflow_suppliers s ON s.supplier_id=q.supplier_id
            WHERE q.project_id=? ORDER BY q.total_amount""", (project_id,)).fetchall()
    if not rows:
        raise HTTPException(status_code=404, detail="No quotations found for this project")
    offers = [dict(row) for row in rows]
    low = min(row["total_amount"] for row in offers)
    return {"success": True, "project_id": project_id, "comparison_report": [
        {"quotation_id":q["quotation_id"],"supplier_id":q["supplier_id"],"supplier_name":q["supplier_name"],
         "verification_status":q["verification_status"],"technical_status":q["technical_status"],
         "technical_notes":q["technical_notes"],"total_amount":q["total_amount"],"currency":q["currency"],
         "delivery_days":q["delivery_days"],"variance_from_lowest":round(q["total_amount"]-low,2),
         "line_items":json.loads(q["line_items_json"])} for q in offers]}


@app.post("/api/v1/workflows/recommend-supplier", dependencies=[Depends(verify_api_key)])
def recommend_supplier(payload: RecommendationRequest):
    with connect() as db:
        _require_buyer_confirmation(db, payload.project_id)
    comparison = compare_offers(payload.project_id)
    offers = comparison["comparison_report"]
    min_price = min(q["total_amount"] for q in offers)
    min_days = min(q["delivery_days"] for q in offers)
    ranked = []
    for q in offers:
        score = (min_price / q["total_amount"] * 100 if q["total_amount"] else 0) * payload.weights.get("price",0.6)
        score += (min_days / max(q["delivery_days"],1) * 100) * payload.weights.get("delivery",0.2)
        ranked.append({**q,"weighted_score":round(score,2)})
    ranked.sort(key=lambda x:x["weighted_score"], reverse=True)
    eligible = [item for item in ranked
                if item.get("verification_status") == "verified" and item.get("technical_status") == "compliant"]
    with connect() as db:
        if eligible and db.execute("SELECT 1 FROM projects WHERE project_id=?", (payload.project_id,)).fetchone():
            _complete_project_milestone(db, payload.project_id, "bid_evaluation", "Completed supplier comparison")
            _recalculate_project(db, payload.project_id)
    return {"success":True,"recommended":eligible[0] if eligible else None,"ranking":ranked,
            "recommendation_note":"Only quotations with verified suppliers and recorded technical compliance are eligible for recommendation. If none qualify, resolve the listed checks before award.",
            "disclaimer":"Decision support only. Verify quote validity, scope, tax, freight and supplier capacity. A human approval is required before award."}


@app.post("/api/v1/workflows/approve-award/{quotation_id}", dependencies=[Depends(verify_api_key)])
def create_award_proposal(quotation_id: str, requested_by: str = Form(...)):
    now, po = _now(), "PO-" + datetime.utcnow().strftime("%Y") + "-" + uuid.uuid4().hex[:8].upper()
    with connect() as db:
        # The unique quotation_id index is the final safeguard, while the write
        # lock makes the duplicate check and proposal insert one atomic operation.
        db.execute("BEGIN IMMEDIATE")
        quote = db.execute("SELECT * FROM workflow_quotations WHERE quotation_id=?", (quotation_id,)).fetchone()
        if not quote:
            raise HTTPException(status_code=404, detail="Quotation not found")
        existing = db.execute(
            "SELECT po_number,status FROM workflow_purchase_orders WHERE quotation_id=?",
            (quotation_id,),
        ).fetchone()
        if existing:
            raise HTTPException(
                status_code=409,
                detail=f"Purchase-order proposal {existing['po_number']} already exists for this quotation.",
            )
        _require_buyer_confirmation(db, quote["project_id"])
        _require_verified_workflow_supplier(db, quote["supplier_id"])
        if quote["technical_status"] != "compliant":
            raise HTTPException(status_code=409, detail="Technical compliance must be reviewed and marked compliant before creating a purchase-order proposal.")
        try:
            db.execute("""INSERT INTO workflow_purchase_orders
                (po_number,project_id,quotation_id,supplier_id,total_amount,currency,status,requested_by,created_at)
                VALUES(?,?,?,?,?,?,'pending_approval',?,?)""",
                (po,quote["project_id"],quotation_id,quote["supplier_id"],quote["total_amount"],quote["currency"],requested_by,now))
        except sqlite3.IntegrityError:
            existing = db.execute(
                "SELECT po_number FROM workflow_purchase_orders WHERE quotation_id=?",
                (quotation_id,),
            ).fetchone()
            if existing:
                raise HTTPException(
                    status_code=409,
                    detail=f"Purchase-order proposal {existing['po_number']} already exists for this quotation.",
                )
            raise HTTPException(status_code=409, detail="Purchase-order number conflict. Retry the proposal.")
    return {"success":True,"purchase_order":{"po_number":po,"status":"pending_approval","total_amount":quote["total_amount"],"currency":quote["currency"]}}


@app.post("/api/v1/workflows/purchase-orders/{po_number}/decision", dependencies=[Depends(verify_api_key)])
def decide_award(po_number: str, payload: AwardApprovalRequest):
    now = _now()
    status = "approved" if payload.action == "approve" else "rejected"
    with connect() as db:
        pending = db.execute("""SELECT po.*,q.technical_status FROM workflow_purchase_orders po
            JOIN workflow_quotations q ON q.quotation_id=po.quotation_id
            WHERE po.po_number=? AND po.status='pending_approval'""", (po_number,)).fetchone()
        if not pending:
            raise HTTPException(status_code=409, detail="Purchase order is not awaiting approval")
        if status == "approved":
            _require_buyer_confirmation(db, pending["project_id"])
            if pending["technical_status"] != "compliant":
                raise HTTPException(status_code=409, detail="Technical compliance must remain approved at the point of purchase-order approval.")
            project = db.execute("SELECT status FROM projects WHERE project_id=?", (pending["project_id"],)).fetchone()
            if project and project["status"] in ("completed", "terminated", "cancelled"):
                raise HTTPException(status_code=409, detail="This project is closed or archived. Purchase-order approval is blocked.")
            supplier = db.execute("SELECT verification_status FROM workflow_suppliers WHERE supplier_id=?", (pending["supplier_id"],)).fetchone()
            if not supplier or supplier["verification_status"] != "verified":
                raise HTTPException(status_code=409, detail="Supplier must remain verified at the point of purchase-order approval.")
        cur = db.execute("""UPDATE workflow_purchase_orders SET status=?,decided_by=?,decision_note=?,decided_at=?
            WHERE po_number=? AND status='pending_approval'""",
            (status,payload.decided_by,payload.note,now,po_number))
        if cur.rowcount != 1:
            raise HTTPException(status_code=409, detail="Purchase order is no longer awaiting approval")
        row = db.execute("SELECT * FROM workflow_purchase_orders WHERE po_number=?", (po_number,)).fetchone()
        if status == "approved":
            _complete_project_milestone(db, row["project_id"], "po_award", "Human-approved purchase order")
            _recalculate_project(db, row["project_id"])
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (payload.decided_by, "approve" if status == "approved" else "reject", "workflow_purchase_order", po_number, json.dumps({"status":status,"note":payload.note,"supplier_id":pending["supplier_id"],"project_id":pending["project_id"]}), now))
    return {"success":True,"purchase_order":dict(row)}


# Agentic intake is mounted on the same database path as the dashboard and BOQ workflow.
intake_store = SQLiteRequestStore()
intake_agent = IntakeAgent(intake_store)


class IntakePayload(BaseModel):
    description: str = Field(min_length=1, max_length=10000)


@app.post("/api/intake")
def create_intake(payload: IntakePayload):
    try:
        result = intake_agent.process(payload.description)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    request = result.request
    return {"request_id":result.request_id,"status":result.status,
            "request":{"description":request.description,"item":request.item,
            "quantity":str(request.quantity) if request.quantity is not None else None,
            "unit":request.unit,"budget":str(request.budget) if request.budget is not None else None,
            "currency":request.currency,"delivery_location":request.delivery_location,
            "required_within_days":request.required_within_days,"category":request.category},
            "missing_fields":result.missing_fields,"next_actions":result.next_actions,
            "sourcing_ready":result.sourcing_ready}


@app.get("/api/agentic/requests")
def list_intake_requests():
    return {"requests":intake_store.list()}


class DashboardSupplierPayload(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    city: str = Field(min_length=2, max_length=120)
    contact: str = Field(default="", max_length=500)
    email: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=80)
    website: str = Field(default="", max_length=240)
    address: str = Field(default="", max_length=300)
    services: str = Field(default="", max_length=1200)
    rating: float = Field(default=0, ge=0, le=5)
    on_time: float = Field(default=0, ge=0, le=100)
    status: str = Field(default="Pending verification", max_length=60)


class CompanyProfilePayload(BaseModel):
    company_name: str = Field(min_length=2, max_length=200)
    registration_number: str = Field(default="", max_length=80)
    industry: str = Field(default="", max_length=160)
    services: List[str] = Field(default_factory=list)
    service_modes: List[str] = Field(default_factory=list)
    client_segments: List[str] = Field(default_factory=list)
    currency: str = Field(default="NGN", min_length=3, max_length=3)


class DashboardRequestPayload(BaseModel):
    material: str
    category: str
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=40)
    site: str
    required_by: str
    priority: str = "Normal"
    project_id: str = Field(min_length=1, max_length=80)
    additional_information: str = Field(default="", max_length=8000)


class DashboardQuotePayload(BaseModel):
    supplier_id: int
    request_id: int
    unit_price: float = Field(gt=0)
    freight: float = Field(ge=0)
    tax_rate: float = Field(ge=0, le=100)
    lead_days: int = Field(ge=0)
    payment_days: int = Field(ge=0)
    note: str = ""


class QuoteParsePayload(BaseModel):
    message: str = Field(min_length=3, max_length=12000)


class PurchaseRequestParsePayload(BaseModel):
    message: str = Field(min_length=3, max_length=12000)


def _extract_quote_line_items(message: str) -> list[dict]:
    """Extract independently priced material lines without creating quotations."""
    items = []
    unit_pattern = r"(kgs?|kilograms?|grams?|g|tonnes?|tons?|mt|litres?|liters?|l|metres?|meters?|m|pieces?|pcs|units?|bags?|boxes?|cartons?|packs?|sets?|rolls?|sheets?|pairs?|drums?|pallets?)"
    quantity_re = re.compile(r"\b(\d[\d,]*(?:\.\d+)?)\s*" + unit_pattern + r"\b", re.I)
    price_re = re.compile(
        r"(?:at|@|for|unit\s+price(?:\s+is)?)\s*(?:₦\s*|NGN\s*|N\s*)?([\d,]+(?:\.\d{1,2})?)\s*(?:naira\s*)?(?:per|/)\s*" + unit_pattern + r"\b",
        re.I,
    )
    compact_price_re = re.compile(
        r"(?:₦\s*|NGN\s*|N\s*)?([\d,]+(?:\.\d{1,2})?)\s*/\s*" + unit_pattern + r"\b",
        re.I,
    )
    for raw_line in message.splitlines():
        line = " ".join(raw_line.replace("\u00a0", " ").split())
        quantity = quantity_re.search(line)
        if not quantity:
            continue
        price = price_re.search(line) or compact_price_re.search(line)
        if not price:
            continue
        description = line[:quantity.start()] + " " + line[quantity.end():price.start()] + " " + line[price.end():]
        description = re.sub(r"^\s*(?:[-*•]+\s*)?(?:i can do|i can|we can|we offer|we have|we supply|can supply|supply|quote for|quotation for)\s+", "", description, flags=re.I)
        description = re.split(r"\b(?:delivery|lead\s*time|transport|freight|vat|tax|payment|validity|available)\b", description, maxsplit=1, flags=re.I)[0]
        description = re.sub(r"^\s*(?:of|for|:|-)+\s*|\s*(?:of|for|at|:|-)+\s*$", "", description).strip(" .,:;-–—")
        items.append({
            "description": description or f"Line item {len(items) + 1}",
            "quantity": float(quantity.group(1).replace(",", "")),
            "unit": quantity.group(2).lower(),
            "unit_price": float(price.group(1).replace(",", "")),
            "price_unit": price.group(2).lower(),
            "source_line": line,
        })
    return items[:50]


def _parse_supplier_quote_message(message: str) -> dict:
    """Conservative, rule-based extraction. Never invent values."""
    text = " ".join(message.replace("\u00a0", " ").split())
    result = {"quantity": None, "unit": None, "unit_price": None, "freight": None,
              "tax_rate": None, "lead_days": None, "payment_days": None,
              "payment_terms": None, "matched": [], "line_items": _extract_quote_line_items(message)}
    unit_pattern = r"(kgs?|kilograms?|grams?|g|tonnes?|tons?|mt|litres?|liters?|l|metres?|meters?|m|pieces?|pcs|units?|bags?|boxes?|cartons?|packs?|sets?)"
    quantity_match = re.search(r"\b(\d[\d,]*(?:\.\d+)?)\s*" + unit_pattern + r"\b", text, re.I)
    if quantity_match:
        result["quantity"] = float(quantity_match.group(1).replace(",", ""))
        result["unit"] = quantity_match.group(2).lower()
        result["matched"].append("quantity")

    money = r"(?:₦\s*|NGN\s*|N\s*)?([\d,]+(?:\.\d{1,2})?)"
    unit_price_patterns = [
        r"(?:at|@|for)\s*" + money + r"\s*(?:naira\s*)?(?:per|/)\s*" + unit_pattern,
        r"(?:unit\s+price|price\s+per\s+unit)\s*(?:is|of|:)?\s*" + money,
        r"(?:rate)\s*(?:is|of|:)?\s*" + money + r"\s*(?:per|/)\s*" + unit_pattern
    ]
    for pattern in unit_price_patterns:
        match = re.search(pattern, text, re.I)
        if match:
            result["unit_price"] = float(match.group(1).replace(",", ""))
            result["matched"].append("unit_price")
            break

    freight_match = re.search(r"(?:transport|freight|delivery\s+(?:fee|cost|charge))\s*(?:is|of|:)?\s*" + money, text, re.I)
    if freight_match:
        result["freight"] = float(freight_match.group(1).replace(",", ""))
        result["matched"].append("freight")
    tax_match = re.search(r"(?:VAT|tax)\s*(?:is|at|of|:)?\s*(\d+(?:\.\d+)?)\s*%", text, re.I)
    if tax_match:
        result["tax_rate"] = float(tax_match.group(1))
        result["matched"].append("tax_rate")
    lead_match = re.search(r"(?:delivery\s+in|delivery|lead\s*time|within|in)\s*(\d+)\s*(working\s+days?|days?|weeks?)\b", text, re.I)
    if lead_match:
        amount = int(lead_match.group(1))
        result["lead_days"] = amount * 7 if lead_match.group(2).lower().startswith("week") else amount
        result["matched"].append("lead_days")
    payment_match = re.search(r"(?:payment\s+terms?\s*[:=]?\s*)?(\d{1,3})\s*%\s*(?:upfront|advance|deposit)", text, re.I)
    if payment_match:
        result["payment_terms"] = payment_match.group(0)
        result["matched"].append("payment_terms")
    else:
        credit_match = re.search(r"(?:payment\s+terms?\s*[:=]?\s*)?(\d+)\s*(days?|weeks?)\s*(?:credit|to\s+pay|payment)", text, re.I)
        if credit_match:
            amount = int(credit_match.group(1))
            result["payment_days"] = amount * 7 if credit_match.group(2).lower().startswith("week") else amount
            result["matched"].append("payment_days")
    return result


class DashboardOrderPayload(BaseModel):
    request_id: int
    supplier_id: int

class AnalysisPurchaseOrderPayload(BaseModel):
    quote_id: int = Field(gt=0)



class DashboardDecisionPayload(BaseModel):
    action: str = Field(pattern="^(approve|reject)$")
    note: str = ""


class TechnicalReviewPayload(BaseModel):
    status: str = Field(pattern="^(pending|compliant|deviation|non_compliant)$")
    notes: str = Field(default="", max_length=5000)


@app.get("/api/requests")
def dashboard_requests():
    return {"requests": dashboard_module.rows("SELECT * FROM requests ORDER BY id DESC")}


@app.put("/api/requests/{request_id}")
def dashboard_update_request(request_id: int, payload: DashboardRequestPayload, request: Request):
    try:
        date.fromisoformat(payload.required_by)
    except ValueError:
        raise HTTPException(status_code=422, detail="required_by must be an ISO date")
    now = _now()
    with dashboard_module.connect() as db:
        current = db.execute("""SELECT r.*, p.project_id AS linked_project_id, p.status AS project_status
            FROM requests r JOIN project_purchase_requests ppr ON ppr.request_id=r.id
            JOIN projects p ON p.project_id=ppr.project_id WHERE r.id=?""", (request_id,)).fetchone()
        if not current:
            raise HTTPException(status_code=404, detail="Project purchase request not found")
        if current["project_status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Its purchase requests are read-only.")
        if payload.project_id != current["linked_project_id"]:
            raise HTTPException(status_code=409, detail="A purchase request cannot be moved to another project while editing.")
        before = {key: current[key] for key in ("material","category","quantity","unit","site","required_by","priority","additional_information")}
        db.execute("""UPDATE requests SET material=?,category=?,quantity=?,unit=?,site=?,required_by=?,priority=?,additional_information=? WHERE id=?""",
            (payload.material.strip(),payload.category,payload.quantity,payload.unit.strip(),payload.site.strip(),
             payload.required_by,payload.priority,payload.additional_information.strip(),request_id))
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        after = {"material":payload.material.strip(),"category":payload.category,"quantity":payload.quantity,
            "unit":payload.unit.strip(),"site":payload.site.strip(),"required_by":payload.required_by,
            "priority":payload.priority,"additional_information":payload.additional_information.strip()}
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (getattr(request.state, "auth_user", ""), "update", "purchase_request", str(request_id),
             json.dumps({"before":before,"after":after}, ensure_ascii=False), now))
        db.execute("UPDATE projects SET updated_at=? WHERE project_id=?", (now,current["linked_project_id"]))
    return {"success":True,"id":request_id,"code":current["code"],"project_id":current["linked_project_id"]}


@app.get("/api/suppliers")
def dashboard_suppliers():
    return {"suppliers": dashboard_module.rows("SELECT * FROM suppliers ORDER BY name COLLATE NOCASE")}


@app.post("/api/suppliers", status_code=201)
def dashboard_create_supplier(payload: DashboardSupplierPayload, request: Request):
    now = _now()
    with dashboard_module.connect() as db:
        cur = db.execute("""INSERT INTO suppliers
            (name,city,rating,on_time,contact,status,email,phone,website,address,services)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (payload.name.strip(), payload.city.strip(), payload.rating, payload.on_time,
             payload.contact.strip(), payload.status.strip(), payload.email.strip(),
             payload.phone.strip(), payload.website.strip(), payload.address.strip(),
             payload.services.strip()))
        supplier_id = cur.lastrowid
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (getattr(request.state, "auth_user", ""), "create", "supplier", str(supplier_id),
             json.dumps({"name": payload.name, "city": payload.city}), now))
    return {"success": True, "supplier_id": supplier_id, "status": payload.status}



@app.put("/api/suppliers/{supplier_id}")
def dashboard_update_supplier(supplier_id: int, payload: DashboardSupplierPayload, request: Request):
    now = _now()
    with dashboard_module.connect() as db:
        existing = db.execute("SELECT id FROM suppliers WHERE id=?", (supplier_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Seller not found")
        db.execute("""UPDATE suppliers SET name=?,city=?,rating=?,on_time=?,contact=?,status=?,email=?,phone=?,website=?,address=?,services=? WHERE id=?""",
            (payload.name.strip(), payload.city.strip(), payload.rating, payload.on_time,
             payload.contact.strip(), payload.status.strip(), payload.email.strip(),
             payload.phone.strip(), payload.website.strip(), payload.address.strip(),
             payload.services.strip(), supplier_id))
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (getattr(request.state, "auth_user", ""), "update", "supplier", str(supplier_id),
             json.dumps({"name": payload.name, "city": payload.city}), now))
    return {"success": True, "supplier_id": supplier_id, "status": payload.status}


@app.delete("/api/suppliers/{supplier_id}")
def dashboard_delete_supplier(supplier_id: int, request: Request):
    with dashboard_module.connect() as db:
        current = db.execute("SELECT id,name,city FROM suppliers WHERE id=?", (supplier_id,)).fetchone()
        if not current:
            raise HTTPException(status_code=404, detail="Seller not found")
        # Preserve all supplier history, including invitations that have not
        # produced a quotation yet.
        quote_count = db.execute("SELECT COUNT(*) FROM quotes WHERE supplier_id=?", (supplier_id,)).fetchone()[0]
        order_count = db.execute("SELECT COUNT(*) FROM orders WHERE supplier_id=?", (supplier_id,)).fetchone()[0]
        invite_count = 0
        invites_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='supplier_rfq_invites'"
        ).fetchone()
        if invites_table:
            invite_count = db.execute(
                "SELECT COUNT(*) FROM supplier_rfq_invites WHERE supplier_id=?", (supplier_id,)
            ).fetchone()[0]
        if quote_count or order_count or invite_count:
            raise HTTPException(
                status_code=409,
                detail=f"This seller has {quote_count} quotation(s), {order_count} purchase-order record(s), and {invite_count} RFQ invitation(s). Keep the seller record to preserve procurement history.",
            )
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (getattr(request.state, "auth_user", ""), "delete", "supplier", str(supplier_id),
             json.dumps({"name": current["name"], "city": current["city"]}), _now()))
        db.execute("DELETE FROM suppliers WHERE id=?", (supplier_id,))
    return {"success": True, "deleted_supplier": current["name"]}


@app.get("/api/quotes")
def dashboard_quotes():
    quotes = dashboard_module.rows("""SELECT q.*,s.name supplier,s.city supplier_city,
        s.contact supplier_contact,r.code request_code,r.material,r.category,
        EXISTS(SELECT 1 FROM orders o WHERE o.quote_id=q.id) AS has_purchase_order
        FROM quotes q JOIN suppliers s ON s.id=q.supplier_id
        JOIN requests r ON r.id=q.request_id ORDER BY q.id DESC""")
    return {"quotes": quotes}


@app.get("/api/orders")
def dashboard_orders():
    orders = dashboard_module.dashboard()["orders"]
    with dashboard_module.connect() as db:
        _ensure_supplier_po_overview_email_table(db)
        sent_rows = db.execute("SELECT order_id,sent_at,recipient FROM supplier_po_overview_emails").fetchall()
    sent = {int(row["order_id"]): dict(row) for row in sent_rows}
    for order in orders:
        record = sent.get(int(order["id"]))
        order["po_overview_sent"] = bool(record)
        order["po_overview_sent_at"] = record["sent_at"] if record else None
        order["po_overview_recipient"] = record["recipient"] if record else None
    return {"orders": orders}


@app.post("/api/orders/{order_id}/send-overview")
def dashboard_send_po_overview(order_id: int, request: Request):
    with dashboard_module.connect() as db:
        _ensure_supplier_po_overview_email_table(db)
        row = db.execute("""SELECT o.id,o.code,o.quantity,o.unit_price,o.freight,o.tax,o.total,
            o.status,o.required_by,o.lead_days,o.payment_days,
            s.id AS supplier_id,s.name AS supplier,s.email AS supplier_email,
            r.code AS request_code,r.material,r.category,r.unit,r.site
            FROM orders o JOIN suppliers s ON s.id=o.supplier_id
            JOIN requests r ON r.id=o.request_id WHERE o.id=?""", (order_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Purchase order not found")
        if row["status"] != "Approved":
            raise HTTPException(status_code=409, detail="Send the seller overview only after the purchase order has been approved. A pending proposal is not authority to supply.")
        existing = db.execute("SELECT recipient,sent_at FROM supplier_po_overview_emails WHERE order_id=?", (order_id,)).fetchone()
        if existing:
            return {"success": True, "already_sent": True, "recipient": existing["recipient"], "sent_at": existing["sent_at"]}
        order = dict(row)
        if order["status"] not in ("Pending approval", "Approved", "Rejected"):
            raise HTTPException(status_code=409, detail="This purchase order is not in a sendable status.")
    _send_supplier_po_overview_email(order)
    sent_at = datetime.utcnow().isoformat()
    with dashboard_module.connect() as db:
        _ensure_supplier_po_overview_email_table(db)
        try:
            db.execute("INSERT INTO supplier_po_overview_emails(order_id,supplier_id,recipient,sent_by,sent_at) VALUES(?,?,?,?,?)",
                (order_id, order["supplier_id"], order["supplier_email"].strip(), getattr(request.state, "auth_user", ""), sent_at))
        except sqlite3.IntegrityError:
            existing = db.execute("SELECT recipient,sent_at FROM supplier_po_overview_emails WHERE order_id=?", (order_id,)).fetchone()
            return {"success": True, "already_sent": True, "recipient": existing["recipient"], "sent_at": existing["sent_at"]}
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (getattr(request.state, "auth_user", ""), "send_supplier_po_overview", "purchase_order", str(order_id),
             json.dumps({"po_number": order["code"], "recipient": order["supplier_email"]}), sent_at))
    return {"success": True, "already_sent": False, "recipient": order["supplier_email"], "sent_at": sent_at}


@app.get("/api/orders/{order_id}")
def dashboard_order_detail(order_id: int):
    with dashboard_module.connect() as db:
        row = db.execute("""SELECT
            o.id, o.code, o.quantity, o.unit_price, o.freight, o.tax, o.total,
            o.status, o.required_by, o.created_at, o.decision_note,
            o.analysis_estimate, o.lead_days, o.payment_days,
            s.name AS supplier, s.email AS supplier_email, s.phone AS supplier_phone,
            s.contact AS supplier_contact, s.address AS supplier_address,
            s.city AS supplier_city,
            r.code AS request_code, r.material, r.category, r.unit,
            r.site, r.priority, r.required_by AS request_required_by,
            q.tax_rate, q.note AS quotation_note
            FROM orders o
            JOIN suppliers s ON s.id=o.supplier_id
            JOIN requests r ON r.id=o.request_id
            LEFT JOIN quotes q ON q.id=o.quote_id
            WHERE o.id=?""", (order_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    return {"order": dict(row)}


@app.get("/api/requests/{request_id}")
def dashboard_request_detail(request_id: int):
    with dashboard_module.connect() as db:
        row = db.execute("""SELECT r.*, p.project_id, p.title AS project_title
            FROM requests r
            LEFT JOIN project_purchase_requests pr ON pr.request_id=r.id
            LEFT JOIN projects p ON p.project_id=pr.project_id
            WHERE r.id=?
            ORDER BY pr.linked_at DESC LIMIT 1""", (request_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Purchase request not found")
    return {"request": dict(row)}


@app.delete("/api/requests/{request_id}")
def dashboard_delete_request(request_id: int, request: Request):
    username = getattr(request.state, "auth_user", "")
    with dashboard_module.connect() as db:
        row = db.execute("SELECT code,material FROM requests WHERE id=?", (request_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Purchase request not found")
        quote_count = db.execute("SELECT COUNT(*) FROM quotes WHERE request_id=?", (request_id,)).fetchone()[0]
        linked_project = db.execute("""SELECT p.status FROM project_purchase_requests pr
            JOIN projects p ON p.project_id=pr.project_id WHERE pr.request_id=?""",
            (request_id,)).fetchone()
        if linked_project and linked_project["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Keep its purchase requests and quotations for project history.")
        order_count = db.execute("SELECT COUNT(*) FROM orders WHERE request_id=?", (request_id,)).fetchone()[0]
        if order_count:
            raise HTTPException(
                status_code=409,
                detail="This purchase request has a purchase-order record. Keep it for approval, invoice and audit history instead of deleting it.",
            )
        db.execute("DELETE FROM orders WHERE request_id=?", (request_id,))
        db.execute("DELETE FROM project_quotations WHERE quote_id IN (SELECT id FROM quotes WHERE request_id=?)", (request_id,))
        db.execute("DELETE FROM quotes WHERE request_id=?", (request_id,))
        db.execute("DELETE FROM requests WHERE id=?", (request_id,))
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (username, "delete", "purchase_request", str(request_id),
             json.dumps({"request_code": row["code"], "material": row["material"], "deleted_quotations": quote_count, "deleted_purchase_orders": order_count}), _now()))
    return {"success": True, "deleted_request": row["code"], "deleted_quotations": quote_count, "deleted_purchase_orders": order_count}

@app.post("/api/requests", status_code=201)
def dashboard_create_request(payload: DashboardRequestPayload):
    try:
        date.fromisoformat(payload.required_by)
    except ValueError:
        raise HTTPException(status_code=422, detail="required_by must be an ISO date")
    with dashboard_module.connect() as db:
        if not payload.project_id.strip():
            raise HTTPException(status_code=422, detail="Select a project before creating a purchase request")
        selected_project = db.execute("SELECT status FROM projects WHERE project_id=?", (payload.project_id,)).fetchone()
        if not selected_project:
            raise HTTPException(status_code=404, detail="Selected project was not found")
        if selected_project["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Reopen it through an authorised process before adding requests.")
        next_id = db.execute("SELECT COALESCE(MAX(id),0)+1 FROM requests").fetchone()[0]
        code = f"PR-{next_id+141:04d}"
        created_at = _now()
        cur = db.execute("""INSERT INTO requests(code,material,category,quantity,unit,site,required_by,priority,status,created_at,additional_information)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (code,payload.material.strip(),payload.category,payload.quantity,payload.unit.strip(),payload.site.strip(),
             payload.required_by,payload.priority,"Open",created_at,payload.additional_information.strip()))
        request_id = cur.lastrowid
        db.execute("""INSERT INTO project_purchase_requests(project_id,request_id,linked_by,linked_at)
            VALUES(?,?,?,?)""",
            (payload.project_id,request_id,"Workspace user",created_at))
        db.execute("UPDATE projects SET updated_at=? WHERE project_id=?", (created_at,payload.project_id))
    try:
        rfq_result = dispatch_request_rfq(request_id, "ProcureAI")
    except Exception as exc:
        rfq_result = {"sent_count":0,"failed_count":0,"error":str(exc)[:240]}
    if int(rfq_result.get("sent_count", 0) or 0) > 0:
        with dashboard_module.connect() as db:
            _complete_project_milestone(db, payload.project_id, "rfq_dispatch", "Automatically dispatched supplier RFQ")
            _recalculate_project(db, payload.project_id)
    return {"success":True,"id":request_id,"code":code,"project_id":payload.project_id,"rfq_dispatch":rfq_result}


@app.get("/api/quotes/{quote_id}")
def dashboard_quote_detail(quote_id: int):
    with dashboard_module.connect() as db:
        _ensure_supplier_request_email_table(db)
        row = db.execute("""SELECT q.*, s.name AS supplier, s.email AS supplier_email,
            s.city AS supplier_city, s.contact AS supplier_contact, s.rating AS supplier_rating,
            r.code AS request_code, r.material, r.category, r.quantity, r.unit, r.site,
            r.required_by, r.priority, r.status AS request_status,
            EXISTS(SELECT 1 FROM supplier_request_emails e WHERE e.quote_id=q.id) AS request_email_sent,
            EXISTS(SELECT 1 FROM orders o WHERE o.quote_id=q.id) AS has_purchase_order
            FROM quotes q
            JOIN suppliers s ON s.id=q.supplier_id
            JOIN requests r ON r.id=q.request_id
            WHERE q.id=?""", (quote_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Quotation not found")
    quote = dict(row)
    quantity = Decimal(str(quote["quantity"]))
    subtotal = quantity * Decimal(str(quote["unit_price"]))
    tax = subtotal * Decimal(str(quote["tax_rate"])) / Decimal("100")
    quote["subtotal"] = float(subtotal)
    quote["tax_amount"] = float(tax)
    quote["total_landed"] = float(subtotal + tax + Decimal(str(quote["freight"])))
    return quote

@app.post("/api/quotes/{quote_id}/technical-review")
def review_quote_technical_compliance(quote_id: int, payload: TechnicalReviewPayload, request: Request):
    now = _now()
    notes = payload.notes.strip()
    if payload.status in ("compliant", "deviation", "non_compliant") and len(notes) < 10:
        raise HTTPException(status_code=422, detail="Record at least 10 characters describing the specification checks, evidence or deviations.")
    with dashboard_module.connect() as db:
        quote = db.execute("SELECT id FROM quotes WHERE id=?", (quote_id,)).fetchone()
        if not quote:
            raise HTTPException(status_code=404, detail="Quotation not found")
        if db.execute("SELECT 1 FROM orders WHERE quote_id=? LIMIT 1", (quote_id,)).fetchone():
            raise HTTPException(status_code=409, detail="This quotation is locked by a purchase-order proposal.")
        db.execute("""UPDATE quotes SET technical_status=?,technical_notes=?,technical_reviewed_by=?,technical_reviewed_at=?
            WHERE id=?""",
            (payload.status, notes, getattr(request.state, "auth_user", ""), now if payload.status != "pending" else None, quote_id))
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (getattr(request.state, "auth_user", ""), "technical_review", "quotation", str(quote_id),
             json.dumps({"status": payload.status, "notes": notes}), now))
    return {"success": True, "technical_status": payload.status,
            "reviewed_by": getattr(request.state, "auth_user", ""),
            "reviewed_at": now if payload.status != "pending" else None}


@app.post("/api/quotes/{quote_id}/send-request")
def dashboard_send_supplier_request(quote_id: int, request: Request):
    with dashboard_module.connect() as db:
        _ensure_supplier_request_email_table(db)
        quote = db.execute("""SELECT q.id AS quote_id, q.supplier_id, q.request_id, s.name AS supplier_name, s.email AS supplier_email, s.status AS supplier_status, r.code AS request_code, r.material, r.category, r.quantity, r.unit, r.site, r.required_by, r.additional_information, r.status AS request_status FROM quotes q JOIN suppliers s ON s.id=q.supplier_id JOIN requests r ON r.id=q.request_id WHERE q.id=?""", (quote_id,)).fetchone()
        if not quote: raise HTTPException(status_code=404, detail="Quotation not found")
        if (quote["supplier_status"] or "").strip().casefold() not in {"verified", "active"} or "[fictional demo]" in quote["supplier_name"].casefold():
            raise HTTPException(status_code=409, detail="Only verified or active real sellers can receive purchase requests.")
        if quote["request_status"] != "Open": raise HTTPException(status_code=409, detail="This purchase request is no longer open.")
        existing = db.execute("SELECT sent_at,recipient FROM supplier_request_emails WHERE quote_id=?", (quote_id,)).fetchone()
        if existing: return {"success": True, "already_sent": True, "sent_at": existing["sent_at"], "recipient": existing["recipient"]}
        _send_supplier_request_email(quote)
        sent_at = datetime.utcnow().isoformat(); recipient = quote["supplier_email"].strip()
        db.execute("INSERT INTO supplier_request_emails(quote_id,supplier_id,request_id,recipient,sent_by,sent_at) VALUES(?,?,?,?,?,?)", (quote_id, quote["supplier_id"], quote["request_id"], recipient, getattr(request.state, "auth_user", ""), sent_at))
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)", (getattr(request.state, "auth_user", ""), "send_supplier_request_email", "quotation", str(quote_id), json.dumps({"recipient": recipient, "request_code": quote["request_code"]}), sent_at))
        linked = db.execute("SELECT project_id FROM project_purchase_requests WHERE request_id=?", (quote["request_id"],)).fetchone()
        if linked:
            _complete_project_milestone(db, linked["project_id"], "rfq_dispatch", "Successfully sent supplier request")
            _recalculate_project(db, linked["project_id"])
    return {"success": True, "already_sent": False, "recipient": recipient, "sent_at": sent_at}

def _parse_purchase_request_message(message: str) -> dict:
    """Conservatively extract request fields from informal buyer instructions."""
    raw = message.strip()
    text = " ".join(raw.replace("\u00a0", " ").split())
    result = {"material": None, "quantity": None, "unit": None, "category": None,
              "site": None, "required_by": None, "priority": None,
              "additional_information": raw}
    unit_map = {
        "each":"ea","ea":"ea","piece":"pcs","pieces":"pcs","pcs":"pcs","unit":"unit","units":"unit","qty":"qty",
        "pair":"pair","pairs":"pair","set":"set","sets":"set","dozen":"dozen","kg":"kg","kgs":"kg",
        "kilogram":"kg","kilograms":"kg","g":"g","gram":"g","grams":"g","tonne":"tonne","tonnes":"tonnes",
        "ton":"tonne","tons":"tonnes","mm":"mm","millimetre":"mm","millimetres":"mm","cm":"cm",
        "m":"m","metre":"m","metres":"m","meter":"m","meters":"m","km":"km","litre":"litre",
        "litres":"litre","liter":"litre","liters":"litre","l":"litre","ml":"ml","pack":"pack","packs":"pack",
        "box":"box","boxes":"box","carton":"carton","cartons":"carton","roll":"roll","rolls":"roll",
        "drum":"drum","drums":"drum","pallet":"pallet","pallets":"pallet","ream":"ream","reams":"ream",
        "hour":"hour","hours":"hour","day":"day","days":"day","trip":"trip","trips":"trip","lot":"lot",
        "job":"job","jobs":"job","bag":"bag","bags":"bag"
    }
    request_core = re.split(r"\b(?:required within|delivery in|deliver within|needed within|required by|needed by)\b", text, maxsplit=1, flags=re.I)[0]
    unit_pattern = "|".join(sorted((re.escape(k) for k in unit_map), key=len, reverse=True))
    quantity_match = re.search(r"\b(\d[\d,]*(?:\.\d+)?)\s*(" + unit_pattern + r")\b", request_core, re.I)
    if quantity_match:
        result["quantity"] = float(quantity_match.group(1).replace(",", ""))
        result["unit"] = unit_map[quantity_match.group(2).lower()]
        before = request_core[:quantity_match.start()].strip(" ,:-")
        after = request_core[quantity_match.end():].strip(" ,:-")
        before = re.sub(r"^(?:(?:we|i)\s+)?(?:need|require|want|request|procure|purchase|supply|order)(?:\s+for)?\s+", "", before, flags=re.I)
        after = re.split(r"[,;\n]|\b(?:at|in|for delivery|deliver to|required by|needed by|within)\b", after, maxsplit=1, flags=re.I)[0].strip(" ,:-")
        candidate = before if before else after
        candidate = re.sub(r"^(?:of|for|a|an|the)\s+", "", candidate, flags=re.I).strip(" .,:;-")
        if candidate and len(candidate) <= 180:
            result["material"] = candidate
    else:
        count_match = re.search(r"\b(\d[\d,]*(?:\.\d+)?)\s+(?=(?:main|distribution|panel|board|cable|breaker|motor|pump|transformer|switchgear|conduit|tray|light|lamp|socket|generator|valve|pipe|equipment|installation)\b)", request_core, re.I)
        if count_match:
            result["quantity"] = float(count_match.group(1).replace(",", ""))
            result["unit"] = "ea"
            candidate = request_core[count_match.end():]
            candidate = re.split(r"[,;\n]|\b(?:at|in|for delivery|deliver to|required by|needed by|within)\b", candidate, maxsplit=1, flags=re.I)[0].strip(" ,:-")
            candidate = re.sub(r"^(?:of|for|a|an|the)\s+", "", candidate, flags=re.I).strip(" .,:;-")
            if candidate and len(candidate) <= 180:
                result["material"] = candidate
        if not result["material"]:
            material_match = re.search(r"\b(?:we need|we require|please supply|need|require|procure|purchase)\s+(?:a|an|the)?\s*([^,;\n.]{3,120})", request_core, re.I)
            if material_match:
                result["material"] = material_match.group(1).strip()
    lower = text.lower()
    category_terms = [
        ("Electrical",("electrical","distribution panel","mccb","circuit breaker","cable","switchgear","transformer")),
        ("Plumbing",("plumbing","pipe","valve","fitting","pump")),
        ("Reinforcement",("reinforcement","rebar","steel rod","tmt")),
        ("Cementitious",("cement","concrete","mortar")),
        ("Aggregate",("aggregate","granite","sharp sand","stone chippings")),
        ("Formwork",("formwork","shuttering","plywood"))
    ]
    for category, terms in category_terms:
        if any(term in lower for term in terms):
            result["category"] = category
            break
    site_match = re.search(r"\b(?:site|location|workshop)\s*(?:is|:|at)?\s+([^,;\n.]{2,100})", text, re.I)
    if site_match:
        result["site"] = re.sub(r"^at\s+", "", site_match.group(1).strip(), flags=re.I)
    date_match = re.search(r"\b(?:required by|needed by|delivery date|deliver by)\s*(?:is|:)?\s*(\d{4}-\d{2}-\d{2})\b", text, re.I)
    if date_match:
        try:
            date.fromisoformat(date_match.group(1))
            result["required_by"] = date_match.group(1)
        except ValueError:
            pass
    if re.search(r"\b(urgent|asap|immediately|emergency)\b", lower):
        result["priority"] = "Urgent"
    elif re.search(r"\b(normal priority|standard priority)\b", lower):
        result["priority"] = "Normal"
    return result


@app.post("/api/requests/parse")
def dashboard_parse_purchase_request(payload: PurchaseRequestParsePayload):
    """Extract clearly stated purchase-request details without creating a record."""
    return {"success": True, "extracted": _parse_purchase_request_message(payload.message)}


@app.post("/api/quotes/parse")
def dashboard_parse_quote(payload: QuoteParsePayload):
    """Extract clearly stated commercial values from an informal supplier message."""
    return {"success": True, "extracted": _parse_supplier_quote_message(payload.message)}


@app.post("/api/quotes", status_code=201)
def dashboard_create_quote(payload: DashboardQuotePayload):
    with dashboard_module.connect() as db:
        # Serialize the duplicate check and insert so simultaneous manual submissions
        # cannot create two quotations for the same supplier/request pair.
        db.execute("BEGIN IMMEDIATE")
        request_row = db.execute("""SELECT r.status,p.status AS project_status
            FROM requests r LEFT JOIN project_purchase_requests pr ON pr.request_id=r.id
            LEFT JOIN projects p ON p.project_id=pr.project_id WHERE r.id=?""",
            (payload.request_id,)).fetchone()
        if not request_row:
            raise HTTPException(status_code=404, detail="Purchase request not found")
        if request_row["status"] != "Open":
            raise HTTPException(status_code=409, detail="This purchase request is no longer accepting quotations.")
        if request_row["project_status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Its quotations are read-only.")
        if not db.execute("SELECT 1 FROM suppliers WHERE id=?", (payload.supplier_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Supplier not found")
        if db.execute("SELECT 1 FROM quotes WHERE request_id=? AND supplier_id=?", (payload.request_id,payload.supplier_id)).fetchone():
            raise HTTPException(status_code=409, detail="This supplier already has a quotation recorded for this purchase request. Open the existing quotation instead of entering it again.")
        cur = db.execute("""INSERT INTO quotes(supplier_id,request_id,unit_price,freight,tax_rate,lead_days,payment_days,note,created_at)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (payload.supplier_id,payload.request_id,payload.unit_price,payload.freight,payload.tax_rate,
             payload.lead_days,payload.payment_days,payload.note,datetime.utcnow().isoformat()))
    return {"success":True,"id":cur.lastrowid}



@app.put("/api/quotes/{quote_id}")
def dashboard_update_quote(quote_id: int, payload: DashboardQuotePayload, request: Request):
    now = datetime.utcnow().isoformat()
    with dashboard_module.connect() as db:
        current = db.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
        if not current: raise HTTPException(status_code=404, detail="Quotation not found")
        if payload.request_id != current["request_id"] or payload.supplier_id != current["supplier_id"]:
            raise HTTPException(status_code=409, detail="A quotation cannot be reassigned to another supplier or purchase request. Create a new quotation to preserve project and audit links.")
        if db.execute("SELECT 1 FROM orders WHERE quote_id=? LIMIT 1", (quote_id,)).fetchone():
            raise HTTPException(status_code=409, detail="This quotation already has a purchase-order proposal. It is locked to preserve approval and audit history.")
        current_project = db.execute("""SELECT p.status FROM project_purchase_requests pr
            JOIN projects p ON p.project_id=pr.project_id WHERE pr.request_id=?""",
            (current["request_id"],)).fetchone()
        if current_project and current_project["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Its quotations are read-only.")
        target_request = db.execute("""SELECT r.status,p.status AS project_status FROM requests r
            LEFT JOIN project_purchase_requests pr ON pr.request_id=r.id
            LEFT JOIN projects p ON p.project_id=pr.project_id WHERE r.id=?""",
            (payload.request_id,)).fetchone()
        if not target_request: raise HTTPException(status_code=404, detail="Purchase request not found")
        if target_request["status"] != "Open": raise HTTPException(status_code=409, detail="This purchase request is no longer accepting quotations.")
        if target_request["project_status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Its quotations are read-only.")
        if not db.execute("SELECT 1 FROM suppliers WHERE id=?", (payload.supplier_id,)).fetchone(): raise HTTPException(status_code=404, detail="Supplier not found")
        duplicate = db.execute("SELECT id FROM quotes WHERE request_id=? AND supplier_id=? AND id<>?", (payload.request_id,payload.supplier_id,quote_id)).fetchone()
        if duplicate: raise HTTPException(status_code=409, detail="This supplier already has another quotation recorded for this purchase request.")
        before = {key: current[key] for key in ("supplier_id","request_id","unit_price","freight","tax_rate","lead_days","payment_days","note")}
        db.execute("""UPDATE quotes SET supplier_id=?,request_id=?,unit_price=?,freight=?,tax_rate=?,lead_days=?,payment_days=?,note=?,technical_status='pending',technical_notes='',technical_reviewed_by='',technical_reviewed_at=NULL WHERE id=?""",
            (payload.supplier_id,payload.request_id,payload.unit_price,payload.freight,payload.tax_rate,payload.lead_days,payload.payment_days,payload.note,quote_id))
        _ensure_supplier_request_email_table(db)
        email_invalidated = db.execute("DELETE FROM supplier_request_emails WHERE quote_id=?", (quote_id,)).rowcount > 0
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (getattr(request.state, "auth_user", ""), "update", "quotation", str(quote_id),
             json.dumps({"before": before, "after": payload.model_dump(), "supplier_email_status_reset": email_invalidated}), now))
    return {"success": True, "id": quote_id, "supplier_email_reset": email_invalidated}


@app.delete("/api/quotes/{quote_id}")
def dashboard_delete_quote(quote_id: int, request: Request):
    with dashboard_module.connect() as db:
        current = db.execute("""SELECT q.id,q.unit_price,r.code AS request_code,s.name AS supplier_name
            FROM quotes q JOIN requests r ON r.id=q.request_id JOIN suppliers s ON s.id=q.supplier_id WHERE q.id=?""", (quote_id,)).fetchone()
        if not current: raise HTTPException(status_code=404, detail="Quotation not found")
        if db.execute("SELECT 1 FROM orders WHERE quote_id=? LIMIT 1", (quote_id,)).fetchone():
            raise HTTPException(status_code=409, detail="This quotation has a linked purchase-order proposal and cannot be deleted. Keep it for approval and audit history.")
        linked_project = db.execute("""SELECT p.status FROM project_purchase_requests pr
            JOIN projects p ON p.project_id=pr.project_id WHERE pr.request_id IN
            (SELECT request_id FROM quotes WHERE id=?)""", (quote_id,)).fetchone()
        if linked_project and linked_project["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Its quotations are read-only.")
        _ensure_supplier_request_email_table(db)
        email_removed = db.execute("DELETE FROM supplier_request_emails WHERE quote_id=?", (quote_id,)).rowcount
        project_links_removed = db.execute("DELETE FROM project_quotations WHERE quote_id=?", (quote_id,)).rowcount
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (getattr(request.state, "auth_user", ""), "delete", "quotation", str(quote_id),
             json.dumps({"request_code": current["request_code"], "supplier": current["supplier_name"], "unit_price": current["unit_price"], "supplier_email_records_removed": email_removed, "project_links_removed": project_links_removed}), _now()))
        db.execute("DELETE FROM quotes WHERE id=?", (quote_id,))
    return {"success": True, "deleted_quote_id": quote_id}


@app.post("/api/orders/from-analysis", status_code=201)
def dashboard_create_order_from_analysis(payload: AnalysisPurchaseOrderPayload, request: Request):
    now = datetime.utcnow().isoformat()
    with dashboard_module.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        quote = db.execute("""SELECT q.*, s.name AS supplier_name, s.status AS supplier_status,
            s.rating AS supplier_rating, r.code AS request_code, r.material, r.category,
            r.quantity, r.unit, r.site, r.required_by, r.status AS request_status
            FROM quotes q JOIN suppliers s ON s.id=q.supplier_id
            JOIN requests r ON r.id=q.request_id WHERE q.id=?""",
            (payload.quote_id,)).fetchone()
        if not quote:
            raise HTTPException(status_code=404, detail="Quotation not found")
        project_state = db.execute("""SELECT p.status FROM project_purchase_requests pr
            JOIN projects p ON p.project_id=pr.project_id WHERE pr.request_id=?""",
            (quote["request_id"],)).fetchone()
        if project_state and project_state["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. New purchase orders cannot be created from its quotations.")
        _require_request_buyer_confirmation(db, int(quote["request_id"]))
        supplier_status = (quote["supplier_status"] or "").strip().casefold()
        if supplier_status not in {"verified", "active"} or "[fictional demo]" in quote["supplier_name"].casefold():
            raise HTTPException(status_code=409, detail="This seller is not verified for purchase-order generation. Verify the seller first.")
        if quote["technical_status"] != "compliant":
            raise HTTPException(status_code=409, detail="Technical compliance must be reviewed and marked compliant before creating a purchase-order proposal.")
        if quote["request_status"] != "Open":
            raise HTTPException(status_code=409, detail="This purchase request is no longer open.")
        _ensure_supplier_request_email_table(db)
        email_record = db.execute("SELECT recipient,sent_at FROM supplier_request_emails WHERE quote_id=?", (payload.quote_id,)).fetchone()
        if not email_record:
            raise HTTPException(status_code=409, detail="Email the purchase request to this seller and receive a successful send confirmation before generating the PO proposal.")
        existing = db.execute("SELECT code,status FROM orders WHERE quote_id=?", (payload.quote_id,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail=f"A purchase order proposal ({existing['code']}) already exists for this quotation.")
        qty, unit_price = Decimal(str(quote["quantity"])), Decimal(str(quote["unit_price"]))
        subtotal = qty * unit_price
        tax = subtotal * Decimal(str(quote["tax_rate"])) / Decimal("100")
        freight = Decimal(str(quote["freight"]))
        total = subtotal + tax + freight
        analysis = dashboard_module.analyse_request(int(quote["request_id"]))
        analysed_offer = next((offer for offer in analysis["offers"] if int(offer["id"]) == payload.quote_id), None)
        analysis_estimate = Decimal(str(analysed_offer["estimated_total"])) if analysed_offer else total
        reasons = ["Generated from quotation analysis; human approval required before any purchase commitment."]
        if total > Decimal("2500000"): reasons.append("Order exceeds the configured review threshold.")
        if float(quote["supplier_rating"] or 0) < 3.5: reasons.append("Supplier rating is below the preferred threshold.")
        if int(quote["lead_days"]) > max(0, (date.fromisoformat(quote["required_by"]) - date.today()).days):
            reasons.append("Quoted lead time misses the requested delivery date.")
        count = db.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        code = f"PO-{datetime.utcnow():%y%m%d}-{count+1:03d}"
        cur = db.execute("""INSERT INTO orders
            (code,supplier_id,request_id,quantity,unit_price,freight,tax,total,status,
             required_by,created_at,decision_note,quote_id,analysis_estimate,lead_days,payment_days)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (code, quote["supplier_id"], quote["request_id"], float(qty), float(unit_price),
             float(freight), float(tax), float(total), "Pending approval", quote["required_by"],
             now, "; ".join(reasons), payload.quote_id, float(analysis_estimate),
             int(quote["lead_days"]), int(quote["payment_days"])))
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (getattr(request.state, "auth_user", ""), "create_from_analysis", "purchase_order",
             str(cur.lastrowid), json.dumps({"po_number": code, "quote_id": payload.quote_id,
             "request_code": quote["request_code"], "supplier": quote["supplier_name"],
             "commercial_total": float(total), "analysis_estimate": float(analysis_estimate)}), now))
    return {"success": True, "id": cur.lastrowid, "code": code,
            "status": "Pending approval", "total": float(total),
            "analysis_estimate": float(analysis_estimate), "reasons": reasons}


@app.post("/api/orders", status_code=201)
def dashboard_create_order(payload: DashboardOrderPayload, request: Request):
    with dashboard_module.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        req = db.execute("SELECT * FROM requests WHERE id=?", (payload.request_id,)).fetchone()
        quote = db.execute("SELECT * FROM quotes WHERE request_id=? AND supplier_id=? ORDER BY id DESC LIMIT 1",
                           (payload.request_id,payload.supplier_id)).fetchone()
        supplier = db.execute("SELECT * FROM suppliers WHERE id=?", (payload.supplier_id,)).fetchone()
        if not req or not quote or not supplier:
            raise HTTPException(status_code=404, detail="A matching request, supplier and quotation are required")
        project_state = db.execute("""SELECT p.status FROM project_purchase_requests pr
            JOIN projects p ON p.project_id=pr.project_id WHERE pr.request_id=?""",
            (payload.request_id,)).fetchone()
        if project_state and project_state["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. New purchase orders cannot be created from its quotations.")
        _require_request_buyer_confirmation(db, int(payload.request_id))
        supplier_status = str(supplier["status"] or "").strip().casefold()
        if supplier_status not in {"verified", "active"} or "[fictional demo]" in str(supplier["name"]).casefold():
            raise HTTPException(status_code=409, detail="This seller is not verified for purchase-order generation.")
        if quote["technical_status"] != "compliant":
            raise HTTPException(status_code=409, detail="Technical compliance must be reviewed and marked compliant before creating a purchase-order proposal.")
        if req["status"] != "Open":
            raise HTTPException(status_code=409, detail="This purchase request is no longer open.")
        _ensure_supplier_request_email_table(db)
        if not db.execute("SELECT 1 FROM supplier_request_emails WHERE quote_id=?", (quote["id"],)).fetchone():
            raise HTTPException(status_code=409, detail="Email the purchase request to this seller and receive a successful send confirmation before generating the PO proposal.")
        if db.execute("SELECT 1 FROM orders WHERE quote_id=?", (quote["id"],)).fetchone():
            raise HTTPException(status_code=409, detail="A purchase order proposal already exists for this quotation.")
        qty, price = Decimal(str(req["quantity"])), Decimal(str(quote["unit_price"]))
        tax = qty * price * Decimal(str(quote["tax_rate"])) / Decimal("100")
        freight = Decimal(str(quote["freight"]))
        total = qty * price + tax + freight
        reasons = ["Human approval required before any purchase commitment"]
        if total > Decimal("2500000"): reasons.append("Order exceeds the configured review threshold")
        if float(supplier["rating"] or 0) < 3.5: reasons.append("Supplier rating is below the preferred threshold")
        if int(quote["lead_days"]) > max(0,(date.fromisoformat(req["required_by"])-date.today()).days):
            reasons.append("Quoted lead time misses the requested delivery date")
        count = db.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        code = f"PO-{datetime.utcnow():%y%m%d}-{count+1:03d}"
        cur = db.execute("""INSERT INTO orders(code,supplier_id,request_id,quantity,unit_price,freight,tax,total,status,required_by,created_at,decision_note,quote_id,analysis_estimate,lead_days,payment_days)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (code,payload.supplier_id,payload.request_id,float(qty),float(price),float(freight),float(tax),
             float(total),"Pending approval",req["required_by"],datetime.utcnow().isoformat(),"; ".join(reasons),
             int(quote["id"]),float(total),int(quote["lead_days"]),int(quote["payment_days"])))
    return {"success":True,"id":cur.lastrowid,"code":code,"status":"Pending approval","total":float(total),"reasons":reasons}


@app.post("/api/orders/{order_id}/decision")
def dashboard_decide_order(order_id: int, payload: DashboardDecisionPayload, request: Request):
    status = "Approved" if payload.action == "approve" else "Rejected"
    with dashboard_module.connect() as db:
        order = db.execute("""SELECT o.request_id,o.supplier_id,s.status AS supplier_status,s.name AS supplier_name,
            q.technical_status
            FROM orders o JOIN suppliers s ON s.id=o.supplier_id
            LEFT JOIN quotes q ON q.id=o.quote_id
            WHERE o.id=? AND o.status='Pending approval'""", (order_id,)).fetchone()
        if not order:
            raise HTTPException(status_code=409, detail="Purchase order is not awaiting approval")
        if payload.action == "approve":
            _require_request_buyer_confirmation(db, int(order["request_id"]))
            if str(order["supplier_status"] or "").strip().casefold() not in {"verified", "active"} or "[fictional demo]" in str(order["supplier_name"]).casefold():
                raise HTTPException(status_code=409, detail="Supplier verification must remain valid at the point of approval.")
            if order["technical_status"] != "compliant":
                raise HTTPException(status_code=409, detail="Technical compliance must remain approved at the point of purchase-order approval.")
        cur = db.execute("UPDATE orders SET status=?,decision_note=? WHERE id=? AND status='Pending approval'",
                         (status,payload.note,order_id))
        if cur.rowcount != 1:
            raise HTTPException(status_code=409, detail="Purchase order is no longer awaiting approval")
        if payload.action == "approve":
            db.execute("UPDATE requests SET status='Awarded' WHERE id=?",(order["request_id"],))
            linked_project = db.execute("SELECT project_id FROM project_purchase_requests WHERE request_id=?",
                                        (order["request_id"],)).fetchone()
            if linked_project:
                _complete_project_milestone(db, linked_project["project_id"], "po_award", "Approved dashboard purchase order")
                _recalculate_project(db, linked_project["project_id"])
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (getattr(request.state,"auth_user",""), "approve" if payload.action=="approve" else "reject", "purchase_order", str(order_id), json.dumps({"status":status,"note":payload.note}), _now()))
        db.execute("""INSERT INTO procurement_lifecycle_events(request_id,entity_type,entity_id,event_type,actor,details_json,created_at)
            VALUES(?,?,?,?,?,?,?)""", (order["request_id"],"purchase_order",str(order_id),"purchase_order_"+status.casefold(),
            getattr(request.state,"auth_user",""),json.dumps({"status":status,"note":payload.note}),_now()))
    return {"success":True,"status":status}


# Reuse the existing dashboard database and calculations; the browser UI is served by this API.

def _ensure_invoice_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL UNIQUE,
        invoice_number TEXT NOT NULL UNIQUE,
        issue_date TEXT NOT NULL,
        due_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Unpaid',
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")

@app.get("/api/invoices")
def dashboard_invoices():
    with dashboard_module.connect() as db:
        _ensure_invoice_table(db)
        rows = db.execute("""SELECT i.id,i.order_id,i.invoice_number,i.issue_date,i.due_date,i.status,i.created_at,
            o.code AS order_code,o.total,r.material,o.quantity,r.unit,s.name AS supplier
            FROM invoices i JOIN orders o ON o.id=i.order_id
            JOIN requests r ON r.id=o.request_id JOIN suppliers s ON s.id=o.supplier_id
            ORDER BY i.id DESC""").fetchall()
    return {"invoices": [dict(row) for row in rows]}

@app.post("/api/orders/{order_id}/invoice", status_code=201)
def dashboard_create_invoice(order_id: int, request: Request):
    now = datetime.utcnow().isoformat()
    tenant_id = str(getattr(request.state, "auth_tenant_id", "") or "")
    if not tenant_id:
        raise HTTPException(status_code=401, detail="Authenticated workspace required")
    credit_consumed = False
    reserved_period_start = None
    try:
        # Do the fast read-only checks before reserving a credit. For the legacy
        # default workspace, the master and tenant databases are the same file.
        with dashboard_module.connect() as db:
            _ensure_invoice_table(db)
            order = db.execute("SELECT id,code,status,payment_days FROM orders WHERE id=?", (order_id,)).fetchone()
            if not order:
                raise HTTPException(status_code=404, detail="Purchase order not found")
            if order["status"] != "Approved":
                raise HTTPException(status_code=409, detail="An invoice can only be generated from an approved purchase order.")
            existing = db.execute("SELECT id,invoice_number FROM invoices WHERE order_id=?", (order_id,)).fetchone()
            if existing:
                raise HTTPException(status_code=409, detail=f"Invoice {existing['invoice_number']} already exists for this purchase order.")

        # Reserve outside the tenant write transaction. This avoids attempting
        # to acquire a second SQLite write lock when tenant_id='default' and the
        # master and tenant database paths point to the same SQLite file.
        try:
            reservation = consume_invoice_credit(tenant_id)
            reserved_period_start = reservation.get("period_start")
            credit_consumed = True
        except ValueError as exc:
            # A concurrent request may have completed the invoice while this
            # request was checking quota. Prefer the duplicate conflict response.
            with dashboard_module.connect() as db:
                existing = db.execute("SELECT invoice_number FROM invoices WHERE order_id=?", (order_id,)).fetchone()
            if existing:
                raise HTTPException(status_code=409, detail=f"Invoice {existing['invoice_number']} already exists for this purchase order.")
            raise HTTPException(status_code=402, detail=str(exc))

        # Recheck under a serialized tenant transaction before allocating the
        # invoice number and inserting. A racing duplicate releases its reservation.
        with dashboard_module.connect() as db:
            _ensure_invoice_table(db)
            db.execute("BEGIN IMMEDIATE")
            order = db.execute("SELECT id,code,status,payment_days FROM orders WHERE id=?", (order_id,)).fetchone()
            if not order:
                raise HTTPException(status_code=404, detail="Purchase order not found")
            if order["status"] != "Approved":
                raise HTTPException(status_code=409, detail="An invoice can only be generated from an approved purchase order.")
            existing = db.execute("SELECT id,invoice_number FROM invoices WHERE order_id=?", (order_id,)).fetchone()
            if existing:
                raise HTTPException(status_code=409, detail=f"Invoice {existing['invoice_number']} already exists for this purchase order.")
            count = db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
            issue_date = date.today()
            due_date = issue_date + timedelta(days=max(0, int(order["payment_days"] or 0)))
            invoice_number = f"INV-{datetime.utcnow():%y%m%d}-{count+1:03d}"
            try:
                cur = db.execute("""INSERT INTO invoices
                    (order_id,invoice_number,issue_date,due_date,status,created_by,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (order_id,invoice_number,issue_date.isoformat(),due_date.isoformat(),"Unpaid",
                     getattr(request.state,"auth_user",""),now,now))
            except sqlite3.IntegrityError:
                existing = db.execute("SELECT invoice_number FROM invoices WHERE order_id=?", (order_id,)).fetchone()
                if existing:
                    raise HTTPException(status_code=409, detail=f"Invoice {existing['invoice_number']} already exists for this purchase order.")
                raise HTTPException(status_code=409, detail="Invoice number conflict. Retry the invoice creation.")
            invoice_id = cur.lastrowid
            db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
                entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
            db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
                VALUES(?,?,?,?,?,?)""",
                (getattr(request.state,"auth_user",""),"create","invoice",str(invoice_id),
                 json.dumps({"invoice_number":invoice_number,"order_code":order["code"],"total":None}),now))
        return {"success":True,"invoice_id":invoice_id,"invoice_number":invoice_number,"status":"Unpaid"}
    except Exception:
        if credit_consumed:
            release_invoice_credit(tenant_id, period_start=reserved_period_start)
        raise
@app.get("/api/invoices/{invoice_id}")
def dashboard_invoice_detail(invoice_id: int):
    with dashboard_module.connect() as db:
        _ensure_invoice_table(db)
        row = db.execute("""SELECT i.id AS invoice_id,i.invoice_number,i.issue_date,i.due_date,i.status AS invoice_status,
            i.created_at AS invoice_created_at,o.id AS order_id,o.code AS order_code,o.quantity,o.unit_price,
            o.freight,o.tax,o.total,o.required_by,o.status AS order_status,o.lead_days,o.payment_days,
            s.name AS supplier,s.email AS supplier_email,s.phone AS supplier_phone,
            s.contact AS supplier_contact,s.address AS supplier_address,s.city AS supplier_city,
            r.code AS request_code,r.material,r.category,r.unit,r.site,r.priority,
            COALESCE((SELECT company_name FROM company_profile WHERE id=1),'Gestro Global Consult Ltd') AS buyer_name
            FROM invoices i JOIN orders o ON o.id=i.order_id
            JOIN suppliers s ON s.id=o.supplier_id JOIN requests r ON r.id=o.request_id
            WHERE i.id=?""",(invoice_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404,detail="Invoice not found")
    return {"invoice":dict(row)}

@app.post("/api/invoices/{invoice_id}/paid")
def dashboard_mark_invoice_paid(invoice_id: int, request: Request):
    now = datetime.utcnow().isoformat()
    with dashboard_module.connect() as db:
        _ensure_invoice_table(db)
        cur = db.execute("UPDATE invoices SET status='Paid',updated_at=? WHERE id=? AND status!='Paid'",(now,invoice_id))
        if cur.rowcount != 1:
            row = db.execute("SELECT status FROM invoices WHERE id=?",(invoice_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404,detail="Invoice not found")
            raise HTTPException(status_code=409,detail="This invoice is already marked as paid.")
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (getattr(request.state,"auth_user",""),"mark_paid","invoice",str(invoice_id),"{}",now))
    return {"success":True,"status":"Paid"}

def _database_inventory(path: Path) -> dict:
    """Read aggregate table counts from a SQLite database without modifying it."""
    if not path.is_file():
        return {"integrity": "missing", "table_count": 0, "row_count": 0, "table_counts": {}}
    tracked_tables = (
        "projects", "workflow_projects", "project_updates", "project_quotations",
        "requests", "quotes", "orders", "suppliers", "workflow_suppliers",
        "workflow_quotations", "workflow_purchase_orders", "invoices", "audit_events",
    )
    with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=30) as db:
        integrity_row = db.execute("PRAGMA integrity_check").fetchone()
        table_names = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()}
        counts = {}
        for table in tracked_tables:
            if table in table_names:
                safe_name = table.replace('"', '""')
                counts[table] = int(db.execute(f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()[0])
            else:
                counts[table] = 0
        return {
            "integrity": integrity_row[0] if integrity_row else "unknown",
            "table_count": len(table_names),
            "row_count": sum(counts.values()),
            "table_counts": counts,
        }


_RECOVERY_COMPARE_TABLES = (
    "projects", "workflow_projects", "project_updates", "project_quotations",
    "requests", "quotes", "orders", "suppliers", "workflow_suppliers",
    "workflow_quotations", "workflow_purchase_orders", "invoices",
)


def _restore_database_backup(filename: str) -> dict:
    """Restore a verified, data-richer backup after preserving the live database snapshot."""
    backup_path = _resolve_database_backup(filename)
    verification = _verify_database_backup(filename)
    live_path = _database_file()
    current_inventory = _database_inventory(live_path)
    backup_inventory = _database_inventory(backup_path)
    if backup_inventory["integrity"] != "ok":
        raise RuntimeError("Selected backup failed SQLite integrity verification")
    current_counts = current_inventory["table_counts"]
    backup_counts = backup_inventory["table_counts"]
    improved = [table for table in _RECOVERY_COMPARE_TABLES
                if backup_counts.get(table, 0) > current_counts.get(table, 0)]
    if not improved:
        raise ValueError("This backup does not contain more records in the tracked procurement tables than the live database.")

    # Keep a full, independent snapshot of the current live database before restoring.
    snapshot_dir = live_path.parent / "recovery-snapshots"
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%S%fZ")
    snapshot_path = snapshot_dir / f"before-restore-{stamp}.sqlite3"
    with sqlite3.connect(str(live_path), timeout=30) as current_db:
        current_db.execute("PRAGMA wal_checkpoint(FULL)")
        with sqlite3.connect(str(snapshot_path), timeout=30) as snapshot_db:
            current_db.backup(snapshot_db)
            snapshot_integrity = snapshot_db.execute("PRAGMA integrity_check").fetchone()
            if not snapshot_integrity or snapshot_integrity[0] != "ok":
                snapshot_path.unlink(missing_ok=True)
                raise RuntimeError("Could not create a verified safety snapshot of the live database")

    # SQLite's online backup API replaces database contents transactionally; no raw file copy.
    with sqlite3.connect(str(backup_path), timeout=30) as source_db:
        with sqlite3.connect(str(live_path), timeout=30) as target_db:
            source_db.backup(target_db)
            restored_integrity = target_db.execute("PRAGMA integrity_check").fetchone()
            if not restored_integrity or restored_integrity[0] != "ok":
                raise RuntimeError("Restored database failed SQLite integrity verification")
            target_db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    restored_inventory = _database_inventory(live_path)
    return {
        "filename": filename,
        "verification": verification,
        "safety_snapshot": snapshot_path.name,
        "restored_counts": restored_inventory["table_counts"],
        "previous_counts": current_counts,
        "improved_tables": improved,
        "integrity": restored_inventory["integrity"],
    }


@app.get("/api/admin/database/backups")
def list_database_backups():
    current = _database_inventory(_database_file())
    backups = []
    for backup in _list_database_backups():
        inventory = _database_inventory(_resolve_database_backup(backup["filename"]))
        backup.update(inventory)
        backup["recoverable"] = (
            inventory["integrity"] == "ok"
            and any(inventory["table_counts"].get(table, 0) > current["table_counts"].get(table, 0)
                    for table in _RECOVERY_COMPARE_TABLES)
        )
        backups.append(backup)
    return {
        "backups": backups,
        "current_counts": current["table_counts"],
        "current_integrity": current["integrity"],
        "retention": 7,
        "automatic_backup": os.getenv("PROCUREAI_AUTO_BACKUP", "true").strip().lower() in ("1", "true", "yes", "on"),
        "storage_note": "Backups are stored beside the configured SQLite database on the Railway volume. Copy them off-volume for disaster recovery.",
    }


@app.post("/api/admin/database/backups/{filename}/restore")
def restore_database_backup(filename: str, payload: dict, request: Request):
    if payload.get("confirm") is not True:
        raise HTTPException(status_code=400, detail="Explicit confirmation is required before restoring a database backup.")
    try:
        result = _restore_database_backup(filename)
        # Bring older snapshots forward to the current safe schema. The retired fixture reset is non-destructive.
        dashboard_module.init_db()
        init_store()
        init_lifecycle_store()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=f"Database restore failed safely: {type(exc).__name__}")
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (getattr(request.state,"auth_user",""), "restore_database_backup", "database_backup", filename,
             json.dumps({"safety_snapshot":result["safety_snapshot"],"improved_tables":result["improved_tables"]}), _now()))
    result["post_migration_counts"] = _database_inventory(_database_file())["table_counts"]
    return {"success": True, "restore": result}


def _resolve_database_backup(filename: str) -> Path:
    if (Path(filename).name != filename or not filename.startswith("procureai-")
            or not filename.endswith(".sqlite3")):
        raise HTTPException(status_code=404, detail="Database backup not found")
    backup_dir = _backup_directory(_database_file()).resolve()
    candidate = (backup_dir / filename).resolve()
    if candidate.parent != backup_dir or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Database backup not found")
    return candidate


def _verify_database_backup(filename: str) -> dict:
    """Copy a backup to an isolated temporary location and exercise a read-only restore check."""
    source = _resolve_database_backup(filename)
    with tempfile.TemporaryDirectory(prefix="procureai-restore-check-") as temp_dir:
        restored_path = Path(temp_dir) / "restore-test.sqlite3"
        shutil.copy2(source, restored_path)
        with sqlite3.connect(str(restored_path), timeout=30) as restored:
            integrity = restored.execute("PRAGMA integrity_check").fetchone()
            foreign_key_violations = restored.execute("PRAGMA foreign_key_check").fetchall()
            tables = restored.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            if not integrity or integrity[0] != "ok":
                raise RuntimeError("Backup failed SQLite integrity verification")
            if foreign_key_violations:
                raise RuntimeError("Backup contains foreign-key violations")
            row_count = 0
            for (table_name,) in tables:
                safe_name = table_name.replace('"', '""')
                row_count += restored.execute(f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()[0]
        return {"filename": filename, "restore_test": "passed", "integrity": "ok",
                "foreign_key_violations": 0, "table_count": len(tables),
                "row_count": row_count, "live_database_changed": False}


@app.get("/api/admin/database/backups/{filename}/download")
def download_database_backup(filename: str):
    path = _resolve_database_backup(filename)
    return FileResponse(path, media_type="application/vnd.sqlite3", filename=filename)


@app.post("/api/admin/database/backups/{filename}/verify-restore")
def verify_database_backup_restore(filename: str, request: Request):
    try:
        result = _verify_database_backup(filename)
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=f"Backup restore verification failed: {type(exc).__name__}")
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (getattr(request.state,"auth_user",""), "verify_database_backup", "database_backup", filename,
             json.dumps({"integrity":result["integrity"],"table_count":result["table_count"],
                         "row_count":result["row_count"],"live_database_changed":False}), _now()))
    return {"success": True, "verification": result}


@app.post("/api/admin/database/backups", status_code=201)
def create_database_backup(request: Request):
    try:
        result = _create_database_backup()
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=f"Database backup could not be completed: {type(exc).__name__}")
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
            (getattr(request.state,"auth_user",""), "create_database_backup", "database_backup", result["filename"], json.dumps({"size_bytes":result["size_bytes"],"integrity":result["integrity"]}), _now()))
    return {"success": True, "backup": result}


@app.get("/api/admin/company-profile")
def get_company_profile():
    with connect() as db:
        row = db.execute("SELECT * FROM company_profile WHERE id=1").fetchone()
    if not row:
        return {
            "company_name": "", "registration_number": "", "industry": "",
            "services": [], "service_modes": [], "client_segments": [], "currency": "NGN"
        }
    return {
        "company_name": row["company_name"],
        "registration_number": row["registration_number"],
        "industry": row["industry"],
        "services": json.loads(row["services_json"]),
        "service_modes": json.loads(row["service_modes_json"]),
        "client_segments": json.loads(row["client_segments_json"]),
        "currency": row["currency"],
        "updated_at": row["updated_at"],
    }


@app.put("/api/admin/company-profile")
def save_company_profile(payload: CompanyProfilePayload):
    now = _now()
    with connect() as db:
        db.execute("""INSERT INTO company_profile
            (id,company_name,registration_number,industry,services_json,service_modes_json,client_segments_json,currency,updated_at)
            VALUES(1,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
              company_name=excluded.company_name,
              registration_number=excluded.registration_number,
              industry=excluded.industry,
              services_json=excluded.services_json,
              service_modes_json=excluded.service_modes_json,
              client_segments_json=excluded.client_segments_json,
              currency=excluded.currency,
              updated_at=excluded.updated_at""",
            (payload.company_name.strip(), payload.registration_number.strip(), payload.industry.strip(),
             json.dumps([x.strip() for x in payload.services if x.strip()]),
             json.dumps([x.strip() for x in payload.service_modes if x.strip()]),
             json.dumps([x.strip() for x in payload.client_segments if x.strip()]),
             payload.currency.upper(), now))
    return {"success": True, "profile": payload.model_dump(), "updated_at": now}


@app.get("/api/projects")
def list_project_workspaces():
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS project_deletions (
            project_id TEXT PRIMARY KEY,
            deleted_at TEXT NOT NULL,
            deleted_by TEXT NOT NULL,
            deletion_note TEXT NOT NULL DEFAULT ''
        )""")
        records = db.execute("""SELECT p.project_id FROM projects p
            LEFT JOIN project_deletions d ON d.project_id=p.project_id
            WHERE d.project_id IS NULL ORDER BY p.updated_at DESC""").fetchall()
        projects = [_project_overview(db, row["project_id"]) for row in records]
    return {"projects": projects}


@app.delete("/api/projects/{project_id}")
def delete_completed_project(project_id: str, request: Request):
    """Hide a completed project from the workspace while retaining its audit and finance records."""
    actor = getattr(request.state, "auth_user", "") or "Workspace user"
    now = _now()
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS project_deletions (
            project_id TEXT PRIMARY KEY,
            deleted_at TEXT NOT NULL,
            deleted_by TEXT NOT NULL,
            deletion_note TEXT NOT NULL DEFAULT ''
        )""")
        project = db.execute(
            "SELECT project_id,title,status FROM projects WHERE project_id=?", (project_id,)
        ).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project["status"] != "completed":
            raise HTTPException(status_code=409, detail="Only completed projects can be deleted. Close the project first.")
        if db.execute("SELECT 1 FROM project_deletions WHERE project_id=?", (project_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Project not found")
        db.execute(
            "INSERT INTO project_deletions(project_id,deleted_at,deleted_by,deletion_note) VALUES(?,?,?,?)",
            (project_id, now, actor, "Removed from the project workspace by an administrator.")
        )
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (actor, "delete", "project", project_id,
             json.dumps({"project_title": project["title"], "deletion_type": "soft_delete",
                         "records_retained": True}), now))
    return {"success": True, "project_id": project_id,
            "message": "Completed project removed from the workspace. Historical procurement and audit records were retained."}


@app.post("/api/projects/{project_id}/unarchive")
def unarchive_project(project_id: str, request: Request):
    """Restore a terminated project to active status without discarding its closure history."""
    now = _now()
    actor = getattr(request.state, "auth_user", "") or "Workspace user"
    with connect() as db:
        project = db.execute("SELECT project_id,title,status FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project["status"] != "terminated":
            raise HTTPException(status_code=409, detail="Only archived (terminated) projects can be unarchived.")
        db.execute("UPDATE projects SET status='active',updated_at=? WHERE project_id=?", (now, project_id))
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (actor, "unarchive", "project", project_id,
             json.dumps({"project_title": project["title"], "previous_status": "terminated",
                         "restored_status": "active", "termination_history_retained": True}), now))
        overview = _project_overview(db, project_id)
    return {"success": True, "project": overview,
            "message": "Project unarchived and restored to the active workspace. Previous termination history was retained."}


@app.post("/api/projects", status_code=201)
def create_project_workspace(payload: ProjectCreatePayload, request: Request):
    try:
        start = date.fromisoformat(payload.start_date)
        due = date.fromisoformat(payload.due_date)
    except ValueError:
        raise HTTPException(status_code=422, detail="Project start and due dates must use YYYY-MM-DD")
    if due < start:
        raise HTTPException(status_code=422, detail="Project due date cannot be earlier than its start date")
    project_id = "prj_" + uuid.uuid4().hex[:12]
    now = _now()
    milestones = [{**item, "completed": False} for item in PROJECT_MILESTONE_TEMPLATE]
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS project_intake (
            project_id TEXT PRIMARY KEY,
            project_location TEXT NOT NULL DEFAULT '',
            project_category TEXT NOT NULL DEFAULT '',
            estimated_budget REAL NOT NULL DEFAULT 0,
            expected_duration_days INTEGER NOT NULL DEFAULT 30,
            priority TEXT NOT NULL DEFAULT 'medium',
            planned_purchase_requests INTEGER NOT NULL DEFAULT 1
        )""")
        db.execute("""INSERT INTO projects
            (project_id,title,client_name,agency_details,executive_summary,procurement_lead,deliverables_json,
             start_date,due_date,status,milestones_json,progress_percent,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?,?)""",
            (project_id,payload.title.strip(),payload.client_name.strip(),payload.agency_details.strip(),
             payload.executive_summary.strip(),payload.procurement_lead.strip(),
             json.dumps([x.strip() for x in payload.deliverables if x.strip()]),
             payload.start_date,payload.due_date,payload.status,json.dumps(milestones),now,now))
        db.execute("""INSERT INTO project_intake
            (project_id,project_location,project_category,estimated_budget,expected_duration_days,priority,planned_purchase_requests)
            VALUES(?,?,?,?,?,?,?)""",
            (project_id,payload.project_location.strip(),payload.project_category.strip(),
             payload.estimated_budget,payload.expected_duration_days,payload.priority,payload.planned_purchase_requests))
        db.execute("""INSERT OR IGNORE INTO workflow_projects
            (project_id,summary,status,created_at,updated_at) VALUES(?,?,?,?,?)""",
            (project_id,payload.executive_summary.strip(), "created", now, now))
        result = _project_overview(db, project_id)
    return {"success": True, "project": result}


@app.post("/api/projects/{project_id}/complete")
def complete_project(project_id: str, payload: ProjectCompletionPayload, request: Request):
    now = _now()
    actor = getattr(request.state, "auth_user", "") or "Workspace user"
    with connect() as db:
        project = db.execute("SELECT project_id,title,status,progress_percent FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is already closed or archived.")
        if project["status"] == "cancelled":
            raise HTTPException(status_code=409, detail="A cancelled project cannot be marked as completed.")
        pending_orders = db.execute("""SELECT COUNT(*) FROM orders o
            JOIN project_purchase_requests pr ON pr.request_id=o.request_id
            WHERE pr.project_id=? AND o.status='Pending approval'""", (project_id,)).fetchone()[0]
        if pending_orders:
            raise HTTPException(status_code=409, detail="Resolve pending purchase-order approvals before completing this project.")
        db.execute("""INSERT INTO project_closures(project_id,completed_at,closed_by,completion_note,progress_at_close)
            VALUES(?,?,?,?,?)""",
            (project_id,now,actor,payload.completion_note.strip(),float(project["progress_percent"] or 0)))
        db.execute("UPDATE projects SET status='completed',progress_percent=100,updated_at=? WHERE project_id=?",
                   (now,project_id))
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (actor,"complete","project",project_id,json.dumps({
                "project_title":project["title"],"completion_note":payload.completion_note.strip(),
                "progress_at_close":float(project["progress_percent"] or 0)
            }),now))
        overview = _project_overview(db, project_id)
    return {"success":True,"project":overview}


@app.post("/api/projects/{project_id}/terminate")
def terminate_project(project_id: str, payload: ProjectTerminationPayload, request: Request):
    now = _now()
    actor = getattr(request.state, "auth_user", "") or "Workspace user"
    note = payload.termination_note.strip()
    with connect() as db:
        project = db.execute("SELECT project_id,title,status,progress_percent FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project["status"] == "terminated":
            raise HTTPException(status_code=409, detail="This project has already been terminated.")
        if project["status"] == "completed":
            raise HTTPException(status_code=409, detail="A completed project cannot be terminated. Its completion record is already final.")
        pending_orders = db.execute("""SELECT COUNT(*) FROM orders o
            JOIN project_purchase_requests pr ON pr.request_id=o.request_id
            WHERE pr.project_id=? AND o.status='Pending approval'""", (project_id,)).fetchone()[0]
        if pending_orders:
            raise HTTPException(status_code=409, detail="Resolve pending purchase-order approvals before terminating this project.")
        db.execute("""CREATE TABLE IF NOT EXISTS project_terminations (
            project_id TEXT PRIMARY KEY REFERENCES projects(project_id),
            terminated_at TEXT NOT NULL,
            terminated_by TEXT NOT NULL,
            termination_note TEXT NOT NULL DEFAULT '',
            progress_at_termination REAL NOT NULL DEFAULT 0
        )""")
        db.execute("""INSERT INTO project_terminations
            (project_id,terminated_at,terminated_by,termination_note,progress_at_termination)
            VALUES(?,?,?,?,?)
            ON CONFLICT(project_id) DO UPDATE SET
                terminated_at=excluded.terminated_at,
                terminated_by=excluded.terminated_by,
                termination_note=excluded.termination_note,
                progress_at_termination=excluded.progress_at_termination""",
            (project_id,now,actor,note,float(project["progress_percent"] or 0)))
        db.execute("UPDATE projects SET status='terminated',updated_at=? WHERE project_id=?", (now,project_id))
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (actor,"terminate","project",project_id,json.dumps({
                "project_title":project["title"],"termination_note":note,
                "progress_at_termination":float(project["progress_percent"] or 0),
                "records_retained":True
            }),now))
        overview = _project_overview(db,project_id)
    return {"success":True,"project":overview}


@app.get("/api/projects/trends")
def project_completion_trends():
    today = date.today()
    cursor = today.replace(day=1)
    months = []
    for _ in range(12):
        key = cursor.strftime("%Y-%m")
        rows = []
        with connect() as db:
            rows = db.execute("""SELECT p.project_id,p.title,p.client_name,p.procurement_lead,
                c.completed_at,c.closed_by,c.completion_note
                FROM project_closures c JOIN projects p ON p.project_id=c.project_id
                WHERE substr(c.completed_at,1,7)=?
                ORDER BY c.completed_at DESC,p.title ASC""", (key,)).fetchall()
        months.append({"month":key,"label":cursor.strftime("%b %Y"),"count":len(rows),
                       "projects":[dict(row) for row in rows]})
        cursor = (cursor.replace(day=1) - __import__("datetime").timedelta(days=1)).replace(day=1)
    current_key = today.strftime("%Y-%m")
    current_month = next((item for item in months if item["month"] == current_key), None)
    featured = current_month["projects"][0] if current_month and current_month["projects"] else None
    return {"months":list(reversed(months)),"current_month":today.strftime("%B %Y"),
            "completed_this_month":current_month["count"] if current_month else 0,
            "project_of_the_month":featured}


@app.get("/api/projects/{project_id}/quotations")
def list_project_quotation_candidates(project_id: str):
    with connect() as db:
        if not db.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Project not found")
        rows = db.execute("""SELECT q.id,q.unit_price,q.freight,q.tax_rate,q.lead_days,q.payment_days,q.note,q.created_at,
            s.name AS supplier,r.code AS request_code,r.material,r.category,r.quantity,r.unit,
            EXISTS(SELECT 1 FROM project_quotations pq WHERE pq.project_id=? AND pq.quote_id=q.id) AS already_linked
            FROM quotes q JOIN suppliers s ON s.id=q.supplier_id JOIN requests r ON r.id=q.request_id
            ORDER BY q.id DESC""", (project_id,)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        subtotal = Decimal(str(item["quantity"])) * Decimal(str(item["unit_price"]))
        tax = subtotal * Decimal(str(item["tax_rate"])) / Decimal("100")
        item["total_landed"] = float(subtotal + tax + Decimal(str(item["freight"])))
        result.append(item)
    return {"quotations": result}


@app.post("/api/projects/{project_id}/quotations/{quote_id}", status_code=201)
def link_quotation_to_project(project_id: str, quote_id: int, request: Request):
    now = _now()
    actor = getattr(request.state, "auth_user", "") or "Workspace user"
    with connect() as db:
        project = db.execute("SELECT title,status FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Linked quotations are read-only.")
        quote = db.execute("""SELECT q.id,s.name AS supplier,r.code AS request_code,r.material
            FROM quotes q JOIN suppliers s ON s.id=q.supplier_id JOIN requests r ON r.id=q.request_id
            WHERE q.id=?""", (quote_id,)).fetchone()
        if not quote:
            raise HTTPException(status_code=404, detail="Quotation not found")
        try:
            db.execute("INSERT INTO project_quotations(project_id,quote_id,linked_by,linked_at) VALUES(?,?,?,?)",
                       (project_id,quote_id,actor,now))
        except Exception as exc:
            if "UNIQUE" in str(exc).upper():
                raise HTTPException(status_code=409, detail="This quotation is already linked to this project.")
            raise
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (actor,"link","project_quotation",f"{project_id}:{quote_id}",
             json.dumps({"project_title":project["title"],"quote_id":quote_id,"supplier":quote["supplier"],
                         "request_code":quote["request_code"],"material":quote["material"]}),now))
        overview = _project_overview(db, project_id)
    return {"success":True,"project":overview}


@app.delete("/api/projects/{project_id}/quotations/{quote_id}")
def unlink_quotation_from_project(project_id: str, quote_id: int, request: Request):
    actor = getattr(request.state, "auth_user", "") or "Workspace user"
    with connect() as db:
        project = db.execute("SELECT status FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed or archived. Linked quotations are read-only.")
        cur = db.execute("DELETE FROM project_quotations WHERE project_id=? AND quote_id=?", (project_id,quote_id))
        if not cur.rowcount:
            raise HTTPException(status_code=404, detail="This quotation is not linked to the project.")
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (actor,"unlink","project_quotation",f"{project_id}:{quote_id}",json.dumps({"quote_id":quote_id}),_now()))
        overview = _project_overview(db, project_id)
    return {"success":True,"project":overview}


@app.get("/api/projects/{project_id}/overview")
def get_project_workspace(project_id: str):
    with connect() as db:
        return {"project": _project_overview(db, project_id)}


@app.get("/api/projects/{project_id}/buyer-confirmations")
def list_buyer_confirmations(project_id: str):
    with connect() as db:
        project = db.execute("SELECT project_id FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        db.execute("""CREATE TABLE IF NOT EXISTS buyer_confirmations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            buyer_name TEXT NOT NULL, organisation TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL, status TEXT NOT NULL,
            requirements_confirmed TEXT NOT NULL,
            budget_delivery_accepted TEXT NOT NULL,
            comments TEXT NOT NULL DEFAULT '', recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )""")
        latest = db.execute(
            "SELECT * FROM buyer_confirmations WHERE project_id=? ORDER BY id DESC LIMIT 1", (project_id,)
        ).fetchone()
        record = dict(latest) if latest else None
    return {"confirmation": record, "latest": record, "confirmations": [record] if record else []}


@app.post("/api/projects/{project_id}/buyer-confirmations")
def record_buyer_confirmation(project_id: str, payload: BuyerConfirmationPayload, request: Request):
    now = _now()
    actor = getattr(request.state, "auth_user", "") or "Workspace user"
    with connect() as db:
        project = db.execute("SELECT project_id,title,status FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed. Buyer confirmation is read-only.")
        db.execute("""CREATE TABLE IF NOT EXISTS buyer_confirmations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            buyer_name TEXT NOT NULL, organisation TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL, status TEXT NOT NULL,
            requirements_confirmed TEXT NOT NULL,
            budget_delivery_accepted TEXT NOT NULL,
            comments TEXT NOT NULL DEFAULT '', recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )""")
        existing = db.execute(
            "SELECT id FROM buyer_confirmations WHERE project_id=? ORDER BY id DESC LIMIT 1", (project_id,)
        ).fetchone()
        values = (payload.buyer_name.strip(),payload.organisation.strip(),payload.channel,
                  payload.status,payload.requirements_confirmed.strip(),payload.budget_delivery_accepted,
                  payload.comments.strip(),actor,now)
        if existing:
            confirmation_id = existing["id"]
            db.execute("""UPDATE buyer_confirmations SET buyer_name=?,organisation=?,channel=?,status=?,
                requirements_confirmed=?,budget_delivery_accepted=?,comments=?,recorded_by=?,recorded_at=?
                WHERE id=?""", (*values,confirmation_id))
            action = "update_buyer_confirmation"
        else:
            cur = db.execute("""INSERT INTO buyer_confirmations
                (project_id,buyer_name,organisation,channel,status,requirements_confirmed,
                 budget_delivery_accepted,comments,recorded_by,recorded_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (project_id,*values))
            confirmation_id = cur.lastrowid
            action = "record_buyer_confirmation"
        # Keep a single current confirmation per project. Older duplicate rows from
        # the previous history-based implementation are removed; audit events remain.
        db.execute("DELETE FROM buyer_confirmations WHERE project_id=? AND id<>?", (project_id,confirmation_id))
        db.execute("""INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at)
            VALUES(?,?,?,?,?,?)""",
            (actor,action,"project",project_id,json.dumps({
                "confirmation_id":confirmation_id,"buyer_name":payload.buyer_name.strip(),
                "channel":payload.channel,"status":payload.status,
                "budget_delivery_accepted":payload.budget_delivery_accepted
            }),now))
        saved = dict(db.execute("SELECT * FROM buyer_confirmations WHERE id=?", (confirmation_id,)).fetchone())
        _set_project_milestone(db, project_id, "buyer_confirmation",
            payload.status == "confirmed" and payload.budget_delivery_accepted == "yes",
            "Recorded buyer decision")
        _recalculate_project(db, project_id)
    return {"success":True,"confirmation":saved,"confirmations":[saved],"updated":bool(existing)}


@app.post("/api/projects/{project_id}/updates", status_code=201)
def add_project_daily_update(project_id: str, payload: ProjectDailyUpdatePayload, request: Request):
    allowed = {item["key"] for item in PROJECT_MILESTONE_TEMPLATE}
    invalid = sorted(set(payload.completed_milestones) - allowed)
    if invalid:
        raise HTTPException(status_code=422, detail="Unknown milestone key: " + ", ".join(invalid))
    now = _now()
    author = getattr(request.state, "auth_user", "") or "Workspace user"
    with connect() as db:
        project_row = db.execute("SELECT status FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project_row:
            raise HTTPException(status_code=404, detail="Project not found")
        if project_row["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed or archived. Daily updates are read-only.")
        db.execute("""INSERT INTO project_updates
            (project_id,author,update_type,status,progress_percent,field_notes,blockers,next_steps,
             completed_milestones_json,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (project_id,author,payload.update_type,payload.status,payload.progress_percent,
             payload.field_notes.strip(),payload.blockers.strip(),payload.next_steps.strip(),
             json.dumps(payload.completed_milestones),now))
        for key in payload.completed_milestones:
            _complete_project_milestone(db, project_id, key, "Daily team update")
        project_row = db.execute("SELECT status FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if project_row and project_row["status"] in ("completed","terminated"):
            raise HTTPException(status_code=409, detail="This project is closed or archived. Updates are read-only.")
        project = _project_overview(db, project_id)
    return {"success": True, "project": project}


@app.post("/api/projects/{project_id}/recalculate")
def recalculate_project_progress(project_id: str):
    with connect() as db:
        current = db.execute("SELECT status FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not current:
            raise HTTPException(status_code=404, detail="Project not found")
        if current["status"] in ("completed", "terminated"):
            raise HTTPException(status_code=409, detail="This project is closed or archived. Progress is read-only.")
        progress = _recalculate_project(db, project_id)
        project = _project_overview(db, project_id)
    return {"success": True, "progress": progress, "project": project}


@app.get("/api/dashboard")
def get_dashboard():
    return dashboard_module.dashboard()


@app.get("/api/analysis")
def get_dashboard_analysis(request_id: int):
    with dashboard_module.connect() as db:
        project_id = _require_request_buyer_confirmation(db, int(request_id))
        try:
            analysis = dashboard_module.analyse_request(request_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        if analysis.get("recommendation"):
            _complete_project_milestone(db, project_id, "bid_evaluation", "Completed quotation analysis")
            _recalculate_project(db, project_id)
        return analysis


@app.get("/welcome")
def welcome_page():
    return FileResponse(BASE_DIR / "static" / "welcome.html")


@app.get("/")
def index(request: Request):
    # Public front door: anonymous visitors get the landing page; only
    # sign-in, magic-link and authenticated sessions open the workspace.
    if (request.query_params.get("signin") or request.query_params.get("magic_token")
            or request.cookies.get(SESSION_COOKIE)):
        return FileResponse(BASE_DIR / "static" / "index.html")
    return FileResponse(BASE_DIR / "static" / "welcome.html")


@app.get("/billing")
def billing_page():
    return FileResponse(BASE_DIR / "static" / "billing.html")


@app.get("/manifest.webmanifest")
def web_app_manifest():
    return FileResponse(BASE_DIR / "static" / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def web_app_service_worker():
    return FileResponse(
        BASE_DIR / "static" / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

# --- Project job completion reports (before / after evidence) ---
@app.get("/api/projects/{project_id}/job-completion-report")
def get_job_completion_report(project_id: str):
    with connect() as db:
        project = db.execute("SELECT project_id FROM projects WHERE project_id=?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        db.execute("""CREATE TABLE IF NOT EXISTS project_job_completion_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL UNIQUE REFERENCES projects(project_id) ON DELETE CASCADE,
            report_json TEXT NOT NULL,
            before_photo_json TEXT,
            after_photo_json TEXT,
            status TEXT NOT NULL DEFAULT 'Draft',
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        row = db.execute("SELECT * FROM project_job_completion_reports WHERE project_id=?", (project_id,)).fetchone()
        report = None
        if row:
            report = json.loads(row["report_json"])
            report.update({"before_photo":json.loads(row["before_photo_json"]) if row["before_photo_json"] else None,
                           "after_photo":json.loads(row["after_photo_json"]) if row["after_photo_json"] else None,
                           "status":row["status"],"recorded_by":row["recorded_by"],
                           "created_at":row["created_at"],"updated_at":row["updated_at"]})
    return {"report":report}


@app.post("/api/projects/{project_id}/job-completion-report")
def save_job_completion_report(project_id: str, payload: dict, request: Request):
    allowed = ("job","job_date","location","equipment","purpose","initial_condition","work_carried_out",
               "final_condition","technician","supervisor","remarks")
    values = {key:str(payload.get(key,"") or "").strip() for key in allowed}
    status = str(payload.get("status","Draft"))
    if status not in ("Draft","Submitted"):
        raise HTTPException(status_code=422, detail="Report status must be Draft or Submitted.")
    for key in ("job","job_date","location","equipment","purpose","initial_condition","work_carried_out"):
        if status == "Submitted" and not values[key]:
            raise HTTPException(status_code=422, detail=f"{key.replace('_',' ').capitalize()} is required before submission.")
    def photo(value, label):
        if value is None: return None
        if not isinstance(value,dict) or not str(value.get("data_url","")).startswith("data:image/"):
            raise HTTPException(status_code=422, detail=f"Invalid {label} photograph.")
        data_url=str(value["data_url"])
        if len(data_url) > 7 * 1024 * 1024:
            raise HTTPException(status_code=413, detail=f"{label.capitalize()} photograph is too large. Maximum size is 5 MB.")
        mime=str(value.get("mime_type",""))
        if mime not in ("image/jpeg","image/png","image/webp") or not data_url.startswith("data:"+mime+";base64,"):
            raise HTTPException(status_code=422, detail=f"{label.capitalize()} photograph must be JPG, PNG or WebP.")
        return {"name":str(value.get("name",""))[:180],"mime_type":mime,"data_url":data_url}
    before=photo(payload.get("before_photo"),"before")
    after=photo(payload.get("after_photo"),"after")
    if status=="Submitted" and (not before or not after):
        raise HTTPException(status_code=422, detail="Both before and after photographs are required before submission.")
    now=_now(); actor=getattr(request.state,"auth_user","") or "Workspace user"
    with connect() as db:
        project=db.execute("SELECT project_id,status FROM projects WHERE project_id=?",(project_id,)).fetchone()
        if not project: raise HTTPException(status_code=404,detail="Project not found")
        if project["status"] == "terminated":
            raise HTTPException(status_code=409,detail="This project is archived. Job completion reports are read-only.")
        db.execute("""CREATE TABLE IF NOT EXISTS project_job_completion_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL UNIQUE REFERENCES projects(project_id) ON DELETE CASCADE,
            report_json TEXT NOT NULL,
            before_photo_json TEXT,
            after_photo_json TEXT,
            status TEXT NOT NULL DEFAULT 'Draft',
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        existing=db.execute("SELECT created_at FROM project_job_completion_reports WHERE project_id=?",(project_id,)).fetchone()
        created=existing["created_at"] if existing else now
        db.execute("""INSERT INTO project_job_completion_reports
            (project_id,report_json,before_photo_json,after_photo_json,status,recorded_by,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(project_id) DO UPDATE SET report_json=excluded.report_json,
            before_photo_json=excluded.before_photo_json,after_photo_json=excluded.after_photo_json,
            status=excluded.status,recorded_by=excluded.recorded_by,updated_at=excluded.updated_at""",
            (project_id,json.dumps(values),json.dumps(before) if before else None,json.dumps(after) if after else None,status,actor,created,now))
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
        db.execute("INSERT INTO audit_events(actor,action,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?,?)",
                   (actor,"submit_job_completion_report" if status=="Submitted" else "save_job_completion_report",
                    "project",project_id,json.dumps({"status":status,"job":values["job"]}),now))
        row=db.execute("SELECT * FROM project_job_completion_reports WHERE project_id=?",(project_id,)).fetchone()
        report=json.loads(row["report_json"])
        report.update({"before_photo":json.loads(row["before_photo_json"]) if row["before_photo_json"] else None,
                       "after_photo":json.loads(row["after_photo_json"]) if row["after_photo_json"] else None,
                       "status":row["status"],"recorded_by":row["recorded_by"],
                       "created_at":row["created_at"],"updated_at":row["updated_at"]})
    return {"success":True,"report":report}
