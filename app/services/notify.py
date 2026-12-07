"""알림. Notifier 인터페이스 + 앱 내 알림 센터 구현(MVP)."""
import sqlite3

from app.db import now_str, rows


class Notifier:
    def send(self, conn, kind, title, body="", link=None, target_role="all", item_id=None, to_stage=None):
        raise NotImplementedError


class InAppNotifier(Notifier):
    def send(self, conn, kind, title, body="", link=None, target_role="all", item_id=None, to_stage=None):
        """같은 (항목, 도착 단계)의 단계 알림은 한 번만 만든다(유니크 인덱스). 중복이면 None."""
        try:
            cur = conn.execute(
                "INSERT INTO notifications(kind, item_id, to_stage, title, body, link, target_role, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (kind, item_id, to_stage, title, body, link, target_role, now_str()))
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None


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
    return rows(conn, sql, args)


def unread_count(conn, user) -> int:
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
