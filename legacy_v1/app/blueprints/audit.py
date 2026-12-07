import csv
import io

from flask import Blueprint, Response, render_template, request

from app.db import get_db

bp = Blueprint("audit", __name__)


def _query(args, limit=500):
    sql, params = "SELECT * FROM audit_logs WHERE 1=1", []
    if args.get("action"):
        sql += " AND action=?"
        params.append(args["action"])
    if args.get("target_type"):
        sql += " AND target_type=?"
        params.append(args["target_type"])
    if args.get("start"):
        sql += " AND ts>=?"
        params.append(args["start"])
    if args.get("end"):
        sql += " AND ts<=?"
        params.append(args["end"] + " 23:59:59")
    sql += " ORDER BY id DESC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return get_db().execute(sql, params).fetchall()


@bp.route("/audit")
def index():
    conn = get_db()
    actions = [r[0] for r in conn.execute("SELECT DISTINCT action FROM audit_logs ORDER BY action")]
    targets = [r[0] for r in conn.execute("SELECT DISTINCT target_type FROM audit_logs WHERE target_type IS NOT NULL ORDER BY 1")]
    return render_template("audit.html", rows=_query(request.args), actions=actions, targets=targets, f=request.args)


@bp.route("/audit.csv")
def export_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "ts", "actor", "action", "target_type", "target_id", "result", "detail"])
    for r in _query(request.args, limit=None):
        w.writerow([r["id"], r["ts"], r["actor"], r["action"], r["target_type"], r["target_id"], r["result"], r["detail"]])
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=audit_logs.csv"})
