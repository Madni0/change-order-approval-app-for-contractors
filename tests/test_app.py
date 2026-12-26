"""Tests for the Change Order Approval App (run: pytest -q)."""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["CO_DB"] = str(ROOT / "tests" / "test.db")

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402

SIG = "data:image/png;base64," + "iVBORw0KGgo" * 10
NEW = {"title": "Add 2 pendant lights over island", "reason": "Homeowner request",
       "items": [{"label": "Pendant light, fitted", "qty": 2, "unit_price": 185},
                 {"label": "Electrician (hours)", "qty": 3, "unit_price": 90}],
       "days_added": 1}


@pytest.fixture()
def c():
    appmod.reset_db()
    return TestClient(appmod.app)


def make(c):
    r = c.post("/api/jobs/1/change-orders", json=NEW)
    assert r.status_code == 200
    return r.json()


def test_seed_totals(c):
    d = c.get("/api/jobs/1").json()
    assert d["original"] == "$48,500.00"
    assert d["approved_total"] == "$2,830.00"  # 1,850 + 620 + 4*90
    assert d["revised_contract"] == "$51,330.00"
    assert d["pending_count"] == 0


def test_create_sends_link_and_holds_work(c):
    info = make(c)
    assert info["amount"] == "$640.00" and info["number"] == 3
    out = c.get("/api/outbox").json()
    assert out[0]["channel"] == "sms" and info["link"] in out[0]["body"]
    d = c.get("/api/jobs/1").json()
    assert d["pending_count"] == 1 and d["revised_contract"] == "$51,330.00"  # not counted until signed


def test_view_marks_viewed_and_shows_new_total(c):
    info = make(c)
    v = c.get(f"/api/co/{info['token']}").json()
    assert v["change_order"]["status"] == "viewed"
    assert v["contract_if_signed"] == "$51,970.00"
    assert "signature_png" not in v["change_order"]
    fin_now = datetime.fromisoformat(v["finish_now"])
    assert datetime.fromisoformat(v["finish_if_signed"]) - fin_now == timedelta(days=1)


def test_approve_requires_consent_name_and_signature(c):
    info = make(c)
    t = info["token"]
    assert c.post(f"/api/co/{t}/approve", json={"signer_name": "Jordan Ellis", "signature": SIG,
                                                "consent": False}).status_code == 400
    assert c.post(f"/api/co/{t}/approve", json={"signer_name": "J", "signature": SIG,
                                                "consent": True}).status_code == 422
    assert c.post(f"/api/co/{t}/approve", json={"signer_name": "Jordan Ellis",
                                                "signature": "x" * 60, "consent": True}).status_code == 400


def test_approve_locks_and_updates_totals(c):
    info = make(c)
    r = c.post(f"/api/co/{info['token']}/approve",
               json={"signer_name": "Jordan Ellis", "signature": SIG, "consent": True})
    assert r.status_code == 200 and len(r.json()["record_hash"]) == 64
    d = c.get("/api/jobs/1").json()
    assert d["revised_contract"] == "$51,970.00" and d["pending_count"] == 0
    # second signature on the same link is refused
    assert c.post(f"/api/co/{info['token']}/approve",
                  json={"signer_name": "Jordan Ellis", "signature": SIG,
                        "consent": True}).status_code == 409
    # signed change orders cannot be edited
    assert c.put(f"/api/change-orders/{info['id']}", json=NEW).status_code == 409
    v = c.get(f"/api/change-orders/{info['id']}/verify").json()
    assert v["content_matches"] and v["signature_record_matches"]


def test_tampering_is_detected(c):
    info = make(c)
    c.post(f"/api/co/{info['token']}/approve",
           json={"signer_name": "Jordan Ellis", "signature": SIG, "consent": True})
    con = appmod.db()
    con.execute("UPDATE change_orders SET amount_cents=99900 WHERE id=?", (info["id"],))
    con.close()
    assert c.get(f"/api/change-orders/{info['id']}/verify").json()["content_matches"] is False


def test_revision_voids_old_link(c):
    info = make(c)
    new = dict(NEW, items=[{"label": "Pendant light, fitted", "qty": 2, "unit_price": 160}])
    r = c.put(f"/api/change-orders/{info['id']}", json=new).json()
    assert r["version"] == 2 and r["number"] == 3 and r["amount"] == "$320.00"
    assert c.get(f"/api/co/{info['token']}").json()["change_order"]["status"] == "void"
    assert c.post(f"/api/co/{info['token']}/approve",
                  json={"signer_name": "Jordan Ellis", "signature": SIG,
                        "consent": True}).status_code == 409


def test_decline_tells_office(c):
    info = make(c)
    assert c.post(f"/api/co/{info['token']}/decline", json={"reason": "Too expensive"}).json()["status"] == "declined"
    out = c.get("/api/outbox").json()
    assert out[0]["subject"].startswith("DECLINED")
    inv = c.get("/api/jobs/1/invoice").json()
    assert inv["total"] == "$51,330.00"
    assert inv["not_billed"][0]["status"] == "declined"


def test_invoice_only_signed(c):
    a = make(c)
    make(c)  # second one stays unsigned
    c.post(f"/api/co/{a['token']}/approve",
           json={"signer_name": "Jordan Ellis", "signature": SIG, "consent": True})
    inv = c.get("/api/jobs/1/invoice").json()
    assert len(inv["lines"]) == 4  # contract + 2 seeded + 1 new signed
    assert inv["total"] == "$51,970.00"
    assert len(inv["not_billed"]) == 1


def test_reminders_24h_then_72h_no_duplicates(c):
    info = make(c)
    base = datetime.now(timezone.utc)
    assert c.post("/api/run-reminders", params={"now": (base + timedelta(hours=2)).isoformat()}).json()["sent"] == []
    s1 = c.post("/api/run-reminders", params={"now": (base + timedelta(hours=25)).isoformat()}).json()["sent"]
    assert s1 == [{"co_id": info["id"], "level": 1}]
    assert c.post("/api/run-reminders", params={"now": (base + timedelta(hours=26)).isoformat()}).json()["sent"] == []
    s3 = c.post("/api/run-reminders", params={"now": (base + timedelta(hours=73)).isoformat()}).json()["sent"]
    assert s3 == [{"co_id": info["id"], "level": 2}]
    assert c.get("/api/outbox").json()[0]["subject"].startswith("UNSIGNED 72 h")


def test_unknown_link_404(c):
    assert c.get("/api/co/nope").status_code == 404
