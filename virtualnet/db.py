import json
import sqlite3
from contextlib import contextmanager
from .config import DB_PATH, DATA, TAX_RATE, SHIPPING_FEE, PRODUCT_PRICE, PRODUCT_ID
from .security import hash_secret

def connect():
    DATA.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    # V0.6 — millions-scale tuning (safe defaults, applied per connection):
    conn.execute("PRAGMA journal_mode=WAL")     # persistent; readers never block the writer
    conn.execute("PRAGMA synchronous=NORMAL")   # safe under WAL; commits without per-txn fsync
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-32000")    # 32 MB page cache for GB-scale files
    conn.execute("PRAGMA mmap_size=536870912")  # 512 MB mmap: indexed reads avoid syscalls
    return conn

@contextmanager
def session():
    """Connection scope that commits/rolls back and always closes it.

    Closing deterministically matters on Windows, where an unclosed SQLite
    connection keeps the database file locked (temp dirs cannot be removed).
    """
    conn = connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def init_db():
    with connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS wallets(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL UNIQUE,
          balance_piasters INTEGER NOT NULL DEFAULT 0,
          FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS cards(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          brand TEXT NOT NULL, public_token TEXT UNIQUE NOT NULL,
          recovery_token_hash TEXT UNIQUE,
          status TEXT NOT NULL DEFAULT 'ACTIVE', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS ledger(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          kind TEXT NOT NULL, amount_piasters INTEGER NOT NULL,
          reference TEXT NOT NULL, note TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS products(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
          price_piasters INTEGER NOT NULL, stock INTEGER NOT NULL,
          currency TEXT NOT NULL DEFAULT 'EGP'
        );
        CREATE TABLE IF NOT EXISTS orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          product_id TEXT NOT NULL, quantity INTEGER NOT NULL,
          subtotal_piasters INTEGER NOT NULL, tax_piasters INTEGER NOT NULL,
          shipping_piasters INTEGER NOT NULL, total_piasters INTEGER NOT NULL,
          status TEXT NOT NULL, payment_ref TEXT UNIQUE,
          currency TEXT NOT NULL DEFAULT 'EGP', tracking_token_hash TEXT UNIQUE,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(user_id) REFERENCES users(id),
          FOREIGN KEY(product_id) REFERENCES products(id)
        );
        CREATE TABLE IF NOT EXISTS payments(
          id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL UNIQUE,
          user_id INTEGER NOT NULL, card_id INTEGER NOT NULL,
          amount_piasters INTEGER NOT NULL, status TEXT NOT NULL,
          idempotency_key TEXT UNIQUE NOT NULL, currency TEXT NOT NULL DEFAULT 'EGP',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(order_id) REFERENCES orders(id),
          FOREIGN KEY(user_id) REFERENCES users(id),
          FOREIGN KEY(card_id) REFERENCES cards(id)
        );
        CREATE TABLE IF NOT EXISTS refunds(
          id INTEGER PRIMARY KEY AUTOINCREMENT, payment_id INTEGER NOT NULL UNIQUE,
          user_id INTEGER NOT NULL, amount_piasters INTEGER NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(payment_id) REFERENCES payments(id)
        );
        CREATE TABLE IF NOT EXISTS order_items(
          id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
          product_id TEXT NOT NULL, quantity INTEGER NOT NULL,
          unit_price_piasters INTEGER NOT NULL, line_total_piasters INTEGER NOT NULL,
          FOREIGN KEY(order_id) REFERENCES orders(id),
          FOREIGN KEY(product_id) REFERENCES products(id)
        );
        CREATE TABLE IF NOT EXISTS product_meta(
          product_id TEXT PRIMARY KEY,
          category TEXT NOT NULL DEFAULT 'general',
          icon TEXT NOT NULL DEFAULT '▣',
          accent TEXT NOT NULL DEFAULT '#7c5cff',
          specs TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS card_details(
          card_id INTEGER PRIMARY KEY,
          pan TEXT NOT NULL,
          cvv TEXT NOT NULL,
          cvv_hash TEXT,
          expiry TEXT NOT NULL,
          balance_piasters INTEGER NOT NULL DEFAULT 0,
          FOREIGN KEY(card_id) REFERENCES cards(id)
        );
        CREATE TABLE IF NOT EXISTS order_events(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          order_id INTEGER NOT NULL,
          status TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
          actor_type TEXT NOT NULL,
          actor_id INTEGER,
          event_type TEXT NOT NULL,
          metadata TEXT,
          FOREIGN KEY(order_id) REFERENCES orders(id)
        );
        CREATE INDEX IF NOT EXISTS idx_order_events_order_time
          ON order_events(order_id, created_at, id);
        CREATE TABLE IF NOT EXISTS operators(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          username TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS app_settings(
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS order_shipping(
          order_id INTEGER PRIMARY KEY,
          full_name TEXT NOT NULL,
          phone TEXT NOT NULL,
          governorate TEXT NOT NULL,
          city TEXT NOT NULL,
          address TEXT NOT NULL,
          notes TEXT NOT NULL DEFAULT '',
          FOREIGN KEY(order_id) REFERENCES orders(id)
        );
        CREATE TABLE IF NOT EXISTS customers(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL UNIQUE,
          full_name TEXT NOT NULL,
          phone TEXT NOT NULL,
          address TEXT NOT NULL DEFAULT '',
          governorate TEXT NOT NULL DEFAULT '',
          city TEXT NOT NULL DEFAULT '',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE INDEX IF NOT EXISTS idx_customers_phone ON customers(phone);
        """)
        # product_meta.specs was added after V0.3 shipped; add it to existing DBs.
        cols = {r["name"] for r in c.execute("PRAGMA table_info(product_meta)").fetchall()}
        if "specs" not in cols:
            c.execute("ALTER TABLE product_meta ADD COLUMN specs TEXT NOT NULL DEFAULT '{}'")
        # V0.4: per-card prepaid balance + payment rail marker.
        cd_cols = {r["name"] for r in c.execute("PRAGMA table_info(card_details)").fetchall()}
        if "balance_piasters" not in cd_cols:
            c.execute("ALTER TABLE card_details ADD COLUMN balance_piasters INTEGER NOT NULL DEFAULT 0")
        if "currency" not in cd_cols:
            c.execute("ALTER TABLE card_details ADD COLUMN currency TEXT NOT NULL DEFAULT 'EGP'")
        if "cvv_hash" not in cd_cols:
            c.execute("ALTER TABLE card_details ADD COLUMN cvv_hash TEXT")
        for row in c.execute("SELECT card_id, cvv FROM card_details WHERE cvv_hash IS NULL AND cvv <> ''").fetchall():
            digest = hash_secret(row["cvv"])
            c.execute("UPDATE card_details SET cvv_hash=?, cvv='' WHERE card_id=?", (digest, row["card_id"]))
        card_cols = {r["name"] for r in c.execute("PRAGMA table_info(cards)").fetchall()}
        if "recovery_token_hash" not in card_cols:
            c.execute("ALTER TABLE cards ADD COLUMN recovery_token_hash TEXT")
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_cards_recovery_token_hash ON cards(recovery_token_hash)"
        )
        # V0.6 — millions-scale schema: unique PAN + hot lookup indexes.
        # The unique index on pan is the algorithmic backbone of card
        # independence at scale: it guarantees no two cards share a number
        # AND turns checkout lookup from a full table scan (O(n) seconds at
        # millions of rows) into an O(log n) index seek (~microseconds).
        try:
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_card_details_pan ON card_details(pan)")
        except sqlite3.IntegrityError:
            # Legacy database that somehow contains duplicate PANs: keep it
            # working with a plain index instead of refusing to start.
            c.execute("CREATE INDEX IF NOT EXISTS idx_card_details_pan ON card_details(pan)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_cards_user ON cards(user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_ledger_user ON ledger(user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id)")
        # Store side at millions of orders: tracking views, refund stock-restore
        # and order details all read order_items by order_id — without this
        # index every such read scans the whole (multi-million-row) table.
        c.execute("CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id)")
        # Bulk issuance manifest (one row per bulk batch; per-card secrets go
        # to the JSONL export file, per-card money to card_details as before).
        c.execute("""CREATE TABLE IF NOT EXISTS card_batches(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          requested INTEGER NOT NULL,
          issued INTEGER NOT NULL DEFAULT 0,
          balance_minor INTEGER NOT NULL,
          currency TEXT NOT NULL,
          brand TEXT NOT NULL,
          note TEXT NOT NULL DEFAULT '',
          export_path TEXT,
          elapsed_seconds REAL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        order_cols = {r["name"] for r in c.execute("PRAGMA table_info(orders)").fetchall()}
        if "currency" not in order_cols:
            c.execute("ALTER TABLE orders ADD COLUMN currency TEXT NOT NULL DEFAULT 'EGP'")
        if "tracking_token_hash" not in order_cols:
            c.execute("ALTER TABLE orders ADD COLUMN tracking_token_hash TEXT")
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_tracking_token_hash ON orders(tracking_token_hash)"
        )
        product_cols = {r["name"] for r in c.execute("PRAGMA table_info(products)").fetchall()}
        if "currency" not in product_cols:
            c.execute("ALTER TABLE products ADD COLUMN currency TEXT NOT NULL DEFAULT 'EGP'")
        pay_cols = {r["name"] for r in c.execute("PRAGMA table_info(payments)").fetchall()}
        if "rail" not in pay_cols:
            c.execute("ALTER TABLE payments ADD COLUMN rail TEXT NOT NULL DEFAULT 'ACCOUNT'")
        if "currency" not in pay_cols:
            c.execute("ALTER TABLE payments ADD COLUMN currency TEXT NOT NULL DEFAULT 'EGP'")
        # Catalog metadata lives in product_meta so the V0.1 products table
        # (and its rows) stay byte-identical across upgrades.
        specs = {
            PRODUCT_ID: {"الشاشة": "6.7 بوصة Dynamic AMOLED", "المعالج": "Octa-core 3.2GHz", "الذاكرة": "8GB RAM / 256GB", "البطارية": "5000mAh شحن سريع 45W", "الكاميرا": "50MP + 12MP + 10MP"},
            "aurora-buds": {"نوع الاتصال": "Bluetooth 5.3", "عمر البطارية": "8 ساعات + 24 من العلبة", "إلغاء الضوضاء": "ANC هجين -42dB", "مقاومة الماء": "IPX5", "الوزن": "4.9جم لكل سماعة"},
            "pixel-watch-s2": {"الشاشة": "1.4 بوصة AMOLEDalways-on", "المستشعرات": "نبض + SpO2 + ECG", "البطارية": "36 ساعة", "مقاومة الماء": "5ATM + IP68", "النظام": "Wear OS"},
            "mech-keyboard-75": {"التخطيط": "75% (84 مفتاح)", "السويتشات": "Hot-swap ثلاثية", "الإضاءة": "RGB لكل مفتاح", "الاتصال": "USB-C + Bluetooth 5.1", "الهيكل": "ألومنيوم CNC"},
            "usb-c-hub-7in1": {"المنافذ": "HDMI 4K@60 + 3×USB-A + SD + PD 100W", "السرعة": "USB 3.0 5Gbps", "التوافق": "Windows / macOS / Android", "الأبعاد": "11×6.5×1.8 سم"},
            "monitor-4k-27": {"الدقة": "3840×2160 UHD", "معدل التحديث": "144Hz", "اللوحة": "IPS 1ms", "السطوع": "400 nits HDR400", "المنافذ": "HDMI 2.1 ×2 + DP 1.4"},
            "webcam-4k-pro": {"الدقة": "3840×2160@30fps", "الحساس": "1/1.8 CMOS", "الميكروفون": "ستريو مع عزل ضوضاء", "الزاوية": "90° قابل للتعديل", "الإضاءة": "HDR تلقائي"},
            "power-bank-20k": {"السعة": "20000mAh (74Wh)", "الشحن السريع": "PD 3.0 65W", "المنافذ": "2×USB-C + 1×USB-A", "الشحن الكامل": "≈2.5 ساعة", "الشهادة": "شحن على الطائرات"},
            "smart-speaker-mini": {"الصوت": "360° صوت مكاني", "المساعد": "مساعد صوتي عربي/إنجليزي", "الاتصال": "Wi-Fi 6 + Bluetooth 5.0", "الأبعاد": "12×12×14 سم", "الوزن": "580جم"},
        }
        for pid, cat, icon, accent in (
            (PRODUCT_ID, "phones", "📱", "#1428a0"),
            ("aurora-buds", "audio", "🎧", "#0ea5e9"),
            ("pixel-watch-s2", "wearables", "⌚", "#f59e0b"),
            ("mech-keyboard-75", "accessories", "⌨️", "#8b5cf6"),
            ("usb-c-hub-7in1", "accessories", "🔌", "#10b981"),
            ("monitor-4k-27", "displays", "🖥️", "#6366f1"),
            ("webcam-4k-pro", "accessories", "📷", "#ec4899"),
            ("power-bank-20k", "accessories", "🔋", "#eab308"),
            ("smart-speaker-mini", "audio", "🔊", "#14b8a6"),
        ):
            c.execute("INSERT OR IGNORE INTO product_meta(product_id,category,icon,accent,specs) VALUES(?,?,?,?,?)",
                      (pid, cat, icon, accent, json.dumps(specs.get(pid, {}), ensure_ascii=False)))
        had_products = c.execute("SELECT COUNT(*) AS n FROM products").fetchone()["n"] > 0
        c.execute("INSERT OR IGNORE INTO products(id,name,description,price_piasters,stock) VALUES(?,?,?,?,?)",
                  (PRODUCT_ID, "Samsung Galaxy Virtual", "هاتف افتراضي لأغراض اختبار التجارة الإلكترونية. ليس منتجاً حقيقياً.", PRODUCT_PRICE*100, 100))
        # V0.3 demo catalog is seeded only on a fresh database: upgrading an
        # existing V0.1 archive must not add rows to the products table.
        if not had_products:
            for pid, name, desc, price, stock in (
                ("aurora-buds", "Aurora Buds Pro", "سماعات لاسلكية بخاصية إلغاء الضوضاء. منتج افتراضي.", 450, 60),
                ("pixel-watch-s2", "Pixel Watch S2", "ساعة ذكية بمتابعة لياقة ونوم. منتج افتراضي.", 1200, 40),
                ("mech-keyboard-75", "Mech Keyboard 75%", "لوحة مفاتيح ميكانيكية مضيئة. منتج افتراضي.", 800, 80),
                ("usb-c-hub-7in1", "USB-C Hub 7-in-1", "مجمع منافذ USB-C مع HDMI وشحن. منتج افتراضي.", 300, 120),
                ("monitor-4k-27", "Monitor 4K 27\"", "شاشة عرض 4K بمعدل تحديث 144Hz. منتج افتراضي.", 2500, 25),
                ("webcam-4k-pro", "Webcam 4K Pro", "كاميرا ويب بدقة 4K وإضاءة تلقائية. منتج افتراضي.", 600, 90),
                ("power-bank-20k", "Power Bank 20K", "شاحن متنقل بسعة 20000mAh وشحن سريع. منتج افتراضي.", 350, 150),
                ("smart-speaker-mini", "Smart Speaker Mini", "مكبر صوت ذكي بمساعد صوتي. منتج افتراضي.", 700, 70),
            ):
                c.execute("INSERT OR IGNORE INTO products(id,name,description,price_piasters,stock) VALUES(?,?,?,?,?)",
                          (pid, name, desc, price*100, stock))
        c.execute("INSERT OR IGNORE INTO users(id,username,password_hash) VALUES(1,'demo','!demo-account-no-password-login')")
        c.execute("INSERT OR IGNORE INTO wallets(user_id,balance_piasters) VALUES(1,0)")
        # V0.2 banking layer: create its schema, seed system accounts and migrate
        # existing V0.1 wallets / unrefunded sales once (guarded by bank_migrations).
        from .banking import ensure_schema_and_migrate
        ensure_schema_and_migrate(c)
        c.execute(
            """INSERT INTO order_events(order_id,status,actor_type,actor_id,event_type)
               SELECT o.id,o.status,'SYSTEM',NULL,'MIGRATION_SNAPSHOT'
               FROM orders o
               WHERE NOT EXISTS (SELECT 1 FROM order_events e WHERE e.order_id=o.id)"""
        )
