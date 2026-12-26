"""Change Order Approval App for Contractors (open-source demo).

The crew writes a change order on site, the homeowner opens a link on their
phone (no login), sees exactly what changes, what it costs and what it does
to the finish date, and signs with a finger. The signed version is locked
(SHA-256), the office dashboard updates live, and the final invoice is built
only from signed change orders.

Messages (SMS/email) are SIMULATED in an outbox unless N8N_WEBHOOK_URL is set.
All sample data is fictional.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
DB_PATH = Path(os.environ.get("CO_DB", BASE / "change_orders.db"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://127.0.0.1:8000")
N8N_WEBHOOK_URL = os.environ.get("N8N_WEBHOOK_URL", "")
CURRENCY = os.environ.get("CURRENCY", "$")  # "$", "£" or "€"
REMINDER_HOURS = (24, 72)

_lock = threading.Lock()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}{CURRENCY}{abs(cents) / 100:,.2f}"


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, name TEXT, company TEXT, client_name TEXT,
  client_phone TEXT, client_email TEXT, address TEXT,
  contract_cents INTEGER, finish_date TEXT
);
CREATE TABLE IF NOT EXISTS change_orders (
  id INTEGER PRIMARY KEY, job_id INTEGER, number INTEGER, version INTEGER,
  title TEXT, reason TEXT, items_json TEXT, amount_cents INTEGER,
  days_added INTEGER, status TEXT, token TEXT UNIQUE, created_by TEXT,
  created_at TEXT, sent_at TEXT, viewed_at TEXT, decided_at TEXT,
  signer_name TEXT, signature_sha TEXT, signature_png TEXT,
  decline_reason TEXT, content_hash TEXT, record_hash TEXT,
  signer_ip TEXT, signer_ua TEXT, reminders_sent INTEGER DEFAULT 0,
  replaced_by INTEGER
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, co_id INTEGER, at TEXT, type TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, at TEXT, channel TEXT, to_addr TEXT,
  subject TEXT, body TEXT
);
"""


def init_db(seed: bool = True) -> None:
    con = db()
    con.executescript(SCHEMA)
    if seed and con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0:
        seed_demo(con)
    con.close()


def reset_db() -> None:
    con = db()
    con.executescript(
        "DROP TABLE IF EXISTS jobs; DROP TABLE IF EXISTS change_orders;"
        "DROP TABLE IF EXISTS events; DROP TABLE IF EXISTS outbox;"
    )
    con.executescript(SCHEMA)
    seed_demo(con)
    con.close()


# ---------------------------------------------------------------- helpers
def content_snapshot(job: sqlite3.Row, co: dict) -> dict:
    """Exactly what the homeowner is shown; hashed so the signed version is provable."""
    return {
        "job": job["name"],
        "address": job["address"],
        "number": co["number"],
        "version": co["version"],
        "title": co["title"],
        "reason": co["reason"],
        "items": co["items"],
        "amount_cents": co["amount_cents"],
        "days_added": co["days_added"],
        "currency": CURRENCY,
    }


def sha(obj) -> str:
    data = obj if isinstance(obj, (bytes, str)) else json.dumps(obj, sort_keys=True)
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def add_event(con, co_id: int, typ: str, detail: str = "", at: Optional[datetime] = None):
    con.execute(
        "INSERT INTO events (co_id, at, type, detail) VALUES (?,?,?,?)",
        (co_id, iso(at or now_utc()), typ, detail),
    )


def send_message(con, channel: str, to: str, subject: str, body: str, payload: dict):
    """Simulated outbox; also forwards to n8n if N8N_WEBHOOK_URL is set."""
    con.execute(
        "INSERT INTO outbox (at, channel, to_addr, subject, body) VALUES (?,?,?,?,?)",
        (iso(now_utc()), channel, to, subject, body),
    )
    if N8N_WEBHOOK_URL:
        def post():
            try:
                req = urllib.request.Request(
                    N8N_WEBHOOK_URL,
                    data=json.dumps({"channel": channel, "to": to, "subject": subject,
                                     "body": body, **payload}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                urllib.request.urlopen(req, timeout=5)
            except Exception:
                pass
        threading.Thread(target=post, daemon=True).start()


def row_to_co(r: sqlite3.Row, public: bool = False) -> dict:
    d = dict(r)
    d["items"] = json.loads(d.pop("items_json"))
    d["amount"] = money(d["amount_cents"])
    if public:
        for k in ("signer_ip", "signer_ua", "signature_png", "created_by"):
            d.pop(k, None)
    return d


def job_summary(con, job_id: int) -> dict:
    job = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise HTTPException(404, "job not found")
    cos = [row_to_co(r) for r in con.execute(
        "SELECT * FROM change_orders WHERE job_id=? ORDER BY number, version", (job_id,))]
    approved = [c for c in cos if c["status"] == "approved"]
    pending = [c for c in cos if c["status"] in ("sent", "viewed")]
    approved_cents = sum(c["amount_cents"] for c in approved)
    days = sum(c["days_added"] for c in approved)
    finish = datetime.fromisoformat(job["finish_date"]).date() + timedelta(days=days)
    for c in cos:
        c["events"] = [dict(e) for e in con.execute(
            "SELECT at, type, detail FROM events WHERE co_id=? ORDER BY id", (c["id"],))]
        c.pop("signature_png", None)
        c["has_signature"] = bool(c.get("signature_sha"))
    return {
        "job": dict(job),
        "currency": CURRENCY,
        "original": money(job["contract_cents"]),
        "approved_total": money(approved_cents),
        "pending_total": money(sum(c["amount_cents"] for c in pending)),
        "pending_count": len(pending),
        "revised_contract": money(job["contract_cents"] + approved_cents),
        "revised_contract_cents": job["contract_cents"] + approved_cents,
        "original_finish": job["finish_date"],
        "revised_finish": finish.isoformat(),
        "change_orders": cos,
    }


def compute_items(items: list) -> tuple[list, int]:
    out, total = [], 0
    for it in items:
        cents = round(it["qty"] * it["unit_price"] * 100)
        total += cents
        out.append({"label": it["label"], "qty": it["qty"],
                    "unit_price": it["unit_price"], "line_cents": cents,
                    "line": money(cents)})
    return out, total


def create_co(con, job_id: int, title: str, reason: str, items: list, days_added: int,
              created_by: str, number: Optional[int] = None, version: int = 1,
              at: Optional[datetime] = None) -> dict:
    job = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise HTTPException(404, "job not found")
    if number is None:
        number = (con.execute("SELECT MAX(number) FROM change_orders WHERE job_id=?",
                              (job_id,)).fetchone()[0] or 0) + 1
    items_out, amount = compute_items(items)
    at = at or now_utc()
    co = {"number": number, "version": version, "title": title, "reason": reason,
          "items": items_out, "amount_cents": amount, "days_added": days_added}
    chash = sha(content_snapshot(job, co))
    token = secrets.token_urlsafe(12)
    cur = con.execute(
        """INSERT INTO change_orders (job_id, number, version, title, reason, items_json,
        amount_cents, days_added, status, token, created_by, created_at, sent_at,
        content_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (job_id, number, version, title, reason, json.dumps(items_out), amount,
         days_added, "sent", token, created_by, iso(at), iso(at), chash),
    )
    co_id = cur.lastrowid
    add_event(con, co_id, "created", f"by {created_by}", at)
    link = f"{PUBLIC_URL}/co/{token}"
    add_event(con, co_id, "sent", f"text + email to {job['client_name']}", at)
    send_message(con, "sms", job["client_phone"],
                 f"Change order #{number}",
                 f"{job['company']}: change order #{number} for your {job['name'].lower()} "
                 f"({title}, {money(amount)}). Review and sign before we start it: {link}",
                 {"event": "change_order.sent", "link": link, "co_id": co_id})
    return {"id": co_id, "token": token, "link": link, "content_hash": chash,
            "amount": money(amount), "number": number, "version": version}


def seed_demo(con) -> None:
    """Fictional job and two earlier change orders (signed in the past)."""
    now = now_utc()
    finish = (now + timedelta(days=24)).date().isoformat()
    con.execute(
        """INSERT INTO jobs (id, name, company, client_name, client_phone, client_email,
        address, contract_cents, finish_date) VALUES (1,?,?,?,?,?,?,?,?)""",
        ("Kitchen remodel", "Oakline Remodeling (fictional)", "Jordan Ellis",
         "+1 555 0100 (sample)", "jordan.ellis@example.com",
         "14 Birchwood Lane (sample address)", 4_850_000, finish),
    )
    past = [
        (12, "Quartz countertop upgrade", "Homeowner chose quartz instead of laminate.",
         [{"label": "Quartz countertop (upgrade difference)", "qty": 1, "unit_price": 1850}], 0),
        (5, "Replace subfloor under sink", "Water damage found after removing old cabinets.",
         [{"label": "Subfloor repair, 3/4 in. plywood", "qty": 1, "unit_price": 620},
          {"label": "Labour (hours)", "qty": 4, "unit_price": 90}], 1),
    ]
    for days_ago, title, reason, items, days in past:
        t = now - timedelta(days=days_ago, hours=3)
        info = create_co(con, 1, title, reason, items, days, "Sam (site lead)", at=t)
        signed = t + timedelta(hours=2, minutes=14)
        sig = sha(f"sample-signature-{title}")
        rec = sha(info["content_hash"] + "Jordan Ellis" + iso(signed) + sig)
        con.execute(
            """UPDATE change_orders SET status='approved', viewed_at=?, decided_at=?,
            signer_name='Jordan Ellis', signature_sha=?, record_hash=?, signer_ip='sample',
            signer_ua='sample' WHERE id=?""",
            (iso(t + timedelta(hours=1)), iso(signed), sig, rec, info["id"]))
        add_event(con, info["id"], "viewed", "opened link", t + timedelta(hours=1))
        add_event(con, info["id"], "approved", "signed by Jordan Ellis", signed)
    con.execute("DELETE FROM outbox")


# ---------------------------------------------------------------- API
class Item(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    qty: float = Field(gt=0, le=10000)
    unit_price: float = Field(ge=-1_000_000, le=1_000_000)


class NewCO(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    reason: str = Field(default="", max_length=500)
    items: List[Item] = Field(min_length=1, max_length=30)
    days_added: int = Field(default=0, ge=-60, le=365)
    created_by: str = Field(default="Site lead", max_length=60)


class Approve(BaseModel):
    signer_name: str = Field(min_length=2, max_length=80)
    signature: str = Field(min_length=50)  # data:image/png;base64,...
    consent: bool


class Decline(BaseModel):
    reason: str = Field(default="", max_length=500)


app = FastAPI(title="Change Order Approval App for Contractors")
init_db()


@app.get("/api/jobs/{job_id}")
def get_job(job_id: int):
    con = db()
    try:
        return job_summary(con, job_id)
    finally:
        con.close()


@app.post("/api/jobs/{job_id}/change-orders")
def new_change_order(job_id: int, body: NewCO):
    t0 = time.perf_counter()
    with _lock:
        con = db()
        try:
            con.execute("BEGIN IMMEDIATE")
            info = create_co(con, job_id, body.title, body.reason,
                             [i.model_dump() for i in body.items], body.days_added,
                             body.created_by)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()
    info["processing_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return info


@app.put("/api/change-orders/{co_id}")
def revise_change_order(co_id: int, body: NewCO):
    """Edits never change what was sent: a new version is issued, the old link is voided."""
    with _lock:
        con = db()
        try:
            con.execute("BEGIN IMMEDIATE")
            old = con.execute("SELECT * FROM change_orders WHERE id=?", (co_id,)).fetchone()
            if not old:
                raise HTTPException(404, "change order not found")
            if old["status"] == "approved":
                raise HTTPException(409, "signed change orders are locked; create a new change order")
            if old["status"] in ("void",):
                raise HTTPException(409, "this version was already replaced")
            info = create_co(con, old["job_id"], body.title, body.reason,
                             [i.model_dump() for i in body.items], body.days_added,
                             body.created_by, number=old["number"],
                             version=old["version"] + 1)
            con.execute("UPDATE change_orders SET status='void', replaced_by=? WHERE id=?",
                        (info["id"], co_id))
            add_event(con, co_id, "replaced", f"by version {info['version']}")
            con.execute("COMMIT")
            return info
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()


def _by_token(con, token: str) -> sqlite3.Row:
    r = con.execute("SELECT * FROM change_orders WHERE token=?", (token,)).fetchone()
    if not r:
        raise HTTPException(404, "link not found")
    return r


@app.get("/api/co/{token}")
def public_view(token: str):
    con = db()
    try:
        r = _by_token(con, token)
        if r["status"] == "sent":
            t = now_utc()
            con.execute("UPDATE change_orders SET status='viewed', viewed_at=? WHERE id=?",
                        (iso(t), r["id"]))
            add_event(con, r["id"], "viewed", "homeowner opened the link", t)
            r = _by_token(con, token)
        summary = job_summary(con, r["job_id"])
        co = row_to_co(r, public=True)
        job = summary["job"]
        new_total = summary["revised_contract_cents"] + (
            co["amount_cents"] if co["status"] in ("sent", "viewed") else 0)
        finish = datetime.fromisoformat(summary["revised_finish"]).date()
        if co["status"] in ("sent", "viewed"):
            finish += timedelta(days=co["days_added"])
        return {
            "company": job["company"], "job": job["name"], "client": job["client_name"],
            "address": job["address"], "change_order": co,
            "contract_now": summary["revised_contract"],
            "contract_if_signed": money(new_total),
            "finish_now": summary["revised_finish"],
            "finish_if_signed": finish.isoformat(),
        }
    finally:
        con.close()


@app.post("/api/co/{token}/approve")
def approve(token: str, body: Approve, request: Request):
    if not body.consent:
        raise HTTPException(400, "consent to sign electronically is required")
    if not body.signature.startswith("data:image/png;base64,"):
        raise HTTPException(400, "signature must be a PNG data URL")
    t0 = time.perf_counter()
    with _lock:
        con = db()
        try:
            con.execute("BEGIN IMMEDIATE")
            r = _by_token(con, token)
            if r["status"] not in ("sent", "viewed"):
                raise HTTPException(409, f"this change order is already {r['status']}")
            job = con.execute("SELECT * FROM jobs WHERE id=?", (r["job_id"],)).fetchone()
            co = row_to_co(r)
            # the content the homeowner signs must still match what was sent
            if sha(content_snapshot(job, co)) != r["content_hash"]:
                raise HTTPException(409, "content changed after sending")
            t = now_utc()
            sig = sha(body.signature)
            rec = sha(r["content_hash"] + body.signer_name + iso(t) + sig)
            con.execute(
                """UPDATE change_orders SET status='approved', decided_at=?, signer_name=?,
                signature_sha=?, signature_png=?, record_hash=?, signer_ip=?, signer_ua=?
                WHERE id=?""",
                (iso(t), body.signer_name, sig, body.signature, rec,
                 request.client.host if request.client else "",
                 request.headers.get("user-agent", "")[:200], r["id"]))
            add_event(con, r["id"], "approved", f"signed by {body.signer_name}", t)
            send_message(con, "email", job["client_email"],
                         f"Signed copy: change order #{r['number']}",
                         f"Thanks {body.signer_name}. You signed change order #{r['number']} "
                         f"({r['title']}, {money(r['amount_cents'])}). Record {rec[:12]}.",
                         {"event": "change_order.approved", "co_id": r["id"]})
            send_message(con, "email", "office@oakline.example",
                         f"APPROVED: change order #{r['number']} - {job['name']}",
                         f"{body.signer_name} signed #{r['number']} ({money(r['amount_cents'])}). "
                         "Crew can start this change.",
                         {"event": "change_order.approved.office", "co_id": r["id"]})
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()
    return {"status": "approved", "record_hash": rec, "signed_at": iso(t),
            "processing_ms": round((time.perf_counter() - t0) * 1000, 2)}


@app.post("/api/co/{token}/decline")
def decline(token: str, body: Decline):
    with _lock:
        con = db()
        try:
            con.execute("BEGIN IMMEDIATE")
            r = _by_token(con, token)
            if r["status"] not in ("sent", "viewed"):
                raise HTTPException(409, f"this change order is already {r['status']}")
            t = now_utc()
            con.execute("UPDATE change_orders SET status='declined', decided_at=?, "
                        "decline_reason=? WHERE id=?", (iso(t), body.reason, r["id"]))
            add_event(con, r["id"], "declined", body.reason or "no reason given", t)
            send_message(con, "email", "office@oakline.example",
                         f"DECLINED: change order #{r['number']}",
                         f"Homeowner declined: {body.reason or 'no reason given'}. Do not start this change.",
                         {"event": "change_order.declined", "co_id": r["id"]})
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()
    return {"status": "declined"}


@app.get("/api/change-orders/{co_id}/verify")
def verify(co_id: int):
    """Recompute the hash of what the homeowner was shown and compare."""
    con = db()
    try:
        r = con.execute("SELECT * FROM change_orders WHERE id=?", (co_id,)).fetchone()
        if not r:
            raise HTTPException(404, "change order not found")
        job = con.execute("SELECT * FROM jobs WHERE id=?", (r["job_id"],)).fetchone()
        ok_content = sha(content_snapshot(job, row_to_co(r))) == r["content_hash"]
        ok_record = None
        if r["status"] == "approved":
            ok_record = sha(r["content_hash"] + r["signer_name"] + r["decided_at"]
                            + r["signature_sha"]) == r["record_hash"]
        return {"content_matches": ok_content, "signature_record_matches": ok_record,
                "content_hash": r["content_hash"], "record_hash": r["record_hash"]}
    finally:
        con.close()


@app.get("/api/jobs/{job_id}/invoice")
def invoice(job_id: int):
    """Final invoice lines come ONLY from the contract and signed change orders."""
    con = db()
    try:
        s = job_summary(con, job_id)
        lines = [{"label": "Original contract", "amount": s["original"], "ref": "contract"}]
        for c in s["change_orders"]:
            if c["status"] == "approved":
                lines.append({"label": f"Change order #{c['number']}: {c['title']}",
                              "amount": c["amount"],
                              "ref": f"signed {c['decided_at'][:10]} by {c['signer_name']} "
                                     f"(record {c['record_hash'][:10]})"})
        not_billed = [{"label": f"#{c['number']} {c['title']}", "status": c["status"],
                       "amount": c["amount"]}
                      for c in s["change_orders"] if c["status"] in ("sent", "viewed", "declined")]
        return {"job": s["job"]["name"], "client": s["job"]["client_name"],
                "lines": lines, "total": s["revised_contract"], "not_billed": not_billed}
    finally:
        con.close()


@app.post("/api/run-reminders")
def run_reminders(now: Optional[str] = None):
    """Call hourly (n8n Schedule). 24 h unsigned -> reminder; 72 h -> office alert."""
    t = datetime.fromisoformat(now) if now else now_utc()
    sent = []
    with _lock:
        con = db()
        try:
            for r in con.execute("SELECT c.*, j.client_phone, j.client_name, j.name AS jname "
                                 "FROM change_orders c JOIN jobs j ON j.id=c.job_id "
                                 "WHERE c.status IN ('sent','viewed')").fetchall():
                age_h = (t - datetime.fromisoformat(r["sent_at"])).total_seconds() / 3600
                level = sum(1 for h in REMINDER_HOURS if age_h >= h)
                if level > r["reminders_sent"]:
                    if level == 1:
                        send_message(con, "sms", r["client_phone"],
                                     f"Reminder: change order #{r['number']}",
                                     f"Reminder: change order #{r['number']} ({r['title']}) is waiting "
                                     f"for your signature: {PUBLIC_URL}/co/{r['token']}",
                                     {"event": "change_order.reminder", "co_id": r["id"]})
                    else:
                        send_message(con, "email", "office@oakline.example",
                                     f"UNSIGNED 72 h: change order #{r['number']}",
                                     f"{r['client_name']} has not signed #{r['number']} for "
                                     f"{r['jname']}. Call before the crew does this work.",
                                     {"event": "change_order.overdue", "co_id": r["id"]})
                    con.execute("UPDATE change_orders SET reminders_sent=? WHERE id=?",
                                (level, r["id"]))
                    add_event(con, r["id"], "reminder", f"level {level}", t)
                    sent.append({"co_id": r["id"], "level": level})
        finally:
            con.close()
    return {"sent": sent}


@app.post("/api/inbound")
def inbound(body: NewCO):
    """For n8n: create + send a change order from a form/email/WhatsApp flow."""
    return new_change_order(1, body)


@app.get("/api/outbox")
def outbox():
    con = db()
    try:
        return [dict(r) for r in con.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 50")]
    finally:
        con.close()


@app.post("/api/reset")
def reset():
    with _lock:
        reset_db()
    return {"ok": True}


# ---------------------------------------------------------------- pages
@app.get("/", response_class=HTMLResponse)
def dashboard_page():
    return FileResponse(STATIC / "dashboard.html")


@app.get("/new", response_class=HTMLResponse)
def new_page():
    return FileResponse(STATIC / "new.html")


@app.get("/co/{token}", response_class=HTMLResponse)
def homeowner_page(token: str):
    return FileResponse(STATIC / "sign.html")


@app.get("/invoice", response_class=HTMLResponse)
def invoice_page():
    return FileResponse(STATIC / "invoice.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
