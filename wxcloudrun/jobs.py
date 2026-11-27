"""定时任务（ROADMAP R5 + v13 活动时间体系）：截止提醒与自动抽签。

扫描四类事件：
  1. 报名截止提醒（组织者，deadline_48h/24h）——原有逻辑
  2. 抽签截止到期 → 自动抽签（draw_confirmed=0 待组织者确认）+ 通知组织者；
     人数不足/互避无解 → 通知组织者处理（draw_auto_failed，去重）
  3. 发货截止 → 逐人提醒未发货的送礼人（ship_due_48h/24h）+ 到期标记逾期（ship_overdue）
  4. 晒单截止 → 逐人提醒未晒图的收礼人（post_due_48h/24h）+ 到期催办（post_overdue）

直接运行（手动扫一次，本地 dev 库）：
    python3 -m wxcloudrun.jobs

未来接入建议：
    - 本地/单机：Flask 启动后起一个后台守护线程，每小时调用一次 scan_deadlines()
    - 云端：微信云托管定时触发器 / cron / APScheduler 调用 scan_deadlines()
    scan_deadlines 内部自带去重（同一活动同一档位只发一次），重复调度安全。
"""
from datetime import datetime, timedelta, timezone

from wxcloudrun.database import DB, init_schema
from wxcloudrun.helpers import draw_matches, draw_published, draw_solvable, notify, parse_excluded_pairs, participant_rows
from wxcloudrun.notify import notify_deadline_approaching, notify_event_once

# 提前提醒的时间点（小时）。每个档位对同一活动只发一次（notify 内部去重）。
REMINDER_HOURS = (48, 24)


def parse_deadline(value):
    """解析 sign_up_deadline 字符串 → aware datetime；无法解析返回 None。

    兼容仓库现存三种存储格式：
      - ISO 带时区（前端 new Date().toISOString()）：2026-08-10T12:00:00.000Z
      - 无时区 datetime（datetime-local 输入）：2026-12-25T20:00 → 按 UTC 处理
      - 纯日期：2026-12-25 → 按当天 23:59:59 UTC 处理（截止到当天结束）
    """
    if not value:
        return None
    value = str(value).strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    # 纯日期（无时间部分）按当天 23:59:59 处理：截止到当天结束
    if not any(sep in value for sep in ("T", "t", " ")):
        dt = dt.replace(hour=23, minute=59, second=59)
    return dt


def scan_deadlines(db=None, now=None):
    """扫描 status='open' 且 sign_up_deadline 即将到期（48h/24h 内）的活动，
    给组织者发截止提醒通知（调用 notify.py，内部自带去重）。

    触发窗口（避免每轮扫描重复触发 + 保证文案准确）：
      - 剩余 (24h, 48h]   → deadline_48h 提醒
      - 剩余 (0h, 24h]    → deadline_24h 提醒
      - 剩余 >48h 或已过期 → 不提醒

    :param db: 可选 DB 实例；不传则自行打开/关闭（with 块负责 commit）
    :param now: 可选基准时间（便于测试）；默认 UTC 当前时间
    :return: 本次新发送的通知条数
    """
    if db is None:
        with DB() as db:
            return _scan(db, now)
    return _scan(db, now)


def _scan(db, now):
    now = now or datetime.now(timezone.utc)
    sent = _scan_signup_reminders(db, now)
    sent += _scan_auto_draw(db, now)
    sent += _scan_ship_reminders(db, now)
    sent += _scan_post_reminders(db, now)
    sent += _scan_reveal_fallback(db, now)
    return sent


def _scan_signup_reminders(db, now):
    """原有逻辑：报名截止前 48h/24h 提醒组织者。"""
    events = db.all(
        "SELECT id, name, creator_id, status, sign_up_deadline FROM events "
        "WHERE status = 'open' AND sign_up_deadline IS NOT NULL AND sign_up_deadline != ''"
    )
    sent = 0
    for event in events:
        deadline = parse_deadline(event["sign_up_deadline"])
        if deadline is None:
            continue
        remaining = deadline - now
        for hours in REMINDER_HOURS:
            window = timedelta(hours=hours)
            prev = timedelta(hours=hours - 24)  # 48h 档在 (24h,48h] 触发；24h 档在 (0h,24h] 触发
            if prev < remaining <= window and notify_deadline_approaching(db, event, hours):
                sent += 1
    return sent


def _scan_auto_draw(db, now):
    """v13：抽签截止到期 → 自动抽签（结果先给组织者审阅，确认后才公布）。

    - 仅 status='open' 且 draw_deadline 已过的活动；抢锁 UPDATE 保证与手动抽签互斥
    - 人数不足（<3）/互避无解 → draw_auto_failed 通知组织者（按活动去重，人齐后自动重试）
    - 成功 → draw_auto 通知组织者去「确认公布」
    """
    from wxcloudrun.draw_routes import _insert_matches  # 内部共享：删旧写新 matches

    events = db.all(
        "SELECT id, name, creator_id, status, sign_up_deadline, draw_deadline, excluded_pairs "
        "FROM events WHERE status = 'open' AND draw_deadline IS NOT NULL AND draw_deadline != ''"
    )
    sent = 0
    for event in events:
        deadline = parse_deadline(event["draw_deadline"])
        if deadline is None or now < deadline:
            continue
        rows = participant_rows(db, event["id"])
        if len(rows) < 3:
            if notify_event_once(db, event["creator_id"], event["id"], "draw_auto_failed",
                                 "无法自动抽签 ⚠️",
                                 f"「{event['name']}」已到抽签截止，但参与人数不足 3 人。调整时间或邀请更多朋友后可手动抽签。"):
                sent += 1
            continue
        excluded = parse_excluded_pairs(event.get("excluded_pairs"))
        if not draw_solvable(len(rows), excluded):
            if notify_event_once(db, event["creator_id"], event["id"], "draw_auto_failed",
                                 "无法自动抽签 ⚠️",
                                 f"「{event['name']}」互避规则太严格，自动抽签无法完成。请调整互避设置后手动抽签。"):
                sent += 1
            continue
        shuffled, draw_ok = draw_matches(rows, excluded)
        if not draw_ok:
            if notify_event_once(db, event["creator_id"], event["id"], "draw_auto_failed",
                                 "无法自动抽签 ⚠️",
                                 f"「{event['name']}」互避规则太严格，自动抽签无法完成。请调整互避设置后手动抽签。"):
                sent += 1
            continue
        # 抢锁：与手动抽签并发时只有一方成功；draw_confirmed=0 → 待组织者确认公布
        cur = db.execute(
            "UPDATE events SET status = 'drawn', draw_confirmed = 0, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND status = 'open'",
            (event["id"],),
        )
        if cur.rowcount == 0:
            continue
        _insert_matches(db, event["id"], shuffled)
        if notify_event_once(db, event["creator_id"], event["id"], "draw_auto",
                             "已自动抽签 🎲",
                             f"「{event['name']}」抽签截止已到，已自动完成抽签。请审阅结果（可重新抽签），确认后向参与者公布。"):
            sent += 1
    return sent


def _scan_ship_reminders(db, now):
    """v13：发货截止前 48h/24h 逐人提醒未发货的送礼人；到期后发 ship_overdue（配合前端逾期徽标）。

    仅在抽签结果已公布后提醒（公布前送礼人还不知道送谁）；按 event+user+type 去重。
    """
    events = db.all(
        "SELECT id, name, status, ship_deadline, draw_confirmed FROM events "
        "WHERE status = 'drawn' AND ship_deadline IS NOT NULL AND ship_deadline != ''"
    )
    sent = 0
    for event in events:
        if not draw_published(event):
            continue
        deadline = parse_deadline(event["ship_deadline"])
        if deadline is None:
            continue
        remaining = deadline - now
        # 未发货的送礼人：给礼 match 仍处待购买（无单号、未标记收货）
        unshipped = db.all(
            """
            SELECT p.user_id FROM matches m
            JOIN participants p ON p.id = m.giver_id
            WHERE m.event_id = ?
              AND COALESCE(m.shipment_status, 'pending') = 'pending'
              AND m.tracking_number IS NULL AND m.received_at IS NULL
            """,
            (event["id"],),
        )
        if not unshipped:
            continue
        if remaining <= timedelta(0):
            for row in unshipped:
                if notify_event_once(db, row["user_id"], event["id"], "ship_overdue",
                                     "发货已逾期 ⚠️",
                                     f"「{event['name']}」的发货截止已过，你还没登记发货。尽快把礼物寄出去，别让收礼人久等。"):
                    sent += 1
            continue
        for hours in REMINDER_HOURS:
            window = timedelta(hours=hours)
            prev = timedelta(hours=hours - 24)
            if not (prev < remaining <= window):
                continue
            for row in unshipped:
                if notify_event_once(db, row["user_id"], event["id"], f"ship_due_{hours}h",
                                     "发货截止临近 ⏰",
                                     f"「{event['name']}」距离发货截止不到 {hours} 小时，记得寄出礼物并登记物流。"):
                    sent += 1
    return sent


def _scan_post_reminders(db, now):
    """v13：晒单截止前 48h/24h 逐人提醒未晒图的收礼人；到期后 post_overdue（仅催办，不自动完结）。"""
    events = db.all(
        "SELECT id, name, status, post_deadline, draw_confirmed FROM events "
        "WHERE status = 'drawn' AND post_deadline IS NOT NULL AND post_deadline != ''"
    )
    sent = 0
    for event in events:
        if not draw_published(event):
            continue
        deadline = parse_deadline(event["post_deadline"])
        if deadline is None:
            continue
        remaining = deadline - now
        # 未晒图的收礼人：收礼 match 无评分/评价/照片
        unposted = db.all(
            """
            SELECT p.user_id FROM matches m
            JOIN participants p ON p.id = m.receiver_id
            WHERE m.event_id = ?
              AND m.gift_rating IS NULL AND m.gift_review IS NULL AND m.gift_photo_url IS NULL
            """,
            (event["id"],),
        )
        if not unposted:
            continue
        if remaining <= timedelta(0):
            for row in unposted:
                if notify_event_once(db, row["user_id"], event["id"], "post_overdue",
                                     "晒单截止已到 📮",
                                     f"「{event['name']}」晒单截止已到，来晒晒你收到的礼物吧（照片/文字都可以）。"):
                    sent += 1
            continue
        for hours in REMINDER_HOURS:
            window = timedelta(hours=hours)
            prev = timedelta(hours=hours - 24)
            if not (prev < remaining <= window):
                continue
            for row in unposted:
                if notify_event_once(db, row["user_id"], event["id"], f"post_due_{hours}h",
                                     "晒单截止临近 ⏰",
                                     f"「{event['name']}」距离晒单截止不到 {hours} 小时，收到礼物记得来晒单。"):
                    sent += 1
    return sent


def _scan_reveal_fallback(db, now):
    """单向匿名兜底揭晓：晒单截止已过且尚未发过揭晓通知的活动 → 通知全员一次。

    正常揭晓时机是「全员晒单完成」（晒单保存时触发）；本扫描兜底个别成员
    始终不晒单的情况，避免送礼人身份永远不公开。
    """
    events = db.all(
        "SELECT id, name, post_deadline FROM events WHERE status = 'drawn' "
        "AND post_deadline IS NOT NULL AND post_deadline != ''"
    )
    sent = 0
    for event in events:
        deadline = parse_deadline(event["post_deadline"])
        if deadline is None or now < deadline:
            continue
        row = db.get(
            "SELECT id FROM notifications WHERE event_id = ? AND type = 'gift_reveal' LIMIT 1",
            (event["id"],),
        )
        if row:
            continue
        for p in participant_rows(db, event["id"]):
            notify(db, p["user_id"], event["id"], None, "gift_reveal",
                   "揭晓时刻 🎭", "晒单截止已到——来看看你的神秘朋友是谁吧！")
            sent += 1
    return sent


if __name__ == "__main__":
    init_schema()
    with DB() as db:
        sent = _scan(db, datetime.now(timezone.utc))
    print(f"[jobs] deadline scan done: {sent} new notification(s) sent")
