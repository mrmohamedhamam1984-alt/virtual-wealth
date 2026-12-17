"""VirtualNet V0.2 — banking layer (stage 2).

Double-entry ledger, internal bank accounts linked to V0.1 users, internal
transfers (with fees and limits), card-style holds (authorize / capture / void),
journal reversal, statements, audit trail, basic risk alerts, and a one-time
non-destructive migration of V0.1 wallet balances into opening balances.

Stage 2 makes the bank ledger the single source of truth for customer money:
the V0.1 flows (topup / pay_order / refund) post to the ledger inside the same
SQLite transaction that moves ``wallets.balance_piasters``, and every banking
operation keeps that wallet column as a synchronised mirror of the customer
account. ``reconciliation()`` therefore expects zero difference everywhere.

Conventions:
- Every amount is an integer number of piasters.
- Every money movement is a journal whose DEBIT total equals its CREDIT total.
- A customer account is credit-normal: balance = credits - debits.
  It must never go negative; available = balance - active holds.
- System accounts (code prefix ``SYS-``) are the counterparty accounts used
  to keep each journal balanced. They have no user_id. ``SYS-OPENING`` is
  debit-side by nature, so its credit-normal balance is negative.
- Originals are never edited: corrections are contra journals (``REVERSAL``
  kind with ``reverses_journal_id``; one reversal per journal).

Concurrency: SQLite allows one writer at a time; every write uses
``BEGIN IMMEDIATE`` (single-writer, 15 s busy timeout), which is appropriate
for this local single-user desktop prototype.
"""
import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .config import (
    LARGE_TRANSFER_ALERT_PIASTERS,
    TOPUP_DAILY_LIMIT_PIASTERS,
    TRANSFER_DAILY_LIMIT_PIASTERS,
    TRANSFER_FEE_MAX_PIASTERS,
    TRANSFER_FEE_MIN_PIASTERS,
    TRANSFER_FEE_RATE_DEN,
    TRANSFER_FEE_RATE_NUM,
    TRANSFER_MAX_PIASTERS,
    TRANSFER_VELOCITY_COUNT,
    TRANSFER_VELOCITY_WINDOW_SECONDS,
)
from .db import connect

STAGE_VERSION = "v0.2-stage2.0"
MAX_AMOUNT_PIASTERS = 100_000_000  # 1,000,000 EGP — same ceiling as wallet top-up.

# (code, name) of the system counterparty accounts.
#   SYS_OPENING : counterparty of opening balances and the historical sales migration.
#   SYS_CLEARING: counterparty of top-ups (external funding source).
#   SYS_MERCHANT: sale proceeds (payments, captured holds, migrated historical sales).
#   SYS_TAX     : tax component of each sale (5%).
#   SYS_SHIPPING: shipping component of each sale.
#   SYS_FEES    : transfer fee income.
SYS_OPENING = ("SYS-OPENING", "VirtualNet Opening Balance Equity")
SYS_CLEARING = ("SYS-CLEARING", "VirtualNet Synthetic Clearing")
SYS_MERCHANT = ("SYS-MERCHANT", "VirtualNet Merchant Clearing")
SYS_TAX = ("SYS-TAX", "VirtualNet Tax Payable")
SYS_SHIPPING = ("SYS-SHIPPING", "VirtualNet Shipping Payable")
SYS_FEES = ("SYS-FEES", "VirtualNet Fee Income")
SYS_CARDS = ("SYS-CARDS", "VirtualNet Prepaid Card Float")
SYS_CARD_FUNDING_EGP = ("SYS-CARD-FUNDING-EGP", "VirtualNet Simulated Card Funding (EGP)")
SYS_CARDS_USD = ("SYS-CARDS-USD", "VirtualNet Prepaid Card Float (USD)")
SYS_CARD_FUNDING_USD = ("SYS-CARD-FUNDING-USD", "VirtualNet Simulated Card Funding (USD)")

SYSTEM_ACCOUNTS = (
    SYS_OPENING, SYS_CLEARING, SYS_MERCHANT, SYS_TAX, SYS_SHIPPING, SYS_FEES, SYS_CARDS,
    SYS_CARD_FUNDING_EGP,
)

MIGRATION_OPENING = "V02_OPENING_BALANCES"
MIGRATION_SALES = "V02_HISTORICAL_MERCHANT_SALES"
MIGRATION_CARD_OPENING = "V05_CARD_OPENING_BALANCES"

# difference_reason values returned by reconciliation().
REASON_MATCHED = "matched"
REASON_UNEXPLAINED = "unexplained_wallet_movement"

MAX_OP_KEY = 100
MAX_HOLD_OP_KEY = 60  # leaves room for the "CAPTURE:" prefix used by capture journals.

REVERSIBLE_KINDS = ("TRANSFER", "HOLD_CAPTURE")

SCHEMA = """
CREATE TABLE IF NOT EXISTS bank_accounts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER UNIQUE,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  account_type TEXT NOT NULL CHECK(account_type IN ('CUSTOMER','SYSTEM')),
  currency TEXT NOT NULL DEFAULT 'EGP',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS bank_journals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  op_key TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  description TEXT NOT NULL,
  actor_user_id INTEGER,
  reverses_journal_id INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(actor_user_id) REFERENCES users(id),
  FOREIGN KEY(reverses_journal_id) REFERENCES bank_journals(id)
);
CREATE TABLE IF NOT EXISTS bank_entries(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  journal_id INTEGER NOT NULL,
  account_id INTEGER NOT NULL,
  side TEXT NOT NULL CHECK(side IN ('DEBIT','CREDIT')),
  amount_piasters INTEGER NOT NULL CHECK(amount_piasters > 0),
  FOREIGN KEY(journal_id) REFERENCES bank_journals(id),
  FOREIGN KEY(account_id) REFERENCES bank_accounts(id)
);
CREATE INDEX IF NOT EXISTS idx_bank_entries_journal ON bank_entries(journal_id);
CREATE INDEX IF NOT EXISTS idx_bank_entries_account ON bank_entries(account_id);
CREATE TABLE IF NOT EXISTS bank_holds(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER NOT NULL,
  op_key TEXT NOT NULL UNIQUE,
  amount_piasters INTEGER NOT NULL CHECK(amount_piasters > 0),
  description TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','CAPTURED','VOID')),
  journal_id INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(account_id) REFERENCES bank_accounts(id),
  FOREIGN KEY(journal_id) REFERENCES bank_journals(id)
);
CREATE INDEX IF NOT EXISTS idx_bank_holds_account_status ON bank_holds(account_id, status);
CREATE TABLE IF NOT EXISTS bank_migrations(
  name TEXT PRIMARY KEY,
  completed_at TEXT DEFAULT CURRENT_TIMESTAMP,
  details TEXT
);
CREATE TABLE IF NOT EXISTS bank_payment_links(
  payment_id INTEGER PRIMARY KEY,
  hold_id INTEGER,
  journal_id INTEGER,
  refund_journal_id INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(payment_id) REFERENCES payments(id),
  FOREIGN KEY(hold_id) REFERENCES bank_holds(id),
  FOREIGN KEY(journal_id) REFERENCES bank_journals(id),
  FOREIGN KEY(refund_journal_id) REFERENCES bank_journals(id)
);
CREATE TABLE IF NOT EXISTS bank_audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  actor_user_id INTEGER,
  action TEXT NOT NULL,
  op_key TEXT,
  journal_id INTEGER,
  hold_id INTEGER,
  account_id INTEGER,
  amount_piasters INTEGER NOT NULL DEFAULT 0,
  balance_before_piasters INTEGER,
  balance_after_piasters INTEGER,
  details TEXT,
  FOREIGN KEY(actor_user_id) REFERENCES users(id),
  FOREIGN KEY(journal_id) REFERENCES bank_journals(id),
  FOREIGN KEY(hold_id) REFERENCES bank_holds(id),
  FOREIGN KEY(account_id) REFERENCES bank_accounts(id)
);
CREATE INDEX IF NOT EXISTS idx_bank_audit_actor ON bank_audit(actor_user_id, id);
CREATE TABLE IF NOT EXISTS bank_risk_alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  user_id INTEGER NOT NULL,
  rule TEXT NOT NULL,
  severity TEXT NOT NULL,
  journal_id INTEGER,
  details TEXT,
  FOREIGN KEY(user_id) REFERENCES users(id),
  FOREIGN KEY(journal_id) REFERENCES bank_journals(id)
);
CREATE INDEX IF NOT EXISTS idx_bank_risk_alerts_user ON bank_risk_alerts(user_id, id);
"""


@contextmanager
def _tx():
    """Open a connection, commit/rollback like ``with connect()`` and close it.

    Closing deterministically matters on Windows, where an unclosed SQLite
    connection keeps the database file locked.
    """
    c = connect()
    try:
        with c:
            yield c
    finally:
        c.close()


class BankingError(ValueError):
    """Base class for banking errors that should be shown to the caller."""
    code = "BANKING_ERROR"


class InsufficientAvailable(BankingError):
    code = "INSUFFICIENT_FUNDS"


class DuplicateOperation(BankingError):
    code = "DUPLICATE_OPERATION"


class LimitExceeded(BankingError):
    code = "LIMIT_EXCEEDED"


def egp(piasters):
    return round(int(piasters) / 100, 2)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def parse_amount_piasters(value):
    """Convert an EGP amount (int/float/str, max 2 decimals) to integer piasters."""
    if value is None or isinstance(value, bool):
        raise ValueError("المبلغ غير صالح.")
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError("المبلغ غير صالح.")
    if not d.is_finite():
        raise ValueError("المبلغ غير صالح.")
    p = d * 100
    if p != p.to_integral_value():
        raise ValueError("المبلغ يجب ألا يقل عن قرش واحد (خانتان عشريتان على الأكثر).")
    p = int(p)
    if p <= 0:
        raise ValueError("المبلغ يجب أن يكون أكبر من صفر.")
    if p > MAX_AMOUNT_PIASTERS:
        raise ValueError("المبلغ يتجاوز الحد المسموح.")
    return p


def _clean_op_key(op_key, prefix, max_len=MAX_OP_KEY):
    if op_key is None or (isinstance(op_key, str) and not op_key.strip()):
        return prefix + "-" + secrets.token_hex(6).upper()
    if not isinstance(op_key, str):
        raise ValueError("مفتاح العملية غير صالح.")
    op_key = op_key.strip()
    if len(op_key) > max_len:
        raise ValueError("مفتاح العملية أطول من المسموح.")
    return op_key


def _require_op_key(op_key):
    if not isinstance(op_key, str) or not op_key.strip():
        raise ValueError("مفتاح العملية مطلوب.")
    op_key = op_key.strip()
    if len(op_key) > MAX_OP_KEY:
        raise ValueError("مفتاح العملية أطول من المسموح.")
    return op_key


def transfer_fee(amount_piasters):
    """Fee for a transfer: 0.5% of the principal, clamped to [1.00, 25.00] EGP."""
    amount_p = int(amount_piasters)
    fee = amount_p * TRANSFER_FEE_RATE_NUM // TRANSFER_FEE_RATE_DEN
    return max(TRANSFER_FEE_MIN_PIASTERS, min(TRANSFER_FEE_MAX_PIASTERS, fee))


# ---------------------------------------------------------------------------
# Accounts and balances
# ---------------------------------------------------------------------------

def account_for_user(c, user_id, name=None):
    """Return the CUSTOMER account id for a user, creating it if missing."""
    code = "USR-%08d" % int(user_id)
    c.execute(
        """INSERT OR IGNORE INTO bank_accounts(user_id, code, name, account_type)
           VALUES(?,?,?,'CUSTOMER')""",
        (user_id, code, name or ("Wallet account — user #%d" % int(user_id))),
    )
    return c.execute("SELECT id FROM bank_accounts WHERE user_id=?", (user_id,)).fetchone()["id"]


def system_account(c, code, name, currency="EGP"):
    """Return the SYSTEM account id for a code, creating it if missing."""
    c.execute(
        """INSERT OR IGNORE INTO bank_accounts(user_id, code, name, account_type, currency)
           VALUES(NULL,?,?,'SYSTEM',?)""",
        (code, name, currency),
    )
    return c.execute("SELECT id FROM bank_accounts WHERE code=?", (code,)).fetchone()["id"]


def _balance(c, account_id):
    row = c.execute(
        """SELECT COALESCE(SUM(CASE WHEN side='CREDIT' THEN amount_piasters ELSE -amount_piasters END),0) AS b
           FROM bank_entries WHERE account_id=?""",
        (account_id,),
    ).fetchone()
    return int(row["b"])


def _held(c, account_id):
    row = c.execute(
        "SELECT COALESCE(SUM(amount_piasters),0) AS h FROM bank_holds WHERE account_id=? AND status='ACTIVE'",
        (account_id,),
    ).fetchone()
    return int(row["h"])


def _wallet_delta(c, user_id, delta):
    """Keep the V0.1 ``wallets`` row as a mirror of the customer ledger account."""
    delta = int(delta)
    if delta == 0:
        return
    cur = c.execute(
        "UPDATE wallets SET balance_piasters = balance_piasters + ? WHERE user_id=?",
        (delta, user_id),
    )
    if cur.rowcount == 0:
        c.execute("INSERT INTO wallets(user_id, balance_piasters) VALUES(?,?)", (user_id, delta))


def available_for_user(c, user_id):
    """Return ``(balance, held, available)`` in piasters from the bank ledger."""
    acc = account_for_user(c, user_id)
    bal = _balance(c, acc)
    held = _held(c, acc)
    return bal, held, bal - held


def account_balance(c, user_id):
    return _balance(c, account_for_user(c, user_id))


# ---------------------------------------------------------------------------
# Journal posting and audit
# ---------------------------------------------------------------------------

def post(c, op_key, kind, description, entries, actor_user_id=None, reverses_journal_id=None):
    """Write one balanced journal. ``entries`` is [(account_id, 'DEBIT'|'CREDIT', piasters), ...]."""
    lines = [(int(a), str(s).upper(), int(m)) for a, s, m in entries]
    if len(lines) < 2:
        raise ValueError("القيد يحتاج إلى طرفين على الأقل.")
    account_ids = {line[0] for line in lines}
    placeholders = ",".join("?" for _ in account_ids)
    account_rows = c.execute(
        "SELECT id, currency FROM bank_accounts WHERE id IN (%s)" % placeholders,
        tuple(account_ids),
    ).fetchall()
    currencies = {row["currency"] for row in account_rows}
    if len(account_rows) != len(account_ids) or len(currencies) != 1:
        raise ValueError("لا يمكن تسجيل قيد بحسابات مفقودة أو بعملات مختلفة.")
    debit = credit = 0
    for _, side, amount in lines:
        if side not in ("DEBIT", "CREDIT"):
            raise ValueError("نوع الطرف غير صالح.")
        if amount <= 0:
            raise ValueError("مبلغ القيد يجب أن يكون أكبر من صفر.")
        if side == "DEBIT":
            debit += amount
        else:
            credit += amount
    if debit != credit:
        raise ValueError("القيد غير متوازن: إجمالي المدين لا يساوي إجمالي الدائن.")
    try:
        cur = c.execute(
            """INSERT INTO bank_journals(op_key,kind,description,actor_user_id,reverses_journal_id)
               VALUES(?,?,?,?,?)""",
            (op_key, kind, description, actor_user_id, reverses_journal_id),
        )
    except sqlite3.IntegrityError:
        raise DuplicateOperation("مفتاح العملية مستخدم مسبقاً.")
    journal_id = cur.lastrowid
    c.executemany(
        "INSERT INTO bank_entries(journal_id,account_id,side,amount_piasters) VALUES(?,?,?,?)",
        [(journal_id, a, s, m) for a, s, m in lines],
    )
    return journal_id


def _audit(c, actor_user_id, action, *, op_key=None, journal_id=None, hold_id=None, account_id=None,
           amount_piasters=0, balance_before=None, balance_after=None, details=None):
    c.execute(
        """INSERT INTO bank_audit(actor_user_id, action, op_key, journal_id, hold_id, account_id,
                                  amount_piasters, balance_before_piasters, balance_after_piasters, details)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            actor_user_id, action, op_key, journal_id, hold_id, account_id, int(amount_piasters),
            balance_before, balance_after,
            json.dumps(details, ensure_ascii=False) if details is not None else None,
        ),
    )


# ---------------------------------------------------------------------------
# Migration (runs once from db.init_db, inside a single transaction)
# ---------------------------------------------------------------------------

def ensure_schema_and_migrate(c):
    """Create banking tables, seed system accounts, and migrate V0.1 data once.

    Never updates or deletes V0.1 rows: wallets, ledger, payments and refunds
    stay exactly as they are. Re-running is a no-op (guarded by bank_migrations).
    """
    c.executescript(SCHEMA)
    c.execute("BEGIN IMMEDIATE")
    try:
        # Stage-1.x databases predate these columns; add them in place.
        _ensure_column(c, "bank_migrations", "details", "TEXT")
        _ensure_column(c, "bank_journals", "reverses_journal_id", "INTEGER")
        _ensure_column(c, "bank_accounts", "currency", "TEXT NOT NULL DEFAULT 'EGP'")
        c.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_bank_journals_reverses
               ON bank_journals(reverses_journal_id) WHERE reverses_journal_id IS NOT NULL"""
        )
        for code, name in SYSTEM_ACCOUNTS:
            system_account(c, code, name)
        system_account(c, *SYS_CARDS_USD, currency="USD")
        system_account(c, *SYS_CARD_FUNDING_USD, currency="USD")
        opening = system_account(c, *SYS_OPENING)
        for u in c.execute("SELECT id, username FROM users ORDER BY id").fetchall():
            account_for_user(c, u["id"], "Wallet account — %s" % u["username"])
        _migrate_opening_balances(c, opening)
        _migrate_historical_sales(c, opening)
        _migrate_card_opening_balances(c)
        _backfill_migration_details(c)
        c.commit()
    except Exception:
        c.rollback()
        raise


def _ensure_column(c, table, column, decl):
    cols = {r["name"] for r in c.execute("PRAGMA table_info(%s)" % table).fetchall()}
    if column not in cols:
        c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))


def _migrate_card_opening_balances(c):
    if c.execute("SELECT 1 FROM bank_migrations WHERE name=?", (MIGRATION_CARD_OPENING,)).fetchone():
        return
    rows = c.execute(
        """SELECT card_id, balance_piasters, currency
           FROM card_details WHERE balance_piasters > 0 ORDER BY card_id"""
    ).fetchall()
    total_by_currency = {}
    for row in rows:
        currency = str(row["currency"] or "").upper()
        if currency not in ("EGP", "USD"):
            raise ValueError("عملة بطاقة قديمة غير مدعومة: %s" % currency)
        amount = int(row["balance_piasters"])
        card_id = int(row["card_id"])
        float_spec = SYS_CARDS if currency == "EGP" else SYS_CARDS_USD
        funding_spec = SYS_CARD_FUNDING_EGP if currency == "EGP" else SYS_CARD_FUNDING_USD
        post(
            c,
            "CARD-OPENING:%d" % card_id,
            "CARD_OPENING_BALANCE",
            "ترحيل رصيد البطاقة الافتتاحي #%d" % card_id,
            [
                (system_account(c, *funding_spec, currency=currency), "DEBIT", amount),
                (system_account(c, *float_spec, currency=currency), "CREDIT", amount),
            ],
        )
        total_by_currency[currency] = total_by_currency.get(currency, 0) + amount
    c.execute(
        "INSERT INTO bank_migrations(name,details) VALUES(?,?)",
        (MIGRATION_CARD_OPENING, json.dumps({"cards_migrated": len(rows), "totals_minor": total_by_currency})),
    )


def _legacy_watermark(c):
    """Highest V0.1 ``ledger.id`` at migration time (rows above it are post-upgrade flows)."""
    return int(c.execute("SELECT COALESCE(MAX(id),0) AS m FROM ledger").fetchone()["m"])


def _record_migration(c, name, details):
    c.execute(
        "INSERT INTO bank_migrations(name, details) VALUES(?,?)",
        (name, json.dumps(details, ensure_ascii=False)),
    )


def _migrate_opening_balances(c, opening_account):
    if c.execute("SELECT 1 FROM bank_migrations WHERE name=?", (MIGRATION_OPENING,)).fetchone():
        return
    watermark = _legacy_watermark(c)
    rows = c.execute(
        """SELECT w.user_id, w.balance_piasters FROM wallets w
           JOIN users u ON u.id = w.user_id
           WHERE w.balance_piasters > 0 ORDER BY w.user_id"""
    ).fetchall()
    total = 0
    for r in rows:
        amount = int(r["balance_piasters"])
        total += amount
        account = account_for_user(c, r["user_id"])
        post(
            c,
            "OPENING:USR-%08d" % int(r["user_id"]),
            "OPENING_BALANCE",
            "ترحيل الرصيد الافتتاحي لمحفظة المستخدم #%d من V0.1" % int(r["user_id"]),
            [(opening_account, "DEBIT", amount), (account, "CREDIT", amount)],
        )
    _record_migration(c, MIGRATION_OPENING, {
        "stage": STAGE_VERSION,
        "wallets_migrated": len(rows),
        "total_amount_piasters": total,
        "legacy_ledger_watermark": watermark,
    })


def _migrate_historical_sales(c, opening_account):
    """Credit merchant clearing with V0.1 sales that are still unrefunded.

    Without this entry, a refund of an old purchase would debit a merchant
    account that never received the original sale value.
    """
    if c.execute("SELECT 1 FROM bank_migrations WHERE name=?", (MIGRATION_SALES,)).fetchone():
        return
    watermark = _legacy_watermark(c)
    row = c.execute(
        """SELECT COUNT(*) AS n, COALESCE(SUM(p.amount_piasters),0) AS t FROM payments p
           WHERE p.status='APPROVED'
             AND NOT EXISTS(SELECT 1 FROM refunds r WHERE r.payment_id = p.id)"""
    ).fetchone()
    count = int(row["n"])
    total = int(row["t"])
    if total > 0:
        merchant = system_account(c, *SYS_MERCHANT)
        post(
            c,
            "OPENING:V01-MERCHANT-SALES",
            "OPENING_MERCHANT_BALANCE",
            "ترحيل المبيعات الناجحة غير المستردة من V0.1 إلى حساب التسوية",
            [(opening_account, "DEBIT", total), (merchant, "CREDIT", total)],
        )
    _record_migration(c, MIGRATION_SALES, {
        "stage": STAGE_VERSION,
        "payments_count": count,
        "total_amount_piasters": total,
        "legacy_ledger_watermark": watermark,
    })


def _backfill_migration_details(c):
    """Fill details for markers written by stage 1.0 (before the details column existed).

    Totals are reconstructed exactly from the posted opening journals. The
    watermark is approximated with the current max legacy ledger id, because
    the original value was not recorded; freshly migrated databases are exact.
    """
    rows = c.execute("SELECT name FROM bank_migrations WHERE details IS NULL").fetchall()
    if not rows:
        return
    watermark = _legacy_watermark(c)
    for r in rows:
        name = r["name"]
        details = {"stage": STAGE_VERSION, "backfilled": True, "legacy_ledger_watermark": watermark}
        if name == MIGRATION_OPENING:
            row = c.execute(
                """SELECT COUNT(DISTINCT j.id) AS n, COALESCE(SUM(e.amount_piasters),0) AS t
                   FROM bank_journals j JOIN bank_entries e ON e.journal_id = j.id
                   WHERE j.kind='OPENING_BALANCE' AND e.side='CREDIT'"""
            ).fetchone()
            details["wallets_migrated"] = int(row["n"])
            details["total_amount_piasters"] = int(row["t"])
        elif name == MIGRATION_SALES:
            row = c.execute(
                """SELECT COALESCE(SUM(e.amount_piasters),0) AS t
                   FROM bank_journals j JOIN bank_entries e ON e.journal_id = j.id
                   JOIN bank_accounts a ON a.id = e.account_id
                   WHERE j.kind='OPENING_MERCHANT_BALANCE' AND e.side='CREDIT' AND a.code=?""",
                (SYS_MERCHANT[0],),
            ).fetchone()
            details["payments_count"] = None
            details["total_amount_piasters"] = int(row["t"])
        c.execute(
            "UPDATE bank_migrations SET details=? WHERE name=?",
            (json.dumps(details, ensure_ascii=False), name),
        )


def _migration_watermark(c):
    row = c.execute("SELECT details FROM bank_migrations WHERE name=?", (MIGRATION_OPENING,)).fetchone()
    if row and row["details"]:
        try:
            return int(json.loads(row["details"]).get("legacy_ledger_watermark") or 0)
        except (ValueError, TypeError):
            pass
    return 0


# ---------------------------------------------------------------------------
# Customer operations: accounts, statements, limits
# ---------------------------------------------------------------------------

def user_summary(user_id):
    with _tx() as c:
        if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValueError("الحساب غير موجود.")
        acc = account_for_user(c, user_id)
        row = c.execute(
            "SELECT id, user_id, code, name, account_type, created_at FROM bank_accounts WHERE id=?", (acc,)
        ).fetchone()
        bal = _balance(c, acc)
        held = _held(c, acc)
        holds = c.execute(
            """SELECT op_key, amount_piasters, description, status, journal_id, created_at, updated_at
               FROM bank_holds WHERE account_id=? ORDER BY id DESC""",
            (acc,),
        ).fetchall()
        return {
            "account": dict(row),
            "balance_piasters": bal,
            "balance": egp(bal),
            "held_piasters": held,
            "held": egp(held),
            "available_piasters": bal - held,
            "available": egp(bal - held),
            "holds": [{**dict(h), "amount": egp(h["amount_piasters"])} for h in holds],
        }


def account_entries(user_id, limit=100):
    limit = max(1, min(int(limit), 500))
    with _tx() as c:
        acc = account_for_user(c, user_id)
        rows = c.execute(
            """SELECT j.id AS journal_id, j.op_key, j.kind, j.description, j.created_at,
                      e.side, e.amount_piasters
               FROM bank_entries e JOIN bank_journals j ON j.id = e.journal_id
               WHERE e.account_id=? ORDER BY e.id DESC LIMIT ?""",
            (acc, limit),
        ).fetchall()
        return [
            {
                "journal_id": r["journal_id"],
                "reference": r["op_key"],
                "kind": r["kind"],
                "description": r["description"],
                "side": r["side"],
                "amount_piasters": int(r["amount_piasters"]),
                "amount": egp(r["amount_piasters"]),
                "signed_piasters": int(r["amount_piasters"]) if r["side"] == "CREDIT" else -int(r["amount_piasters"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]


def _parse_date(value, label):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise ValueError("صيغة التاريخ غير صالحة (%s). استخدم YYYY-MM-DD." % label)
    value = value.strip()
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError("صيغة التاريخ غير صالحة (%s). استخدم YYYY-MM-DD." % label)
    return value


def statement(user_id, date_from=None, date_to=None):
    """Bank statement for a period: opening balance, movements with a running
    balance, closing balance and period totals. Dates are UTC ``YYYY-MM-DD``."""
    date_from = _parse_date(date_from, "from")
    date_to = _parse_date(date_to, "to")
    if date_from and date_to and date_from > date_to:
        raise ValueError("تاريخ البداية يجب أن يسبق تاريخ النهاية.")
    with _tx() as c:
        if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValueError("الحساب غير موجود.")
        acc = account_for_user(c, user_id)
        account_row = c.execute("SELECT id, user_id, code, name FROM bank_accounts WHERE id=?", (acc,)).fetchone()
        opening = 0
        if date_from:
            opening = int(
                c.execute(
                    """SELECT COALESCE(SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE -e.amount_piasters END),0) AS t
                       FROM bank_entries e JOIN bank_journals j ON j.id = e.journal_id
                       WHERE e.account_id=? AND date(j.created_at) < ?""",
                    (acc, date_from),
                ).fetchone()["t"]
            )
        rows = c.execute(
            """SELECT e.id AS entry_id, j.id AS journal_id, j.op_key, j.kind, j.description, j.created_at,
                      e.side, e.amount_piasters
               FROM bank_entries e JOIN bank_journals j ON j.id = e.journal_id
               WHERE e.account_id=?
                 AND (? IS NULL OR date(j.created_at) >= ?)
                 AND (? IS NULL OR date(j.created_at) <= ?)
               ORDER BY e.id ASC""",
            (acc, date_from, date_from, date_to, date_to),
        ).fetchall()
        running = opening
        total_debit = total_credit = 0
        lines = []
        for r in rows:
            amount = int(r["amount_piasters"])
            signed = amount if r["side"] == "CREDIT" else -amount
            running += signed
            if r["side"] == "CREDIT":
                total_credit += amount
            else:
                total_debit += amount
            lines.append(
                {
                    "journal_id": r["journal_id"],
                    "reference": r["op_key"],
                    "kind": r["kind"],
                    "description": r["description"],
                    "created_at": r["created_at"],
                    "side": r["side"],
                    "amount_piasters": amount,
                    "amount": egp(amount),
                    "signed_piasters": signed,
                    "balance_after_piasters": running,
                    "balance_after": egp(running),
                }
            )
        return {
            "account": dict(account_row),
            "from": date_from,
            "to": date_to,
            "opening_piasters": opening,
            "opening": egp(opening),
            "closing_piasters": running,
            "closing": egp(running),
            "total_debit_piasters": total_debit,
            "total_credit_piasters": total_credit,
            "entries_count": len(lines),
            "entries": lines,
        }


def _transfer_used_today(c, user_id, account_id):
    """Principal of today's transfers (excludes fees), UTC day."""
    row = c.execute(
        """SELECT COALESCE(SUM(CASE WHEN e.account_id=? AND e.side='DEBIT' THEN e.amount_piasters
                                   WHEN a.code=? AND e.side='CREDIT' THEN -e.amount_piasters
                                   ELSE 0 END),0) AS used
           FROM bank_journals j
           JOIN bank_entries e ON e.journal_id = j.id
           JOIN bank_accounts a ON a.id = e.account_id
           WHERE j.kind='TRANSFER' AND j.actor_user_id=? AND date(j.created_at)=date('now')""",
        (account_id, SYS_FEES[0], user_id),
    ).fetchone()
    return int(row["used"])


def _topup_used_today(c, user_id):
    row = c.execute(
        """SELECT COALESCE(SUM(amount_piasters),0) AS used FROM ledger
           WHERE user_id=? AND kind='TOPUP' AND date(created_at)=date('now')""",
        (user_id,),
    ).fetchone()
    return int(row["used"])


def limits_summary(user_id):
    with _tx() as c:
        if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValueError("الحساب غير موجود.")
        acc = account_for_user(c, user_id)
        used_transfer = _transfer_used_today(c, user_id, acc)
        used_topup = _topup_used_today(c, user_id)
        return {
            "transfer_max_piasters": TRANSFER_MAX_PIASTERS,
            "transfer_max": egp(TRANSFER_MAX_PIASTERS),
            "transfer_daily_limit_piasters": TRANSFER_DAILY_LIMIT_PIASTERS,
            "transfer_daily_limit": egp(TRANSFER_DAILY_LIMIT_PIASTERS),
            "transfer_used_today_piasters": used_transfer,
            "transfer_used_today": egp(used_transfer),
            "transfer_remaining_today_piasters": max(0, TRANSFER_DAILY_LIMIT_PIASTERS - used_transfer),
            "transfer_remaining_today": egp(max(0, TRANSFER_DAILY_LIMIT_PIASTERS - used_transfer)),
            "topup_daily_limit_piasters": TOPUP_DAILY_LIMIT_PIASTERS,
            "topup_daily_limit": egp(TOPUP_DAILY_LIMIT_PIASTERS),
            "topup_used_today_piasters": used_topup,
            "topup_used_today": egp(used_topup),
            "topup_remaining_today_piasters": max(0, TOPUP_DAILY_LIMIT_PIASTERS - used_topup),
            "topup_remaining_today": egp(max(0, TOPUP_DAILY_LIMIT_PIASTERS - used_topup)),
            "transfer_fee": {
                "rate": "0.5%",
                "min_piasters": TRANSFER_FEE_MIN_PIASTERS,
                "min": egp(TRANSFER_FEE_MIN_PIASTERS),
                "max_piasters": TRANSFER_FEE_MAX_PIASTERS,
                "max": egp(TRANSFER_FEE_MAX_PIASTERS),
            },
            "day_basis": "UTC (date('now') in SQLite)",
        }


# ---------------------------------------------------------------------------
# Transfers (fee + limits + risk alerts)
# ---------------------------------------------------------------------------

def _risk_check_transfer(c, user_id, amount_p, journal_id):
    """Flag-only risk rules; alerts never block the operation."""
    if amount_p >= LARGE_TRANSFER_ALERT_PIASTERS:
        c.execute(
            "INSERT INTO bank_risk_alerts(user_id, rule, severity, journal_id, details) VALUES(?,?,?,?,?)",
            (
                user_id, "LARGE_TRANSFER", "MEDIUM", journal_id,
                json.dumps(
                    {"amount_piasters": amount_p, "threshold_piasters": LARGE_TRANSFER_ALERT_PIASTERS},
                    ensure_ascii=False,
                ),
            ),
        )
    row = c.execute(
        """SELECT COUNT(*) AS n FROM bank_journals
           WHERE kind='TRANSFER' AND actor_user_id=? AND created_at >= datetime('now', ?)""",
        (user_id, "-%d seconds" % TRANSFER_VELOCITY_WINDOW_SECONDS),
    ).fetchone()
    count = int(row["n"])
    if count >= TRANSFER_VELOCITY_COUNT:
        c.execute(
            "INSERT INTO bank_risk_alerts(user_id, rule, severity, journal_id, details) VALUES(?,?,?,?,?)",
            (
                user_id, "VELOCITY_TRANSFERS", "HIGH", journal_id,
                json.dumps(
                    {"count": count, "window_seconds": TRANSFER_VELOCITY_WINDOW_SECONDS},
                    ensure_ascii=False,
                ),
            ),
        )


def transfer(user_id, target_user_id, amount, op_key=None):
    """Move funds between two customer accounts. Idempotent on ``op_key``.

    The sender is debited ``amount + fee``; the receiver is credited ``amount``;
    the fee is credited to ``SYS-FEES``. Wallet rows are mirrored for both sides.
    """
    amount_p = parse_amount_piasters(amount)
    if isinstance(target_user_id, bool):
        raise ValueError("الحساب المستهدف غير موجود.")
    try:
        target = int(target_user_id)
    except (TypeError, ValueError):
        raise ValueError("الحساب المستهدف غير موجود.")
    if target == int(user_id):
        raise ValueError("لا يمكن التحويل إلى الحساب نفسه.")
    op_key = _clean_op_key(op_key, "TRF")
    with _tx() as c:
        c.execute("BEGIN IMMEDIATE")
        existing = c.execute("SELECT * FROM bank_journals WHERE op_key=?", (op_key,)).fetchone()
        if existing:
            return _duplicate_transfer(c, existing, user_id)
        if c.execute("SELECT 1 FROM bank_holds WHERE op_key=?", (op_key,)).fetchone():
            raise DuplicateOperation("مفتاح العملية مستخدم مسبقاً لعملية أخرى.")
        target_row = c.execute("SELECT id, username FROM users WHERE id=?", (target,)).fetchone()
        if not target_row:
            raise ValueError("الحساب المستهدف غير موجود.")
        if amount_p > TRANSFER_MAX_PIASTERS:
            raise LimitExceeded(
                "المبلغ يتجاوز الحد الأقصى للتحويل الواحد (%.2f ج.م)." % egp(TRANSFER_MAX_PIASTERS)
            )
        src = account_for_user(c, user_id)
        dst = account_for_user(c, target, "Wallet account — %s" % target_row["username"])
        bal = _balance(c, src)
        held = _held(c, src)
        available = bal - held
        fee = transfer_fee(amount_p)
        total_debit = amount_p + fee
        if available < total_debit:
            raise InsufficientAvailable(
                "الرصيد المتاح غير كافٍ. المطلوب %.2f (منها %.2f رسوم) والمتاح %.2f"
                % (egp(total_debit), egp(fee), egp(available))
            )
        used = _transfer_used_today(c, user_id, src)
        if used + amount_p > TRANSFER_DAILY_LIMIT_PIASTERS:
            raise LimitExceeded(
                "تجاوزت الحد اليومي للتحويلات (%.2f ج.م). المتبقي اليوم %.2f ج.م."
                % (egp(TRANSFER_DAILY_LIMIT_PIASTERS), egp(max(0, TRANSFER_DAILY_LIMIT_PIASTERS - used)))
            )
        entries = [(src, "DEBIT", total_debit), (dst, "CREDIT", amount_p)]
        if fee > 0:
            entries.append((system_account(c, *SYS_FEES), "CREDIT", fee))
        jid = post(
            c, op_key, "TRANSFER", "تحويل داخلي إلى المستخدم #%d" % target, entries, actor_user_id=user_id
        )
        _wallet_delta(c, user_id, -total_debit)
        _wallet_delta(c, target, amount_p)
        new_bal = bal - total_debit
        _audit(
            c, user_id, "TRANSFER", op_key=op_key, journal_id=jid, account_id=src,
            amount_piasters=total_debit, balance_before=bal, balance_after=new_bal,
            details={"target_user_id": target, "amount_piasters": amount_p, "fee_piasters": fee},
        )
        _risk_check_transfer(c, user_id, amount_p, jid)
        return {
            "duplicate": False,
            "reference": op_key,
            "journal_id": jid,
            "amount_piasters": amount_p,
            "amount": egp(amount_p),
            "fee_piasters": fee,
            "fee": egp(fee),
            "total_debit_piasters": total_debit,
            "total_debit": egp(total_debit),
            "target_user_id": target,
            "balance_piasters": new_bal,
            "balance": egp(new_bal),
            "available_piasters": new_bal - held,
            "available": egp(new_bal - held),
        }


def _duplicate_transfer(c, journal, user_id):
    if journal["kind"] != "TRANSFER" or journal["actor_user_id"] != user_id:
        raise DuplicateOperation("مفتاح العملية مستخدم مسبقاً لعملية أخرى.")
    src = account_for_user(c, user_id)
    debit_row = c.execute(
        "SELECT amount_piasters FROM bank_entries WHERE journal_id=? AND account_id=? AND side='DEBIT'",
        (journal["id"], src),
    ).fetchone()
    if not debit_row:
        raise DuplicateOperation("مفتاح العملية مستخدم مسبقاً لعملية أخرى.")
    total_debit = int(debit_row["amount_piasters"])
    fee = int(
        c.execute(
            """SELECT COALESCE(SUM(e.amount_piasters),0) AS f FROM bank_entries e
               JOIN bank_accounts a ON a.id = e.account_id
               WHERE e.journal_id=? AND e.side='CREDIT' AND a.code=?""",
            (journal["id"], SYS_FEES[0]),
        ).fetchone()["f"]
    )
    amount = total_debit - fee
    target_row = c.execute(
        """SELECT a.user_id FROM bank_entries e JOIN bank_accounts a ON a.id = e.account_id
           WHERE e.journal_id=? AND e.side='CREDIT' AND a.account_type='CUSTOMER'""",
        (journal["id"],),
    ).fetchone()
    bal = _balance(c, src)
    held = _held(c, src)
    return {
        "duplicate": True,
        "reference": journal["op_key"],
        "journal_id": journal["id"],
        "amount_piasters": amount,
        "amount": egp(amount),
        "fee_piasters": fee,
        "fee": egp(fee),
        "total_debit_piasters": total_debit,
        "total_debit": egp(total_debit),
        "target_user_id": target_row["user_id"] if target_row else None,
        "balance_piasters": bal,
        "balance": egp(bal),
        "available_piasters": bal - held,
        "available": egp(bal - held),
    }


# ---------------------------------------------------------------------------
# Holds (authorize / capture / void)
# ---------------------------------------------------------------------------

def authorize(user_id, amount, description=None, op_key=None):
    """Reserve funds on the customer account without moving them yet."""
    amount_p = parse_amount_piasters(amount)
    desc = (description or "حجز بطاقة")
    if not isinstance(desc, str):
        raise ValueError("وصف الحجز غير صالح.")
    desc = desc.strip()[:200] or "حجز بطاقة"
    op_key = _clean_op_key(op_key, "HOLD", MAX_HOLD_OP_KEY)
    with _tx() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValueError("الحساب غير موجود.")
        acc = account_for_user(c, user_id)
        existing = c.execute("SELECT * FROM bank_holds WHERE op_key=?", (op_key,)).fetchone()
        if existing:
            if existing["account_id"] != acc or int(existing["amount_piasters"]) != amount_p:
                raise DuplicateOperation("مفتاح العملية مستخدم مسبقاً لحجز آخر.")
            return _hold_summary(c, acc, existing, duplicate=True)
        if c.execute("SELECT 1 FROM bank_journals WHERE op_key=?", (op_key,)).fetchone():
            raise DuplicateOperation("مفتاح العملية مستخدم مسبقاً لعملية أخرى.")
        bal = _balance(c, acc)
        held = _held(c, acc)
        available = bal - held
        if available < amount_p:
            raise InsufficientAvailable(
                "الرصيد المتاح غير كافٍ للحجز. المطلوب %.2f والمتاح %.2f" % (egp(amount_p), egp(available))
            )
        cur = c.execute(
            "INSERT INTO bank_holds(account_id,op_key,amount_piasters,description) VALUES(?,?,?,?)",
            (acc, op_key, amount_p, desc),
        )
        hold = c.execute("SELECT * FROM bank_holds WHERE id=?", (cur.lastrowid,)).fetchone()
        _audit(
            c, user_id, "HOLD_AUTHORIZE", op_key=op_key, hold_id=hold["id"], account_id=acc,
            amount_piasters=amount_p, balance_before=bal, balance_after=bal,
            details={"description": desc, "held_piasters": held + amount_p, "available_piasters": available - amount_p},
        )
        return _hold_summary(c, acc, hold, duplicate=False)


def capture(user_id, op_key):
    """Convert an ACTIVE hold into a posted transfer to merchant clearing."""
    op_key = _require_op_key(op_key)
    with _tx() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValueError("الحساب غير موجود.")
        acc = account_for_user(c, user_id)
        hold = c.execute("SELECT * FROM bank_holds WHERE op_key=?", (op_key,)).fetchone()
        if not hold or hold["account_id"] != acc:
            raise ValueError("الحجز غير موجود.")
        if hold["status"] == "CAPTURED":
            return _hold_summary(c, acc, hold, duplicate=True)
        if hold["status"] == "VOID":
            raise ValueError("لا يمكن التقاط حجز ملغى.")
        amount = int(hold["amount_piasters"])
        bal = _balance(c, acc)
        if bal < amount:
            raise InsufficientAvailable("الرصيد غير كافٍ لالتقاط الحجز.")
        merchant = system_account(c, *SYS_MERCHANT)
        jid = post(
            c,
            "CAPTURE:" + op_key,
            "HOLD_CAPTURE",
            "التقاط حجز: %s" % hold["description"],
            [(acc, "DEBIT", amount), (merchant, "CREDIT", amount)],
            actor_user_id=user_id,
        )
        c.execute(
            "UPDATE bank_holds SET status='CAPTURED', journal_id=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (jid, hold["id"]),
        )
        _wallet_delta(c, user_id, -amount)
        hold = c.execute("SELECT * FROM bank_holds WHERE id=?", (hold["id"],)).fetchone()
        _audit(
            c, user_id, "HOLD_CAPTURE", op_key="CAPTURE:" + op_key, journal_id=jid, hold_id=hold["id"],
            account_id=acc, amount_piasters=amount, balance_before=bal, balance_after=bal - amount,
            details={"hold_op_key": op_key, "description": hold["description"]},
        )
        return _hold_summary(c, acc, hold, duplicate=False)


def void(user_id, op_key):
    """Release an ACTIVE hold without moving funds."""
    op_key = _require_op_key(op_key)
    with _tx() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValueError("الحساب غير موجود.")
        acc = account_for_user(c, user_id)
        hold = c.execute("SELECT * FROM bank_holds WHERE op_key=?", (op_key,)).fetchone()
        if not hold or hold["account_id"] != acc:
            raise ValueError("الحجز غير موجود.")
        if hold["status"] == "VOID":
            return _hold_summary(c, acc, hold, duplicate=True)
        if hold["status"] == "CAPTURED":
            raise ValueError("لا يمكن إلغاء حجز تم التقاطه.")
        c.execute(
            "UPDATE bank_holds SET status='VOID', updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (hold["id"],),
        )
        hold = c.execute("SELECT * FROM bank_holds WHERE id=?", (hold["id"],)).fetchone()
        bal = _balance(c, acc)
        _audit(
            c, user_id, "HOLD_VOID", op_key=op_key, hold_id=hold["id"], account_id=acc,
            amount_piasters=int(hold["amount_piasters"]), balance_before=bal, balance_after=bal,
            details={"description": hold["description"]},
        )
        return _hold_summary(c, acc, hold, duplicate=False)


def _hold_summary(c, account_id, hold, duplicate):
    bal = _balance(c, account_id)
    held = _held(c, account_id)
    return {
        "duplicate": duplicate,
        "op_key": hold["op_key"],
        "status": hold["status"],
        "amount_piasters": int(hold["amount_piasters"]),
        "amount": egp(hold["amount_piasters"]),
        "description": hold["description"],
        "journal_id": hold["journal_id"],
        "balance_piasters": bal,
        "balance": egp(bal),
        "held_piasters": held,
        "held": egp(held),
        "available_piasters": bal - held,
        "available": egp(bal - held),
    }


# ---------------------------------------------------------------------------
# Reversal (contra journal; separate from the business-level refund)
# ---------------------------------------------------------------------------

def reverse(user_id, journal_id, reason, op_key=None):
    """Reverse a banking-native journal (TRANSFER or HOLD_CAPTURE) with a contra
    entry. The original journal is never modified; one reversal per journal."""
    if isinstance(journal_id, bool):
        raise ValueError("القيد غير موجود.")
    try:
        target_jid = int(journal_id)
    except (TypeError, ValueError):
        raise ValueError("القيد غير موجود.")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("سبب العكس مطلوب.")
    reason = reason.strip()[:200]
    op_key = _clean_op_key(op_key, "REV")
    with _tx() as c:
        c.execute("BEGIN IMMEDIATE")
        existing = c.execute("SELECT * FROM bank_journals WHERE op_key=?", (op_key,)).fetchone()
        if existing:
            return _duplicate_reversal(c, existing, user_id, target_jid)
        if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValueError("الحساب غير موجود.")
        acc = account_for_user(c, user_id)
        orig = c.execute("SELECT * FROM bank_journals WHERE id=?", (target_jid,)).fetchone()
        if not orig:
            raise ValueError("القيد غير موجود.")
        if orig["kind"] not in REVERSIBLE_KINDS:
            raise ValueError("يمكن عكس قيود التحويلات والتقاط الحجوزات فقط؛ استخدم مسار الاسترداد للطلبات.")
        # Only the initiator (sender / hold owner) may reverse; a recipient
        # cannot unilaterally pull back funds they received.
        if orig["actor_user_id"] != user_id:
            raise ValueError("القيد لا يخص حسابك.")
        orig_entries = c.execute(
            "SELECT account_id, side, amount_piasters FROM bank_entries WHERE journal_id=? ORDER BY id",
            (target_jid,),
        ).fetchall()
        if not any(e["account_id"] == acc for e in orig_entries):
            raise ValueError("القيد لا يخص حسابك.")
        if c.execute("SELECT 1 FROM bank_holds WHERE op_key=?", (op_key,)).fetchone():
            raise DuplicateOperation("مفتاح العملية مستخدم مسبقاً لعملية أخرى.")
        if c.execute("SELECT 1 FROM bank_journals WHERE reverses_journal_id=?", (target_jid,)).fetchone():
            raise ValueError("هذا القيد معكوس مسبقاً.")
        flipped = [
            (e["account_id"], "CREDIT" if e["side"] == "DEBIT" else "DEBIT", int(e["amount_piasters"]))
            for e in orig_entries
        ]
        for a_id, side, amt in flipped:
            row = c.execute("SELECT user_id, account_type FROM bank_accounts WHERE id=?", (a_id,)).fetchone()
            if side == "DEBIT" and row["account_type"] == "CUSTOMER":
                bal_a = _balance(c, a_id)
                held_a = _held(c, a_id)
                if bal_a - held_a < amt:
                    raise InsufficientAvailable(
                        "لا يمكن عكس القيد: الرصيد المتاح للحساب #%d غير كافٍ." % int(row["user_id"])
                    )
        bal_before = _balance(c, acc)
        new_jid = post(
            c, op_key, "REVERSAL", "عكس القيد #%d: %s" % (target_jid, reason), flipped,
            actor_user_id=user_id, reverses_journal_id=target_jid,
        )
        for a_id, side, amt in flipped:
            row = c.execute("SELECT user_id, account_type FROM bank_accounts WHERE id=?", (a_id,)).fetchone()
            if row["account_type"] == "CUSTOMER":
                _wallet_delta(c, row["user_id"], amt if side == "CREDIT" else -amt)
        bal_after = _balance(c, acc)
        held_after = _held(c, acc)
        actor_amount = sum(amt for a_id, _, amt in flipped if a_id == acc)
        _audit(
            c, user_id, "REVERSAL", op_key=op_key, journal_id=new_jid, account_id=acc,
            amount_piasters=actor_amount, balance_before=bal_before, balance_after=bal_after,
            details={"reverses_journal_id": target_jid, "reason": reason, "original_kind": orig["kind"]},
        )
        return {
            "duplicate": False,
            "reference": op_key,
            "journal_id": new_jid,
            "reverses_journal_id": target_jid,
            "kind": "REVERSAL",
            "reason": reason,
            "balance_piasters": bal_after,
            "balance": egp(bal_after),
            "available_piasters": bal_after - held_after,
            "available": egp(bal_after - held_after),
            "entries": [
                {"account_id": a_id, "side": side, "amount_piasters": amt, "amount": egp(amt)}
                for a_id, side, amt in flipped
            ],
        }


def _duplicate_reversal(c, journal, user_id, target_jid):
    if (
        journal["kind"] != "REVERSAL"
        or journal["actor_user_id"] != user_id
        or journal["reverses_journal_id"] != target_jid
    ):
        raise DuplicateOperation("مفتاح العملية مستخدم مسبقاً لعملية أخرى.")
    acc = account_for_user(c, user_id)
    bal = _balance(c, acc)
    held = _held(c, acc)
    return {
        "duplicate": True,
        "reference": journal["op_key"],
        "journal_id": journal["id"],
        "reverses_journal_id": target_jid,
        "kind": "REVERSAL",
        "balance_piasters": bal,
        "balance": egp(bal),
        "available_piasters": bal - held,
        "available": egp(bal - held),
    }


# ---------------------------------------------------------------------------
# Stage-2 hooks called by service.py inside the caller's transaction
# ---------------------------------------------------------------------------

def record_topup(c, user_id, ref, amount_piasters):
    """Post a top-up: DEBIT SYS-CLEARING / CREDIT customer. Wallet mirrors the credit."""
    p = int(amount_piasters)
    if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
        raise ValueError("الحساب غير موجود.")
    used = _topup_used_today(c, user_id)
    if used + p > TOPUP_DAILY_LIMIT_PIASTERS:
        raise LimitExceeded(
            "تجاوزت الحد اليومي للشحن (%.2f ج.م). المتبقي اليوم %.2f ج.م."
            % (egp(TOPUP_DAILY_LIMIT_PIASTERS), egp(max(0, TOPUP_DAILY_LIMIT_PIASTERS - used)))
        )
    acc = account_for_user(c, user_id)
    clearing = system_account(c, *SYS_CLEARING)
    before = _balance(c, acc)
    _wallet_delta(c, user_id, p)
    op_key = "TOPUP-" + ref
    jid = post(
        c, op_key, "TOPUP", "شحن افتراضي للمحفظة",
        [(clearing, "DEBIT", p), (acc, "CREDIT", p)], actor_user_id=user_id,
    )
    _audit(
        c, user_id, "TOPUP", op_key=op_key, journal_id=jid, account_id=acc, amount_piasters=p,
        balance_before=before, balance_after=before + p, details={"reference": ref},
    )
    return jid


def record_payment(c, user_id, payment_id, order_id, total, subtotal, tax, shipping, op_key):
    """Authorize + capture a card payment for an order atomically.

    Posts one PAYMENT journal: DEBIT customer total; CREDIT SYS-MERCHANT subtotal,
    SYS-TAX tax, SYS-SHIPPING shipping. The hold is recorded as ACTIVE and
    immediately CAPTURED in the same transaction, and linked to the payment.
    """
    total, subtotal, tax, shipping = int(total), int(subtotal), int(tax), int(shipping)
    if subtotal + tax + shipping != total:
        raise ValueError("تفاصيل الطلب غير متوازنة.")
    acc = account_for_user(c, user_id)
    before = _balance(c, acc)
    desc = "دفع الطلب #%d" % int(order_id)
    hold_key = "PAY-HOLD-%d" % int(payment_id)
    cur = c.execute(
        "INSERT INTO bank_holds(account_id,op_key,amount_piasters,description) VALUES(?,?,?,?)",
        (acc, hold_key, total, desc),
    )
    hold_id = cur.lastrowid
    entries = [(acc, "DEBIT", total)]
    for amount, spec in ((subtotal, SYS_MERCHANT), (tax, SYS_TAX), (shipping, SYS_SHIPPING)):
        if amount > 0:
            entries.append((system_account(c, *spec), "CREDIT", amount))
    jid = post(c, op_key, "PAYMENT", desc, entries, actor_user_id=user_id)
    c.execute(
        "UPDATE bank_holds SET status='CAPTURED', journal_id=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (jid, hold_id),
    )
    _wallet_delta(c, user_id, -total)
    c.execute(
        "INSERT INTO bank_payment_links(payment_id, hold_id, journal_id) VALUES(?,?,?)",
        (int(payment_id), hold_id, jid),
    )
    _audit(
        c, user_id, "PAYMENT", op_key=op_key, journal_id=jid, hold_id=hold_id, account_id=acc,
        amount_piasters=total, balance_before=before, balance_after=before - total,
        details={"order_id": int(order_id), "payment_id": int(payment_id), "hold_op_key": hold_key},
    )
    return hold_id, jid


def record_card_topup(c, user_id, card_id, ref, amount_piasters):
    """Load a prepaid card from the customer's account:
    DEBIT customer / CREDIT SYS-CARDS (card float). Wallet mirrors the debit."""
    p = int(amount_piasters)
    if p <= 0:
        raise ValueError("مبلغ الشحن غير صالح.")
    acc = account_for_user(c, user_id)
    float_acc = system_account(c, *SYS_CARDS)
    before = _balance(c, acc)
    _wallet_delta(c, user_id, -p)
    op_key = "CARD-TOPUP-" + ref
    jid = post(
        c, op_key, "CARD_TOPUP", "شحن بطاقة رقم %d" % int(card_id),
        [(acc, "DEBIT", p), (float_acc, "CREDIT", p)], actor_user_id=user_id,
    )
    _audit(
        c, user_id, "CARD_TOPUP", op_key=op_key, journal_id=jid, account_id=acc, amount_piasters=p,
        balance_before=before, balance_after=before - p,
        details={"card_id": int(card_id), "reference": ref},
    )
    return jid


def record_card_payment(c, card_id, payment_id, order_id, total, subtotal, tax, shipping, op_key):
    """Capture a prepaid-card payment: DEBIT SYS-CARDS total;
    CREDIT SYS-MERCHANT subtotal, SYS-TAX tax, SYS-SHIPPING shipping.
    The card balance itself is debited by the caller in the same transaction."""
    total, subtotal, tax, shipping = int(total), int(subtotal), int(tax), int(shipping)
    if subtotal + tax + shipping != total:
        raise ValueError("تفاصيل الطلب غير متوازنة.")
    float_acc = system_account(c, *SYS_CARDS)
    desc = "دفع الطلب #%d ببطاقة مسبقة الدفع" % int(order_id)
    entries = [(float_acc, "DEBIT", total)]
    for amount, spec in ((subtotal, SYS_MERCHANT), (tax, SYS_TAX), (shipping, SYS_SHIPPING)):
        if amount > 0:
            entries.append((system_account(c, *spec), "CREDIT", amount))
    jid = post(c, op_key, "PAYMENT", desc, entries)
    c.execute(
        "INSERT INTO bank_payment_links(payment_id, journal_id) VALUES(?,?)",
        (int(payment_id), jid),
    )
    _audit(
        c, None, "PAYMENT", op_key=op_key, journal_id=jid, account_id=float_acc,
        amount_piasters=total,
        details={"order_id": int(order_id), "payment_id": int(payment_id), "card_id": int(card_id), "rail": "CARD"},
    )
    return jid


def record_card_issuance(c, card_id, amount, currency, op_key):
    """Record simulated opening funding against the matching card float."""
    currency = str(currency).upper()
    if currency not in ("EGP", "USD"):
        raise ValueError("عملة البطاقة غير مدعومة.")
    amount = int(amount)
    if amount <= 0:
        raise ValueError("رصيد البطاقة الابتدائي يجب أن يكون أكبر من صفر.")
    float_spec = SYS_CARDS if currency == "EGP" else SYS_CARDS_USD
    funding_spec = SYS_CARD_FUNDING_EGP if currency == "EGP" else SYS_CARD_FUNDING_USD
    float_account = system_account(c, *float_spec, currency=currency)
    funding_account = system_account(c, *funding_spec, currency=currency)
    jid = post(
        c,
        op_key,
        "CARD_ISSUANCE_FUNDING",
        "تمويل افتراضي ابتدائي للبطاقة #%d" % int(card_id),
        [(funding_account, "DEBIT", amount), (float_account, "CREDIT", amount)],
    )
    _audit(
        c, None, "CARD_ISSUANCE", op_key=op_key, journal_id=jid, account_id=float_account,
        amount_piasters=amount, details={"card_id": int(card_id), "currency": currency},
    )
    return jid


def record_card_issuance_batch(c, batch_id, total, currency, op_key, count):
    """V0.6 — batch funding journal: ONE balanced journal + ONE audit row per
    bulk issuance batch instead of one journal per card.

    Accounting is unchanged in substance: DEBIT SYS-CARD-FUNDING / CREDIT
    SYS-CARDS for the exact batch total, so the float account still equals
    sum(card_details balances) per currency and reconciliation stays exact.
    This is standard bank practice (aggregate batch posting with a batch
    manifest) and cuts the ledger rows from ~4 per card to ~2 per batch —
    at a million cards that is the difference between gigabytes of journals
    and a handful of rows. Per-card money detail remains in card_details;
    per-card traceability remains via cards.created_at + the batch manifest.
    """
    currency = str(currency).upper()
    if currency not in ("EGP", "USD"):
        raise ValueError("عملة البطاقة غير مدعومة.")
    amount = int(total)
    if amount < 0:
        raise ValueError("إجمالي الدفعة غير صالح.")
    if amount == 0:
        return None
    float_spec = SYS_CARDS if currency == "EGP" else SYS_CARDS_USD
    funding_spec = SYS_CARD_FUNDING_EGP if currency == "EGP" else SYS_CARD_FUNDING_USD
    float_account = system_account(c, *float_spec, currency=currency)
    funding_account = system_account(c, *funding_spec, currency=currency)
    jid = post(
        c,
        op_key,
        "CARD_ISSUANCE_FUNDING",
        "تمويل دفعة إصدار بطاقات #%d (%d بطاقة)" % (int(batch_id), int(count)),
        [(funding_account, "DEBIT", amount), (float_account, "CREDIT", amount)],
    )
    _audit(
        c, None, "CARD_ISSUANCE_BATCH", op_key=op_key, journal_id=jid,
        account_id=float_account, amount_piasters=amount,
        details={"batch_id": int(batch_id), "cards": int(count), "currency": currency},
    )
    return jid


def record_card_refund(c, user_id, payment_row, order_id, ref, card_id):
    """Refund a prepaid-card payment: reverse the original journal entries
    (merchant/tax/shipping -> SYS-CARDS). Wallet is untouched; the caller
    credits the card balance in the same transaction."""
    pid = int(payment_row["id"])
    link = c.execute("SELECT * FROM bank_payment_links WHERE payment_id=?", (pid,)).fetchone()
    reverses = None
    if link and link["journal_id"]:
        orig_entries = c.execute(
            "SELECT account_id, side, amount_piasters FROM bank_entries WHERE journal_id=? ORDER BY id",
            (link["journal_id"],),
        ).fetchall()
        entries = [
            (e["account_id"], "CREDIT" if e["side"] == "DEBIT" else "DEBIT", int(e["amount_piasters"]))
            for e in orig_entries
        ]
        reverses = int(link["journal_id"])
    else:
        float_acc = system_account(c, *SYS_CARDS)
        merchant = system_account(c, *SYS_MERCHANT)
        entries = [(merchant, "DEBIT", int(payment_row["amount_piasters"])), (float_acc, "CREDIT", int(payment_row["amount_piasters"]))]
    op_key = "REFUND-" + ref
    jid = post(
        c, op_key, "REFUND", "استرداد الطلب #%d إلى البطاقة" % int(order_id), entries,
        actor_user_id=user_id, reverses_journal_id=reverses,
    )
    c.execute(
        """INSERT INTO bank_payment_links(payment_id, refund_journal_id) VALUES(?,?)
           ON CONFLICT(payment_id) DO UPDATE SET refund_journal_id=excluded.refund_journal_id""",
        (pid, jid),
    )
    _audit(
        c, user_id, "REFUND", op_key=op_key, journal_id=jid, account_id=None,
        amount_piasters=int(payment_row["amount_piasters"]),
        details={"order_id": int(order_id), "payment_id": pid, "card_id": int(card_id), "rail": "CARD",
                 "reverses_journal_id": reverses},
    )
    return jid


def record_refund(c, user_id, payment_row, order_id, ref):
    """Post a refund: reverse the original PAYMENT journal's entries when it
    exists (merchant/tax/shipping -> customer), otherwise (V0.1 historical
    payment) DEBIT SYS-MERCHANT / CREDIT customer. Wallet mirrors the credit."""
    pid = int(payment_row["id"])
    amount = int(payment_row["amount_piasters"])
    acc = account_for_user(c, user_id)
    before = _balance(c, acc)
    link = c.execute("SELECT * FROM bank_payment_links WHERE payment_id=?", (pid,)).fetchone()
    reverses = None
    if link and link["journal_id"]:
        orig_entries = c.execute(
            "SELECT account_id, side, amount_piasters FROM bank_entries WHERE journal_id=? ORDER BY id",
            (link["journal_id"],),
        ).fetchall()
        entries = [
            (e["account_id"], "CREDIT" if e["side"] == "DEBIT" else "DEBIT", int(e["amount_piasters"]))
            for e in orig_entries
        ]
        reverses = int(link["journal_id"])
    else:
        merchant = system_account(c, *SYS_MERCHANT)
        entries = [(merchant, "DEBIT", amount), (acc, "CREDIT", amount)]
    op_key = "REFUND-" + ref
    jid = post(
        c, op_key, "REFUND", "استرداد الطلب #%d" % int(order_id), entries,
        actor_user_id=user_id, reverses_journal_id=reverses,
    )
    _wallet_delta(c, user_id, amount)
    c.execute(
        """INSERT INTO bank_payment_links(payment_id, refund_journal_id) VALUES(?,?)
           ON CONFLICT(payment_id) DO UPDATE SET refund_journal_id=excluded.refund_journal_id""",
        (pid, jid),
    )
    _audit(
        c, user_id, "REFUND", op_key=op_key, journal_id=jid, account_id=acc, amount_piasters=amount,
        balance_before=before, balance_after=before + amount,
        details={"order_id": int(order_id), "payment_id": pid, "reverses_journal_id": reverses},
    )
    return jid


# ---------------------------------------------------------------------------
# Integrity, reconciliation, audit and risk reports
# ---------------------------------------------------------------------------

def ledger_check():
    """Verify double-entry integrity across all journals and accounts."""
    with _tx() as c:
        journals = int(c.execute("SELECT COUNT(*) AS n FROM bank_journals").fetchone()["n"])
        entries = int(c.execute("SELECT COUNT(*) AS n FROM bank_entries").fetchone()["n"])
        totals = c.execute(
            """SELECT COALESCE(SUM(CASE WHEN side='DEBIT' THEN amount_piasters ELSE 0 END),0) AS d,
                      COALESCE(SUM(CASE WHEN side='CREDIT' THEN amount_piasters ELSE 0 END),0) AS cr
               FROM bank_entries"""
        ).fetchone()
        unbalanced = c.execute(
            """SELECT j.id, j.op_key, j.kind,
                      COALESCE(SUM(CASE WHEN e.side='DEBIT' THEN e.amount_piasters ELSE 0 END),0) AS debit_piasters,
                      COALESCE(SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE 0 END),0) AS credit_piasters
               FROM bank_journals j LEFT JOIN bank_entries e ON e.journal_id = j.id
               GROUP BY j.id
               HAVING debit_piasters != credit_piasters OR debit_piasters = 0
               ORDER BY j.id"""
        ).fetchall()
        accounts = c.execute(
            """SELECT a.id, a.code, a.name, a.account_type, a.user_id, a.currency,
                      COALESCE(SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE -e.amount_piasters END),0) AS balance_piasters
               FROM bank_accounts a LEFT JOIN bank_entries e ON e.account_id = a.id
               GROUP BY a.id ORDER BY a.id"""
        ).fetchall()
        account_list = [
            {
                **dict(a),
                "balance": ("$%.2f" % (int(a["balance_piasters"]) / 100.0))
                if a["currency"] == "USD" else egp(a["balance_piasters"]),
            }
            for a in accounts
        ]
        negative_customers = [
            {"id": a["id"], "code": a["code"], "balance_piasters": a["balance_piasters"]}
            for a in account_list
            if a["account_type"] == "CUSTOMER" and a["balance_piasters"] < 0
        ]
        total_balance = sum(int(a["balance_piasters"]) for a in account_list)
        currency_balances = {}
        for account in account_list:
            currency = account["currency"]
            currency_balances[currency] = currency_balances.get(currency, 0) + int(account["balance_piasters"])
        debit = int(totals["d"])
        credit = int(totals["cr"])
        return {
            "balanced": debit == credit and not unbalanced and total_balance == 0
                        and all(amount == 0 for amount in currency_balances.values())
                        and not negative_customers,
            "journals": journals,
            "entries": entries,
            "total_debit_piasters": debit,
            "total_credit_piasters": credit,
            "sum_of_account_balances_piasters": total_balance,
            "sum_of_account_balances_by_currency": currency_balances,
            "unbalanced_journals": [dict(r) for r in unbalanced],
            "negative_customer_accounts": negative_customers,
            "accounts": account_list,
        }


def reconciliation():
    """Compare each wallet (mirror) with its bank ledger account.

    Stage 2: every flow (topup / payment / refund / transfer / capture /
    reversal) updates both the ledger and the wallet mirror in one transaction,
    so any difference is unexpected and flagged as ``unexplained_wallet_movement``.

    V0.6: the per-user loop (3 queries per user) became unusable at millions of
    cardholder accounts, so the whole comparison is now ONE aggregated SQL
    query (O(total entries) instead of O(users × queries)). Output shape is
    unchanged.
    """
    with _tx() as c:
        watermark = _migration_watermark(c)
        rows = c.execute(
            """WITH led AS (
                     SELECT a.user_id AS uid,
                            COALESCE(SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters
                                              ELSE -e.amount_piasters END),0) AS ledger_piasters
                     FROM bank_accounts a
                     LEFT JOIN bank_entries e ON e.account_id = a.id
                     WHERE a.user_id IS NOT NULL
                     GROUP BY a.user_id),
                   opening AS (
                     SELECT a.user_id AS uid,
                            COALESCE(SUM(e.amount_piasters),0) AS opening_piasters
                     FROM bank_accounts a
                     JOIN bank_entries e ON e.account_id = a.id
                     JOIN bank_journals j ON j.id = e.journal_id
                     WHERE a.user_id IS NOT NULL AND e.side='CREDIT' AND j.kind='OPENING_BALANCE'
                     GROUP BY a.user_id)
                SELECT u.id AS user_id, u.username,
                       COALESCE(w.balance_piasters,0) AS wallet_piasters,
                       COALESCE(led.ledger_piasters,0) AS ledger_piasters,
                       COALESCE(op.opening_piasters,0) AS opening_piasters
                FROM users u
                LEFT JOIN wallets w ON w.user_id = u.id
                LEFT JOIN led ON led.uid = u.id
                LEFT JOIN opening op ON op.uid = u.id
                ORDER BY u.id"""
        ).fetchall()
        items = []
        for r in rows:
            wallet = int(r["wallet_piasters"])
            ledger = int(r["ledger_piasters"])
            opening = int(r["opening_piasters"])
            difference = wallet - ledger
            items.append(
                {
                    "user_id": r["user_id"],
                    "username": r["username"],
                    "wallet_piasters": wallet,
                    "wallet": egp(wallet),
                    "ledger_piasters": ledger,
                    "ledger": egp(ledger),
                    "opening_piasters": opening,
                    "opening": egp(opening),
                    "difference_piasters": difference,
                    "difference": egp(difference),
                    "expected_difference_piasters": 0,
                    "expected_difference": 0.0,
                    "residual_piasters": difference,
                    "residual": egp(difference),
                    "difference_reason": REASON_MATCHED if difference == 0 else REASON_UNEXPLAINED,
                }
            )
        matched = sum(1 for i in items if i["difference_piasters"] == 0)
        divergent = len(items) - matched
        card_totals = c.execute(
            """SELECT currency,COALESCE(SUM(balance_piasters),0) AS balance_piasters
               FROM card_details GROUP BY currency"""
        ).fetchall()
        card_balances = {row["currency"]: int(row["balance_piasters"]) for row in card_totals}
        card_reconciliation = []
        for currency, account_spec in (("EGP", SYS_CARDS), ("USD", SYS_CARDS_USD)):
            account_id = system_account(c, *account_spec, currency=currency)
            ledger_balance = _balance(c, account_id)
            card_balance = card_balances.get(currency, 0)
            card_reconciliation.append(
                {
                    "currency": currency,
                    "card_balances_minor": card_balance,
                    "float_ledger_minor": ledger_balance,
                    "difference_minor": card_balance - ledger_balance,
                    "matched": card_balance == ledger_balance,
                }
            )
        cards_balanced = all(item["matched"] for item in card_reconciliation)
        return {
            "items": items,
            "matched_count": matched,
            "divergent_count": divergent,
            "unexplained_count": divergent,
            "legacy_ledger_watermark": watermark,
            "card_reconciliation": card_reconciliation,
            "cards_balanced": cards_balanced,
            "note": (
                "المرحلة الثانية: كل الحركات (شحن، دفع، استرداد، تحويل، التقاط، عكس) تُرحَّل إلى الدفتر "
                "وتُحدِّث المحفظة في المعاملة نفسها؛ لذلك الفرق المتوقع صفر دائماً. أي فرق غير صفري "
                "(difference_reason = unexplained_wallet_movement) يعني تلاعباً مباشراً أو تلفاً ويجب التحقيق فيه."
            ),
        }


def audit_trail(user_id, limit=100):
    limit = max(1, min(int(limit), 500))
    with _tx() as c:
        rows = c.execute(
            "SELECT * FROM bank_audit WHERE actor_user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d["details"]) if d["details"] else None
            out.append(d)
        return out


def find_users(user_id, query="", limit=10):
    """Search users by username for transfer recipients (id + username only)."""
    limit = max(1, min(int(limit), 50))
    query = (query or "").strip()
    with _tx() as c:
        if query:
            rows = c.execute(
                "SELECT id, username FROM users WHERE username LIKE ? AND id<>? ORDER BY id LIMIT ?",
                ("%" + query + "%", user_id, limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id, username FROM users WHERE id<>? ORDER BY id LIMIT ?", (user_id, limit)
            ).fetchall()
        return [{"id": r["id"], "username": r["username"]} for r in rows]


def risk_alerts(user_id, limit=100):
    limit = max(1, min(int(limit), 500))
    with _tx() as c:
        rows = c.execute(
            "SELECT * FROM bank_risk_alerts WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d["details"]) if d["details"] else None
            out.append(d)
        return out
