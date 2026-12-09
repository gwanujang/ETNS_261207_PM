"""ESRM 히스토리: 요청 번호·고객사·기간·이벤트 유형으로 조회, CSV, 아웃박스 재전송."""
import csv
import io

from flask import Blueprint, Response, flash, g, redirect, render_template, request, url_for

from app.blueprints.auth import actor
from app.db import get_db, rows
from app.services import access, audit, esrm_service

bp = Blueprint("esrm", __name__, url_prefix="/esrm")


def _filters():
    return {k: (request.args.get(k) or None) for k in ("request_no", "client_code", "date_from", "date_to", "event_type")}


@bp.route("/")
def history():
    """v2.1: ESRM 히스토리는 '내 문서'에 합쳐짐."""
    return redirect(url_for("work.my_documents", **{k: v for k, v in request.args.items() if k in ("client_code",)}))


@bp.route("/history.csv")
def history_csv():
    conn = get_db()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "request_no", "client", "event_type", "status", "created_at", "sent_at", "payload"])
    for e in esrm_service.history(conn, **_filters(), limit=10000):
        if not access.can_see_client(conn, g.user, e["client_code"]):
            continue
        w.writerow([e["id"], e["request_no"], e["client_name"] or e["client_code"], e["event_type"], e["status"], e["created_at"],
                    e["sent_at"], e["payload"]])
    audit.log(conn, actor(), "REPORT_DOWNLOAD", "esrm", "csv", commit=True)
    return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=esrm_history.csv"})


@bp.route("/retry", methods=["POST"])
def retry():
    conn = get_db()
    n = esrm_service.retry_failed(conn)
    conn.commit()
    flash(f"재전송 시도 {n}건", "ok")
    return redirect(url_for("work.my_documents"))
