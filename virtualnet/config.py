import os
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
# VW_DATA_DIR lets hosted deployments (e.g. a Fly.io volume) keep the
# SQLite database and card pepper key outside the ephemeral container fs.
DATA = Path(os.environ.get("VW_DATA_DIR", str(ROOT / "data")))
DB_PATH = DATA / "virtualnet.sqlite3"
# Locally the server stays loopback-only; set VW_HOST=0.0.0.0 (or rely on the
# platform) when deploying behind a TLS-terminating proxy.
HOST = os.environ.get("VW_HOST", "127.0.0.1")
PORT = int(os.environ.get("VW_PORT", "8765"))
# Set VW_SECURE_COOKIES=1 behind HTTPS so session cookies carry the Secure flag.
SECURE_COOKIES = os.environ.get("VW_SECURE_COOKIES", "") == "1"
# Set VW_OPEN_BROWSER=0 to disable the auto-open browser (always off in containers).
OPEN_BROWSER = os.environ.get("VW_OPEN_BROWSER", "1") == "1"
TAX_RATE = 0.05
SHIPPING_FEE = 50
PRODUCT_PRICE = 1000
PRODUCT_ID = "samsung-galaxy-virtual"

# V0.2 banking controls & pricing (all amounts in piasters, all periods UTC).
TRANSFER_MAX_PIASTERS = 500_000             # 5,000 EGP max per single transfer
TRANSFER_DAILY_LIMIT_PIASTERS = 1_000_000   # 10,000 EGP per user per day (principal only)
TOPUP_DAILY_LIMIT_PIASTERS = 2_000_000      # 20,000 EGP per user per day
TRANSFER_FEE_RATE_NUM = 5                   # 0.5% = 5/1000 of the transferred amount
TRANSFER_FEE_RATE_DEN = 1000
TRANSFER_FEE_MIN_PIASTERS = 100             # 1.00 EGP
TRANSFER_FEE_MAX_PIASTERS = 2_500           # 25.00 EGP
LARGE_TRANSFER_ALERT_PIASTERS = 300_000     # 3,000 EGP -> risk alert (flag only)
TRANSFER_VELOCITY_COUNT = 3                 # 3 transfers ...
TRANSFER_VELOCITY_WINDOW_SECONDS = 60       # ... within 60 seconds -> risk alert (flag only)

# Store catalog prices and orders are currently denominated in EGP. USD cards
# can be issued and funded, but checkout rejects currency mismatches.
