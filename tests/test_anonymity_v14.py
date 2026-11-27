"""单向匿名（v14）：送礼人知道送谁，收礼人在送礼阶段不知道谁送；晒单可猜；
全员晒单完成后统一揭晓。

产品决策（Hubert 2026-11-27）：单向匿名 + 晒单猜测 + 统一揭晓。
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
    tmp = tempfile.mkdtemp(prefix="gift_test_anon_v14_")
    os.environ["DB_PATH"] = os.path.join(tmp, "test.db")
    os.environ["JWT_SECRET"] = "test-secret-anon-v14"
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
    r = client.post("/api/auth/register", json={"username": name, "email": f"{name}@test.com", "password": PASSWORD})
    assert r.status_code == 201, r.get_json()
    r = client.post("/api/auth/login", json={"username": name, "password": PASSWORD})
    assert r.status_code == 200, r.get_json()
    d = r.get_json()["data"]
    return {"Authorization": f"Bearer {d['token']}"}, d["user"]["id"]


def unique(p):
    return f"{p}_{uuid.uuid4().hex[:8]}"


def notif_items(client, headers):
    r = client.get("/api/notifications", headers=headers)
    assert r.status_code == 200
    return r.get_json()["data"]["items"]


def setup_drawn_event(client, n_joiners=2, contact=True):
    """建活动 + 加人 + 抽签 + 确认公布；返回 (owner_headers, code, [joiner_headers], [ids])"""
    owner_headers, owner_id = register_and_login(client, unique("anon_o"))
    r = client.post("/api/events", json={"title": "匿名测试"}, headers=owner_headers)
    assert r.status_code == 201, r.get_json()
    code = r.get_json()["data"]["code"]
    joiners = []
    for i in range(n_joiners):
        h, _ = register_and_login(client, unique(f"anon_j{i}"))
        r = client.post(
            f"/api/events/{code}/join",
            json={"receiverName": f"收{i}", "phone": f"1380000000{i}", "address": f"路 {i} 号"} if contact else {},
            headers=h,
        )
        assert r.status_code == 201, r.get_json()
        joiners.append(h)
    assert client.post(f"/api/events/{code}/draw", json={}, headers=owner_headers).status_code == 200
    assert client.post(f"/api/events/{code}/draw/confirm", headers=owner_headers).status_code == 200
    return owner_headers, code, joiners


def my_received(client, headers, code):
    r = client.get(f"/api/events/{code}/received-gift", headers=headers)
    assert r.status_code == 200, r.get_json()
    return r.get_json()["data"]


def post_gift(client, headers, code, guess_user_id=None):
    rec = my_received(client, headers, code)
    assert rec, "应有收到的礼物"
    payload = {"matchId": rec["matchId"], "rating": 5, "review": "喜欢！", "photoUrl": "/uploads/anon_test.png"}
    if guess_user_id is not None:
        payload["guessUserId"] = guess_user_id
    r = client.put(f"/api/events/{code}/received-gift", json=payload, headers=headers)
    assert r.status_code == 200, r.get_json()
    return r


# ========== 揭晓前：身份隐藏 ==========

def test_giver_hidden_before_reveal(client):
    """送礼阶段：收礼人看不到送礼人身份（giverId/名字为空），但能看到物流信息"""
    owner_headers, code, joiners = setup_drawn_event(client)
    for h in [owner_headers] + joiners:
        rec = my_received(client, h, code)
        assert rec is not None
        assert rec["giverRevealed"] is False
        assert rec["giverId"] is None
        assert rec["giverName"] == ""
        assert rec["giverDisplayName"] == ""
        # 物流信息保留（收礼人可以看到快递单号，需查包裹）
        assert "shipment" in rec


def test_gift_wall_names_hidden_before_reveal(client):
    """礼物墙：揭晓前不署名"""
    owner_headers, code, joiners = setup_drawn_event(client)
    r = client.get(f"/api/events/{code}/gift-wall", headers=owner_headers)
    assert r.status_code == 200
    data = r.get_json()["data"]
    assert data["revealed"] is False


def test_shipment_notification_hides_giver_name(client):
    """发货通知不能暴露送礼人姓名"""
    owner_headers, code, joiners = setup_drawn_event(client)
    # 找一个人的送礼任务，给收礼人发货
    giver_headers = joiners[0]
    r = client.get(f"/api/events/{code}/my-match", headers=giver_headers)
    match = r.get_json()["data"]
    assert match
    rec = client.get(f"/api/events/{code}/received-gift", headers=giver_headers).get_json()["data"]
    # 用收礼人视角的收件再发一次（找收礼人是谁）——直接用 shipment 端点
    r = client.put(
        f"/api/events/{code}/shipment",
        json={"matchId": match["matchId"], "carrier": "顺丰", "trackingNumber": "SF1234567890"},
        headers=giver_headers,
    )
    assert r.status_code == 200, r.get_json()
    # 任何人的 shipment_sent 通知文本都不能包含送礼人名字
    giver_name = client.get("/api/profile", headers=giver_headers).get_json()["data"]["displayName"]
    for h in [owner_headers] + joiners:
        for n in notif_items(client, h):
            if n["type"] == "shipment_sent":
                assert giver_name not in n["message"], f"发货通知泄露送礼人: {n}"


# ========== 猜测 ==========

def test_guess_saved_and_visible(client):
    """晒单带猜测 → 回存并在 received-gift 中可见（揭晓前也返回自己的猜测）"""
    owner_headers, code, joiners = setup_drawn_event(client)
    h = joiners[0]
    # 猜一个人（随便一个参与者，不一定是真的）
    profile = client.get("/api/events/{}/participants".format(code), headers=h).get_json()["data"]["participants"]
    others = [p for p in profile if p["userId"] != client.get("/api/profile", headers=h).get_json()["data"]["id"]]
    guess_id = others[0]["userId"]
    post_gift(client, h, code, guess_user_id=guess_id)
    rec = my_received(client, h, code)
    assert rec["guess"] is not None
    assert rec["guess"]["userId"] == guess_id
    assert rec["guessCorrect"] is None  # 未揭晓不给对错


def test_guess_validation(client):
    """猜自己 400；猜非参与者 400"""
    owner_headers, code, joiners = setup_drawn_event(client)
    h = joiners[0]
    my_id = client.get("/api/profile", headers=h).get_json()["data"]["id"]
    rec = my_received(client, h, code)
    r = client.put(
        f"/api/events/{code}/received-gift",
        json={"matchId": rec["matchId"], "rating": 5, "review": "x", "photoUrl": "/uploads/anon_test.png", "guessUserId": my_id},
        headers=h,
    )
    assert r.status_code == 400
    r = client.put(
        f"/api/events/{code}/received-gift",
        json={"matchId": rec["matchId"], "rating": 5, "review": "x", "photoUrl": "/uploads/anon_test.png", "guessUserId": 999999},
        headers=h,
    )
    assert r.status_code == 400


# ========== 统一揭晓 ==========

def test_reveal_after_all_posted(client):
    """全员晒单完成 → 统一揭晓：名字出现 + 猜对判定 + gift_reveal 通知（全员·一次）"""
    owner_headers, code, joiners = setup_drawn_event(client)
    everyone = [owner_headers] + joiners
    for h in everyone:
        post_gift(client, h, code)

    for h in everyone:
        rec = my_received(client, h, code)
        assert rec["giverRevealed"] is True
        assert rec["giverName"], "揭晓后应有送礼人名字"

    # 通知：所有参与者都收到 gift_reveal（且去重只有一条）
    for h in everyone:
        types = [n["type"] for n in notif_items(client, h)]
        assert types.count("gift_reveal") == 1, types

    wall = client.get(f"/api/events/{code}/gift-wall", headers=owner_headers).get_json()["data"]
    assert wall["revealed"] is True


def test_no_reveal_when_partial(client):
    """只有部分人晒单 → 不揭晓"""
    owner_headers, code, joiners = setup_drawn_event(client)
    post_gift(client, owner_headers, code)
    rec = my_received(client, owner_headers, code)
    assert rec["giverRevealed"] is False


def test_guess_result_after_reveal(client):
    """揭晓后给出猜测对错（猜对 / 猜错）"""
    owner_headers, code, joiners = setup_drawn_event(client)
    everyone = [owner_headers] + joiners

    # 先获取每个人真实送礼人（绕过 API 直接查库）
    from wxcloudrun.database import DB

    with DB() as db:
        event_row = db.get("SELECT id FROM events WHERE code = ?", (code,))
        participants = db.all("SELECT p.id, p.user_id FROM participants p WHERE p.event_id = ?", (event_row["id"],))
        pid_to_uid = {p["id"]: p["user_id"] for p in participants}
        uid_to_pid = {v: k for k, v in pid_to_uid.items()}
        matches = db.all("SELECT receiver_id, giver_id FROM matches WHERE event_id = ?", (event_row["id"],))
        truth = {pid_to_uid[m["receiver_id"]]: pid_to_uid[m["giver_id"]] for m in matches}

    # 每个收礼人：一半猜对一半猜错
    for idx, h in enumerate(everyone):
        me = client.get("/api/profile", headers=h).get_json()["data"]["id"]
        real = truth[me]
        if idx % 2 == 0:
            guess = real  # 猜对
        else:
            guess = next(u for u in truth.keys() if u != me and u != truth[me])  # 猜错
        post_gift(client, h, code, guess_user_id=guess)

    for idx, h in enumerate(everyone):
        rec = my_received(client, h, code)
        assert rec["giverRevealed"] is True
        assert rec["guessCorrect"] is (idx % 2 == 0), (idx, rec["guess"], rec["giverName"])


def test_reveal_fallback_on_post_deadline(client):
    """兜底：晒单截止到点即揭晓（不必全员晒单）"""
    owner_headers, code, joiners = setup_drawn_event(client)
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    r = client.put(f"/api/events/{code}/deadlines", json={"postDeadline": past}, headers=owner_headers)
    assert r.status_code == 200, r.get_json()

    rec = my_received(client, owner_headers, code)
    assert rec["giverRevealed"] is True, "晒单截止已过应兜底揭晓"

    # 扫描器兜底通知（一次）
    from wxcloudrun.jobs import _scan
    from wxcloudrun.database import DB

    with DB() as db:
        _scan(db, datetime.now(timezone.utc))
    types = [n["type"] for n in notif_items(client, owner_headers)]
    assert "gift_reveal" in types
