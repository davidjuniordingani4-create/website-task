import hashlib
import io
import json
import os
import re
import secrets
import time
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import Flask, abort, g, jsonify, request, send_file
from pypdf import PdfReader
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

import gemini
from storage import ROOT, ROLES, connect, initialize

app = Flask(__name__, static_folder=str(ROOT / "public"), static_url_path="")
LIMIT = 8 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = LIMIT + 16384
STAGES = {1: ("Reviewer",), 2: ("Manager",), 3: ("Finance", "Admin")}
COLS = "id,owner,filename,kind,vendor,date,number,amount,vat,flags,status,stage,round,revision,reason,created"
initialize()


@app.before_request
def authenticate():
    if not request.path.startswith("/api/"):
        return
    g.db = connect()
    if request.path == "/api/login":
        return
    token = request.headers.get("Authorization", "").removeprefix("Bearer ")
    g.token = hashlib.sha256(token.encode()).hexdigest()
    g.user = g.db.execute(
        """SELECT u.id,email,role FROM users u JOIN sessions s ON s.user=u.id
                             WHERE token=? AND expires>?""",
        (g.token, time.time()),
    ).fetchone()
    if not g.user:
        abort(401, "Sign in to continue.")


@app.teardown_request
def close(error):
    if "db" in g:
        g.db.close()


@app.after_request
def headers(response):
    if request.path.startswith("/api"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.errorhandler(HTTPException)
def failure(error):
    return (
        jsonify(
            error=(
                "PDF exceeds the 8 MB limit."
                if error.code == 413
                else error.description
            )
        ),
        error.code,
    )


@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.post("/api/login")
def login():
    body = request.get_json()
    email = str(body.get("email", "")).strip().lower()
    db = g.db
    db.execute("CREATE TABLE IF NOT EXISTS failures(email TEXT, time INTEGER)")
    with db:
        db.execute("DELETE FROM failures WHERE time<?", (time.time() - 300,))
        if (
            db.execute(
                "SELECT count(*) FROM failures WHERE email=?", (email,)
            ).fetchone()[0]
            >= 12
        ):
            abort(429, "Too many attempts. Try again in five minutes.")
        user = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not user or not check_password_hash(
            user["password"], str(body.get("password", ""))
        ):
            db.execute("INSERT INTO failures VALUES(?,?)", (email, time.time()))
            return jsonify(error="Check your email and password."), 401
        token = secrets.token_urlsafe(32)
        db.execute(
            "INSERT INTO sessions VALUES(?,?,?)",
            (
                hashlib.sha256(token.encode()).hexdigest(),
                user["id"],
                time.time() + 8 * 3600,
            ),
        )
    return jsonify(token=token)


@app.post("/api/logout")
def logout():
    with g.db:
        g.db.execute("DELETE FROM sessions WHERE token=?", (g.token,))
    return jsonify(ok=True)


def visible(row):
    return (
        row["status"] != "Draft"
        or row["owner"] == g.user["id"]
        or g.user["role"] == "Admin"
    )


def document(doc):
    row = g.db.execute(f"SELECT {COLS} FROM docs WHERE id=?", (doc,)).fetchone()
    if not row or not visible(row):
        abort(404, "Document unavailable.")
    return row


def can_decide(row):
    if row["status"] != "Pending" or g.user["role"] not in STAGES.get(row["stage"], ()):
        return False
    if row["owner"] == g.user["id"]:
        return False
    prior = g.db.execute(
        """SELECT 1 FROM events WHERE doc=? AND actor=? AND action='Approved'
                             AND stage<>?""",
        (row["id"], g.user["id"], row["stage"]),
    ).fetchone()
    return not prior


def present(row):
    item = dict(row)
    item["canDecide"] = can_decide(row)
    item["canEdit"] = row["owner"] == g.user["id"] and row["status"] in (
        "Draft",
        "Rejected",
    )
    item["next"] = (
        " / ".join(STAGES.get(row["stage"], ()))
        if row["status"] == "Pending"
        else ("Uploader" if row["status"] in ("Rejected", "Draft") else "Complete")
    )
    return item


@app.get("/api/workspace")
def workspace():
    docs = [
        present(r)
        for r in g.db.execute(
            f"SELECT {COLS} FROM docs ORDER BY created DESC,rowid DESC"
        )
        if visible(r)
    ]
    return jsonify(user=dict(g.user), documents=docs)


@app.get("/api/docs/<doc>")
def detail(doc):
    item = present(document(doc))
    history = g.db.execute(
        """SELECT round,stage,email,action,comment,time FROM events JOIN users ON actor=users.id
                              WHERE doc=? ORDER BY events.id""",
        (doc,),
    )
    return jsonify(**item, history=[dict(x) for x in history])


@app.get("/api/docs/<doc>/source")
def source(doc):
    row = document(doc)
    blob = g.db.execute("SELECT source FROM docs WHERE id=?", (doc,)).fetchone()[0]
    return send_file(
        io.BytesIO(blob), mimetype="application/pdf", download_name=row["filename"]
    )


def cents(value):
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 <= n <= 99999999999 and n == n.quantize(Decimal(".01")):
            return int(n * 100)
    except (ValueError, InvalidOperation):
        pass
    return None


def normalized(value):
    return re.sub(r"[\s\-–—]", "", value or "").casefold()


def duplicates(doc, number, vendor, amount, submitted_only=False):
    matches = []
    query = "SELECT number,vendor,amount FROM docs WHERE id<>?"
    if submitted_only:
        query += " AND status<>'Draft'"
    for row in g.db.execute(query, (doc,)):
        if normalized(number) and normalized(number) == normalized(row["number"]):
            matches.append("Document number already exists.")
        if (
            vendor
            and row["vendor"]
            and vendor.strip().casefold() == row["vendor"].strip().casefold()
            and amount is not None
            and amount == row["amount"]
        ):
            matches.append("Another document has the same vendor and amount.")
    return list(dict.fromkeys(matches))


@app.post("/api/docs")
def upload():
    file = request.files.get("file")
    if not file or not (file.filename or "").lower().endswith(".pdf"):
        abort(415, "Choose an invoice or credit note in PDF format.")
    data = file.read(LIMIT + 1)
    if len(data) > LIMIT:
        abort(413)
    try:
        if not data.startswith(b"%PDF-") or not len(PdfReader(io.BytesIO(data)).pages):
            raise ValueError()
    except Exception:
        abort(422, "Unreadable PDF. Upload an unlocked, legible copy.")
    digest = hashlib.sha256(data).hexdigest()

    def identical():
        if g.db.execute("SELECT 1 FROM docs WHERE digest=?", (digest,)).fetchone():
            abort(409, "This exact PDF has already been uploaded.")

    identical()
    doc = uuid.uuid4().hex
    info = gemini.extract(doc, data)
    kind = info["kind"]
    if kind == "Unsupported":
        abort(415, "This PDF is neither an invoice nor a credit note.")
    if kind == "Unreadable":
        abort(422, "The document is illegible. Upload a clearer copy.")
    if info.get("currency") not in (None, "", "ZAR"):
        abort(422, "This workspace supports ZAR documents only.")
    flags = list(info.get("flags", []))
    if not info.get("currency"):
        flags.append("Confirm the source currency is ZAR.")
    vendor, number, issued = [
        str(info.get(k) or "").strip() for k in ("vendor", "number", "date")
    ]
    amount, vat = [cents(info.get(k)) for k in ("amount", "vat")]
    for label, value in zip(
        ("vendor", "number", "date", "amount", "VAT"),
        (vendor, number, issued, amount, vat),
    ):
        if value is None or value == "":
            flags.append("Check missing " + label)
    with g.db:
        g.db.execute("BEGIN IMMEDIATE")
        identical()
        flags.extend(duplicates(doc, number, vendor, amount))
        g.db.execute(
            """INSERT INTO docs(id,owner,filename,digest,source,kind,vendor,date,number,amount,vat,flags)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                doc,
                g.user["id"],
                Path(file.filename).name,
                digest,
                data,
                kind,
                vendor,
                issued,
                number,
                amount,
                vat,
                json.dumps(flags),
            ),
        )
    return jsonify(id=doc), 201


def event(doc, cycle, stage, action, comment):
    g.db.execute(
        "INSERT INTO events(doc,round,stage,actor,action,comment) VALUES(?,?,?,?,?,?)",
        (doc, cycle, stage, g.user["id"], action, comment),
    )


def locked(doc, body):
    g.db.execute("BEGIN IMMEDIATE")
    g.user = g.db.execute(
        "SELECT id,email,role FROM users WHERE id=?", (g.user["id"],)
    ).fetchone()
    row = document(doc)
    if body.get("revision") != row["revision"]:
        abort(409, "This document changed. Reopen it to see the latest decision.")
    return row


@app.post("/api/docs/<doc>/submit")
def submit(doc):
    b = request.get_json()
    with g.db:
        row = locked(doc, b)
        if not present(row)["canEdit"]:
            abort(403, "Only the uploader can submit a draft or rejected document.")
        vendor, number = [str(b.get(k) or "").strip() for k in ("vendor", "number")]
        amount, vat = [cents(b.get(k)) for k in ("amount", "vat")]
        try:
            issued = date.fromisoformat(b["date"]).isoformat()
        except (ValueError, TypeError, KeyError):
            abort(400, "Enter a valid document date.")
        if (
            not vendor
            or not normalized(number)
            or amount is None
            or vat is None
            or vat > amount
            or b.get("kind") not in ("Invoice", "Credit note")
        ):
            abort(
                400,
                "Check the vendor, document number, type and amounts. VAT must be within the total.",
            )
        flags = duplicates(doc, number, vendor, amount, submitted_only=True)
        if "Document number already exists." in flags:
            abort(409, "Document number already exists. Check the source number.")
        if flags and b.get("acknowledge") is not True:
            return jsonify(error=flags[0], confirm=True), 409
        cycle = row["round"] + 1
        g.db.execute(
            """UPDATE docs SET vendor=?,number=?,date=?,amount=?,vat=?,kind=?,round=?,stage=1,
                        status='Pending',reason='',flags=?,revision=revision+1 WHERE id=?""",
            (
                vendor,
                number,
                issued,
                amount,
                vat,
                b["kind"],
                cycle,
                json.dumps(flags),
                doc,
            ),
        )
        event(doc, cycle, 0, "Submitted", " ".join(flags))
    return jsonify(ok=True)


@app.post("/api/docs/<doc>/decision")
def decide(doc):
    b = request.get_json()
    with g.db:
        row = locked(doc, b)
        if not can_decide(row):
            abort(403, "You cannot act at this stage.")
        action, comment = b.get("action"), str(b.get("comment") or "").strip()
        if action not in ("Approved", "Rejected") or (
            action == "Rejected" and not comment
        ):
            abort(400, "Choose a decision and give a reason for rejection.")
        stage = row["stage"]
        status = "Pending" if action == "Approved" and stage < 3 else action
        g.db.execute(
            "UPDATE docs SET status=?,stage=?,reason=?,revision=revision+1 WHERE id=?",
            (
                status,
                stage + 1 if status == "Pending" else 0,
                comment if action == "Rejected" else "",
                doc,
            ),
        )
        event(doc, row["round"], stage, action, comment)
    return jsonify(ok=True)


@app.route("/api/admin", methods=["GET", "POST"])
def admin():
    if g.user["role"] != "Admin":
        abort(403, "Administrator access required.")
    if request.method == "POST":
        b = request.get_json()
        if b.get("role") not in ROLES:
            abort(400, "Choose a valid role.")
        with g.db:
            if b.get("id"):
                if str(b["id"]) == str(g.user["id"]):
                    abort(400, "Another administrator must change your role.")
                g.db.execute("UPDATE users SET role=? WHERE id=?", (b["role"], b["id"]))
            else:
                email = str(b.get("email", "")).strip().lower()
                password = str(b.get("password", ""))
                if (
                    "@" not in email
                    or len(password) < 12
                    or g.db.execute(
                        "SELECT 1 FROM users WHERE email=?", (email,)
                    ).fetchone()
                ):
                    abort(
                        400,
                        "Use a new email address and a password of at least 12 characters.",
                    )
                g.db.execute(
                    "INSERT INTO users(email,password,role) VALUES(?,?,?)",
                    (email, generate_password_hash(password), b["role"]),
                )
    return jsonify(
        users=[dict(x) for x in g.db.execute("SELECT id,email,role FROM users")],
        usage=[
            dict(x)
            for x in g.db.execute("SELECT * FROM usage ORDER BY id DESC LIMIT 100")
        ],
    )


from reports import register

register(app)

if __name__ == "__main__":
    from waitress import serve

    serve(
        app, host=os.getenv("BIND_HOST", "127.0.0.1"), port=int(os.getenv("PORT", 8000))
    )
