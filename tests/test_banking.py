"""Tests for the V0.2 banking layer (stage 2).

Covers: schema, V0.1 -> V0.2 migration (non-destructive + idempotent),
double-entry invariants, transfers (fee + limits + risk alerts), holds
(authorize/capture/void, concurrency), reversals, statements, audit trail,
Stage-2 integration (topup / payment / refund post to the ledger and the
wallet row mirrors the ledger), and tamper detection with difference == 0.
"""
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path

from virtualnet import banking, db, service
from virtualnet.config import PRODUCT_ID


@contextmanager
def session():
    """Connection helper that always closes (Windows keeps files locked otherwise)."""
    c = db.connect()
    try:
        with c:
            yield c
    finally:
        c.close()


# Exact V0.1 schema (before the banking layer existed) used to simulate an
# existing archive database that is being upgraded in place.
LEGACY_V01_SCHEMA = """
CREATE TABLE users(
  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE wallets(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL UNIQUE,
  balance_piasters INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE cards(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
  brand TEXT NOT NULL, public_token TEXT UNIQUE NOT NULL,
  status TEXT NOT NULL DEFAULT 'ACTIVE', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
  kind TEXT NOT NULL, amount_piasters INTEGER NOT NULL,
  reference TEXT NOT NULL, note TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE products(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
  price_piasters INTEGER NOT NULL, stock INTEGER NOT NULL
);
CREATE TABLE orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
  product_id TEXT NOT NULL, quantity INTEGER NOT NULL,
  subtotal_piasters INTEGER NOT NULL, tax_piasters INTEGER NOT NULL,
  shipping_piasters INTEGER NOT NULL, total_piasters INTEGER NOT NULL,
  status TEXT NOT NULL, payment_ref TEXT UNIQUE,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(user_id) REFERENCES users(id),
  FOREIGN KEY(product_id) REFERENCES products(id)
);
CREATE TABLE payments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL UNIQUE,
  user_id INTEGER NOT NULL, card_id INTEGER NOT NULL,
  amount_piasters INTEGER NOT NULL, status TEXT NOT NULL,
  idempotency_key TEXT UNIQUE NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(order_id) REFERENCES orders(id),
  FOREIGN KEY(user_id) REFERENCES users(id),
  FOREIGN KEY(card_id) REFERENCES cards(id)
);
CREATE TABLE refunds(
  id INTEGER PRIMARY KEY AUTOINCREMENT, payment_id INTEGER NOT NULL UNIQUE,
  user_id INTEGER NOT NULL, amount_piasters INTEGER NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(payment_id) REFERENCES payments(id)
);
"""


class BankingBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._old_paths = (db.DATA, db.DB_PATH)
        db.DATA = Path(self._tmp.name)
        db.DB_PATH = Path(self._tmp.name) / "bank.sqlite3"

    def tearDown(self):
        db.DATA, db.DB_PATH = self._old_paths

    # -- helpers ----------------------------------------------------------
    def fresh_db(self):
        db.init_db()

    def legacy_db(self, with_sales=True, alice_balance=90000):
        """Create a V0.1 database (no bank_* tables) with users and balances.

        demo(1): wallet 0
        alice(2): wallet 900.00 EGP (default); one unrefunded purchase of 1100.00 EGP
        bob(3): wallet 0; one refunded purchase of 1100.00 EGP
        """
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(LEGACY_V01_SCHEMA)
        conn.execute("INSERT INTO users(id,username,password_hash) VALUES(1,'demo','!demo')")
        conn.execute("INSERT INTO users(id,username,password_hash) VALUES(2,'alice','x')")
        conn.execute("INSERT INTO users(id,username,password_hash) VALUES(3,'bob','x')")
        conn.execute(
            "INSERT INTO wallets(user_id,balance_piasters) VALUES(1,0),(2,?),(3,0)",
            (int(alice_balance),),
        )
        conn.execute("INSERT INTO cards(id,user_id,brand,public_token) VALUES(1,2,'VISA','VNET-OLD001')")
        conn.execute(
            "INSERT INTO products(id,name,description,price_piasters,stock) VALUES(?,?,?,?,?)",
            (PRODUCT_ID, "Samsung Galaxy Virtual", "هاتف افتراضي", 100000, 100),
        )
        conn.execute(
            """INSERT INTO orders(id,user_id,product_id,quantity,subtotal_piasters,tax_piasters,
               shipping_piasters,total_piasters,status,payment_ref)
               VALUES(1,2,?,1,100000,5000,5000,110000,'PAID','PAY-OLD0001')""",
            (PRODUCT_ID,),
        )
        conn.execute(
            """INSERT INTO orders(id,user_id,product_id,quantity,subtotal_piasters,tax_piasters,
               shipping_piasters,total_piasters,status,payment_ref)
               VALUES(2,3,?,1,100000,5000,5000,110000,'REFUNDED','PAY-OLD0002')""",
            (PRODUCT_ID,),
        )
        conn.execute(
            """INSERT INTO payments(order_id,user_id,card_id,amount_piasters,status,idempotency_key)
               VALUES(1,2,1,110000,'APPROVED','legacy-key-1')"""
        )
        conn.execute(
            """INSERT INTO payments(order_id,user_id,card_id,amount_piasters,status,idempotency_key)
               VALUES(2,3,1,110000,'REFUNDED','legacy-key-2')"""
        )
        conn.execute("INSERT INTO refunds(payment_id,user_id,amount_piasters) VALUES(2,3,110000)")
        conn.execute(
            "INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(2,'TOPUP',200000,'TOP-OLD','قديم')"
        )
        conn.commit()
        conn.close()

    def upgraded_legacy_db(self, with_sales=True, alice_balance=90000):
        self.legacy_db(with_sales=with_sales, alice_balance=alice_balance)
        db.init_db()

    @staticmethod
    def snapshot():
        # Compare only shipped columns; additive migration columns must not make
        # preserved V0.1 values look like rewritten data.
        cols = {
            "cards": "id,user_id,brand,public_token,status,created_at",
            "products": "id,name,description,price_piasters,stock",
            "orders": "id,user_id,product_id,quantity,subtotal_piasters,tax_piasters,shipping_piasters,total_piasters,status,payment_ref,created_at",
            "payments": "id,order_id,user_id,card_id,amount_piasters,status,idempotency_key,created_at",
        }
        with session() as c:
            out = {}
            for t in ("users", "wallets", "cards", "ledger", "products", "orders", "payments", "refunds"):
                sel = cols.get(t, "*")
                out[t] = [tuple(r) for r in c.execute("SELECT %s FROM %s ORDER BY id" % (sel, t)).fetchall()]
            return out

    def fresh_users(self):
        """Fresh DB with two funded users: alice (1000 EGP) and bob (0)."""
        self.fresh_db()
        alice = service.create_user("alice", "secret123")
        bob = service.create_user("bob", "secret123")
        service.topup(alice, 1000)
        return alice, bob

    @staticmethod
    def account_id(user_id):
        with session() as c:
            return banking.account_for_user(c, user_id)

    @staticmethod
    def system_balance(code):
        with session() as c:
            acc = banking.system_account(c, code, code)
            return banking._balance(c, acc)

    @staticmethod
    def journal_by_key(op_key):
        with session() as c:
            row = c.execute("SELECT * FROM bank_journals WHERE op_key=?", (op_key,)).fetchone()
            return dict(row) if row else None

    @staticmethod
    def entries_of(journal_id):
        with session() as c:
            rows = c.execute(
                """SELECT a.code, a.account_type, e.side, e.amount_piasters
                   FROM bank_entries e JOIN bank_accounts a ON a.id = e.account_id
                   WHERE e.journal_id=? ORDER BY e.id""",
                (journal_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def count(table):
        with session() as c:
            return int(c.execute("SELECT COUNT(*) AS n FROM %s" % table).fetchone()["n"])


# ---------------------------------------------------------------------------
# Schema, amounts, fees
# ---------------------------------------------------------------------------

class SchemaAndAccountTests(BankingBase):
    def test_01_fresh_db_creates_banking_schema(self):
        self.fresh_db()
        with session() as c:
            tables = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            for t in ("bank_accounts", "bank_journals", "bank_entries", "bank_holds", "bank_migrations",
                      "bank_payment_links", "bank_audit", "bank_risk_alerts"):
                self.assertIn(t, tables)
            codes = {r["code"] for r in c.execute(
                "SELECT code FROM bank_accounts WHERE account_type='SYSTEM'").fetchall()}
            self.assertEqual(codes, {"SYS-OPENING", "SYS-CLEARING", "SYS-MERCHANT",
                                     "SYS-TAX", "SYS-SHIPPING", "SYS-FEES", "SYS-CARDS",
                                     "SYS-CARD-FUNDING-EGP", "SYS-CARDS-USD", "SYS-CARD-FUNDING-USD"})
            # demo user gets a customer account at zero balance
            row = c.execute("SELECT code FROM bank_accounts WHERE user_id=1").fetchone()
            self.assertEqual(row["code"], "USR-00000001")
            cols = {r["name"] for r in c.execute("PRAGMA table_info(bank_journals)").fetchall()}
            self.assertIn("reverses_journal_id", cols)
            idx = c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_bank_journals_reverses'"
            ).fetchone()
            self.assertIsNotNone(idx)
        self.assertTrue(banking.ledger_check()["balanced"])

    def test_02_parse_amount_piasters(self):
        self.assertEqual(banking.parse_amount_piasters("10.50"), 1050)
        self.assertEqual(banking.parse_amount_piasters(100), 10000)
        self.assertEqual(banking.parse_amount_piasters("0.01"), 1)
        for bad in (0, -5, "0", "-1", "10.005", "abc", None, True, False, float("nan"), float("inf")):
            with self.assertRaises(ValueError, msg=repr(bad)):
                banking.parse_amount_piasters(bad)
        with self.assertRaises(ValueError):
            banking.parse_amount_piasters(banking.MAX_AMOUNT_PIASTERS + 1)

    def test_03_transfer_fee_bounds(self):
        self.assertEqual(banking.transfer_fee(100), 100)        # 1 EGP  -> min 1.00
        self.assertEqual(banking.transfer_fee(10000), 100)      # 100 EGP -> 0.50 clamped up to 1.00
        self.assertEqual(banking.transfer_fee(100000), 500)     # 1,000 EGP -> 5.00
        self.assertEqual(banking.transfer_fee(400000), 2000)    # 4,000 EGP -> 20.00
        self.assertEqual(banking.transfer_fee(500000), 2500)    # 5,000 EGP -> 25.00
        self.assertEqual(banking.transfer_fee(600000), 2500)    # clamped to max 25.00

    def test_04_account_for_user_idempotent(self):
        self.fresh_db()
        uid = service.create_user("carol", "secret123")
        with session() as c:
            a1 = banking.account_for_user(c, uid)
            a2 = banking.account_for_user(c, uid)
            self.assertEqual(a1, a2)
            row = c.execute("SELECT * FROM bank_accounts WHERE id=?", (a1,)).fetchone()
            self.assertEqual(row["code"], "USR-%08d" % uid)
            self.assertEqual(row["account_type"], "CUSTOMER")
            self.assertEqual(banking._balance(c, a1), 0)
        self.assertEqual(service.wallet(uid), 0)


# ---------------------------------------------------------------------------
# Migration from V0.1
# ---------------------------------------------------------------------------

class MigrationTests(BankingBase):
    def test_10_legacy_upgrade_preserves_v01_rows(self):
        self.legacy_db()
        before = self.snapshot()
        db.init_db()
        after = self.snapshot()
        self.assertEqual(before, after)

    def test_11_migration_markers_and_details(self):
        self.upgraded_legacy_db()
        with session() as c:
            rows = c.execute("SELECT name, details, completed_at FROM bank_migrations ORDER BY name").fetchall()
        names = [r["name"] for r in rows]
        self.assertEqual(names, ["V02_HISTORICAL_MERCHANT_SALES", "V02_OPENING_BALANCES",
                                 "V05_CARD_OPENING_BALANCES"])
        by_name = {r["name"]: r for r in rows}
        for r in rows:
            self.assertTrue(r["completed_at"])
        opening = json.loads(by_name["V02_OPENING_BALANCES"]["details"])
        self.assertEqual(opening["stage"], banking.STAGE_VERSION)
        self.assertEqual(opening["wallets_migrated"], 1)
        self.assertEqual(opening["total_amount_piasters"], 90000)
        self.assertEqual(opening["legacy_ledger_watermark"], 1)
        sales = json.loads(by_name["V02_HISTORICAL_MERCHANT_SALES"]["details"])
        self.assertEqual(sales["payments_count"], 1)
        self.assertEqual(sales["total_amount_piasters"], 110000)
        self.assertEqual(sales["legacy_ledger_watermark"], 1)
        card_opening = json.loads(by_name["V05_CARD_OPENING_BALANCES"]["details"])
        self.assertEqual(card_opening["cards_migrated"], 0)

    def test_12_opening_journal_balances(self):
        self.upgraded_legacy_db()
        with session() as c:
            self.assertEqual(banking.account_balance(c, 2), 90000)
            self.assertEqual(banking.account_balance(c, 1), 0)
            self.assertEqual(banking.account_balance(c, 3), 0)
        self.assertEqual(self.system_balance("SYS-OPENING"), -(90000 + 110000))
        self.assertEqual(self.system_balance("SYS-MERCHANT"), 110000)
        self.assertEqual(self.system_balance("SYS-CLEARING"), 0)
        self.assertTrue(banking.ledger_check()["balanced"])

    def test_13_reinit_is_idempotent(self):
        self.upgraded_legacy_db()
        with session() as c:
            journals = c.execute("SELECT COUNT(*) AS n FROM bank_journals").fetchone()["n"]
            migrations = c.execute("SELECT COUNT(*) AS n FROM bank_migrations").fetchone()["n"]
            accounts = c.execute("SELECT COUNT(*) AS n FROM bank_accounts").fetchone()["n"]
        db.init_db()
        with session() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) AS n FROM bank_journals").fetchone()["n"], journals)
            self.assertEqual(c.execute("SELECT COUNT(*) AS n FROM bank_migrations").fetchone()["n"], migrations)
            self.assertEqual(c.execute("SELECT COUNT(*) AS n FROM bank_accounts").fetchone()["n"], accounts)

    def test_14_wallet_mirror_matches_ledger_after_upgrade(self):
        self.upgraded_legacy_db()
        rec = banking.reconciliation()
        self.assertEqual(rec["matched_count"], 3)
        self.assertEqual(rec["divergent_count"], 0)
        self.assertEqual(rec["unexplained_count"], 0)
        self.assertEqual(rec["legacy_ledger_watermark"], 1)
        for item in rec["items"]:
            self.assertEqual(item["expected_difference_piasters"], 0)
            self.assertEqual(item["residual_piasters"], 0)
            self.assertEqual(item["difference_reason"], banking.REASON_MATCHED)
        alice = [i for i in rec["items"] if i["user_id"] == 2][0]
        self.assertEqual(alice["wallet_piasters"], 90000)
        self.assertEqual(alice["ledger_piasters"], 90000)
        self.assertEqual(alice["opening_piasters"], 90000)

    def test_15_new_user_gets_zero_account(self):
        self.upgraded_legacy_db()
        uid = service.create_user("dave", "secret123")
        s = banking.user_summary(uid)
        self.assertEqual(s["balance_piasters"], 0)
        self.assertEqual(s["account"]["code"], "USR-%08d" % uid)
        self.assertEqual(banking.reconciliation()["matched_count"], 4)

    def test_16_stage1_markers_without_details_are_backfilled(self):
        # Simulate a stage-1.0 database: bank_migrations has no details column.
        self.legacy_db()
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("CREATE TABLE bank_migrations(name TEXT PRIMARY KEY, completed_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("INSERT INTO bank_migrations(name) VALUES('V02_OPENING_BALANCES')")
        conn.execute("INSERT INTO bank_migrations(name) VALUES('V02_HISTORICAL_MERCHANT_SALES')")
        conn.commit()
        conn.close()
        db.init_db()
        with session() as c:
            cols = {r["name"] for r in c.execute("PRAGMA table_info(bank_migrations)").fetchall()}
            self.assertIn("details", cols)
            rows = c.execute("SELECT name, details FROM bank_migrations ORDER BY name").fetchall()
        details = {r["name"]: json.loads(r["details"]) for r in rows}
        self.assertTrue(details["V02_OPENING_BALANCES"]["backfilled"])
        self.assertEqual(details["V02_OPENING_BALANCES"]["wallets_migrated"], 0)
        self.assertTrue(details["V02_HISTORICAL_MERCHANT_SALES"]["backfilled"])
        # legacy wallet rows untouched even though no opening journals were posted
        self.assertEqual(service.wallet(2), 900.0)

    def test_17_legacy_card_balances_move_to_currency_float_and_hash_cvv(self):
        self.legacy_db()
        with sqlite3.connect(db.DB_PATH) as conn:
            conn.execute(
                """CREATE TABLE card_details(
                   card_id INTEGER PRIMARY KEY,pan TEXT NOT NULL,cvv TEXT NOT NULL,expiry TEXT NOT NULL,
                   balance_piasters INTEGER NOT NULL DEFAULT 0,currency TEXT NOT NULL DEFAULT 'EGP')"""
            )
            conn.execute(
                "INSERT INTO card_details(card_id,pan,cvv,expiry,balance_piasters,currency) VALUES(1,?,?,?,?,?)",
                ("4111111111111111","123","12/30",54321,"USD"),
            )
        db.init_db()
        with session() as c:
            details=c.execute(
                "SELECT cvv,cvv_hash,balance_piasters,currency FROM card_details WHERE card_id=1"
            ).fetchone()
            float_account=c.execute(
                "SELECT id,currency FROM bank_accounts WHERE code='SYS-CARDS-USD'"
            ).fetchone()
            float_balance=banking._balance(c,float_account["id"])
        self.assertEqual(details["cvv"],"")
        self.assertTrue(details["cvv_hash"])
        self.assertEqual(details["balance_piasters"],54321)
        self.assertEqual(details["currency"],"USD")
        self.assertEqual(float_account["currency"],"USD")
        self.assertEqual(float_balance,54321)
        self.assertTrue(banking.reconciliation()["cards_balanced"])
        self.assertTrue(banking.ledger_check()["balanced"])


# ---------------------------------------------------------------------------
# Transfers (fee, idempotency, wallet mirror)
# ---------------------------------------------------------------------------

class TransferTests(BankingBase):
    def setUp(self):
        super().setUp()
        self.alice, self.bob = self.fresh_users()

    def test_20_transfer_moves_funds_and_charges_fee(self):
        r = banking.transfer(self.alice, self.bob, 100, "T-20")
        self.assertFalse(r["duplicate"])
        self.assertEqual(r["amount_piasters"], 10000)
        self.assertEqual(r["fee_piasters"], 100)
        self.assertEqual(r["total_debit_piasters"], 10100)
        self.assertEqual(r["balance_piasters"], 100000 - 10100)
        self.assertEqual(r["available_piasters"], 100000 - 10100)
        with session() as c:
            self.assertEqual(banking.account_balance(c, self.alice), 89900)
            self.assertEqual(banking.account_balance(c, self.bob), 10000)
        self.assertEqual(self.system_balance("SYS-FEES"), 100)
        self.assertEqual(service.wallet(self.alice), 899.0)
        self.assertEqual(service.wallet(self.bob), 100.0)
        self.assertTrue(banking.ledger_check()["balanced"])

    def test_21_transfer_journal_entries(self):
        r = banking.transfer(self.alice, self.bob, 100, "T-21")
        entries = self.entries_of(r["journal_id"])
        self.assertEqual(
            sorted((e["code"], e["side"], e["amount_piasters"]) for e in entries),
            sorted([
                ("USR-%08d" % self.alice, "DEBIT", 10100),
                ("USR-%08d" % self.bob, "CREDIT", 10000),
                ("SYS-FEES", "CREDIT", 100),
            ]),
        )
        j = self.journal_by_key("T-21")
        self.assertEqual(j["kind"], "TRANSFER")
        self.assertEqual(j["actor_user_id"], self.alice)

    def test_22_idempotent_transfer_replay(self):
        r1 = banking.transfer(self.alice, self.bob, 100, "T-22")
        journals_before = self.count("bank_journals")
        r2 = banking.transfer(self.alice, self.bob, 100, "T-22")
        self.assertTrue(r2["duplicate"])
        self.assertEqual(r2["journal_id"], r1["journal_id"])
        self.assertEqual(r2["fee_piasters"], 100)
        self.assertEqual(r2["amount_piasters"], 10000)
        self.assertEqual(r2["balance_piasters"], r1["balance_piasters"])
        self.assertEqual(self.count("bank_journals"), journals_before)
        with session() as c:
            self.assertEqual(banking.account_balance(c, self.alice), 89900)
            self.assertEqual(banking.account_balance(c, self.bob), 10000)

    def test_23_op_key_owned_by_another_user_or_kind(self):
        banking.transfer(self.alice, self.bob, 10, "T-23")
        carol = service.create_user("carol", "secret123")
        service.topup(carol, 100)
        with self.assertRaises(banking.DuplicateOperation):
            banking.transfer(carol, self.bob, 10, "T-23")
        with self.assertRaises(banking.DuplicateOperation):
            banking.authorize(self.alice, 10, "x", "T-23")

    def test_24_invalid_transfers_rejected(self):
        with self.assertRaises(ValueError):
            banking.transfer(self.alice, self.alice, 10, "T-24a")
        with self.assertRaises(ValueError):
            banking.transfer(self.alice, 99999, 10, "T-24b")
        with self.assertRaises(ValueError):
            banking.transfer(self.alice, self.bob, 0, "T-24c")
        with self.assertRaises(ValueError):
            banking.transfer(self.alice, self.bob, "10.005", "T-24d")
        self.assertIsNone(self.journal_by_key("T-24a"))

    def test_25_insufficient_available_including_fee(self):
        # 1000 EGP available; 1000 EGP transfer needs 1000 + 5.00 fee = 1005.
        with self.assertRaises(banking.InsufficientAvailable):
            banking.transfer(self.alice, self.bob, 1000, "T-25a")
        self.assertIsNone(self.journal_by_key("T-25a"))
        # Active holds reduce available funds.
        banking.authorize(self.alice, 500, "hold", "H-25")
        with self.assertRaises(banking.InsufficientAvailable):
            banking.transfer(self.alice, self.bob, 500, "T-25b")
        with session() as c:
            self.assertEqual(banking.account_balance(c, self.alice), 100000)
            self.assertEqual(banking.account_balance(c, self.bob), 0)

    def test_26_wallet_mirror_and_reconciliation(self):
        banking.transfer(self.alice, self.bob, 250, "T-26")
        rec = banking.reconciliation()
        self.assertEqual(rec["divergent_count"], 0)
        self.assertEqual(rec["matched_count"], 3)
        for item in rec["items"]:
            self.assertEqual(item["difference_piasters"], 0)
            self.assertEqual(item["difference_reason"], banking.REASON_MATCHED)
            self.assertEqual(item["expected_difference_piasters"], 0)
        alice = [i for i in rec["items"] if i["user_id"] == self.alice][0]
        self.assertEqual(alice["wallet_piasters"], alice["ledger_piasters"])
        self.assertEqual(alice["wallet_piasters"], 100000 - 25000 - 125)

    def test_27_transfer_audit_has_before_after(self):
        r = banking.transfer(self.alice, self.bob, 100, "T-27")
        rows = banking.audit_trail(self.alice)
        tr = [a for a in rows if a["action"] == "TRANSFER"][0]
        self.assertEqual(tr["balance_before_piasters"], 100000)
        self.assertEqual(tr["balance_after_piasters"], 89900)
        self.assertEqual(tr["amount_piasters"], 10100)
        self.assertEqual(tr["journal_id"], r["journal_id"])
        self.assertEqual(tr["details"]["fee_piasters"], 100)
        self.assertEqual(tr["details"]["amount_piasters"], 10000)
        self.assertEqual(tr["details"]["target_user_id"], self.bob)


# ---------------------------------------------------------------------------
# Limits and risk alerts
# ---------------------------------------------------------------------------

class LimitAndRiskTests(BankingBase):
    def test_28_single_transfer_max_limit(self):
        self.upgraded_legacy_db(alice_balance=2_000_000)
        with self.assertRaises(banking.LimitExceeded):
            banking.transfer(2, 3, "5000.01", "L-28a")
        r = banking.transfer(2, 3, 5000, "L-28b")
        self.assertEqual(r["amount_piasters"], 500000)
        self.assertEqual(r["fee_piasters"], 2500)

    def test_29_daily_limit_counts_principal_only(self):
        self.upgraded_legacy_db(alice_balance=2_000_000)
        banking.transfer(2, 3, 5000, "L-29a")
        lim = banking.limits_summary(2)
        self.assertEqual(lim["transfer_used_today_piasters"], 500000)  # fee excluded
        self.assertEqual(lim["transfer_remaining_today_piasters"], 500000)
        banking.transfer(2, 3, 5000, "L-29b")
        lim = banking.limits_summary(2)
        self.assertEqual(lim["transfer_used_today_piasters"], 1000000)
        self.assertEqual(lim["transfer_remaining_today_piasters"], 0)
        with self.assertRaises(banking.LimitExceeded):
            banking.transfer(2, 3, 1, "L-29c")
        self.assertIsNone(self.journal_by_key("L-29c"))
        with session() as c:
            # 2,000,000 - 2 * (500,000 + 2,500)
            self.assertEqual(banking.account_balance(c, 2), 995000)
        rec = banking.reconciliation()
        self.assertEqual(rec["divergent_count"], 0)

    def test_30_topup_daily_limit(self):
        self.fresh_db()
        alice = service.create_user("alice", "secret123")
        service.topup(alice, 20000)
        self.assertEqual(service.wallet(alice), 20000.0)
        with self.assertRaises(banking.LimitExceeded):
            service.topup(alice, 0.01)
        self.assertEqual(service.wallet(alice), 20000.0)
        lim = banking.limits_summary(alice)
        self.assertEqual(lim["topup_used_today_piasters"], 2000000)
        self.assertEqual(lim["topup_remaining_today_piasters"], 0)
        self.assertEqual(self.count("bank_journals"), 1)

    def test_31_large_transfer_alert_is_flag_only(self):
        self.fresh_db()
        alice = service.create_user("alice", "secret123")
        bob = service.create_user("bob", "secret123")
        service.topup(alice, 4000)
        self.assertEqual(banking.risk_alerts(alice), [])
        r = banking.transfer(alice, bob, 3000, "R-31")
        self.assertEqual(r["fee_piasters"], 1500)
        alerts = banking.risk_alerts(alice)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["rule"], "LARGE_TRANSFER")
        self.assertEqual(alerts[0]["severity"], "MEDIUM")
        self.assertEqual(alerts[0]["details"]["amount_piasters"], 300000)
        self.assertEqual(alerts[0]["journal_id"], r["journal_id"])
        # the transfer was not blocked
        with session() as c:
            self.assertEqual(banking.account_balance(c, bob), 300000)

    def test_32_velocity_alert_after_three_transfers(self):
        self.fresh_db()
        alice = service.create_user("alice", "secret123")
        bob = service.create_user("bob", "secret123")
        service.topup(alice, 5000)
        banking.transfer(alice, bob, 10, "V-1")
        banking.transfer(alice, bob, 10, "V-2")
        self.assertEqual(banking.risk_alerts(alice), [])
        r = banking.transfer(alice, bob, 10, "V-3")
        alerts = banking.risk_alerts(alice)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["rule"], "VELOCITY_TRANSFERS")
        self.assertEqual(alerts[0]["severity"], "HIGH")
        self.assertEqual(alerts[0]["details"]["count"], 3)
        self.assertEqual(alerts[0]["journal_id"], r["journal_id"])
        self.assertEqual(alerts[0]["user_id"], alice)

    def test_33_limits_summary_shape(self):
        self.fresh_db()
        lim = banking.limits_summary(1)
        self.assertEqual(lim["transfer_max_piasters"], 500000)
        self.assertEqual(lim["transfer_daily_limit_piasters"], 1000000)
        self.assertEqual(lim["topup_daily_limit_piasters"], 2000000)
        self.assertEqual(lim["transfer_used_today_piasters"], 0)
        self.assertEqual(lim["topup_used_today_piasters"], 0)
        self.assertEqual(lim["transfer_fee"]["min_piasters"], 100)
        self.assertEqual(lim["transfer_fee"]["max_piasters"], 2500)
        self.assertEqual(lim["transfer_fee"]["rate"], "0.5%")
        self.assertIn("UTC", lim["day_basis"])


# ---------------------------------------------------------------------------
# Holds
# ---------------------------------------------------------------------------

class HoldTests(BankingBase):
    def setUp(self):
        super().setUp()
        self.alice, self.bob = self.fresh_users()

    def test_40_authorize_reduces_available_not_balance(self):
        r = banking.authorize(self.alice, 300, "حجز اختبار", "H-40")
        self.assertFalse(r["duplicate"])
        self.assertEqual(r["status"], "ACTIVE")
        self.assertEqual(r["balance_piasters"], 100000)
        self.assertEqual(r["held_piasters"], 30000)
        self.assertEqual(r["available_piasters"], 70000)
        self.assertEqual(service.wallet(self.alice), 1000.0)
        s = banking.user_summary(self.alice)
        self.assertEqual(s["balance_piasters"], 100000)
        self.assertEqual(s["held_piasters"], 30000)
        self.assertEqual(s["available_piasters"], 70000)
        self.assertEqual(s["holds"][0]["op_key"], "H-40")

    def test_41_void_releases_hold(self):
        banking.authorize(self.alice, 300, "حجز", "H-41")
        r = banking.void(self.alice, "H-41")
        self.assertEqual(r["status"], "VOID")
        self.assertEqual(r["held_piasters"], 0)
        self.assertEqual(r["available_piasters"], 100000)
        again = banking.void(self.alice, "H-41")
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["status"], "VOID")

    def test_42_capture_posts_journal_and_mirrors_wallet(self):
        banking.authorize(self.alice, 300, "حجز", "H-42")
        r = banking.capture(self.alice, "H-42")
        self.assertEqual(r["status"], "CAPTURED")
        self.assertEqual(r["balance_piasters"], 70000)
        self.assertEqual(r["held_piasters"], 0)
        self.assertEqual(r["available_piasters"], 70000)
        self.assertIsNotNone(r["journal_id"])
        self.assertEqual(self.system_balance("SYS-MERCHANT"), 30000)
        self.assertEqual(service.wallet(self.alice), 700.0)
        j = self.journal_by_key("CAPTURE:H-42")
        self.assertEqual(j["kind"], "HOLD_CAPTURE")
        self.assertEqual(j["id"], r["journal_id"])
        again = banking.capture(self.alice, "H-42")
        self.assertTrue(again["duplicate"])
        self.assertEqual(self.count("bank_journals"), 2)  # topup + one capture

    def test_43_capture_voided_and_void_captured_rejected(self):
        banking.authorize(self.alice, 100, "حجز", "H-43a")
        banking.void(self.alice, "H-43a")
        with self.assertRaises(ValueError):
            banking.capture(self.alice, "H-43a")
        banking.authorize(self.alice, 100, "حجز", "H-43b")
        banking.capture(self.alice, "H-43b")
        with self.assertRaises(ValueError):
            banking.void(self.alice, "H-43b")

    def test_44_hold_insufficient_available(self):
        with self.assertRaises(banking.InsufficientAvailable):
            banking.authorize(self.alice, 1001, "كبير", "H-44")
        self.assertEqual(banking.user_summary(self.alice)["held_piasters"], 0)

    def test_45_hold_op_key_reuse_with_different_amount(self):
        banking.authorize(self.alice, 100, "حجز", "H-45")
        dup = banking.authorize(self.alice, 100, "حجز", "H-45")
        self.assertTrue(dup["duplicate"])
        with self.assertRaises(banking.DuplicateOperation):
            banking.authorize(self.alice, 200, "حجز", "H-45")

    def test_46_transfer_cannot_use_held_funds(self):
        banking.authorize(self.alice, 900, "حجز", "H-46")
        # available = 100.00 EGP; a 100.00 transfer needs 100.00 + 1.00 fee
        with self.assertRaises(banking.InsufficientAvailable):
            banking.transfer(self.alice, self.bob, 100, "T-46a")
        # 99.00 + 1.00 fee == 100.00 fits exactly
        r = banking.transfer(self.alice, self.bob, 99, "T-46b")
        self.assertEqual(r["fee_piasters"], 100)
        self.assertEqual(r["available_piasters"], 0)
        with session() as c:
            self.assertEqual(banking.account_balance(c, self.alice), 90000)
        self.assertEqual(service.wallet(self.alice), 900.0)

    def test_47_three_thread_hold_race(self):
        results = []
        errors = []
        barrier = threading.Barrier(3)

        def worker(i):
            barrier.wait()
            try:
                r = banking.authorize(self.alice, 600, "race", "RACE-%d" % i)
                results.append(r["op_key"])
            except banking.InsufficientAvailable as e:
                errors.append(type(e).__name__)
            except Exception as e:  # pragma: no cover - surfaced by assertion below
                errors.append("%s: %s" % (type(e).__name__, e))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 1, errors)
        self.assertEqual(errors.count("InsufficientAvailable"), 2, errors)
        s = banking.user_summary(self.alice)
        self.assertEqual(s["balance_piasters"], 100000)
        self.assertEqual(s["held_piasters"], 60000)
        self.assertEqual(s["available_piasters"], 40000)
        # failed authorizations leave no rows behind: one hold total, ACTIVE
        self.assertEqual(self.count("bank_holds"), 1)
        self.assertEqual(
            self.count_rows("bank_holds", "status='ACTIVE'"), 1
        )

    @staticmethod
    def count_rows(table, where):
        with session() as c:
            return int(c.execute("SELECT COUNT(*) AS n FROM %s WHERE %s" % (table, where)).fetchone()["n"])

    def test_48_hold_audit_actions(self):
        banking.authorize(self.alice, 100, "حجز", "H-48a")
        banking.void(self.alice, "H-48a")
        banking.authorize(self.alice, 100, "حجز", "H-48b")
        banking.capture(self.alice, "H-48b")
        actions = [a["action"] for a in banking.audit_trail(self.alice)]
        for act in ("HOLD_AUTHORIZE", "HOLD_VOID", "HOLD_CAPTURE", "TOPUP"):
            self.assertIn(act, actions)
        cap = [a for a in banking.audit_trail(self.alice) if a["action"] == "HOLD_CAPTURE"][0]
        self.assertEqual(cap["balance_before_piasters"], 100000)
        self.assertEqual(cap["balance_after_piasters"], 90000)
        self.assertEqual(cap["details"]["hold_op_key"], "H-48b")


# ---------------------------------------------------------------------------
# Stage 2 integration: topup / payment / refund post to the ledger
# ---------------------------------------------------------------------------

class Stage2IntegrationTests(BankingBase):
    def test_50_topup_posts_ledger_and_mirrors_wallet(self):
        self.fresh_db()
        r = service.topup(1, 200)
        self.assertEqual(r["balance"], 200.0)
        self.assertEqual(service.wallet(1), 200.0)
        with session() as c:
            self.assertEqual(banking.account_balance(c, 1), 20000)
        self.assertEqual(self.system_balance("SYS-CLEARING"), -20000)
        entries = banking.account_entries(1)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "TOPUP")
        self.assertEqual(entries[0]["side"], "CREDIT")
        self.assertEqual(entries[0]["amount_piasters"], 20000)
        self.assertTrue(entries[0]["reference"].startswith("TOPUP-TOP-"))
        self.assertEqual(banking.reconciliation()["divergent_count"], 0)
        self.assertTrue(banking.ledger_check()["balanced"])

    def test_51_full_purchase_and_refund_cycle(self):
        self.fresh_db()
        service.topup(1, 2000)
        card = service.issue_card(1)
        order = service.create_order(1)
        oid = order["id"]
        self.assertEqual(order["total_piasters"], 110000)
        res = service.pay_order(1, oid, card["token"], "idem-51")
        self.assertEqual(res["status"], "APPROVED")
        self.assertFalse(res["duplicate"])
        pid = res["payment_id"]
        self.assertEqual(res["balance"], 900.0)
        self.assertEqual(service.wallet(1), 900.0)

        journals_after_pay = self.count("bank_journals")
        self.assertEqual(journals_after_pay, 2)  # topup + payment
        pay_j = self.journal_by_key("PAYMENT-idem-51")
        self.assertEqual(pay_j["kind"], "PAYMENT")
        entries = self.entries_of(pay_j["id"])
        self.assertEqual(
            sorted((e["code"], e["side"], e["amount_piasters"]) for e in entries),
            sorted([
                ("USR-00000001", "DEBIT", 110000),
                ("SYS-MERCHANT", "CREDIT", 100000),
                ("SYS-TAX", "CREDIT", 5000),
                ("SYS-SHIPPING", "CREDIT", 5000),
            ]),
        )
        self.assertEqual(self.system_balance("SYS-MERCHANT"), 100000)
        self.assertEqual(self.system_balance("SYS-TAX"), 5000)
        self.assertEqual(self.system_balance("SYS-SHIPPING"), 5000)
        with session() as c:
            hold = c.execute("SELECT * FROM bank_holds WHERE op_key=?", ("PAY-HOLD-%d" % pid,)).fetchone()
            self.assertIsNotNone(hold)
            self.assertEqual(hold["status"], "CAPTURED")
            self.assertEqual(hold["amount_piasters"], 110000)
            self.assertEqual(hold["journal_id"], pay_j["id"])
            link = c.execute("SELECT * FROM bank_payment_links WHERE payment_id=?", (pid,)).fetchone()
            self.assertEqual(link["hold_id"], hold["id"])
            self.assertEqual(link["journal_id"], pay_j["id"])
            self.assertIsNone(link["refund_journal_id"])
        self.assertEqual(banking.reconciliation()["divergent_count"], 0)

        ref = service.refund(1, oid)
        self.assertEqual(ref["status"], "REFUNDED")
        self.assertEqual(ref["amount"], 1100.0)
        self.assertEqual(ref["balance"], 2000.0)
        self.assertEqual(service.wallet(1), 2000.0)
        self.assertEqual(self.count("bank_journals"), 3)
        self.assertEqual(self.system_balance("SYS-MERCHANT"), 0)
        self.assertEqual(self.system_balance("SYS-TAX"), 0)
        self.assertEqual(self.system_balance("SYS-SHIPPING"), 0)
        with session() as c:
            self.assertEqual(banking.account_balance(c, 1), 200000)
            link = c.execute("SELECT * FROM bank_payment_links WHERE payment_id=?", (pid,)).fetchone()
            self.assertIsNotNone(link["refund_journal_id"])
            refund_j = c.execute("SELECT * FROM bank_journals WHERE id=?", (link["refund_journal_id"],)).fetchone()
            self.assertEqual(refund_j["kind"], "REFUND")
            self.assertEqual(refund_j["reverses_journal_id"], pay_j["id"])
        rec = banking.reconciliation()
        self.assertEqual(rec["divergent_count"], 0)
        self.assertEqual(rec["matched_count"], 1)
        self.assertTrue(banking.ledger_check()["balanced"])

    def test_52_payment_idempotency(self):
        self.fresh_db()
        service.topup(1, 2000)
        card = service.issue_card(1)
        oid = service.create_order(1)["id"]
        r1 = service.pay_order(1, oid, card["token"], "idem-52")
        journals = self.count("bank_journals")
        r2 = service.pay_order(1, oid, card["token"], "idem-52")
        self.assertTrue(r2["duplicate"])
        self.assertEqual(r2["payment_id"], r1["payment_id"])
        self.assertEqual(self.count("bank_journals"), journals)
        self.assertEqual(self.count("payments"), 1)
        with session() as c:
            self.assertEqual(banking.account_balance(c, 1), 90000)

    def test_53_historical_v01_refund_reverses_merchant_clearing(self):
        self.upgraded_legacy_db()
        self.assertEqual(self.account_balance_with_new_conn(2), 90000)
        self.assertEqual(self.system_balance("SYS-MERCHANT"), 110000)
        r = service.refund(2, 1)
        self.assertEqual(r["status"], "REFUNDED")
        self.assertEqual(r["amount"], 1100.0)
        self.assertEqual(r["balance"], 2000.0)
        self.assertEqual(service.wallet(2), 2000.0)
        with session() as c:
            self.assertEqual(banking.account_balance(c, 2), 200000)
        self.assertEqual(self.system_balance("SYS-MERCHANT"), 0)
        rec = banking.reconciliation()
        self.assertEqual(rec["divergent_count"], 0)
        self.assertTrue(banking.ledger_check()["balanced"])
        j = [a for a in banking.audit_trail(2) if a["action"] == "REFUND"][0]
        self.assertEqual(j["details"]["reverses_journal_id"], None)
        self.assertEqual(j["balance_before_piasters"], 90000)
        self.assertEqual(j["balance_after_piasters"], 200000)

    def test_54_pay_order_blocked_by_active_hold_changes_nothing(self):
        self.fresh_db()
        service.topup(1, 2000)
        card = service.issue_card(1)
        oid = service.create_order(1)["id"]
        banking.authorize(1, 1900, "حجز يمنع الدفع", "BLOCK-54")
        before = self.snapshot()
        journals_before = self.count("bank_journals")
        with self.assertRaises(service.InsufficientFunds):
            service.pay_order(1, oid, card["token"], "idem-54")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.count("bank_journals"), journals_before)
        self.assertEqual(self.count("payments"), 0)
        self.assertEqual(self.count("bank_payment_links"), 0)
        self.assertEqual(service.order(oid)["status"], "PENDING")
        self.assertEqual(service.wallet(1), 2000.0)
        # after releasing the hold the same order can be paid
        banking.void(1, "BLOCK-54")
        res = service.pay_order(1, oid, card["token"], "idem-54b")
        self.assertEqual(res["status"], "APPROVED")
        self.assertEqual(res["balance"], 900.0)

    def test_55_insufficient_funds_leaves_order_pending(self):
        self.fresh_db()
        service.topup(1, 500)
        card = service.issue_card(1)
        oid = service.create_order(1)["id"]
        with self.assertRaises(service.InsufficientFunds):
            service.pay_order(1, oid, card["token"], "idem-55")
        self.assertEqual(service.order(oid)["status"], "PENDING")
        self.assertEqual(self.count("payments"), 0)
        self.assertEqual(self.count("bank_journals"), 1)
        self.assertEqual(banking.reconciliation()["divergent_count"], 0)

    @staticmethod
    def account_balance_with_new_conn(user_id):
        with session() as c:
            return banking.account_balance(c, user_id)


# ---------------------------------------------------------------------------
# Reversal (contra journal)
# ---------------------------------------------------------------------------

class ReversalTests(BankingBase):
    def setUp(self):
        super().setUp()
        self.alice, self.bob = self.fresh_users()

    def test_60_reverse_transfer_restores_all_accounts(self):
        t = banking.transfer(self.alice, self.bob, 100, "T-60")
        self.assertEqual(self.system_balance("SYS-FEES"), 100)
        r = banking.reverse(self.alice, t["journal_id"], "تحويل خاطئ", "REV-60")
        self.assertFalse(r["duplicate"])
        self.assertEqual(r["kind"], "REVERSAL")
        self.assertEqual(r["reverses_journal_id"], t["journal_id"])
        self.assertEqual(r["balance_piasters"], 100000)
        j = self.journal_by_key("REV-60")
        self.assertEqual(j["kind"], "REVERSAL")
        self.assertEqual(j["reverses_journal_id"], t["journal_id"])
        with session() as c:
            self.assertEqual(banking.account_balance(c, self.alice), 100000)
            self.assertEqual(banking.account_balance(c, self.bob), 0)
        self.assertEqual(self.system_balance("SYS-FEES"), 0)
        self.assertEqual(service.wallet(self.alice), 1000.0)
        self.assertEqual(service.wallet(self.bob), 0.0)
        # the original journal is untouched
        orig = self.journal_by_key("T-60")
        self.assertEqual(orig["id"], t["journal_id"])
        self.assertEqual(len(self.entries_of(t["journal_id"])), 3)
        self.assertTrue(banking.ledger_check()["balanced"])
        self.assertEqual(banking.reconciliation()["divergent_count"], 0)
        aud = [a for a in banking.audit_trail(self.alice) if a["action"] == "REVERSAL"][0]
        self.assertEqual(aud["balance_before_piasters"], 89900)
        self.assertEqual(aud["balance_after_piasters"], 100000)
        self.assertEqual(aud["details"]["reverses_journal_id"], t["journal_id"])
        self.assertEqual(aud["details"]["reason"], "تحويل خاطئ")

    def test_61_reverse_twice_rejected_and_idempotent_replay(self):
        t = banking.transfer(self.alice, self.bob, 100, "T-61")
        r1 = banking.reverse(self.alice, t["journal_id"], "سبب", "REV-61")
        r2 = banking.reverse(self.alice, t["journal_id"], "سبب", "REV-61")
        self.assertTrue(r2["duplicate"])
        self.assertEqual(r2["journal_id"], r1["journal_id"])
        with self.assertRaises(ValueError):
            banking.reverse(self.alice, t["journal_id"], "مرة ثانية", "REV-61b")
        self.assertEqual(self.count("bank_journals"), 3)  # topup + transfer + reversal

    def test_62_reverse_blocked_when_recipient_spent_funds(self):
        carol = service.create_user("carol", "secret123")
        t = banking.transfer(self.alice, self.bob, 100, "T-62")  # bob receives 100.00, pays 1.00 fee
        banking.transfer(self.bob, carol, 50, "T-62b")  # bob pays 50.00 + 1.00 fee, keeps 49.00
        with self.assertRaises(banking.InsufficientAvailable):
            banking.reverse(self.alice, t["journal_id"], "عكس", "REV-62")
        self.assertIsNone(self.journal_by_key("REV-62"))
        with session() as c:
            self.assertEqual(banking.account_balance(c, self.bob), 4900)
        self.assertEqual(banking.reconciliation()["divergent_count"], 0)

    def test_63_only_banking_native_journals_are_reversible(self):
        with session() as c:
            jid = c.execute("SELECT id FROM bank_journals WHERE kind='TOPUP' LIMIT 1").fetchone()["id"]
        with self.assertRaises(ValueError):
            banking.reverse(self.alice, jid, "عكس شحن", "REV-63")
        service.topup(self.alice, 2000)
        card = service.issue_card(self.alice)
        oid = service.create_order(self.alice)["id"]
        service.pay_order(self.alice, oid, card["token"], "idem-63")
        pay = self.journal_by_key("PAYMENT-idem-63")
        with self.assertRaises(ValueError):
            banking.reverse(self.alice, pay["id"], "عكس دفع", "REV-63b")
        self.assertEqual(self.system_balance("SYS-TAX"), 5000)

    def test_64_cannot_reverse_other_users_journal(self):
        t = banking.transfer(self.alice, self.bob, 100, "T-64")
        with self.assertRaises(ValueError):
            banking.reverse(self.bob, t["journal_id"], "ليس حسابي", "REV-64")

    def test_65_reverse_hold_capture(self):
        banking.authorize(self.alice, 300, "حجز", "H-65")
        cap = banking.capture(self.alice, "H-65")
        self.assertEqual(self.system_balance("SYS-MERCHANT"), 30000)
        r = banking.reverse(self.alice, cap["journal_id"], "إلغاء الالتقاط", "REV-65")
        self.assertEqual(r["balance_piasters"], 100000)
        self.assertEqual(self.system_balance("SYS-MERCHANT"), 0)
        self.assertEqual(service.wallet(self.alice), 1000.0)
        self.assertEqual(banking.reconciliation()["divergent_count"], 0)
        self.assertTrue(banking.ledger_check()["balanced"])


# ---------------------------------------------------------------------------
# Statement and audit trail
# ---------------------------------------------------------------------------

class StatementAndAuditTests(BankingBase):
    def test_70_statement_totals_and_running_balance(self):
        self.fresh_db()
        service.topup(1, 2000)
        card = service.issue_card(1)
        oid = service.create_order(1)["id"]
        service.pay_order(1, oid, card["token"], "idem-70")
        st = banking.statement(1)
        self.assertEqual(st["opening_piasters"], 0)
        self.assertEqual(st["closing_piasters"], 90000)
        self.assertEqual(st["closing"], 900.0)
        self.assertEqual(st["total_credit_piasters"], 200000)
        self.assertEqual(st["total_debit_piasters"], 110000)
        self.assertEqual(st["entries_count"], 2)
        self.assertEqual([e["kind"] for e in st["entries"]], ["TOPUP", "PAYMENT"])
        self.assertEqual(st["entries"][0]["balance_after_piasters"], 200000)
        self.assertEqual(st["entries"][1]["balance_after_piasters"], 90000)
        self.assertEqual(st["entries"][1]["signed_piasters"], -110000)
        self.assertEqual(st["account"]["code"], "USR-00000001")

    def test_71_statement_period_filters(self):
        self.fresh_db()
        service.topup(1, 500)
        st = banking.statement(1, date_from="2999-01-01")
        self.assertEqual(st["opening_piasters"], 50000)
        self.assertEqual(st["entries_count"], 0)
        self.assertEqual(st["closing_piasters"], 50000)
        st = banking.statement(1, date_to="2000-01-01")
        self.assertEqual(st["opening_piasters"], 0)
        self.assertEqual(st["closing_piasters"], 0)
        self.assertEqual(st["entries_count"], 0)
        today = banking.statement(1)["entries"][0]["created_at"][:10]
        st = banking.statement(1, date_from=today, date_to=today)
        self.assertEqual(st["entries_count"], 1)
        self.assertEqual(st["closing_piasters"], 50000)
        with self.assertRaises(ValueError):
            banking.statement(1, date_from="2999-01-02", date_to="2999-01-01")
        with self.assertRaises(ValueError):
            banking.statement(1, date_from="2026-13-40")

    def test_72_audit_trail_before_after_and_isolation(self):
        self.fresh_db()
        alice = service.create_user("alice", "secret123")
        bob = service.create_user("bob", "secret123")
        service.topup(1, 2000)
        card = service.issue_card(1)
        oid = service.create_order(1)["id"]
        res = service.pay_order(1, oid, card["token"], "idem-72")
        rows = banking.audit_trail(1)
        self.assertEqual([r["action"] for r in rows], ["PAYMENT", "TOPUP"])
        pay, top = rows
        self.assertEqual(top["balance_before_piasters"], 0)
        self.assertEqual(top["balance_after_piasters"], 200000)
        self.assertEqual(top["amount_piasters"], 200000)
        self.assertEqual(pay["balance_before_piasters"], 200000)
        self.assertEqual(pay["balance_after_piasters"], 90000)
        self.assertEqual(pay["amount_piasters"], 110000)
        self.assertEqual(pay["details"]["order_id"], oid)
        self.assertEqual(pay["details"]["payment_id"], res["payment_id"])
        self.assertEqual(pay["details"]["hold_op_key"], "PAY-HOLD-%d" % res["payment_id"])
        self.assertEqual(banking.audit_trail(alice), [])
        self.assertEqual(banking.audit_trail(bob), [])
        self.assertEqual(len(banking.audit_trail(1, limit=1)), 1)


# ---------------------------------------------------------------------------
# Integrity and boundaries
# ---------------------------------------------------------------------------

class IntegrityAndBoundaryTests(BankingBase):
    def test_80_ledger_check_balanced_after_mixed_operations(self):
        alice, bob = self.fresh_users()
        service.topup(bob, 300)
        banking.transfer(alice, bob, 100, "M-1")
        banking.authorize(alice, 200, "حجز", "M-2")
        banking.void(alice, "M-2")
        banking.authorize(alice, 150, "حجز", "M-3")
        cap = banking.capture(alice, "M-3")
        banking.reverse(alice, cap["journal_id"], "عكس", "M-4")
        service.topup(alice, 1000)
        card = service.issue_card(alice)
        oid = service.create_order(alice)["id"]
        service.pay_order(alice, oid, card["token"], "idem-80")
        service.refund(alice, oid)
        chk = banking.ledger_check()
        self.assertTrue(chk["balanced"], chk["unbalanced_journals"])
        self.assertEqual(chk["sum_of_account_balances_piasters"], 0)
        self.assertEqual(chk["negative_customer_accounts"], [])
        rec = banking.reconciliation()
        self.assertEqual(rec["divergent_count"], 0)
        self.assertEqual(rec["matched_count"], 3)

    def test_81_tampered_wallet_is_unexplained_difference(self):
        self.fresh_db()
        service.topup(1, 100)
        with session() as c:
            c.execute("UPDATE wallets SET balance_piasters = balance_piasters + 500 WHERE user_id=1")
        rec = banking.reconciliation()
        self.assertEqual(rec["divergent_count"], 1)
        self.assertEqual(rec["unexplained_count"], 1)
        item = rec["items"][0]
        self.assertEqual(item["difference_piasters"], 500)
        self.assertEqual(item["expected_difference_piasters"], 0)
        self.assertEqual(item["residual_piasters"], 500)
        self.assertEqual(item["difference_reason"], banking.REASON_UNEXPLAINED)
        # ledger is untouched, so double-entry integrity still holds
        self.assertTrue(banking.ledger_check()["balanced"])
        with session() as c:
            c.execute("UPDATE wallets SET balance_piasters = balance_piasters - 500 WHERE user_id=1")
        rec = banking.reconciliation()
        self.assertEqual(rec["divergent_count"], 0)
        self.assertEqual(rec["items"][0]["difference_reason"], banking.REASON_MATCHED)

    def test_82_unbalanced_journal_rejected_without_trace(self):
        self.fresh_db()
        a1 = self.account_id(1)
        with session() as c:
            a2 = banking.system_account(c, *banking.SYS_CLEARING)
            with self.assertRaises(ValueError):
                banking.post(c, "BAD-82", "X", "غير متوازن", [(a1, "DEBIT", 100), (a2, "CREDIT", 90)])
            self.assertIsNone(c.execute("SELECT 1 FROM bank_journals WHERE op_key='BAD-82'").fetchone())
            with self.assertRaises(ValueError):
                banking.post(c, "BAD-82b", "X", "طرف واحد", [(a1, "DEBIT", 100)])
            with self.assertRaises(ValueError):
                banking.post(c, "BAD-82c", "X", "مبلغ صفر", [(a1, "DEBIT", 0), (a2, "CREDIT", 0)])

    def test_83_op_key_unique_at_db_level(self):
        self.fresh_db()
        a1 = self.account_id(1)
        with session() as c:
            a2 = banking.system_account(c, *banking.SYS_CLEARING)
            banking.post(c, "UNIQ-83", "X", "أول", [(a2, "DEBIT", 100), (a1, "CREDIT", 100)])
            with self.assertRaises(banking.DuplicateOperation):
                banking.post(c, "UNIQ-83", "X", "ثانٍ", [(a2, "DEBIT", 100), (a1, "CREDIT", 100)])
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute(
                    "INSERT INTO bank_journals(op_key,kind,description) VALUES('UNIQ-83','X','يدوي')"
                )
        with session() as c:
            c.execute(
                "INSERT INTO bank_holds(account_id,op_key,amount_piasters,description) VALUES(?,?,?,?)",
                (a1, "HOLD-UNIQ-83", 100, "يدوي"),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute(
                    "INSERT INTO bank_holds(account_id,op_key,amount_piasters,description) VALUES(?,?,?,?)",
                    (a1, "HOLD-UNIQ-83", 100, "مكرر"),
                )
        # op_key checks are enforced by a UNIQUE constraint/index, not only in code
        with session() as c:
            indexes = c.execute("PRAGMA index_list(bank_journals)").fetchall()
            unique_cols = set()
            for idx in indexes:
                if idx["unique"]:
                    cols = [r["name"] for r in c.execute("PRAGMA index_info(%s)" % idx["name"]).fetchall()]
                    if cols == ["op_key"]:
                        unique_cols.add(tuple(cols))
            self.assertIn(("op_key",), unique_cols)
        self.assertEqual(self.count("bank_journals"), 1)

    def test_84_bad_inputs_do_not_create_rows(self):
        alice, bob = self.fresh_users()
        journals = self.count("bank_journals")
        with self.assertRaises(ValueError):
            banking.transfer(alice, bob, "abc", "B-1")
        with self.assertRaises(ValueError):
            banking.transfer(alice, bob, -10, "B-2")
        with self.assertRaises(ValueError):
            banking.authorize(alice, 0, "x", "B-3")
        with self.assertRaises(ValueError):
            banking.reverse(alice, "abc", "سبب", "B-4")
        with self.assertRaises(ValueError):
            banking.reverse(alice, 1, "   ", "B-5")
        self.assertEqual(self.count("bank_journals"), journals)
        self.assertEqual(banking.reconciliation()["divergent_count"], 0)

    def test_85_audit_and_risk_are_per_user(self):
        alice, bob = self.fresh_users()
        service.topup(bob, 4000)
        banking.transfer(bob, alice, 3000, "A-85")
        self.assertTrue(any(a["rule"] == "LARGE_TRANSFER" for a in banking.risk_alerts(bob)))
        self.assertEqual(banking.risk_alerts(alice), [])
        bob_actions = {a["action"] for a in banking.audit_trail(bob)}
        self.assertEqual(bob_actions, {"TOPUP", "TRANSFER"})
        alice_actions = {a["action"] for a in banking.audit_trail(alice)}
        self.assertEqual(alice_actions, {"TOPUP"})


if __name__ == "__main__":
    unittest.main()
