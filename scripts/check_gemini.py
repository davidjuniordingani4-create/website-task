"""Run paid, real provider checks with synthetic documents in an isolated database."""

import io
import os
from contextlib import closing
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dotenv import load_dotenv
import requests
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import ImageReader
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader

load_dotenv(ROOT / ".env")
key = os.environ.get("GEMINI_API_KEY")
if not key:
    raise SystemExit("Set GEMINI_API_KEY in .env to run the account checks.")

with tempfile.TemporaryDirectory() as folder:
    os.environ["DATABASE_URL"] = ""
    os.environ["RENDER"] = ""
    os.environ["DATA_DIR"] = folder
    os.environ["HANDOFF_DIR"] = folder
    import app
    import gemini
    from storage import connect

    available = []
    for model in (
        os.getenv("GEMINI_MODEL") or gemini.PRIMARY,
        os.getenv("GEMINI_FALLBACK") or gemini.FALLBACK,
    ):
        response = requests.get(
            gemini.BASE + model, headers={"x-goog-api-key": key}, timeout=20
        )
        ok = response.ok and "generateContent" in response.json().get(
            "supportedGenerationMethods", []
        )
        print(
            model, "available" if ok else f"unconfirmed (HTTP {response.status_code})"
        )
        available.append(ok)
    if not any(available):
        raise SystemExit("Configure an account-supported model before continuing.")
    client = app.app.test_client()
    line = Path(folder, "test-logins.txt").read_text().splitlines()[-1].split()
    token = client.post(
        "/api/login", json={"email": line[1], "password": line[2]}
    ).json["token"]
    headers = {"Authorization": "Bearer " + token}
    for kind, number, total, vat in (
        ("Invoice", "TEST-100", 1150, 150),
        ("Credit note", "CN-200", 230, 30),
    ):
        pdf = io.BytesIO()
        page = Canvas(pdf)
        lines = [
            kind + " " + number,
            "Vendor: Example Print Studio",
            "Bill to: Example Office",
            "Date: 2026-12-01",
            "Description: "
            + ("Stationery return" if kind == "Credit note" else "Stationery"),
            f"Subtotal ZAR {total-vat:.2f}",
            f"VAT (15%) ZAR {vat:.2f}",
            f"Total including VAT ZAR {total:.2f}",
        ]
        if kind == "Invoice":
            scan = Image.new("L", (1200, 1600), 250)
            pen = ImageDraw.Draw(scan)
            font = ImageFont.load_default(size=36)
            for i, text in enumerate(lines):
                pen.text((75, 100 + i * 80), text, font=font, fill=22)
            page.drawImage(ImageReader(scan), 0, 0, width=595, height=800)
        else:
            for i, text in enumerate(lines):
                page.drawString(50, 780 - 30 * i, text)
        page.save()
        if kind == "Invoice":
            assert not PdfReader(pdf).pages[0].extract_text().strip()
        pdf.seek(0)
        result = client.post(
            "/api/docs", headers=headers, data={"file": (pdf, number + ".pdf")}
        )
        if result.status_code != 201:
            raise SystemExit(result.json["error"])
        path = "/api/docs/" + result.json["id"]
        d = client.get(path, headers=headers).json
        if (d["kind"], d["amount"], d["vat"], d["number"]) != (
            kind,
            total * 100,
            vat * 100,
            number,
        ):
            raise SystemExit("Extraction returned unexpected values for " + number)
        assert d["vendor"] == "Example Print Studio" and d["date"] == "2026-12-01"
        body = dict(
            kind=d["kind"],
            vendor=d["vendor"],
            date=d["date"],
            number=d["number"],
            amount=total,
            vat=vat,
            revision=0,
        )
        assert (
            client.post(path + "/submit", headers=headers, json=body).status_code == 200
        )
    letter = io.BytesIO()
    canvas = Canvas(letter)
    canvas.drawString(50, 750, "Team meeting agenda: introductions, project updates, next steps.")
    canvas.save()
    letter.seek(0)
    unrelated = client.post("/api/docs", headers=headers, data={"file": (letter, "agenda.pdf")})
    assert unrelated.status_code == 415, f"Agenda classification returned {unrelated.status_code}: {unrelated.json}"
    r = client.get("/api/reports", headers=headers).json
    assert (r["amount"], r["vat"]) == (92000, 12000)
    insights = client.post("/api/insights", headers=headers)
    assert insights.status_code == 200 and insights.json["insight"]
    with closing(connect()) as db, db:
        for row in db.execute(
            "SELECT purpose,attempt,actual,input,output,success FROM usage"
        ):
            print(dict(row))
    print("Real extraction and filtered insight checks passed.")
