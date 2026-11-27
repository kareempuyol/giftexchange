"""v13 活动时间体系测试：四个截止时间 + 自动抽签 + 公布门 + 发货/晒单提醒。

覆盖 Hubert 2026-11-18 定的产品决策：
1. 抽签截止到期自动抽，组织者可重抽，确认后才向参与者公布
2. 发货截止前 2 天/1 天提醒，到期提醒并标记逾期
3. 晒单截止仅催办
4. 时间粒度：日期+时间

复用 tests/test_member_status.py 的临时 SQLite + Flask test client 模式。
"""
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

import pytest

PASSWORD = "Pass123!"


@pytest.fixture(scope="module")
def ctx():
    saved_db = os.environ.get("DB_PATH")
    saved_jwt = os.environ.get("JWT_SECRET")
    tmp = tempfile.mkdtemp(prefix="gift_test_deadlines_v13_")
    os.environ["DB_PATH"] = os.path.join(tmp, "test.db")
    os.environ["JWT_SECRET"] = "test-secret-deadlines-v13"
    try:
        from wxcloudrun.database import init_schema  # noqa: E402

        init_schema()
        from wxcloudrun import app as flask_app  # noqa: E402

        flask_app.config["TESTING"] = True
        yield flask_app
    finally:
        if saved_db is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = saved_db
        if saved_jwt is None:
            os.environ.pop("JWT_SECRET", None)
        else:
            os.environ["JWT_SECRET"] = saved_jwt
        if saved_db and saved_db.startswith(tempfile.gettempdir()):
            try:
                from wxcloudrun.database import init_schema as _heal

                _heal()
            except Exception:
                pass


@pytest.fixture(scope="module")
def client(ctx):
    return ctx.test_client()


def register_and_login(client, name):
    r = client.post(
        "/api/auth/register",
        json={"username": name, "email": f"{name}@test.com", "password": PASSWORD},
    )
    assert r.status_code == 201, r.get_json()
    r = client.post("/api/auth/login", json={"username": name, "password": PASSWORD})
    assert r.status_code == 200, r.get_json()
    data = r.get_json()["data"]
    return {"Authorization": f"Bearer {data['token']}"}, data["user"]["id"]


def unique(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def create_event(client, headers, **fields):
    r = client.post("/api/events", json={"title": "v13 测试", **fields}, headers=headers)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["data"]["code"]


def join_event(client, headers, code):
    r = client.post(
        f"/api/events/{code}/join",
        json={"receiverName": "收", "phone": "13800000000", "address": "地址"},
        headers=headers,
    )
    assert r.status_code in (201, 400), r.get_json()


def notif_types(client, headers):
    r = client.get("/api/notifications", headers=headers)
    assert r.status_code == 200, r.get_json()
    data = r.get_json()["data"]
    items = data["items"] if isinstance(data, dict) else data
    return [n["type"] for n in items]


# ========== 迁移与序列化 ==========

def test_migration_v13_columns(client):
    """v13 四列存在且存量行为不变（draw_confirmed NULL=旧活动视为已公布）"""
    from wxcloudrun.database import DB

    with DB() as db:
        cols = {r["name"] for r in db.all("PRAGMA table_info(events)")}
    assert {"draw_deadline", "ship_deadline", "post_deadline", "draw_confirmed"} <= cols


def test_event_payload_has_deadline_fields(client):
    headers, _ = register_and_login(client, unique("payload"))
    code = create_event(client, headers)
    r = client.get(f"/api/events/{code}", headers=headers)
    data = r.get_json()["data"]
    assert data["signUpDeadline"] == ""
    assert data["drawDeadline"] == ""
    assert data["shipDeadline"] == ""
    assert data["postDeadline"] == ""
    assert data["drawConfirmed"] is True  # 未抽签不挡任何展示


# ========== deadlines API ==========

def test_deadlines_update_and_notify(client):
    """组织者改时间 → 读回一致 + 全员收到 deadline_changed（含 diff 文案）"""
    headers, owner_id = register_and_login(client, unique("dl_owner"))
    joiner_headers, joiner_id = register_and_login(client, unique("dl_joiner"))
    code = create_event(client, headers)
    join_event(client, joiner_headers, code)

    payload = {
        "signUpDeadline": "2027-01-10T20:00",
        "drawDeadline": "2027-01-11T20:00",
        "shipDeadline": "2027-01-20T20:00",
        "postDeadline": "2027-02-01T20:00",
    }
    r = client.put(f"/api/events/{code}/deadlines", json=payload, headers=headers)
    assert r.status_code == 200, r.get_json()
    data = r.get_json()["data"]
    assert data["drawDeadline"] == "2027-01-11T20:00"
    assert data["postDeadline"] == "2027-02-01T20:00"

    # 全员通知（组织者 + 加入者）都收到 deadline_changed
    for h in (headers, joiner_headers):
        assert "deadline_changed" in notif_types(client, h)


def test_deadlines_same_value_no_notify(client):
    """同值保存：时间安排未变化，不发新通知"""
    headers, _ = register_and_login(client, unique("dl_same"))
    code = create_event(client, headers)
    payload = {"signUpDeadline": "2027-01-10T20:00", "drawDeadline": "2027-01-11T20:00"}
    assert client.put(f"/api/events/{code}/deadlines", json=payload, headers=headers).status_code == 200
    before = notif_types(client, headers).count("deadline_changed")
    r = client.put(f"/api/events/{code}/deadlines", json=payload, headers=headers)
    assert r.status_code == 200
    assert r.get_json()["message"] == "时间安排未变化"
    assert notif_types(client, headers).count("deadline_changed") == before


def test_deadlines_validation(client):
    """非法格式 400；顺序颠倒 400；非组织者 403"""
    headers, _ = register_and_login(client, unique("dl_val"))
    other_headers, _ = register_and_login(client, unique("dl_other"))
    code = create_event(client, headers)

    r = client.put(f"/api/events/{code}/deadlines", json={"drawDeadline": "not-a-date"}, headers=headers)
    assert r.status_code == 400

    r = client.put(
        f"/api/events/{code}/deadlines",
        json={"signUpDeadline": "2027-01-10T20:00", "drawDeadline": "2027-01-09T20:00"},
        headers=headers,
    )
    assert r.status_code == 400  # 报名截止晚于抽签截止

    r = client.put(f"/api/events/{code}/deadlines", json={"drawDeadline": "2027-01-11T20:00"}, headers=other_headers)
    assert r.status_code == 403


def test_deadlines_clear_allowed(client):
    """清空某时间（=不设截止）合法"""
    headers, _ = register_and_login(client, unique("dl_clear"))
    code = create_event(client, headers)
    assert client.put(
        f"/api/events/{code}/deadlines", json={"shipDeadline": "2027-01-20T20:00"}, headers=headers
    ).status_code == 200
    r = client.put(f"/api/events/{code}/deadlines", json={"shipDeadline": ""}, headers=headers)
    assert r.status_code == 200
    assert r.get_json()["data"]["shipDeadline"] == ""


# ========== 公布门 ==========

def test_draw_gate_pending_then_confirm(client):
    """抽签 → 公布前 my-match 403 → 确认公布 → 可见 + 全员 draw_result 通知"""
    owner_headers, _ = register_and_login(client, unique("gate_o"))
    code = create_event(client, owner_headers)
    for i in range(2):
        h, _ = register_and_login(client, unique(f"gate_j{i}"))
        join_event(client, h, code)

    r = client.post(f"/api/events/{code}/draw", json={}, headers=owner_headers)
    assert r.status_code == 200, r.get_json()

    # 公布前：my-match 403（连组织者也不可见送礼对象）
    r = client.get(f"/api/events/{code}/my-match", headers=owner_headers)
    assert r.status_code == 403
    detail = client.get(f"/api/events/{code}", headers=owner_headers).get_json()["data"]
    assert detail["drawConfirmed"] is False

    # 确认公布（幂等：再点一次也成功但不重复通知）
    r = client.post(f"/api/events/{code}/draw/confirm", headers=owner_headers)
    assert r.status_code == 200, r.get_json()
    r = client.post(f"/api/events/{code}/draw/confirm", headers=owner_headers)
    assert r.status_code == 200

    detail = client.get(f"/api/events/{code}", headers=owner_headers).get_json()["data"]
    assert detail["drawConfirmed"] is True
    r = client.get(f"/api/events/{code}/my-match", headers=owner_headers)
    assert r.status_code == 200
    assert "draw_result" in notif_types(client, owner_headers)


def test_redraw_silent_before_publish(client):
    """公布前重抽静默（参与者不知道抽过）；公布后重抽才通知 draw_redraw"""
    owner_headers, _ = register_and_login(client, unique("rd_o"))
    joiner_headers, _ = register_and_login(client, unique("rd_j"))
    code = create_event(client, owner_headers)
    join_event(client, joiner_headers, code)
    h2, _ = register_and_login(client, unique("rd_j2"))
    join_event(client, h2, code)

    assert client.post(f"/api/events/{code}/draw", json={}, headers=owner_headers).status_code == 200
    assert client.post(f"/api/events/{code}/redraw", json={}, headers=owner_headers).status_code == 200
    assert "draw_redraw" not in notif_types(client, joiner_headers)

    assert client.post(f"/api/events/{code}/draw/confirm", headers=owner_headers).status_code == 200
    assert client.post(f"/api/events/{code}/redraw", json={}, headers=owner_headers).status_code == 200
    assert "draw_redraw" in notif_types(client, joiner_headers)


def test_legacy_drawn_event_stays_visible(client):
    """兼容性：draw_confirmed=NULL 的旧式抽签结果照常可见（存量行为不回归）"""
    owner_headers, _ = register_and_login(client, unique("legacy_o"))
    joiner_headers, _ = register_and_login(client, unique("legacy_j"))
    code = create_event(client, owner_headers)
    join_event(client, joiner_headers, code)
    h2, _ = register_and_login(client, unique("legacy_j2"))
    join_event(client, h2, code)
    assert client.post(f"/api/events/{code}/draw", json={}, headers=owner_headers).status_code == 200

    from wxcloudrun.database import DB

    with DB() as db:
        db.execute("UPDATE events SET draw_confirmed = NULL WHERE code = ?", (code,))
    r = client.get(f"/api/events/{code}/my-match", headers=owner_headers)
    assert r.status_code == 200


# ========== 自动抽签（jobs） ==========

def _past(hours_ago=1):
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _future(hours_later=1):
    return (datetime.now(timezone.utc) + timedelta(hours=hours_later)).strftime("%Y-%m-%dT%H:%M:%S")


def test_auto_draw_on_deadline(client):
    """抽签截止到期：自动抽 → 待确认（my-match 403）→ 组织者收到 draw_auto"""
    owner_headers, _ = register_and_login(client, unique("auto_o"))
    code = create_event(client, owner_headers)
    for i in range(2):
        h, _ = register_and_login(client, unique(f"auto_j{i}"))
        join_event(client, h, code)
    r = client.put(f"/api/events/{code}/deadlines", json={"drawDeadline": _past()}, headers=owner_headers)
    assert r.status_code == 200, r.get_json()

    from wxcloudrun.jobs import _scan
    from wxcloudrun.database import DB

    with DB() as db:
        _scan(db, datetime.now(timezone.utc))

    detail = client.get(f"/api/events/{code}", headers=owner_headers).get_json()["data"]
    assert detail["status"] == "drawn"
    assert detail["drawConfirmed"] is False  # 公布门生效
    assert client.get(f"/api/events/{code}/my-match", headers=owner_headers).status_code == 403
    assert "draw_auto" in notif_types(client, owner_headers)


def test_auto_draw_skips_before_deadline(client):
    """抽签截止未到：不自动抽"""
    owner_headers, _ = register_and_login(client, unique("skip_o"))
    code = create_event(client, owner_headers)
    for i in range(2):
        h, _ = register_and_login(client, unique(f"skip_j{i}"))
        join_event(client, h, code)
    assert client.put(f"/api/events/{code}/deadlines", json={"drawDeadline": _future(48)}, headers=owner_headers).status_code == 200

    from wxcloudrun.jobs import _scan
    from wxcloudrun.database import DB

    with DB() as db:
        _scan(db, datetime.now(timezone.utc))
    detail = client.get(f"/api/events/{code}", headers=owner_headers).get_json()["data"]
    assert detail["status"] == "open"


def test_auto_draw_fails_notifies_once(client):
    """人数不足：draw_auto_failed 通知组织者且不去重（只发一次）"""
    owner_headers, _ = register_and_login(client, unique("fail_o"))
    code = create_event(client, owner_headers)  # 只有组织者 1 人
    assert client.put(f"/api/events/{code}/deadlines", json={"drawDeadline": _past()}, headers=owner_headers).status_code == 200

    from wxcloudrun.jobs import _scan
    from wxcloudrun.database import DB

    for _ in range(2):
        with DB() as db:
            _scan(db, datetime.now(timezone.utc))
    assert notif_types(client, owner_headers).count("draw_auto_failed") == 1


# ========== 发货/晒单提醒 + 逾期 ==========

def test_ship_reminders_and_overdue(client):
    """发货截止前 48h/24h 逐人提醒未发货者；到期 ship_overdue + participants overdue 标记"""
    owner_headers, _ = register_and_login(client, unique("ship_o"))
    joiner_headers, _ = register_and_login(client, unique("ship_j"))
    code = create_event(client, owner_headers)
    join_event(client, joiner_headers, code)
    h2, _ = register_and_login(client, unique("ship_j2"))
    join_event(client, h2, code)
    assert client.post(f"/api/events/{code}/draw", json={}, headers=owner_headers).status_code == 200
    assert client.post(f"/api/events/{code}/draw/confirm", headers=owner_headers).status_code == 200

    # 截止剩 30 小时 → 48h 档窗口
    assert client.put(
        f"/api/events/{code}/deadlines", json={"shipDeadline": _future(30)}, headers=owner_headers
    ).status_code == 200

    from wxcloudrun.jobs import _scan
    from wxcloudrun.database import DB

    with DB() as db:
        _scan(db, datetime.now(timezone.utc))
    assert "ship_due_48h" in notif_types(client, joiner_headers)

    # 到期 → ship_overdue + 逾期标记
    assert client.put(
        f"/api/events/{code}/deadlines", json={"shipDeadline": _past()}, headers=owner_headers
    ).status_code == 200
    with DB() as db:
        _scan(db, datetime.now(timezone.utc))
    assert "ship_overdue" in notif_types(client, joiner_headers)

    r = client.get(f"/api/events/{code}/participants", headers=owner_headers)
    rows = r.get_json()["data"]["participants"]
    overdue_ids = [p["userId"] for p in rows if p["overdue"]]
    assert len(overdue_ids) >= 2  # 两个送礼人都没发货


def test_post_reminders_only(client):
    """晒单截止：逐人提醒未晒图者；到期 post_overdue（仅催办，活动不自动完结）"""
    owner_headers, _ = register_and_login(client, unique("post_o"))
    joiner_headers, _ = register_and_login(client, unique("post_j"))
    code = create_event(client, owner_headers)
    join_event(client, joiner_headers, code)
    h2, _ = register_and_login(client, unique("post_j2"))
    join_event(client, h2, code)
    assert client.post(f"/api/events/{code}/draw", json={}, headers=owner_headers).status_code == 200
    assert client.post(f"/api/events/{code}/draw/confirm", headers=owner_headers).status_code == 200
    assert client.put(
        f"/api/events/{code}/deadlines", json={"postDeadline": _past()}, headers=owner_headers
    ).status_code == 200

    from wxcloudrun.jobs import _scan
    from wxcloudrun.database import DB

    with DB() as db:
        _scan(db, datetime.now(timezone.utc))
    assert "post_overdue" in notif_types(client, joiner_headers)
    detail = client.get(f"/api/events/{code}", headers=owner_headers).get_json()["data"]
    assert detail["status"] == "drawn"  # 不自动完结


# ========== 人均预算编辑（v14 语义：budget = 人均） ==========

def test_budget_update_and_notify(client):
    """组织者改人均预算 → 读回一致 + 全员 budget_changed 通知"""
    owner_headers, _ = register_and_login(client, unique("bg_o"))
    joiner_headers, _ = register_and_login(client, unique("bg_j"))
    code = create_event(client, owner_headers)
    join_event(client, joiner_headers, code)

    r = client.put(f"/api/events/{code}/budget", json={"budget": 300}, headers=owner_headers)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["data"]["budget"] == 300

    detail = client.get(f"/api/events/{code}", headers=owner_headers).get_json()["data"]
    assert detail["budget"] == 300
    for h in (owner_headers, joiner_headers):
        assert "budget_changed" in notif_types(client, h)


def test_budget_same_value_no_notify(client):
    """同值保存：预算未变化，不发通知"""
    headers, _ = register_and_login(client, unique("bg_same"))
    code = create_event(client, headers, budget=200)
    r = client.put(f"/api/events/{code}/budget", json={"budget": 200}, headers=headers)
    assert r.status_code == 200
    assert r.get_json()["message"] == "预算未变化"
    assert notif_types(client, headers).count("budget_changed") == 0


def test_budget_permissions_and_validation(client):
    """非组织者 403；负数/超上限 400"""
    owner_headers, _ = register_and_login(client, unique("bg_perm_o"))
    other_headers, _ = register_and_login(client, unique("bg_perm_x"))
    code = create_event(client, owner_headers)

    assert client.put(f"/api/events/{code}/budget", json={"budget": 100}, headers=other_headers).status_code == 403
    assert client.put(f"/api/events/{code}/budget", json={"budget": -1}, headers=owner_headers).status_code == 400
    assert client.put(f"/api/events/{code}/budget", json={"budget": 100001}, headers=owner_headers).status_code == 400
