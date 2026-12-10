import os
import re
from pathlib import Path

origin = os.environ.get("RENDER_ORIGIN", "").rstrip("/")
if not re.fullmatch(r"https://[a-zA-Z0-9-]+\.onrender\.com", origin):
    raise SystemExit("Set RENDER_ORIGIN to the deployed Render HTTPS service origin.")
Path("public/_redirects").write_text(
    f"/api/*  {origin}/api/:splat  200!\n", encoding="utf-8"
)
