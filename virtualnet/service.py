import datetime, hashlib, hmac, json, secrets, sqlite3, time
from itertools import islice
from .db import connect, session
from .config import TAX_RATE, SHIPPING_FEE, PRODUCT_ID, DATA
from . import banking
from .security import hash_secret, verify_secret, hash_secret_fast

def money(piasters):
    return round(int(piasters)/100, 2)

def create_user(username, password):
    username = (username or "").strip()
    if len(username) < 3 or len(password or "") < 6:
        raise ValueError("اسم المستخدم 3 أحرف على الأقل وكلمة المرور 6 أحرف على الأقل.")
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), b"VirtualNet-v1-local", 180000).hex()
    with session() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise ValueError("اسم المستخدم مستخدم مسبقاً.")
        cur = c.execute("INSERT INTO users(username,password_hash) VALUES(?,?)", (username,digest))
        uid = cur.lastrowid
        c.execute("INSERT INTO wallets(user_id,balance_piasters) VALUES(?,0)", (uid,))
        # V0.2: every new V0.1 user also gets an internal bank account (zero balance).
        banking.account_for_user(c, uid, f"Wallet account — {username}")
        return uid

def login(username, password):
    digest = hashlib.pbkdf2_hmac("sha256", (password or "").encode(), b"VirtualNet-v1-local", 180000).hex()
    with session() as c:
        row = c.execute("SELECT id FROM users WHERE username=? AND password_hash=?", (username,digest)).fetchone()
        return row["id"] if row else None

def create_operator_bootstrap_token():
    """Create a one-time console token while no operator account exists."""
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM operators LIMIT 1").fetchone():
            return None
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        c.execute(
            "INSERT INTO app_settings(key,value) VALUES('operator_setup_token_hash',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (digest,),
        )
        return token

def setup_operator(token, username, password):
    username = str(username or "").strip()
    password = str(password or "")
    if len(username) < 3 or len(username) > 40:
        raise ValueError("اسم المشغّل يجب أن يكون بين 3 و40 حرفاً.")
    if len(password) < 12:
        raise ValueError("كلمة مرور المشغّل يجب ألا تقل عن 12 حرفاً.")
    supplied = hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()
    password_hash = hash_secret(password, rounds=310_000)
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        expected = c.execute(
            "SELECT value FROM app_settings WHERE key='operator_setup_token_hash'"
        ).fetchone()
        if not expected or not hmac.compare_digest(supplied, expected["value"]):
            raise ValueError("رمز الإعداد غير صالح أو استُخدم مسبقاً.")
        if c.execute("SELECT 1 FROM operators LIMIT 1").fetchone():
            raise ValueError("تم إعداد حساب المشغّل مسبقاً.")
        cur = c.execute(
            "INSERT INTO operators(username,password_hash) VALUES(?,?)",
            (username, password_hash),
        )
        c.execute("DELETE FROM app_settings WHERE key='operator_setup_token_hash'")
        return cur.lastrowid

def login_operator(username, password):
    with session() as c:
        row = c.execute(
            "SELECT id,password_hash FROM operators WHERE username=?",
            (str(username or "").strip(),),
        ).fetchone()
    if not row:
        return None
    return row["id"] if verify_secret(password, row["password_hash"]) else None

def _luhn_check_digit(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9: d -= 9
        total += d
    return str((10 - total % 10) % 10)

def _generate_pan(brand):
    """16-digit test PAN: Visa starts 4, Mastercard starts 5, valid Luhn."""
    prefix = "4" if brand == "VISA" else "5"
    body = prefix + "".join(str(secrets.randbelow(10)) for _ in range(14))
    return body + _luhn_check_digit(body)

def _generate_expiry():
    """MM/YY roughly 3 years ahead."""
    import datetime
    now = datetime.datetime.utcnow()
    month = (now.month + secrets.randbelow(12)) % 12 + 1
    year = (now.year + 3 + secrets.randbelow(2)) % 100
    return "%02d/%02d" % (month, year)

def issue_card(user_id, brand="VISA"):
    brand = brand.upper()
    if brand not in ("VISA","MASTERCARD"):
        raise ValueError("نوع البطاقة غير مدعوم.")
    token = "VNET-" + secrets.token_hex(6).upper()
    recovery_token = secrets.token_urlsafe(32)
    pan = _generate_pan(brand)
    cvv = "%03d" % secrets.randbelow(1000)
    expiry = _generate_expiry()
    with session() as c:
        cur = c.execute(
            "INSERT INTO cards(user_id,brand,public_token,recovery_token_hash) VALUES(?,?,?,?)",
            (user_id, brand, token, hashlib.sha256(recovery_token.encode("utf-8")).hexdigest()),
        )
        cid = cur.lastrowid
        cvv_hash = hash_secret(cvv)
        c.execute(
            "INSERT INTO card_details(card_id,pan,cvv,cvv_hash,expiry) VALUES(?,?,?, ?,?)",
            (cid, pan, "", cvv_hash, expiry),
        )
        return {"id":cid,"brand":brand,"token":token,"status":"ACTIVE",
                "pan":pan,"cvv":cvv,"expiry":expiry,"recovery_token":recovery_token}

def _card_details_map(c, user_id):
    try:
        rows = c.execute("""SELECT cd.card_id, cd.pan, cd.cvv_hash, cd.expiry, cd.balance_piasters, cd.currency
                            FROM card_details cd JOIN cards k ON k.id = cd.card_id WHERE k.user_id=?""", (user_id,)).fetchall()
        return {r["card_id"]: dict(r) for r in rows}
    except sqlite3.OperationalError:
        return {}

def wallet(user_id):
    with session() as c:
        row = c.execute("SELECT balance_piasters FROM wallets WHERE user_id=?", (user_id,)).fetchone()
        if not row: raise ValueError("الحساب غير موجود.")
        return money(row["balance_piasters"])

def topup(user_id, amount):
    p = int(round(float(amount)*100))
    if p <= 0 or p > 100000000: raise ValueError("مبلغ الشحن غير صالح.")
    ref = "TOP-" + secrets.token_hex(5).upper()
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        # V0.2: ledger posting + wallet mirror + daily limit check, same transaction.
        banking.record_topup(c, user_id, ref, p)
        c.execute("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)",
                  (user_id,"TOPUP",p,ref,"شحن افتراضي للمحفظة"))
    return {"reference":ref,"balance":wallet(user_id)}

def get_cards(user_id):
    with session() as c:
        rows = c.execute("SELECT id,brand,public_token,status,created_at FROM cards WHERE user_id=? ORDER BY id DESC",(user_id,)).fetchall()
        details = _card_details_map(c, user_id)
        out = []
        for r in rows:
            d = dict(r)
            det = details.get(d["id"])
            if not det:
                # Legacy card issued before card_details existed: generate full details now.
                pan = _generate_pan(d["brand"]); cvv = "%03d" % secrets.randbelow(1000); expiry = _generate_expiry()
                try:
                    c.execute("INSERT INTO card_details(card_id,pan,cvv,cvv_hash,expiry,balance_piasters) VALUES(?,?,?,?,?,0)",
                              (d["id"], pan, "", hash_secret(cvv), expiry))
                    det = {"pan": pan, "expiry": expiry, "balance_piasters": 0}
                except sqlite3.OperationalError:
                    det = None
            if det:
                d["last4"] = det["pan"][-4:]
                d["pan"] = "•••• •••• •••• " + d["last4"]
                d["expiry"] = det["expiry"]
                d["balance"] = money(det.get("balance_piasters", 0))
                d["balance_piasters"] = det.get("balance_piasters", 0)
                d["currency"] = det.get("currency", "EGP")
            out.append(d)
        return out

def topup_card(user_id, card_id, amount):
    """Load a prepaid card from the customer's bank account (wallet)."""
    p = int(round(float(amount)*100))
    if p <= 0 or p > 100000000: raise ValueError("مبلغ الشحن غير صالح.")
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        card = c.execute("SELECT k.id, k.status FROM cards k WHERE k.id=? AND k.user_id=?", (card_id, user_id)).fetchone()
        if not card: raise ValueError("البطاقة غير موجودة.")
        if card["status"] != "ACTIVE": raise ValueError("البطاقة غير نشطة.")
        det = c.execute("SELECT balance_piasters,currency FROM card_details WHERE card_id=?", (card_id,)).fetchone()
        if not det: raise ValueError("البطاقة بدون بيانات — أعد إصدارها.")
        if det["currency"] != "EGP": raise ValueError("لا يمكن شحن بطاقة بعملة مختلفة عن حساب المحفظة (EGP).")
        bal, held, available = banking.available_for_user(c, user_id)
        if available < p:
            raise InsufficientFunds(f"رصيد الحساب غير كافٍ. المطلوب {money(p):.2f} والمتاح {money(available):.2f}")
        ref = "CTOP-" + secrets.token_hex(5).upper()
        banking.record_card_topup(c, user_id, card_id, ref, p)
        c.execute("UPDATE card_details SET balance_piasters=balance_piasters+? WHERE card_id=?", (p, card_id))
        c.execute("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)",
                  (user_id,"CARD_TOPUP",-p,ref,f"شحن البطاقة #{card_id}"))
        new_card = c.execute("SELECT balance_piasters FROM card_details WHERE card_id=?", (card_id,)).fetchone()["balance_piasters"]
        new_wallet = banking.account_balance(c, user_id)
        return {"reference": ref, "card_balance": money(new_card), "wallet_balance": money(new_wallet)}

# ---------------------------------------------------------------------------
# V0.5 — Public prepaid cards & guest checkout (no login required)
# ---------------------------------------------------------------------------

_CURRENCIES = ("EGP", "USD")

def _fmt_card_money(minor, currency):
    """Format a card balance: EGP piasters or USD cents -> display string."""
    if currency == "USD":
        return "$%.2f" % (int(minor) / 100.0)
    return "%.2f ج.م" % money(minor)

def _find_or_create_cardholder(c, full_name, phone, address, governorate, city):
    """Find a customer by phone or create one (with a shadow user, no login).

    V0.7: when the phone already exists but the desk is given a different
    name, the customer record is refreshed in place (most-recent-details-wins,
    like a real bank updating KYC) so a card never ends up carrying another
    person's name.
    """
    row = c.execute("SELECT * FROM customers WHERE phone=? ORDER BY id LIMIT 1", (phone,)).fetchone()
    if row:
        if full_name and full_name != row["full_name"]:
            c.execute("UPDATE customers SET full_name=?,address=?,governorate=?,city=? WHERE user_id=?",
                      (full_name, address or row["address"], governorate or row["governorate"],
                       city or row["city"], row["user_id"]))
        return row["user_id"]
    username = "CH-" + secrets.token_hex(5).upper()
    cur = c.execute("INSERT INTO users(username,password_hash) VALUES(?,?)",
                    (username, "!card-holder-no-login"))
    uid = cur.lastrowid
    c.execute("INSERT INTO wallets(user_id,balance_piasters) VALUES(?,0)", (uid,))
    c.execute("INSERT INTO customers(user_id,full_name,phone,address,governorate,city) VALUES(?,?,?,?,?,?)",
              (uid, full_name, phone, address, governorate, city))
    return uid

def issue_card_public(full_name, phone, address, governorate, city, balance, currency, brand):
    """Public card issuance: any visitor can open a card with a starting balance.

    Like a real prepaid-card desk: the customer gives name/address/phone and the
    initial balance (EGP or USD); the bank issues a Visa/Mastercard with PAN/CVV/expiry.
    """
    full_name = str(full_name or "").strip()
    phone = str(phone or "").strip()
    if len(full_name) < 3: raise ValueError("يرجى إدخال الاسم الكامل.")
    if len(phone) < 8: raise ValueError("يرجى إدخال رقم هاتف صحيح.")
    currency = str(currency or "EGP").upper()
    if currency not in _CURRENCIES: raise ValueError("العملة غير مدعومة (EGP أو USD).")
    brand = str(brand or "VISA").upper()
    if brand not in ("VISA", "MASTERCARD"): raise ValueError("نوع البطاقة غير مدعوم.")
    try:
        amount = float(balance)
    except (TypeError, ValueError):
        raise ValueError("مبلغ الرصيد غير صالح.")
    if amount <= 0 or amount > 10_000_000: raise ValueError("مبلغ الرصيد خارج الحدود المسموحة.")
    minor = int(round(amount * 100))
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        uid = _find_or_create_cardholder(c, full_name, phone,
                                         str(address or "").strip()[:300],
                                         str(governorate or "").strip()[:100],
                                         str(city or "").strip()[:100])
        token = "VNET-" + secrets.token_hex(6).upper()
        recovery_token = secrets.token_urlsafe(32)
        pan = _generate_pan(brand)
        cvv = "%03d" % secrets.randbelow(1000)
        expiry = _generate_expiry()
        cur = c.execute(
            "INSERT INTO cards(user_id,brand,public_token,recovery_token_hash) VALUES(?,?,?,?)",
            (uid, brand, token, hashlib.sha256(recovery_token.encode("utf-8")).hexdigest()),
        )
        cid = cur.lastrowid
        c.execute(
            "INSERT INTO card_details(card_id,pan,cvv,cvv_hash,expiry,balance_piasters,currency) VALUES(?,?,?,?,?,?,?)",
            (cid, pan, "", hash_secret(cvv), expiry, minor, currency),
        )
        banking.record_card_issuance(c, cid, minor, currency, "CARD-ISSUE-%d" % cid)
        c.execute("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)",
                  (uid, "CARD_ISSUE", 0, token, "إصدار بطاقة عامة برصيد %s" % _fmt_card_money(minor, currency)))
        return {"id": cid, "brand": brand, "token": token, "status": "ACTIVE",
                "pan": pan, "cvv": cvv, "expiry": expiry, "recovery_token": recovery_token,
                "balance": _fmt_card_money(minor, currency), "currency": currency,
                "customer": {"full_name": full_name, "phone": phone}}

def lookup_cards(recovery_token):
    """Recover one card using its high-entropy secret; CVV is never returned."""
    recovery_token = str(recovery_token or "").strip()
    if len(recovery_token) < 32: raise ValueError("رمز الاستعادة غير صالح.")
    token_hash = hashlib.sha256(recovery_token.encode("utf-8")).hexdigest()
    with session() as c:
        row = c.execute(
            """SELECT k.id,k.brand,k.status,k.created_at,cd.pan,cd.expiry,
                      cd.balance_piasters,cd.currency,cu.full_name
               FROM cards k JOIN card_details cd ON cd.card_id=k.id
               JOIN customers cu ON cu.user_id=k.user_id
               WHERE k.recovery_token_hash=?""",
            (token_hash,),
        ).fetchone()
        if not row: return {"cards": []}
        card = dict(row)
        card["last4"] = card["pan"][-4:]
        card["balance"] = _fmt_card_money(card.pop("balance_piasters"), card["currency"])
        return {"cards": [card]}

def public_card_topup(recovery_token, amount):
    """V0.7 — desk recharge for a recovered public card (cash-deposit model).

    The customer presents the recovery secret; the bank loads funds and posts
    the same balanced funding journal used at issuance
    (DEBIT SYS-CARD-FUNDING / CREDIT SYS-CARDS), so the float account still
    equals sum(card balances) and reconciliation stays exact.
    """
    recovery_token = str(recovery_token or "").strip()
    if len(recovery_token) < 32: raise ValueError("رمز الاستعادة غير صالح.")
    try:
        p = int(round(float(amount) * 100))
    except (TypeError, ValueError):
        raise ValueError("مبلغ الشحن غير صالح.")
    if p <= 0 or p > 10_000_000 * 100: raise ValueError("مبلغ الشحن خارج الحدود المسموحة.")
    token_hash = hashlib.sha256(recovery_token.encode("utf-8")).hexdigest()
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        card = c.execute(
            """SELECT k.id,k.status,k.user_id,cd.currency
               FROM cards k JOIN card_details cd ON cd.card_id=k.id
               WHERE k.recovery_token_hash=?""",
            (token_hash,),
        ).fetchone()
        if not card: raise ValueError("رمز الاستعادة غير صالح أو لا توجد بطاقة مرتبطة به.")
        if card["status"] != "ACTIVE": raise ValueError("البطاقة ملغاة — لا يمكن شحنها.")
        ref = "CTOP-P-%d-%s" % (card["id"], secrets.token_hex(5).upper())
        banking.record_card_issuance(c, card["id"], p, card["currency"], ref)
        c.execute("UPDATE card_details SET balance_piasters=balance_piasters+? WHERE card_id=?",
                  (p, card["id"]))
        c.execute("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)",
                  (card["user_id"], "CARD_TOPUP", 0, ref,
                   "شحن بطاقة عامة بمبلغ %s (إيداع مكتب)" % _fmt_card_money(p, card["currency"])))
        new_bal = int(c.execute("SELECT balance_piasters FROM card_details WHERE card_id=?",
                                (card["id"],)).fetchone()["balance_piasters"])
        return {"status": "ACTIVE", "card_id": card["id"], "reference": ref,
                "currency": card["currency"], "balance": _fmt_card_money(new_bal, card["currency"])}

def public_card_cancel(recovery_token):
    """V0.7 — close a recovered public card (lost/stolen desk flow).

    The card becomes CANCELLED: payments reject it (checkout checks status)
    and re-charge rejects it. The remaining balance is frozen on the card
    record, not paid out — the same as closing a prepaid card at a desk.
    """
    recovery_token = str(recovery_token or "").strip()
    if len(recovery_token) < 32: raise ValueError("رمز الاستعادة غير صالح.")
    token_hash = hashlib.sha256(recovery_token.encode("utf-8")).hexdigest()
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        card = c.execute(
            "SELECT k.id,k.status,k.user_id FROM cards k WHERE k.recovery_token_hash=?",
            (token_hash,),
        ).fetchone()
        if not card: raise ValueError("رمز الاستعادة غير صالح أو لا توجد بطاقة مرتبطة به.")
        cur = c.execute(
            "UPDATE cards SET status='CANCELLED' WHERE id=? AND status='ACTIVE'",
            (card["id"],),
        )
        if cur.rowcount != 1: raise ValueError("البطاقة ملغاة مسبقاً.")
        det = c.execute("SELECT balance_piasters,currency FROM card_details WHERE card_id=?",
                        (card["id"],)).fetchone()
        c.execute("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)",
                  (card["user_id"], "CARD_CANCEL", 0,
                   "CCANCEL-%d-%s" % (card["id"], secrets.token_hex(5).upper()),
                   "إلغاء البطاقة #%d — الرصيد المتبقي %s مجمّد" % (
                       card["id"], _fmt_card_money(det["balance_piasters"], det["currency"]))))
        return {"status": "CANCELLED", "card_id": card["id"],
                "frozen_balance": _fmt_card_money(det["balance_piasters"], det["currency"])}

def list_card_batches(limit=50):
    """V0.7 — card production batches for the operator console."""
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        limit = 50
    with session() as c:
        rows = c.execute(
            """SELECT id,requested,issued,balance_minor,currency,brand,note,
                      export_path,elapsed_seconds,created_at
               FROM card_batches ORDER BY id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["balance"] = _fmt_card_money(d["balance_minor"], d["currency"])
            d["funded_minor"] = d["balance_minor"] * d["issued"]
            out.append(d)
        return {"batches": out}

def _resolve_card_public(c, pan, cvv, expiry):
    """Resolve any active card by PAN+CVV+expiry (guest checkout, all customers)."""
    digits = "".join(ch for ch in str(pan or "") if ch.isdigit())
    if len(digits) != 16: raise ValueError("رقم البطاقة يجب أن يكون 16 رقماً.")
    row = c.execute("""SELECT k.* FROM cards k JOIN card_details cd ON cd.card_id=k.id WHERE cd.pan=?""",
                    (digits,)).fetchone()
    if not row: raise ValueError("البطاقة غير معروفة — تأكد من الرقم أو أصدر بطاقة من البنك.")
    det = c.execute("SELECT * FROM card_details WHERE card_id=?", (row["id"],)).fetchone()
    if not det["cvv_hash"] or not verify_secret(str(cvv or "").strip(), det["cvv_hash"]):
        raise ValueError("رمز CVV غير صحيح.")
    if str(expiry or "").strip() != det["expiry"]: raise ValueError("تاريخ الانتهاء غير صحيح.")
    return row, det

def checkout_pay(items, shipping, pan, cvv, expiry, idempotency_key):
    """Guest checkout: create order + pay with a prepaid card in one transaction.

    No login required. The card's own balance (EGP or USD) is debited; the order
    is attributed to the cardholder's account.
    """
    if not idempotency_key or len(str(idempotency_key)) > 100: raise ValueError("مفتاح العملية غير صالح.")
    idempotency_key = str(idempotency_key)
    lines = _normalize_items(items)
    ship = _normalize_shipping(shipping)
    if not ship: raise ValueError("يرجى إكمال بيانات الشحن.")
    subtotal = sum(p["price_piasters"] * q for p, q in lines)
    order_currency = lines[0][0].get("currency", "EGP")
    if any(p.get("currency", "EGP") != order_currency for p, _ in lines):
        raise ValueError("لا يمكن جمع منتجات بعملات مختلفة في طلب واحد.")
    total_qty = sum(q for _, q in lines)
    first_pid = lines[0][0]["id"]
    tax = int(round(subtotal * TAX_RATE))
    ship_fee = SHIPPING_FEE * 100
    total = subtotal + tax + ship_fee
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        existing = c.execute("SELECT * FROM payments WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if existing:
            o = c.execute("SELECT * FROM orders WHERE id=?", (existing["order_id"],)).fetchone()
            return {"status": existing["status"], "order_id": existing["order_id"], "duplicate": True,
                    "total": money(o["total_piasters"]), "reference": o["payment_ref"]}
        card, det = _resolve_card_public(c, pan, cvv, expiry)
        if card["status"] != "ACTIVE": raise ValueError("البطاقة غير نشطة.")
        currency = det["currency"] if "currency" in det.keys() else "EGP"
        if currency != order_currency:
            raise CurrencyMismatch("اختلاف العملة — المتجر يقبل حالياً بطاقات EGP فقط.")
        if order_currency != "EGP":
            raise CurrencyMismatch("عملة المنتجات غير مدعومة حالياً.")
        required = total
        bal = int(det["balance_piasters"])
        if bal < required:
            raise InsufficientFunds(
                "عملية غير مكتملة — رصيد البطاقة غير كافٍ. المطلوب %s ورصيد البطاقة %s."
                % (_fmt_card_money(required, currency), _fmt_card_money(bal, currency)))
        uid = card["user_id"]
        tracking_token = secrets.token_urlsafe(32)
        cur = c.execute("""INSERT INTO orders(user_id,product_id,quantity,subtotal_piasters,tax_piasters,
                          shipping_piasters,total_piasters,status,currency,tracking_token_hash)
                          VALUES(?,?,?,?,?,?,?,'PENDING',?,?)""",
                        (uid, first_pid, total_qty, subtotal, tax, ship_fee, total, order_currency,
                         hashlib.sha256(tracking_token.encode("utf-8")).hexdigest()))
        oid = cur.lastrowid
        c.execute(
            "INSERT INTO order_events(order_id,status,actor_type,event_type) VALUES(?,'PENDING','SYSTEM','ORDER_CREATED')",
            (oid,),
        )
        for p, q in lines:
            c.execute("""INSERT INTO order_items(order_id,product_id,quantity,unit_price_piasters,line_total_piasters)
                         VALUES(?,?,?,?,?)""",
                      (oid, p["id"], q, p["price_piasters"], p["price_piasters"] * q))
        c.execute("""INSERT INTO order_shipping(order_id,full_name,phone,governorate,city,address,notes)
                     VALUES(?,?,?,?,?,?,?)""",
                  (oid, ship["full_name"], ship["phone"], ship["governorate"], ship["city"], ship["address"], ship["notes"]))
        ref = "PAY-" + secrets.token_hex(5).upper()
        cur = c.execute("""INSERT INTO payments(order_id,user_id,card_id,amount_piasters,status,idempotency_key,rail,currency)
                           VALUES(?,?,?,?, 'APPROVED',?,'CARD',?)""",
                        (oid, uid, card["id"], total, idempotency_key, order_currency))
        pid = cur.lastrowid
        c.execute("UPDATE card_details SET balance_piasters=balance_piasters-? WHERE card_id=?",
                  (required, card["id"]))
        banking.record_card_payment(c, card["id"], pid, oid, total, subtotal, tax, ship_fee,
                                    "PAYMENT-" + idempotency_key)
        c.execute("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)",
                  (uid, "PURCHASE", -total, ref, "شراء الطلب #%d (بطاقة عامة)" % oid))
        c.execute("UPDATE orders SET status='PAID',payment_ref=? WHERE id=?", (ref, oid))
        c.execute(
            "INSERT INTO order_events(order_id,status,actor_type,event_type,metadata) VALUES(?,'PAID','SYSTEM','PAYMENT_CAPTURED',?)",
            (oid, json.dumps({"payment_id": int(pid)}, separators=(",", ":"))),
        )
        for p, q in lines:
            c.execute("UPDATE products SET stock=MAX(0,stock-?) WHERE id=?", (q, p["id"]))
        new_bal = int(c.execute("SELECT balance_piasters FROM card_details WHERE card_id=?", (card["id"],)).fetchone()["balance_piasters"])
        return {"status": "APPROVED", "order_id": oid, "tracking_token": tracking_token,
                "duplicate": False, "total": money(total),
                "reference": ref, "currency": currency,
                "card_balance_after": _fmt_card_money(new_bal, currency)}

class CurrencyMismatch(ValueError):
    pass

def public_order(tracking_token):
    """Read a minimal order summary using its secret tracking token."""
    token_hash = hashlib.sha256(str(tracking_token or "").encode("utf-8")).hexdigest()
    with session() as c:
        row = c.execute(
            "SELECT id,status,total_piasters,currency FROM orders WHERE tracking_token_hash=?",
            (token_hash,),
        ).fetchone()
        if not row: raise ValueError("رمز التتبع غير صالح.")
        items = c.execute(
            """SELECT p.name, oi.quantity FROM order_items oi
               JOIN products p ON p.id=oi.product_id WHERE oi.order_id=? ORDER BY oi.id""",
            (row["id"],),
        ).fetchall()
        events = c.execute(
            """SELECT status,created_at,actor_type,event_type
               FROM order_events WHERE order_id=? ORDER BY created_at,id""",
            (row["id"],),
        ).fetchall()
        return {
            "id": row["id"], "status": row["status"],
            "total": money(row["total_piasters"]), "currency": row["currency"],
            "items": [dict(item) for item in items],
            "events": [dict(event) for event in events],
            "migration_snapshot": any(event["event_type"] == "MIGRATION_SNAPSHOT" for event in events),
        }

_ORDER_FLOW = {"PENDING": 0, "PAID": 1, "SHIPPED": 2, "DELIVERED": 3, "REFUNDED": 4}

def set_order_status(order_id, status, operator_id):
    """Advance a paid order through the shipping flow as an authorized operator."""
    status = str(status or "").upper()
    if status not in ("SHIPPED", "DELIVERED"):
        raise ValueError("الحالة غير مدعومة (SHIPPED أو DELIVERED).")
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM operators WHERE id=?", (operator_id,)).fetchone():
            raise ValueError("يلزم حساب مشغّل مخوّل لتحديث حالة الطلب.")
        o = c.execute("SELECT * FROM orders WHERE id=?", (int(order_id),)).fetchone()
        if not o: raise ValueError("الطلب غير موجود.")
        cur = o["status"]
        if _ORDER_FLOW.get(status, 0) <= _ORDER_FLOW.get(cur, 0):
            raise ValueError("لا يمكن الرجوع بحالة الطلب (الحالية: %s)." % cur)
        if cur not in ("PAID", "SHIPPED"):
            raise ValueError("لا يمكن شحن طلب بحالة %s." % cur)
        c.execute("UPDATE orders SET status=? WHERE id=?", (status, int(order_id)))
        c.execute(
            """INSERT INTO order_events(order_id,status,actor_type,actor_id,event_type,metadata)
               VALUES(?,?,'OPERATOR',?,'STATUS_CHANGED',?)""",
            (int(order_id), status, int(operator_id),
             json.dumps({"from_status": cur}, separators=(",", ":"))),
        )
        return {"order_id": int(order_id), "status": status}

def admin_orders(limit=50):
    """Return minimal order and shipping details for the operator panel."""
    with session() as c:
        rows = c.execute(
            """SELECT id,product_id,quantity,total_piasters,status,currency,created_at
               FROM orders ORDER BY id DESC LIMIT ?""",
            (max(1, min(int(limit), 200)),),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["total"] = money(d["total_piasters"])
            s = c.execute("SELECT full_name,phone,city FROM order_shipping WHERE order_id=?", (d["id"],)).fetchone()
            d["customer"] = dict(s) if s else None
            events = c.execute(
                """SELECT status,created_at,actor_type,actor_id,event_type
                   FROM order_events WHERE order_id=? ORDER BY created_at,id""",
                (d["id"],),
            ).fetchall()
            d["events"] = [dict(event) for event in events]
            d["migration_snapshot"] = any(event["event_type"] == "MIGRATION_SNAPSHOT" for event in events)
            out.append(d)
        return out

def get_ledger(user_id):
    with session() as c:
        rows = c.execute("SELECT kind,amount_piasters,reference,note,created_at FROM ledger WHERE user_id=? ORDER BY id DESC",(user_id,)).fetchall()
        return [{**dict(r),"amount":money(r["amount_piasters"])} for r in rows]

def product():
    with session() as c:
        r=c.execute("SELECT * FROM products WHERE id=?",(PRODUCT_ID,)).fetchone()
        return dict(r)

def _with_meta(c, row):
    d = dict(row)
    m = c.execute("SELECT category,icon,accent,specs FROM product_meta WHERE product_id=?", (d["id"],)).fetchone()
    d["category"] = m["category"] if m else "general"
    d["icon"] = m["icon"] if m else "▣"
    d["accent"] = m["accent"] if m else "#7c5cff"
    d["price"] = money(d["price_piasters"])
    try:
        d["specs"] = json.loads(m["specs"]) if m and m["specs"] else {}
    except (json.JSONDecodeError, TypeError):
        d["specs"] = {}
    return d

def products():
    """Full demo catalog with display metadata (V0.3)."""
    with session() as c:
        rows = c.execute("SELECT * FROM products ORDER BY id").fetchall()
        return [_with_meta(c, r) for r in rows]

def product_by_id(product_id):
    with session() as c:
        r = c.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
        if not r: raise ValueError("المنتج غير موجود.")
        return _with_meta(c, r)

def _normalize_items(items):
    """Validate a cart: [{product_id, quantity}] -> [(product_row, qty), ...]."""
    if not isinstance(items, list) or not items:
        raise ValueError("السلة فارغة.")
    if len(items) > 50: raise ValueError("عدد الأصناف كبير جداً.")
    merged = {}
    for it in items:
        pid = it.get("product_id") if isinstance(it, dict) else None
        qty = int(it.get("quantity", 1)) if isinstance(it, dict) else 0
        if not pid or qty < 1 or qty > 10:
            raise ValueError("صنف غير صالح في السلة.")
        merged[pid] = merged.get(pid, 0) + qty
        if merged[pid] > 10: raise ValueError("الكمية لكل صنف يجب ألا تتجاوز 10.")
    with session() as c:
        out = []
        for pid, qty in merged.items():
            r = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
            if not r: raise ValueError("منتج غير موجود: %s" % pid)
            if r["stock"] < qty: raise ValueError("الكمية المطلوبة من %s غير متوفرة." % r["name"])
            out.append((dict(r), qty))
    return out

def _normalize_shipping(shipping):
    if shipping is None: return None
    if not isinstance(shipping, dict): raise ValueError("بيانات الشحن غير صالحة.")
    fields = {}
    for k in ("full_name","phone","governorate","city","address"):
        v = str(shipping.get(k) or "").strip()
        if not v: raise ValueError("يرجى إكمال بيانات الشحن.")
        fields[k] = v[:200]
    fields["notes"] = str(shipping.get("notes") or "").strip()[:500]
    return fields

def create_order(user_id, quantity=1, items=None, shipping=None):
    if items is not None:
        lines = _normalize_items(items)
        order_currency = lines[0][0].get("currency", "EGP")
        if any(p.get("currency", "EGP") != order_currency for p, _ in lines):
            raise ValueError("لا يمكن جمع منتجات بعملات مختلفة في طلب واحد.")
        subtotal = sum(p["price_piasters"]*q for p, q in lines)
        total_qty = sum(q for _, q in lines)
        first_pid = lines[0][0]["id"]
    else:
        quantity=int(quantity)
        if quantity < 1 or quantity > 10: raise ValueError("الكمية يجب أن تكون بين 1 و10.")
        p=product()
        if p["stock"] < quantity: raise ValueError("الكمية المطلوبة غير متوفرة.")
        lines = [(p, quantity)]
        order_currency = p.get("currency", "EGP")
        subtotal=p["price_piasters"]*quantity
        total_qty = quantity
        first_pid = PRODUCT_ID
    tax=int(round(subtotal*TAX_RATE))
    ship_fee=SHIPPING_FEE*100
    total=subtotal+tax+ship_fee
    tracking_token = secrets.token_urlsafe(32)
    with session() as c:
        cur=c.execute("""INSERT INTO orders(user_id,product_id,quantity,subtotal_piasters,tax_piasters,
          shipping_piasters,total_piasters,status,currency,tracking_token_hash)
          VALUES(?,?,?,?,?,?,?,'PENDING',?,?)""",
          (user_id,first_pid,total_qty,subtotal,tax,ship_fee,total,order_currency,
           hashlib.sha256(tracking_token.encode("utf-8")).hexdigest()))
        oid=cur.lastrowid
        c.execute(
            "INSERT INTO order_events(order_id,status,actor_type,event_type) VALUES(?,'PENDING','SYSTEM','ORDER_CREATED')",
            (oid,),
        )
        for p, q in lines:
            c.execute("""INSERT INTO order_items(order_id,product_id,quantity,unit_price_piasters,line_total_piasters)
                         VALUES(?,?,?,?,?)""",
                      (oid, p["id"], q, p["price_piasters"], p["price_piasters"]*q))
        ship = _normalize_shipping(shipping)
        if ship:
            c.execute("""INSERT INTO order_shipping(order_id,full_name,phone,governorate,city,address,notes)
                         VALUES(?,?,?,?,?,?,?)""",
                      (oid, ship["full_name"], ship["phone"], ship["governorate"], ship["city"], ship["address"], ship["notes"]))
    result = order(oid,user_id)
    result["tracking_token"] = tracking_token
    return result

def order(order_id,user_id=None):
    with session() as c:
        sql="SELECT * FROM orders WHERE id=?"
        args=[order_id]
        if user_id is not None: sql += " AND user_id=?"; args.append(user_id)
        r=c.execute(sql,args).fetchone()
        if not r: raise ValueError("الطلب غير موجود.")
        d=dict(r)
        d.pop("tracking_token_hash", None)
        for k in ("subtotal","tax","shipping","total"):
            d[k]=money(d[k+"_piasters"])
        try:
            items = c.execute(
                """SELECT oi.product_id, oi.quantity, oi.unit_price_piasters, oi.line_total_piasters,
                          p.name, p.description
                   FROM order_items oi JOIN products p ON p.id = oi.product_id
                   WHERE oi.order_id=? ORDER BY oi.id""", (order_id,)).fetchall()
            d["items"] = [{
                "product_id": i["product_id"], "name": i["name"], "description": i["description"],
                "quantity": i["quantity"], "unit_price": money(i["unit_price_piasters"]),
                "line_total": money(i["line_total_piasters"]),
            } for i in items]
        except sqlite3.OperationalError:
            d["items"] = []
        if not d["items"]:
            p = c.execute("SELECT name, description FROM products WHERE id=?", (d["product_id"],)).fetchone()
            d["items"] = [{
                "product_id": d["product_id"], "name": p["name"] if p else d["product_id"],
                "description": p["description"] if p else "",
                "quantity": d["quantity"], "unit_price": money(d["subtotal_piasters"]/max(1,d["quantity"])),
                "line_total": money(d["subtotal_piasters"]),
            }]
        try:
            s = c.execute("SELECT * FROM order_shipping WHERE order_id=?", (order_id,)).fetchone()
            d["shipping_address"] = dict(s) if s else None
        except sqlite3.OperationalError:
            d["shipping_address"] = None
        return d

def _resolve_card(c, user_id, card_token, pan=None, cvv=None, expiry=None):
    """Resolve the paying card: by PAN+CVV+expiry (real checkout) or legacy token."""
    if pan:
        digits = "".join(ch for ch in str(pan) if ch.isdigit())
        if len(digits) != 16: raise ValueError("رقم البطاقة يجب أن يكون 16 رقماً.")
        row = c.execute("""SELECT k.* FROM cards k JOIN card_details cd ON cd.card_id=k.id
                           WHERE cd.pan=? AND k.user_id=?""", (digits, user_id)).fetchone()
        if not row: raise ValueError("البطاقة غير معروفة.")
        det = c.execute("SELECT * FROM card_details WHERE card_id=?", (row["id"],)).fetchone()
        if not det["cvv_hash"] or not verify_secret(str(cvv or "").strip(), det["cvv_hash"]):
            raise ValueError("رمز CVV غير صحيح.")
        if str(expiry or "").strip() != det["expiry"]: raise ValueError("تاريخ الانتهاء غير صحيح.")
        return row
    return c.execute("SELECT * FROM cards WHERE public_token=? AND user_id=?",(card_token,user_id)).fetchone()

def pay_order(user_id, order_id, card_token, idempotency_key, pan=None, cvv=None, expiry=None):
    if not idempotency_key or len(idempotency_key)>100: raise ValueError("مفتاح العملية غير صالح.")
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        existing=c.execute("SELECT * FROM payments WHERE idempotency_key=?",(idempotency_key,)).fetchone()
        if existing:
            return {"status":existing["status"],"payment_id":existing["id"],"duplicate":True}
        o=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(order_id,user_id)).fetchone()
        if not o: raise ValueError("الطلب غير موجود.")
        if o["status"] != "PENDING": raise ValueError("الطلب ليس في حالة انتظار الدفع.")
        card=_resolve_card(c, user_id, card_token, pan, cvv, expiry)
        if not card: raise ValueError("البطاقة الاختبارية غير معروفة.")
        if card["status"] != "ACTIVE": raise ValueError("البطاقة غير نشطة.")
        rail = "CARD" if pan else "ACCOUNT"
        if rail == "ACCOUNT" and o["currency"] != "EGP":
            raise CurrencyMismatch("حساب المحفظة يعمل بعملة EGP فقط.")
        if rail == "CARD":
            det = c.execute("SELECT balance_piasters,currency FROM card_details WHERE card_id=?", (card["id"],)).fetchone()
            if (det["currency"] if det else "EGP") != o["currency"]:
                raise CurrencyMismatch("اختلاف العملة بين البطاقة والطلب.")
            card_bal = det["balance_piasters"] if det else 0
            if card_bal < o["total_piasters"]:
                raise InsufficientFunds(f"رصيد البطاقة غير كافٍ. المطلوب {money(o['total_piasters']):.2f} ورصيد البطاقة {money(card_bal):.2f}")
        else:
            bal, held, available = banking.available_for_user(c, user_id)
            if available < o["total_piasters"]:
                # Failed attempts are deliberately not entered as money movements; the
                # transaction rolls back, so the order stays PENDING and can be retried.
                raise InsufficientFunds(f"الرصيد غير كافٍ. المطلوب {money(o['total_piasters']):.2f} والمتاح {money(available):.2f}")
        ref="PAY-"+secrets.token_hex(5).upper()
        cur=c.execute("""INSERT INTO payments(order_id,user_id,card_id,amount_piasters,status,idempotency_key,rail,currency)
                         VALUES(?,?,?,?, 'APPROVED',?,?,?)""",
                      (order_id,user_id,card["id"],o["total_piasters"],idempotency_key,rail,o["currency"]))
        pid=cur.lastrowid
        if rail == "CARD":
            # Prepaid card rail: debit the card balance, post against SYS-CARDS float.
            c.execute("UPDATE card_details SET balance_piasters=balance_piasters-? WHERE card_id=?",
                      (o["total_piasters"], card["id"]))
            banking.record_card_payment(c, card["id"], pid, order_id, o["total_piasters"],
                                        o["subtotal_piasters"], o["tax_piasters"], o["shipping_piasters"],
                                        "PAYMENT-"+idempotency_key)
            new_balance = money(c.execute("SELECT balance_piasters FROM card_details WHERE card_id=?", (card["id"],)).fetchone()["balance_piasters"])
        else:
            # V0.2: authorize+capture hold, post PAYMENT journal (customer -> merchant/tax/shipping)
            # and mirror the wallet debit, all inside this transaction.
            banking.record_payment(c, user_id, pid, order_id, o["total_piasters"], o["subtotal_piasters"],
                                   o["tax_piasters"], o["shipping_piasters"], "PAYMENT-"+idempotency_key)
            new_balance = money(bal-o["total_piasters"])
        c.execute("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)",
                  (user_id,"PURCHASE",-o["total_piasters"],ref,f"شراء الطلب #{order_id}"))
        c.execute("UPDATE orders SET status='PAID',payment_ref=? WHERE id=?",(ref,order_id))
        c.execute(
            "INSERT INTO order_events(order_id,status,actor_type,event_type,metadata) VALUES(?,'PAID','SYSTEM','PAYMENT_CAPTURED',?)",
            (int(order_id), json.dumps({"payment_id": int(pid)}, separators=(",", ":"))),
        )
        for it in c.execute("SELECT product_id,quantity FROM order_items WHERE order_id=?", (order_id,)).fetchall():
            c.execute("UPDATE products SET stock=MAX(0,stock-?) WHERE id=?", (it["quantity"], it["product_id"]))
        return {"status":"APPROVED","payment_id":pid,"reference":ref,"duplicate":False,
                "balance":new_balance}

class InsufficientFunds(ValueError): pass

def refund(user_id, order_id):
    with session() as c:
        c.execute("BEGIN IMMEDIATE")
        p=c.execute("SELECT * FROM payments WHERE order_id=? AND user_id=? AND status='APPROVED'",(order_id,user_id)).fetchone()
        if not p: raise ValueError("لا توجد عملية ناجحة قابلة للاسترداد.")
        if c.execute("SELECT 1 FROM refunds WHERE payment_id=?",(p["id"],)).fetchone():
            raise ValueError("تم استرداد هذه العملية مسبقاً.")
        ref="REF-"+secrets.token_hex(5).upper()
        c.execute("INSERT INTO refunds(payment_id,user_id,amount_piasters) VALUES(?,?,?)",(p["id"],user_id,p["amount_piasters"]))
        c.execute("UPDATE payments SET status='REFUNDED' WHERE id=?",(p["id"],))
        c.execute("UPDATE orders SET status='REFUNDED' WHERE id=?",(order_id,))
        c.execute(
            """INSERT INTO order_events(order_id,status,actor_type,event_type,metadata)
               VALUES(?,'REFUNDED','SYSTEM','REFUND_COMPLETED',?)""",
            (int(order_id), json.dumps({"payment_id": int(p["id"])}, separators=(",", ":"))),
        )
        c.execute("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)",
                  (user_id,"REFUND",p["amount_piasters"],ref,f"استرداد الطلب #{order_id}"))
        for it in c.execute("SELECT product_id,quantity FROM order_items WHERE order_id=?", (order_id,)).fetchall():
            c.execute("UPDATE products SET stock=stock+? WHERE id=?", (it["quantity"], it["product_id"]))
        rail = p["rail"] if "rail" in p.keys() else "ACCOUNT"
        if rail == "CARD":
            # Prepaid card rail: credit the card balance, reverse the float journal.
            c.execute("UPDATE card_details SET balance_piasters=balance_piasters+? WHERE card_id=?",
                      (p["amount_piasters"], p["card_id"]))
            banking.record_card_refund(c, user_id, p, order_id, ref, p["card_id"])
            new_balance = money(c.execute("SELECT balance_piasters FROM card_details WHERE card_id=?", (p["card_id"],)).fetchone()["balance_piasters"])
        else:
            # V0.2: contra posting (reverses the PAYMENT journal when it exists, else merchant -> customer)
            # and wallet mirror credit, in the same transaction.
            banking.record_refund(c, user_id, p, order_id, ref)
            new_balance = money(banking.account_balance(c, user_id))
        result = {"status":"REFUNDED","amount":money(p["amount_piasters"]),"balance":new_balance}
    return result

def transactions(user_id):
    with session() as c:
        rows=c.execute("""SELECT p.id,p.order_id,p.amount_piasters,p.status,p.created_at
                          FROM payments p WHERE p.user_id=? ORDER BY p.id DESC""",(user_id,)).fetchall()
        return [{**dict(r),"amount":money(r["amount_piasters"])} for r in rows]

def orders(user_id):
    with session() as c:
        rows=c.execute("SELECT id,status,total_piasters,created_at FROM orders WHERE user_id=? ORDER BY id DESC",(user_id,)).fetchall()
        return [{**dict(r),"total":money(r["total_piasters"])} for r in rows]

# ---------------------------------------------------------------------------
# V0.6 — million-scale bulk issuance (independent prepaid cards, batch engine)
# ---------------------------------------------------------------------------

BULK_CHUNK = 2000        # cards per transaction: amortises commit/fsync cost
BULK_MAX = 10_000_000    # hard ceiling per batch
BULK_SAMPLE = 3          # cards returned inline in the API response

def _bulk_generate_pan(brand):
    """One CSPRNG draw per PAN (47 bits -> 14 digits) + Luhn check digit:
    prefix(1) + 14 random digits + check = a valid 16-digit PAN, same shape as
    the original generator but with a single secrets call instead of 14."""
    prefix = "4" if brand == "VISA" else "5"
    rand = int.from_bytes(secrets.token_bytes(6), "big") % 10**14
    body = prefix + "%014d" % rand
    pan = body + _luhn_check_digit(body)
    if len(pan) != 16:
        raise ValueError("توليد رقم بطاقة غير صالح.")
    return pan

def _bulk_expiry():
    return "%02d/%02d" % (secrets.randbelow(12) + 1,
                          (datetime.datetime.utcnow().year + 3 + secrets.randbelow(2)) % 100)

def _bulk_export_path(batch_id):
    return DATA / "exports" / ("batch_%d.jsonl" % int(batch_id))

def _bulk_sample(batch_id, n=BULK_SAMPLE):
    """Read the first n manifest lines back (the printout preview)."""
    out = []
    try:
        with open(_bulk_export_path(batch_id), encoding="utf-8") as f:
            for line in islice(f, n):
                out.append(json.loads(line))
    except OSError:
        pass
    return out

def _bulk_chunk(conn, batch_id, n, minor, currency, brand, export, offset=0):
    """Issue exactly n cards inside ONE transaction.

    ``offset`` is the count of cards already issued in this batch (for globally
    unique holder usernames/phones across chunks). IDs are allocated explicitly
    from MAX(id) — safe because BEGIN IMMEDIATE holds the single SQLite write
    lock for the whole transaction, so no other writer can interleave. Every
    card still gets its own customer, PAN, CVV (fast keyed hash), expiry,
    recovery token and its own balance row: the independence guarantees are
    identical to single issuance.
    """
    uid0 = conn.execute("SELECT COALESCE(MAX(id),0) FROM users").fetchone()[0]
    cid0 = conn.execute("SELECT COALESCE(MAX(id),0) FROM cards").fetchone()[0]
    tag = "B%05d" % int(batch_id)
    users, wallets, customers, cards, details, ledger = [], [], [], [], [], []
    seen_pans = set()
    for i in range(n):
        uid = uid0 + 1 + i
        cid = cid0 + 1 + i
        seq = "%07d" % (offset + i + 1)
        pan = None
        for _ in range(8):  # intra-chunk uniqueness; the unique DB index is the backstop
            candidate = _bulk_generate_pan(brand)
            if candidate not in seen_pans:
                seen_pans.add(candidate)
                pan = candidate
                break
        if pan is None:
            raise ValueError("تعذر توليد رقم بطاقة فريد — أعد المحاولة.")
        cvv = "%03d" % secrets.randbelow(1000)
        expiry = _bulk_expiry()
        token = "VNET-" + secrets.token_hex(6).upper()
        recovery = secrets.token_urlsafe(32)
        name = "عميل بطاقة — دفعة %d — %s" % (batch_id, seq)
        phone = "CHP" + tag + seq          # unique by construction: one holder per card
        users.append((uid, "CH-" + tag + "-" + seq, "!card-holder-no-login"))
        wallets.append((uid, 0))
        customers.append((uid, name, phone, "", "", ""))
        cards.append((cid, uid, brand, token, hashlib.sha256(recovery.encode("utf-8")).hexdigest()))
        details.append((cid, pan, "", hash_secret_fast(cvv), expiry, minor, currency))
        ledger.append((uid, "CARD_ISSUE", 0, token, "إصدار دفعة بطاقات #%d" % batch_id))
        export.write(json.dumps(
            {"card_id": cid, "brand": brand, "pan": pan, "cvv": cvv, "expiry": expiry,
             "token": token, "recovery_token": recovery,
             "balance": _fmt_card_money(minor, currency), "currency": currency,
             "customer": {"user_id": uid, "phone": phone}},
            ensure_ascii=False, separators=(",", ":")) + "\n")
    conn.executemany("INSERT INTO users(id,username,password_hash) VALUES(?,?,?)", users)
    conn.executemany("INSERT INTO wallets(user_id,balance_piasters) VALUES(?,?)", wallets)
    conn.executemany("INSERT INTO customers(user_id,full_name,phone,address,governorate,city) VALUES(?,?,?,?,?,?)", customers)
    conn.executemany("INSERT INTO cards(id,user_id,brand,public_token,recovery_token_hash) VALUES(?,?,?,?,?)", cards)
    conn.executemany("INSERT INTO card_details(card_id,pan,cvv,cvv_hash,expiry,balance_piasters,currency) VALUES(?,?,?,?,?,?,?)", details)
    conn.executemany("INSERT INTO ledger(user_id,kind,amount_piasters,reference,note) VALUES(?,?,?,?,?)", ledger)
    conn.commit()
    return n

def issue_cards_bulk(count, balance=100, currency="EGP", brand="VISA", note=""):
    """V0.6 — issue thousands to millions of independent prepaid cards.

    Same per-card guarantees as issue_card_public (own customer, own PAN/CVV/
    expiry/recovery token, own balance, float funding per card money) with
    three algorithmic changes that make millions feasible on SQLite:
      1. Chunked transactions: BULK_CHUNK cards per BEGIN IMMEDIATE commit
         instead of one commit per card — the fsync/commit cost is amortised.
      2. Batch accounting: one balanced funding journal + one audit row for
         the whole batch (banking.record_card_issuance_batch) instead of per
         card, while SYS-CARDS still equals sum(card_details balances) exactly.
      3. Fast CVV hashing: HMAC-SHA256 with a server-side pepper (~1µs)
         instead of PBKDF2 120k rounds (~50ms) — see security.py.
    Card secrets are streamed line-by-line to data/exports/batch_<id>.jsonl
    (the card-printout manifest); they are never held in memory beyond the
    current chunk. Returns a batch summary with a small preview sample.
    """
    try:
        count = int(count)
    except (TypeError, ValueError):
        raise ValueError("عدد البطاقات غير صالح.")
    if count < 1 or count > BULK_MAX:
        raise ValueError("عدد البطاقات يجب أن يكون بين 1 و%s." % format(BULK_MAX, ","))
    currency = str(currency or "EGP").upper()
    if currency not in _CURRENCIES: raise ValueError("العملة غير مدعومة (EGP أو USD).")
    brand = str(brand or "VISA").upper()
    if brand not in ("VISA", "MASTERCARD"): raise ValueError("نوع البطاقة غير مدعوم.")
    try:
        amount = float(balance)
    except (TypeError, ValueError):
        raise ValueError("مبلغ الرصيد غير صالح.")
    if amount <= 0 or amount > 10_000_000:
        raise ValueError("مبلغ الرصيد خارج الحدود المسموحة.")
    minor = int(round(amount * 100))
    note = str(note or "").strip()[:200]

    started = time.monotonic()
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "INSERT INTO card_batches(requested,issued,balance_minor,currency,brand,note) VALUES(?,?,?,?,?,?)",
            (count, 0, minor, currency, brand, note))
        batch_id = cur.lastrowid
        conn.commit()

        export_path = _bulk_export_path(batch_id)
        export_path.parent.mkdir(exist_ok=True)
        issued = 0
        with open(export_path, "w", encoding="utf-8") as export:
            done = 0
            while done < count:
                chunk = min(BULK_CHUNK, count - done)
                attempts = 0
                while True:  # retry on the (astronomically rare) unique-index collision
                    export_pos = export.tell()
                    try:
                        issued += _bulk_chunk(conn, batch_id, chunk, minor, currency, brand,
                                              export, offset=done)
                        break
                    except sqlite3.IntegrityError:
                        conn.rollback()
                        export.flush()
                        export.seek(export_pos)
                        export.truncate()
                        attempts += 1
                        if attempts >= 3:
                            raise
                done += chunk
        elapsed = time.monotonic() - started
        # One balanced funding journal + one audit row for the whole batch.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE card_batches SET issued=?,export_path=?,elapsed_seconds=? WHERE id=?",
                     (issued, str(export_path), round(elapsed, 3), batch_id))
        banking.record_card_issuance_batch(conn, batch_id, minor * issued, currency,
                                           "CARD-ISSUE-BATCH-%d" % batch_id, issued)
        conn.commit()
    finally:
        conn.close()
    return {
        "batch_id": batch_id, "requested": count, "issued": issued,
        "brand": brand, "currency": currency,
        "balance_each": _fmt_card_money(minor, currency),
        "total_funded": _fmt_card_money(minor * issued, currency),
        "note": note,
        "export_file": str(export_path),
        "elapsed_seconds": round(elapsed, 2),
        "cards_per_second": int(issued / max(elapsed, 1e-9)),
        "sample": _bulk_sample(batch_id),
    }
