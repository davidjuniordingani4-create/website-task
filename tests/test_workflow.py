import io
import os
import tempfile
import threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

# Set isolation before app initialization, including during test collection.
os.environ["DATABASE_URL"] = ""
os.environ["RENDER"] = ""
sandbox = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = sandbox.name + "/db"
os.environ["HANDOFF_DIR"] = sandbox.name + "/handoff"
import app as service
from storage import connect


def pdf(text):
    stream = io.BytesIO()
    page = Canvas(stream)
    page.drawString(50, 750, text)
    page.save()
    return stream.getvalue()


def fake_extract(doc, data):
    text = PdfReader(io.BytesIO(data)).pages[0].extract_text().strip()
    if text == "Letter":
        return {"kind": "Unsupported"}
    credit = text.startswith("CN")
    return dict(
        kind="Credit note" if credit else "Invoice",
        vendor="Studio",
        number=text,
        amount=230 if credit else 1150,
        vat=30 if credit else 150,
        date="2026-12-01",
        currency="ZAR",
        flags=[],
    )


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "db"))
    monkeypatch.setenv("HANDOFF_DIR", str(tmp_path / "users"))
    url = os.getenv("FOLIO_TEST_POSTGRES")
    if url:
        import secrets
        import psycopg

        schema = "test_" + secrets.token_hex(8)
        with psycopg.connect(url) as db:
            db.execute(f"CREATE SCHEMA {schema}")
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema}")
        for role in service.ROLES:
            monkeypatch.setenv(f"{role.upper()}_PASSWORD", secrets.token_urlsafe(18))
    service.initialize()
    monkeypatch.setattr(service.gemini, "extract", fake_extract)
    client = service.app.test_client()
    keys = {}
    logins = {}
    if url:
        lines = [
            f"{role} {role.lower()}@folio.test " + os.environ[f"{role.upper()}_PASSWORD"]
            for role in service.ROLES
        ]
    else:
        lines = (tmp_path / "users" / "test-logins.txt").read_text().splitlines()
    for line in lines:
        role, email, password = line.split()
        logins[role] = (email, password)
        response = client.post("/api/login", json=dict(email=email, password=password))
        assert response.status_code == 200
        keys[role] = {"Authorization": "Bearer " + response.json["token"]}
    return client, keys, logins


def test_lifecycle(setup):
    c, h, _ = setup

    def upload(data, name="source.pdf", role="Viewer"):
        return c.post(
            "/api/docs", headers=h[role], data={"file": (io.BytesIO(data), name)}
        )

    def submit(doc, number, rev, kind="Invoice", **more):
        return c.post(
            f"/api/docs/{doc}/submit",
            headers=h["Viewer"],
            json=dict(
                number=number,
                revision=rev,
                kind=kind,
                vendor="Studio",
                amount=230 if kind == "Credit note" else 1150,
                vat=30 if kind == "Credit note" else 150,
                date="2026-12-01",
                **more,
            ),
        )

    def decision(doc, role, rev, action="Approved", comment=""):
        return c.post(
            f"/api/docs/{doc}/decision",
            headers=h[role],
            json=dict(revision=rev, action=action, comment=comment),
        )

    assert upload(pdf("Letter")).status_code == 415
    assert upload(b"garbage").status_code == 422
    assert upload(b"a" * (service.LIMIT + 1)).status_code == 413
    assert upload(b"a", "file.txt").status_code == 415
    data = pdf("OCR mistake")
    doc = upload(data).json["id"]
    assert upload(data, "renamed.pdf").status_code == 409
    path = f"/api/docs/{doc}"
    assert c.get(path + "/source", headers=h["Finance"]).status_code == 404
    assert c.get(path + "/source").status_code == 401
    assert submit(doc, "INV-1", 0).status_code == 200
    assert decision(doc, "Manager", 1).status_code == 403
    assert c.get("/api/workspace", headers=h["Reviewer"]).json["documents"][0][
        "canDecide"
    ]
    assert decision(doc, "Reviewer", 1, "Rejected").status_code == 400
    assert (
        decision(doc, "Reviewer", 1, "Rejected", "Correct the reference").status_code
        == 200
    )
    assert decision(doc, "Manager", 2).status_code == 403
    assert submit(doc, "INV-1", 2).status_code == 200
    with ThreadPoolExecutor(2) as ex:
        codes = list(
            ex.map(lambda _: decision(doc, "Reviewer", 3).status_code, range(2))
        )
    assert sorted(codes) == [200, 409]
    with connect() as db:
        db.execute("UPDATE users SET role='Manager' WHERE role='Reviewer'")
    assert decision(doc, "Reviewer", 4).status_code == 403
    assert decision(doc, "Manager", 4).status_code == 200
    assert decision(doc, "Admin", 5).status_code == 200
    assert c.get(path, headers=h["Viewer"]).json["status"] == "Approved"
    assert len(c.get(path, headers=h["Viewer"]).json["history"]) == 6
    credit = upload(pdf("CN-1")).json["id"]
    assert submit(credit, "i nV 1", 0, "Credit note").status_code == 409
    assert submit(credit, "CN-1", 0, "Credit note").status_code == 200
    assert c.get("/api/export/pdf").status_code == 401
    r = c.get("/api/reports", headers=h["Viewer"]).json
    assert (r["amount"], r["vat"]) == (92000, 12000)
    query = "?from=2026-12-01&to=2026-12-01&vendor=Studio&min=100&max=2000"
    assert c.get("/api/reports?min=9999999999999999999", headers=h["Viewer"]).status_code == 400
    assert (
        c.get("/api/reports" + query + "&status=Approved", headers=h["Finance"]).json[
            "amount"
        ]
        == 115000
    )
    xlsx = c.get("/api/export/xlsx" + query, headers=h["Finance"])
    assert tuple(next(load_workbook(io.BytesIO(xlsx.data))["Tax and VAT"].values)) == (
        "Net spend (R)",
        "Net VAT (R)",
        "Excluding VAT (R)",
    )
    assert list(load_workbook(io.BytesIO(xlsx.data))["Tax and VAT"].values)[1] == (
        920,
        120,
        800,
    )
    pages = PdfReader(
        io.BytesIO(c.get("/api/export/pdf" + query, headers=h["Viewer"]).data)
    ).pages
    assert (
        "Net spend R 920.00" in pages[0].extract_text()
        and "Net VAT R 120.00" in pages[0].extract_text()
    )
    other = upload(pdf("INV-2")).json["id"]
    assert submit(other, "INV-2", 0).json["confirm"]
    assert submit(other, "INV-2", 0, acknowledge=True).status_code == 200
    assert c.get("/api/admin", headers=h["Viewer"]).status_code == 403
    service.initialize()
    assert c.get(path + "/source", headers=h["Viewer"]).data == data


@pytest.mark.parametrize("stage", [1, 2, 3])
@pytest.mark.parametrize("action", ["Approved", "Rejected"])
def test_admin_can_decide_at_each_stage(setup, stage, action):
    client, headers, _ = setup
    viewer = headers["Viewer"]
    admin = headers["Admin"]
    upload = client.post("/api/docs", headers=viewer,
                         data={"file": (io.BytesIO(pdf("ADM-1")), "admin-test.pdf")})
    path = "/api/docs/" + upload.json["id"]
    fields = dict(kind="Invoice", revision=0, vendor="Studio", number="ADM-1",
                  date="2026-12-01", amount=1150, vat=150)
    assert client.post(path + "/submit", headers=viewer, json=fields).status_code == 200

    def decide(role, revision, decision="Approved", comment=""):
        return client.post(path + "/decision", headers=headers[role],
                           json=dict(revision=revision, action=decision, comment=comment))

    for revision in range(1, stage):
        assert decide("Admin", revision).status_code == 200
    item = client.get("/api/workspace", headers=admin).json["documents"][0]
    assert item["canDecide"] and "Admin" in item["next"]
    if action == "Rejected":
        assert decide("Admin", stage, action).status_code == 400
    assert decide("Admin", stage, action, "Checked the PDF").status_code == 200
    result = client.get(path, headers=admin).json
    assert result["canDecide"] == (action == "Approved" and stage < 3)
    if action == "Approved" and stage < 3:
        assert result["status"] == "Pending" and result["stage"] == stage + 1
        assert decide("Admin", stage).status_code == 409
    else:
        assert result["status"] == action


def test_all_roles_upload_and_submit(setup):
    c, headers, _ = setup
    for role, h in headers.items():
        doc = c.post(
            "/api/docs", headers=h, data={"file": (io.BytesIO(pdf(role)), "a.pdf")}
        ).json["id"]
        body = dict(
            kind="Invoice",
            revision=0,
            vendor=role,
            number=role,
            date="2026-11-01",
            amount=55,
            vat=5,
        )
        assert (
            c.post(f"/api/docs/{doc}/submit", headers=h, json=body).status_code == 200
        )
        assert (
            c.post(
                f"/api/docs/{doc}/decision",
                headers=h,
                json={"action": "Approved", "revision": 1},
            ).status_code
            == (200 if role == "Admin" else 403)
        )


def test_session_and_empty_workspace(setup):
    client, headers, users = setup
    email, _ = users["Viewer"]
    assert client.post("/api/login", json={"email":email,"password":"incorrect"}).status_code == 401
    for path in ("workspace", "reports", "export/pdf", "export/xlsx", "admin"):
        assert client.get("/api/" + path).status_code == 401
    assert client.post("/api/insights", headers=headers["Viewer"]).status_code == 400
    result = client.get("/api/reports", headers=headers["Viewer"]).json
    assert result["amount"] == result["vat"] == 0 and not result["rows"]
    admin = client.get("/api/workspace", headers=headers["Admin"]).json["user"]
    change = {"role":"Finance", "id":admin["id"]}
    assert client.post("/api/admin", headers=headers["Admin"], json=change).status_code == 400
    assert client.post("/api/logout", headers=headers["Viewer"]).status_code == 200
    assert client.get("/api/workspace", headers=headers["Viewer"]).status_code == 401


def test_ai_usage_and_outage(setup, monkeypatch):
    import gemini
    import requests

    c, h, _ = setup
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")

    class Result:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "modelVersion": "reported-model",
                "usageMetadata": {"promptTokenCount": 42, "candidatesTokenCount": 9},
                "candidates": [
                    {"content": {"parts": [{"text": '{"insight":"Example"}'}]}}
                ],
            }

    attempts = iter([None, Result()])

    def post(*args, **kwargs):
        response = next(attempts)
        if response is None:
            raise requests.Timeout()
        return response

    monkeypatch.setattr(requests, "post", post)
    assert gemini.generate("insights", "Figures")["insight"] == "Example"
    assert set(c.get("/api/admin", headers=h["Admin"]).json) == {"users"}
    with connect() as db:
        rows = db.execute("SELECT * FROM usage ORDER BY id DESC").fetchall()
    assert len(rows) == 2 and rows[0]["op"] == rows[1]["op"]
    assert (
        rows[0]["actual"],
        rows[0]["input"],
        rows[0]["output"],
        rows[1]["success"],
        rows[1]["input"],
    ) == ("reported-model", 42, 9, 0, None)
    monkeypatch.delenv("GEMINI_API_KEY")
    from werkzeug.exceptions import ServiceUnavailable

    with pytest.raises(ServiceUnavailable):
        gemini.generate("extraction", "PDF", "example")


def test_insights_cache_and_calculations(setup, monkeypatch):
    import gemini
    client, headers, _ = setup
    calls = []

    def generate(purpose, prompt, validate):
        calls.append(prompt)
        result = {"insight": "Review the large invoice."}
        validate(result)
        return result

    monkeypatch.setattr(gemini, "generate", generate)
    with connect() as db:
        for i, amount in enumerate([10000, 10000, 10000, 70000, 10000]):
            db.execute(
                """INSERT INTO docs(id,kind,vendor,date,number,amount,vat,status)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (str(i), "Credit note" if i == 4 else "Invoice", "Test vendor",
                 "2025-12-15" if i < 3 else "2026-01-15", str(i), amount, 0,
                 "Pending" if i == 4 else "Approved"),
            )
    stats = client.get("/api/reports", headers=headers["Viewer"]).json["analysis"]
    assert stats["change"] == 100 and stats["creditRate"] == 10
    assert stats["approvalRate"] == 80 and stats["share"] == 100
    assert stats["unusual"] == [{"number": "3", "amount": 70000}]

    def request_summary(role="Viewer", query=""):
        return client.post("/api/insights" + query, headers=headers[role])

    assert request_summary().json["cached"] is False
    assert "R900.00" in calls[0] and "Test vendor" not in calls[0]
    assert request_summary("Finance").json["cached"] is True
    assert len(calls) == 1
    assert request_summary(query="?status=Approved").json["cached"] is False
    assert request_summary(query="?status=Rejected").status_code == 400
    with connect() as db:
        db.execute("UPDATE docs SET status='Approved' WHERE id='4'")
    assert request_summary().json["cached"] is False
    assert len(calls) == 3


def test_insight_lease_and_recovery(setup, monkeypatch):
    import gemini
    from werkzeug.exceptions import ServiceUnavailable

    client, headers, _ = setup
    with connect() as db:
        db.execute("""INSERT INTO docs(id,kind,vendor,date,number,amount,vat,status)
                      VALUES('one','Invoice','Test','2026-01-01','1',100,0,'Pending')""")

    calls = []
    def generate(purpose, prompt, validate):
        calls.append(prompt)
        if len(calls) == 1:
            raise ServiceUnavailable()
        def simultaneous_request():
            with service.app.test_client() as second:
                return second.post("/api/insights", headers=headers["Finance"]).status_code

        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(simultaneous_request).result(timeout=5) == 409
        return {"insight": "Only one month recorded."}

    monkeypatch.setattr(gemini, "generate", generate)
    assert client.post("/api/insights", headers=headers["Viewer"]).status_code == 503
    assert client.post("/api/insights", headers=headers["Viewer"]).status_code == 200
    assert client.post("/api/insights", headers=headers["Finance"]).json["cached"]
    assert len(calls) == 2


def test_no_fallback_for_invalid_key(setup, monkeypatch):
    import gemini
    import requests
    from werkzeug.exceptions import ServiceUnavailable

    attempts = []
    def forbidden(*args, **kwargs):
        attempts.append(kwargs["json"]["generationConfig"])
        response = requests.Response()
        response.status_code = 403
        return response

    monkeypatch.setenv("GEMINI_API_KEY", "synthetic")
    monkeypatch.setattr(requests, "post", forbidden)
    with pytest.raises(ServiceUnavailable):
        gemini.generate("insights", "Test")
    assert len(attempts) == 1 and attempts[0]["maxOutputTokens"] == 512


def test_backend_process_restart(setup):
    import socket
    import subprocess
    import sys
    import time
    import requests

    c, headers, _ = setup
    original = pdf("Restart-1")
    result = c.post(
        "/api/docs",
        headers=headers["Viewer"],
        data={"file": (io.BytesIO(original), "restart.pdf")},
    )
    path = "/api/docs/" + result.json["id"] + "/source"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    for _ in range(2):
        proc = subprocess.Popen(
            [sys.executable, str(service.ROOT / "app.py")],
            env={**os.environ, "PORT": str(port)},
        )
        try:
            url = f"http://127.0.0.1:{port}" + path
            for attempt in range(80):
                try:
                    response = requests.get(url, headers=headers["Viewer"], timeout=1)
                    break
                except requests.ConnectionError:
                    if proc.poll() is not None or attempt == 79:
                        raise
                    time.sleep(0.1)
            assert response.status_code == 200 and response.content == original
            assert requests.get(url, timeout=2).status_code == 401
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def test_browser(setup, tmp_path):
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    _, _, users = setup
    server = make_server("127.0.0.1", 0, service.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    with sync_playwright() as p:
        chrome = os.getenv("CHROME_PATH")
        browser = p.chromium.launch(executable_path=chrome)
        page = browser.new_page(viewport={"width": 1280, "height": 850})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{server.server_port}")

        def login(role):
            email, password = users[role]
            page.get_by_label("Email address").fill(email)
            page.get_by_label("Password", exact=True).fill(password)
            page.get_by_role("button", name="Sign in").click()
            page.get_by_role("heading", name="Workspace overview").wait_for()

        def logout():
            page.get_by_role("button", name="Sign out").click()
            page.get_by_label("Email address").wait_for()

        login("Viewer")
        for number in ("INV-1", "CN-1"):
            if number == "CN-1":
                page.set_viewport_size({"width": 375, "height": 812})
            page.get_by_role("button", name="Upload document").click()
            picker = page.get_by_label("Source PDF", exact=True)
            picker.set_input_files({"name":"letter.txt","mimeType":"text/plain","buffer":b"Hello"})
            assert page.get_by_role("button", name="Extract document").is_disabled()
            page.get_by_text("Choose a PDF invoice or credit note.", exact=True).wait_for()
            page.locator("input[type=file]").set_input_files(
                {
                    "name": number + ".pdf",
                    "mimeType": "application/pdf",
                    "buffer": pdf(number),
                }
            )
            page.get_by_role("button", name="Extract document").click()
            page.get_by_role("heading", name="Review extracted fields").wait_for()
            assert page.locator("iframe[title='Original PDF']").count() == 1
            assert page.get_by_label("Document number").input_value() == number
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="Submit for approval").click()
            page.get_by_text("Round 1", exact=False).first.wait_for()
            page.get_by_role("button", name="Overview", exact=True).click()
        page.set_viewport_size({"width": 1280, "height": 850})
        logout()
        login("Reviewer")
        page.get_by_role("button", name="Inbox").click()
        page.get_by_role("heading", name="Inbox", exact=True).wait_for()
        page.get_by_role("button", name="INV-1", exact=True).click()
        page.get_by_label("Comment", exact=False).fill("Please check the vendor name.")
        page.get_by_role("button", name="Reject", exact=True).click()
        page.get_by_text("Returned for correction").wait_for()
        logout()
        login("Viewer")
        page.get_by_role("button", name="Inbox").click()
        page.get_by_role("heading", name="Inbox", exact=True).wait_for()
        page.get_by_role("button", name="INV-1", exact=True).click()
        page.get_by_text("Please check the vendor name.", exact=True).first.wait_for()
        page.get_by_label("Vendor", exact=True).fill("Studio Print")
        page.get_by_role("button", name="Submit for approval").click()
        page.get_by_text("Round 2", exact=False).first.wait_for()
        logout()
        for role in ("Reviewer", "Manager", "Finance"):
            login(role)
            page.get_by_role("button", name="INV-1", exact=True).first.click()
            page.get_by_role("button", name="Approve", exact=True).click()
            page.get_by_text(users[role][0] + " ·", exact=False).last.wait_for()
            logout()
        login("Admin")
        page.get_by_role("button", name="Documents", exact=True).click()
        page.get_by_role("button", name="CN-1", exact=True).first.click()
        for stage in (1, 2, 3):
            page.get_by_role("heading", name=f"Stage {stage} decision").wait_for()
            assert page.get_by_role("button", name="Reject", exact=True).is_enabled()
            page.get_by_role("button", name="Approve", exact=True).click()
        page.get_by_text("Complete", exact=True).wait_for()
        assert page.locator(".event").filter(has_text="admin@folio.test").count() == 3
        page.get_by_role("button", name="Admin", exact=True).click()
        add_member = page.locator("#newuser")
        add_member.get_by_label("Email", exact=True).fill("extra@folio.test")
        add_member.get_by_label("Temporary password").fill("local-test-password")
        add_member.get_by_role("button", name="Add member").click()
        member = page.locator("form.member").filter(has_text="extra@folio.test")
        member.get_by_label("Role").select_option("Manager")
        member.get_by_role("button", name="Save role").click()
        page.get_by_role("button", name="Documents", exact=True).click()
        page.get_by_role("button", name="Admin", exact=True).click()
        assert member.get_by_label("Role").input_value() == "Manager"
        for width in (375, 768, 1440):
            page.set_viewport_size({"width": width, "height": 850})
            for nav, heading in (("Documents","Documents"),("Reports","Financial reports"),
                                 ("AI Insights","AI Insights"),("Admin","Administration"),
                                 ("Overview","Workspace overview")):
                page.get_by_role("button", name=nav, exact=True).click()
                page.get_by_role("heading", name=heading, exact=True).wait_for()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, nav)
                if nav == "AI Insights":
                    assert page.locator(".insight-charts .panel").count() == 3
                    assert page.locator(".approval-ring").is_visible()
                    assert page.locator(".vendor-bar").count() > 0
                    assert page.locator(".finding").count() >= 3
                if nav in ("Reports", "Overview"):
                    assert page.locator(".metric strong").evaluate_all(
                        "(items) => items.every(el => el.scrollWidth <= el.clientWidth + 1)"
                    ), (width, nav, "total overlaps its card")
        page.get_by_role("button", name="Reports", exact=True).click()
        page.get_by_role("heading", name="Financial reports").wait_for()
        for name in ("Excel", "PDF"):
            with page.expect_download() as download:
                page.get_by_role("button", name=name + " ↓").click()
            assert Path(download.value.path()).stat().st_size > 500
        assert page.get_by_role("button", name="Generate insights").count() == 0
        page.get_by_role("button", name="AI Insights", exact=True).click()
        page.get_by_role("heading", name="AI Insights", exact=True).wait_for()
        page.get_by_label("Status", exact=True).select_option("Approved")
        page.get_by_role("button", name="Apply filters").click()
        page.route("**/api/insights?**", lambda route: route.fulfill(json={"insight": "Filtered analysis"}))
        with page.expect_request(lambda req: "/api/insights?" in req.url) as insight_request:
            page.get_by_role("button", name="Generate insights").click()
        assert "status=Approved" in insight_request.value.url
        page.get_by_text("Filtered analysis", exact=True).wait_for()
        page.set_viewport_size({"width": 375, "height": 812})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        logout()
        assert not errors, errors
        browser.close()
    server.shutdown()
