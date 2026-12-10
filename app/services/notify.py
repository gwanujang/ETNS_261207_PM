"""알림. Notifier 인터페이스 + 앱 내 알림 센터 구현(MVP)."""
from app.db import now_str, rows


class Notifier:
    def send(self, conn, kind, title, body="", link=None, target_role="all", item_id=None, to_stage=None):
        raise NotImplementedError


class InAppNotifier(Notifier):
    def send(self, conn, kind, title, body="", link=None, target_role="all", item_id=None, to_stage=None):
        """같은 (항목, 도착 단계)의 단계 알림은 한 번만 만든다(유니크 인덱스). 중복이면 None."""
        cur = conn.execute(
            "INSERT OR IGNORE INTO notifications(kind, item_id, to_stage, title, body, link, target_role, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (kind, item_id, to_stage, title, body, link, target_role, now_str()))
        return cur.lastrowid if cur.rowcount else None


notifier: Notifier = InAppNotifier()


def send(conn, kind, title, body="", link=None, target_role="all", item_id=None, to_stage=None):
    return notifier.send(conn, kind, title, body, link, target_role, item_id, to_stage)


def _role_clause(role):
    return "(target_role='all' OR target_role=?)", (role,)


def list_for(conn, user, kind=None, unread_only=False, limit=200):
    clause, params = _role_clause(user["role"])
    sql = ("SELECT n.*, r.read_at FROM notifications n LEFT JOIN notification_reads r "
           "ON r.notification_id=n.id AND r.user_id=? WHERE " + clause)
    args = [user["id"], *params]
    if kind:
        sql += " AND n.kind=?"
        args.append(kind)
    if unread_only:
        sql += " AND r.read_at IS NULL"
    sql += " ORDER BY n.id DESC LIMIT ?"
    args.append(limit)
    from app.services import access
    return access.filter_notifications(conn, user, rows(conn, sql, args))


def unread_count(conn, user) -> int:
    if user["role"] != "admin":
        return len(list_for(conn, user, unread_only=True, limit=10000))
    clause, params = _role_clause(user["role"])
    return conn.execute(
        "SELECT COUNT(*) FROM notifications n LEFT JOIN notification_reads r ON r.notification_id=n.id AND r.user_id=? "
        "WHERE r.read_at IS NULL AND " + clause, (user["id"], *params)).fetchone()[0]


def mark_read(conn, user, notification_id=None):
    targets = [n["id"] for n in list_for(conn, user, unread_only=True, limit=10000)]
    if notification_id is not None:
        targets = [t for t in targets if t == notification_id]
    for nid in targets:
        conn.execute("INSERT OR IGNORE INTO notification_reads(notification_id, user_id, read_at) VALUES (?,?,?)",
                     (nid, user["id"], now_str()))


# ── 우측 하단 세법 변경 알림(모든 화면) ───────────────────────
TOAST_PREF = "law_toast_seen"


def _still_applied(conn, n):
    import re
    m = re.match(r"/proposals/(\d+)", n["link"] or "")
    if not m:
        return True
    p = conn.execute("SELECT status FROM rule_change_proposals WHERE id=?", (int(m.group(1)),)).fetchone()
    return bool(p) and p["status"] == "applied"


def seen_all(conn):
    """모든 사용자: 지금까지의 세법 새 소식·자동 반영 알림을 본 것으로(시연 초기화 뒤 새 소식만 뜨게)."""
    from app.services.workspace import set_pref
    top = conn.execute("SELECT COALESCE(MAX(id),0) FROM notifications").fetchone()[0]
    for u in conn.execute("SELECT id FROM users").fetchall():
        for pref in (TOAST_PREF, AUTO_PREF):
            set_pref(conn, u["id"], pref, str(top))


def toasts(conn, user, limit=3, kind="stage_change", pref=None):
    """아직 읽지 않았고, 사용자가 [확인]하지 않은 알림(기본: 세법 단계 변경). 확인해도 '안 읽음'은 그대로(알림 센터·소식 화면에 남음).
    우측 하단 [기준] 패널의 '새 소식'(stage_change)·'새로 자동 반영됨'(auto_applied, 패널을 한 번 펼침)에 쓴다."""
    if not user:
        return {"items": [], "more": 0, "max_id": 0}
    from app.services.workspace import get_prefs
    seen = int(get_prefs(conn, user["id"], pref or TOAST_PREF) or 0)
    items, items_seen = [], set()
    for n in list_for(conn, user, kind=kind, unread_only=True, limit=100):   # 최신 순 → 개정 항목마다 최신 단계 하나
        if kind == "auto_applied" and not _still_applied(conn, n):
            continue
        key = n["item_id"] or ("n", n["id"])
        if n["id"] > seen and key not in items_seen:
            items_seen.add(key)
            items.append(n)
    return {"items": items[:limit], "more": max(0, len(items) - limit), "max_id": max((n["id"] for n in items), default=0)}


AUTO_PREF = "auto_applied_seen"


def dismiss_toasts(conn, user, upto, pref=None):
    from app.services.workspace import get_prefs, set_pref
    seen = int(get_prefs(conn, user["id"], pref or TOAST_PREF) or 0)
    if upto > seen:
        set_pref(conn, user["id"], pref or TOAST_PREF, str(upto))
