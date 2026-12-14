"""Deterministic report analysis and shared, on-demand Gemini summaries."""
import hashlib
import json
import time
import uuid
from collections import Counter
from statistics import median

from flask import abort, g

import gemini


def percent(value, base):
    return round(100 * value / base, 1) if base > 0 else None


def analyse(report):
    rows = report["rows"]
    invoices = [row for row in rows if row["kind"] == "Invoice"]
    gross = sum(row["amount"] for row in invoices)
    credits = gross - report["amount"]
    approved = report["statuses"].get("Approved", {}).get("count", 0)
    vendors = Counter()
    for row in invoices:
        vendors[row["vendor"]] += row["amount"]
    leader = max(vendors, key=vendors.get) if gross else None

    months = sorted(report["months"])
    change = None
    if len(months) >= 2:
        previous, current = months[-2:]
        year, month = map(int, current.split("-"))
        prior_month = f"{year - 1}-12" if month == 1 else f"{year}-{month - 1:02d}"
        if previous == prior_month:
            base = report["months"][previous]["amount"]
            change = percent(report["months"][current]["amount"] - base, base)

    # Exclude credits and require a baseline before flagging large invoices.
    typical = None
    large = []
    if len(invoices) >= 4:
        typical = median(row["amount"] for row in invoices)
        if typical > 0:
            large = [row for row in invoices if row["amount"] > 3 * typical]
            large.sort(key=lambda row: row["amount"], reverse=True)
    return dict(
        gross=gross, credits=credits, creditRate=percent(credits, gross),
        approvalRate=percent(approved, len(rows)), approved=approved,
        leader=leader, share=percent(vendors[leader], gross) if leader else None,
        change=change, baseline=typical, invoiceCount=len(invoices), unusualCount=len(large),
        unusual=[{"number": row["number"], "amount": row["amount"]} for row in large[:3]],
    )


def prompt_for(report, stats):
    def rand(amount):
        return f"R{amount / 100:,.2f}"

    # No document identifiers, PDF text or untrusted vendor names in the prompt.
    facts = {
        "documents": len(report["rows"]),
        "net": rand(report["amount"]), "VAT": rand(report["vat"]),
        "grossInvoices": rand(stats["gross"]), "credits": rand(stats["credits"]),
        "creditPercent": stats["creditRate"], "approvedPercent": stats["approvalRate"],
        "largestSupplierGrossPercent": stats["share"],
        "latestMonthChangePercent": stats["change"],
        "invoicesOverThreeTimesMedian": stats["unusualCount"],
        "statusCounts": {k: v["count"] for k, v in report["statuses"].items()},
        "monthlyNet": {m: rand(report["months"][m]["amount"])
                       for m in sorted(report["months"])[-6:]},
    }
    return (
        'Return JSON {"insight":"..."} in plain English, at most 150 words. '
        'Explain a spending pattern, a risk worth checking and a practical next step. '
        'Use only these filtered figures. Quote currency exactly in rand (R), never cents. '
        'Do not infer fraud, savings or approval speed. Null means unavailable. '
        'Mention limited history when there are fewer than two months. '
        'Monthly figures may cover partial months. '
        + json.dumps(facts, separators=(",", ":"))
    )


def summary(report):
    if not report["rows"]:
        abort(400, "Choose a filter with submitted documents.")
    stats = analyse(report)
    prompt = prompt_for(report, stats)
    # Same effective report shares a summary across all authorised readers.
    snapshot = json.dumps(sorted(json.dumps(row, sort_keys=True) for row in report["rows"]))
    key = hashlib.sha256((prompt + snapshot).encode()).hexdigest()
    owner = uuid.uuid4().hex
    now = int(time.time())
    with g.db:
        # Claim a short lease without holding a write lock during the HTTP call.
        claim = g.db.execute(
            """INSERT INTO insight_cache (digest, owner, created) VALUES (?, ?, ?)
               ON CONFLICT (digest) DO UPDATE SET owner=excluded.owner, created=excluded.created
               WHERE insight_cache.body IS NULL AND insight_cache.created < ?""",
            (key, owner, now, now - 180),
        )
        if not claim.rowcount:
            row = g.db.execute("SELECT body FROM insight_cache WHERE digest=?", (key,)).fetchone()
            if row and row["body"]:
                return dict(insight=row["body"], cached=True)
            abort(409, "This analysis is already running. Try again shortly.")

    def validate(result):
        body = result["insight"]
        if not isinstance(body, str) or not body.strip() or len(body.split()) > 200:
            raise ValueError("Invalid insight")

    try:
        result = gemini.generate("insights", prompt, validate=validate)
        body = result["insight"].strip()
        with g.db:
            g.db.execute("UPDATE insight_cache SET body=? WHERE digest=? AND owner=?",
                         (body, key, owner))
            g.db.execute("""DELETE FROM insight_cache WHERE body IS NOT NULL AND digest NOT IN
                            (SELECT digest FROM insight_cache WHERE body IS NOT NULL
                             ORDER BY created DESC, digest DESC LIMIT 200)""")
        return dict(insight=body, cached=False)
    except Exception:
        with g.db:
            g.db.execute("DELETE FROM insight_cache WHERE digest=? AND owner=?", (key, owner))
        raise
