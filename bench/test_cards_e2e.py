#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end proof for VirtualNet card questions:
1) Scale: issue 1000 cards and measure throughput.
2) Independence: each card has its own balance/customer and cannot spend another card's money.
3) Real store checkout: approve funded card, reject insufficient balance, validate CVV/expiry/PAN,
   idempotency, guest tracking, logged-in card rail, and double-entry integrity.
"""
import json, os, shutil, sqlite3, subprocess, sys, time, urllib.request, urllib.error

ROOT = os.environ.get("VNET_ROOT", "/home/z/my-project/upload/run_extracted")
TEST = "/tmp/vnet_test"
BASE = "http://127.0.0.1:8765"
DB = os.path.join(TEST, "data", "virtualnet.sqlite3")

PASS = FAIL = 0
def ok(cond, label, extra=""):
    global PASS, FAIL
    if cond: PASS += 1; print(f"  PASS  {label}" + (f" — {extra}" if extra else ""))
    else:    FAIL += 1; print(f"  FAIL  {label}" + (f" — {extra}" if extra else ""))

def call(path, data=None, method=None, headers=None):
    h = {"Content-Type": "application/json"}
    if headers: h.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode(); method = method or "POST"
    req = urllib.request.Request(BASE + path, data=body, headers=h, method=method or ("POST" if body else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            setc = r.headers.get("Set-Cookie", "")
            return r.status, json.loads(r.read().decode() or "{}"), setc
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}"), e.headers.get("Set-Cookie", "")

def luhn_ok(digits):
    """Validate a complete PAN: double every second digit from the right,
    i.e. the digits at ODD indices of the reversed number."""
    t = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9: d -= 9
        t += d
    return t % 10 == 0

def db():
    return sqlite3.connect("file:" + DB + "?mode=ro", uri=True)

SHIP = {"full_name": "عميل اختبار", "phone": "01000000009", "governorate": "القاهرة",
        "city": "مدينة نصر", "address": "12 شارع التحرير", "notes": ""}

# ---------------- setup fresh copy ----------------
subprocess.run(["pkill", "-f", "vnet_test/run.py"], check=False)
time.sleep(1.0)
shutil.rmtree(TEST, ignore_errors=True)
os.makedirs(TEST)
for item in ("run.py", "virtualnet", "web"):
    src = os.path.join(ROOT, item)
    dst = os.path.join(TEST, item)
    (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, dst)

srv = subprocess.Popen([sys.executable, os.path.join(TEST, "run.py")],
                       stdout=open("/tmp/vnet_test_server.log", "w"), stderr=subprocess.STDOUT)
try:
    for _ in range(100):
        try:
            st, r, _ = call("/api/products")
            if st == 200 and isinstance(r, list) and r:
                break
        except Exception:
            pass
        time.sleep(0.2)
    else:
        raise RuntimeError("server did not start: " + open("/tmp/vnet_test_server.log").read())
except BaseException:
    srv.terminate(); srv.wait(timeout=5); raise


# ---------------- Phase A: scale — 1000 cards ----------------
print("\n=== A) إصدار 1000 بطاقة (اختبار الحجم) ===")
cards = {}  # label -> response dict
t0 = time.time()
spec = [
    ("A1", "أحمد التجريبي", "01000000001", 1000.0, "EGP", "VISA"),
    ("A2", "أحمد التجريبي", "01000000001",   50.0, "EGP", "MASTERCARD"),
    ("B1", "محمد التجريبي", "01000000002",  100.0, "EGP", "VISA"),
    ("USD1", "دولار تجريبي", "01000000003", 200.0, "USD", "VISA"),
]
for label, name, phone, bal, cur, brand in spec:
    st, r, _ = call("/api/cards/public-issue", {"full_name": name, "phone": phone,
        "address": "شارع 1", "governorate": "القاهرة", "city": "القاهرة",
        "balance": bal, "currency": cur, "brand": brand})
    ok(st == 201 and "pan" in r, f"إصدار {label} ({brand} {bal} {cur})",
       f"PAN={r.get('pan','?')} CVV={r.get('cvv','?')} exp={r.get('expiry','?')}")
    cards[label] = r

bulk = []
for i in range(996):
    bulk.append({"full_name": f"عميل كتلة {i}", "phone": f"011{i:08d}", "address": "عنوان",
                 "governorate": "الجيزة", "city": "الجيزة",
                 "balance": 100 + (i % 50), "currency": "EGP", "brand": "VISA" if i % 2 else "MASTERCARD"})
t_b0 = time.time()
statuses = []
for b in bulk:
    st, r, _ = call("/api/cards/public-issue", b)
    statuses.append(st)
dt_b = time.time() - t_b0
n_ok = sum(1 for s in statuses if s == 201)
ok(n_ok == 996, f"إصدار 996 بطاقة دفعة واحدة: {n_ok}/996 نجحت",
   f"الزمن الكلي {dt_b:.1f}s = {996/dt_b:.0f} بطاقة/ثانية — {dt_b/996*1000:.1f}ms لكل بطاقة")
print(f"  إجمالي وقت 1000 بطاقة: {time.time()-t0:.1f} ثانية")

# ---------------- Phase B: independence in DB ----------------
print("\n=== B) استقلالية البطاقات في قاعدة البيانات ===")
c = db()
n_cards = c.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
n_det   = c.execute("SELECT COUNT(*) FROM card_details").fetchone()[0]
pans    = [r[0] for r in c.execute("SELECT pan FROM card_details").fetchall()]
ok(n_cards == 1000 and n_det == 1000, "عدد البطاقات وبياناتها = 1000", f"cards={n_cards}, card_details={n_det}")
ok(len(set(pans)) == len(pans), "كل أرقام البطاقات (PAN) فريدة تماماً", f"{len(set(pans))} رقم فريد")
ok(all(len(p) == 16 and p.isdigit() and luhn_ok(p) for p in pans), "كل PAN من 16 رقماً وصيغة Luhn صحيحة")
# same customer owns A1+A2, different balance per card
row = c.execute("""SELECT cu.user_id, cu.full_name FROM customers cu WHERE cu.phone='01000000001'""").fetchone()
own = [r[0] for r in c.execute("""SELECT k.user_id FROM cards k JOIN card_details d ON d.card_id=k.id
                                  WHERE d.pan IN (?,?)""", (cards['A1']['pan'], cards['A2']['pan'])).fetchall()]
ok(len(set(own)) == 1 and own[0] == row[0], "البطاقتان A1+A2 لنفس العميل (نفس الهاتف) لكن رصيدهما منفصل",
   f"customer user_id={row[0]}")
bals = dict(c.execute("""SELECT d.pan, d.balance_piasters FROM card_details d
                         WHERE d.pan IN (?,?,?)""", (cards['A1']['pan'], cards['A2']['pan'], cards['B1']['pan'])).fetchall())
ok(bals[cards['A1']['pan']] == 100000 and bals[cards['A2']['pan']] == 5000 and bals[cards['B1']['pan']] == 10000,
   "أرصدة البطاقات الثلاث منفصلة تماماً", f"A1={bals[cards['A1']['pan']]} قرش, A2={bals[cards['A2']['pan']]}, B1={bals[cards['B1']['pan']]}")
n_cust = c.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
ok(n_cust == 999, "عدد العملاء = 999 (996 كتلة + أحمد + محمد + دولار)", f"customers={n_cust}")
c.close()

# ---------------- Phase C: real checkout — success ----------------
print("\n=== C) الشراء الحقيقي بالبطاقة — عملية ناجحة ===")
TOTAL = 45000*2 + int(round(45000*2*0.05)) + 5000  # 99500 piasters = 995.00 EGP
st, r, _ = call("/api/checkout/pay", {
    "items": [{"product_id": "aurora-buds", "quantity": 2}], "shipping": SHIP,
    "pan": cards['A1']['pan'], "cvv": cards['A1']['cvv'], "expiry": cards['A1']['expiry'],
    "idempotency_key": "TEST-ORDER-1"})
ok(st == 201 and r.get("status") == "APPROVED", "الدفع ببطاقة A1 (رصيد 1000 ج.م) — APPROVED",
   f"order_id={r.get('order_id')} total={r.get('total')} مرجع={r.get('reference')}")
ok(r.get("total") == 995.0, "حساب الفاتورة صحيح: 900 + 45 ضريبة(5%) + 50 شحن = 995.00 ج.م", f"total={r.get('total')}")
ok(r.get("card_balance_after") == "5.00 ج.م", "خصم رصيد البطاقة بدقة: 1000 - 995 = 5.00 ج.م", f"بعد العملية={r.get('card_balance_after')}")
TRACK = r.get("tracking_token")
oid1 = r.get("order_id")
c = db()
ost = c.execute("SELECT status, total_piasters FROM orders WHERE id=?", (oid1,)).fetchone()
ok(ost and ost[0] == "PAID", "حالة الطلب في قاعدة البيانات = PAID", f"status={ost[0] if ost else None}")
pay = c.execute("SELECT status, rail, amount_piasters, currency FROM payments WHERE order_id=?", (oid1,)).fetchone()
ok(pay and pay[0] == "APPROVED" and pay[1] == "CARD" and pay[2] == TOTAL, "سجل الدفع APPROVED على مسار CARD بمبلغ 995.00")
# float accounting: SYS-CARDS -99500, MERCHANT +90000, TAX +4500, SHIPPING +5000
def acct(code):
    return c.execute("""SELECT COALESCE(SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE -e.amount_piasters END),0)
                        FROM bank_entries e JOIN bank_accounts a ON a.id=e.account_id WHERE a.code=?""", (code,)).fetchone()[0]
ok(acct("SYS-MERCHANT") >= 90000 and acct("SYS-TAX") >= 4500 and acct("SYS-SHIPPING") >= 5000,
   "القيود المحاسبية: توجيه المبلغ للتاجر + الضريبة + الشحن", f"merchant={acct('SYS-MERCHANT')}, tax={acct('SYS-TAX')}, shipping={acct('SYS-SHIPPING')}")
stock = c.execute("SELECT stock FROM products WHERE id='aurora-buds'").fetchone()[0]
ok(stock == 58, "خصم المخزون تلقائياً (60 → 58)", f"stock={stock}")
c.close()

# ---------------- Phase D: insufficient balance ----------------
print("\n=== D) بطاقة برصيد غير كافٍ — يجب الرفض ===")
st, r, _ = call("/api/checkout/pay", {
    "items": [{"product_id": "aurora-buds", "quantity": 2}], "shipping": SHIP,
    "pan": cards['B1']['pan'], "cvv": cards['B1']['cvv'], "expiry": cards['B1']['expiry'],
    "idempotency_key": "TEST-ORDER-2"})
ok(st == 402 and r.get("code") == "INSUFFICIENT_FUNDS", "الرفض بكود 402 INSUFFICIENT_FUNDS", f"رسالة الخادم: {r.get('error')}")
ok("995.00" in r.get("error", "") and "100.00" in r.get("error", ""),
   "الرسالة تعرض المطلوب (995.00) والرصيد الفعلي (100.00)")
c = db()
n_o = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
n_p = c.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
b1b = c.execute("SELECT balance_piasters FROM card_details WHERE pan=?", (cards['B1']['pan'],)).fetchone()[0]
ok(n_o == 1 and n_p == 1 and b1b == 10000, "لم يُسجَّل أي طلب أو دفع فاشل، ورصيد B1 سليم 100 ج.م",
   f"orders={n_o}, payments={n_p}, B1={b1b}")
c.close()

# ---------------- Phase E: card validation failures ----------------
print("\n=== E) التحقق الحقيقي من بيانات البطاقة ===")
st, r, _ = call("/api/checkout/pay", {"items": [{"product_id": "aurora-buds", "quantity": 1}],
    "shipping": SHIP, "pan": cards['A1']['pan'], "cvv": "999", "expiry": cards['A1']['expiry'],
    "idempotency_key": "TEST-ORDER-3"})
ok(st == 400 and "CVV" in r.get("error", ""), "CVV خاطئ → رفض 400", r.get("error"))
st, r, _ = call("/api/checkout/pay", {"items": [{"product_id": "aurora-buds", "quantity": 1}],
    "shipping": SHIP, "pan": cards['A1']['pan'], "cvv": cards['A1']['cvv'], "expiry": "01/99",
    "idempotency_key": "TEST-ORDER-4"})
ok(st == 400 and "الانتهاء" in r.get("error", ""), "تاريخ انتهاء خاطئ → رفض 400", r.get("error"))
c = db()
fake = "4000000000000002"
while c.execute("SELECT 1 FROM card_details WHERE pan=?", (fake,)).fetchone():
    fake = fake[:-1] + "7"
c.close()
st, r, _ = call("/api/checkout/pay", {"items": [{"product_id": "aurora-buds", "quantity": 1}],
    "shipping": SHIP, "pan": fake, "cvv": "123", "expiry": "12/29", "idempotency_key": "TEST-ORDER-5"})
ok(st == 400 and "غير معروفة" in r.get("error", ""), "بطاقة غير موجودة في البنك → رفض 400", r.get("error"))
st, r, _ = call("/api/checkout/pay", {"items": [{"product_id": "aurora-buds", "quantity": 1}],
    "shipping": SHIP, "pan": cards['USD1']['pan'], "cvv": cards['USD1']['cvv'], "expiry": cards['USD1']['expiry'],
    "idempotency_key": "TEST-ORDER-6"})
ok(st == 409 and "العملة" in r.get("error", ""), "بطاقة دولار (عملة مختلفة) → رفض 409", r.get("error"))

# ---------------- Phase F: per-card independence after spending ----------------
print("\n=== F) استقلالية الأرصدة بعد الشراء ===")
c = db()
a2 = c.execute("SELECT balance_piasters FROM card_details WHERE pan=?", (cards['A2']['pan'],)).fetchone()[0]
b1 = c.execute("SELECT balance_piasters FROM card_details WHERE pan=?", (cards['B1']['pan'],)).fetchone()[0]
c.close()
ok(a2 == 5000 and b1 == 10000, "شراء A1 لم يمس بطاقة A2 (نفس العميل!) ولا B1", f"A2={a2}, B1={b1}")
st, r, _ = call("/api/checkout/pay", {"items": [{"product_id": "aurora-buds", "quantity": 2}],
    "shipping": SHIP, "pan": cards['A1']['pan'], "cvv": cards['A1']['cvv'], "expiry": cards['A1']['expiry'],
    "idempotency_key": "TEST-ORDER-7"})
ok(st == 402 and "5.00" in r.get("error", ""), "إعادة الشراء بـ A1 (المتبقي 5.00 ج.م) → رفض فوري", r.get("error"))

# ---------------- Phase G: idempotency ----------------
print("\n=== G) حماية التكرار (idempotency) ===")
st, r, _ = call("/api/checkout/pay", {"items": [{"product_id": "aurora-buds", "quantity": 2}],
    "shipping": SHIP, "pan": cards['A1']['pan'], "cvv": cards['A1']['cvv'], "expiry": cards['A1']['expiry'],
    "idempotency_key": "TEST-ORDER-1"})
ok(st == 201 and r.get("duplicate") is True and r.get("order_id") == oid1,
   "نفس مفتاح العملية → إرجاع الطلب الأصلي بدون خصم جديد", f"duplicate={r.get('duplicate')}, order={r.get('order_id')}")
c = db()
n_p = c.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
a1 = c.execute("SELECT balance_piasters FROM card_details WHERE pan=?", (cards['A1']['pan'],)).fetchone()[0]
ok(n_p == 1 and a1 == 500, "لا يوجد خصم مزدوج: لا يزال دفعة واحدة ورصيد A1 = 5.00 ج.م", f"payments={n_p}, A1={a1}")
c.close()

# ---------------- Phase H: guest order tracking ----------------
print("\n=== H) تتبع الطلب بدون تسجيل دخول ===")
st, r, _ = call("/api/orders/tracking", headers={"X-Tracking-Token": TRACK})
ok(st == 200 and r.get("status") == "PAID" and len(r.get("items", [])) == 1 and len(r.get("events", [])) >= 2,
   "تتبع الطلب برمز التتبع يعمل", f"status={r.get('status')}, أحداث={len(r.get('events', []))}")

# ---------------- Phase I: logged-in card rail ----------------
print("\n=== I) مسار العميل المسجّل: محفظة → شحن بطاقة → شراء ===")
st, r, setc = call("/api/register", {"username": "buyer_one", "password": "Secret123"})
cookie = setc.split(";")[0]
uid = r.get("user_id")
ok(st == 200 and cookie.startswith("vnet_session="), "تسجيل عميل جديد", f"user_id={uid}")
st, r, _ = call("/api/wallets/topup", {"amount": 2000}, headers={"Cookie": cookie})
ok(st == 200 and r.get("balance") == 2000.0, "شحن المحفظة 2000 ج.م", f"balance={r.get('balance')}")
st, r, _ = call("/api/cards/issue", {"brand": "VISA"}, headers={"Cookie": cookie})
ok(st == 200 and r.get("pan"), "إصدار بطاقة للعميل المسجّل", f"PAN={r.get('pan')}")
card_id, pan2, cvv2, exp2 = r["id"], r["pan"], r["cvv"], r["expiry"]
st, r, _ = call("/api/cards/topup", {"card_id": card_id, "amount": 500}, headers={"Cookie": cookie})
ok(st == 200 and r.get("card_balance") == 500.0 and r.get("wallet_balance") == 1500.0,
   "شحن البطاقة 500 من المحفظة (المحفظة 1500)", f"card={r.get('card_balance')}, wallet={r.get('wallet_balance')}")
st, r, _ = call("/api/orders", {"items": [{"product_id": "usb-c-hub-7in1", "quantity": 1}],
    "shipping": SHIP}, headers={"Cookie": cookie})
oid2 = r.get("id")  # /api/orders returns the order row dict (key "id")
ok(st == 201 and r.get("status") == "PENDING" and oid2 is not None, "إنشاء طلب (365.00 ج.م) بحالة انتظار", f"order={oid2}")
st, r, _ = call("/api/payments/authorize", {"order_id": oid2, "card_token": None,
    "idempotency_key": "LOG-1", "pan": cards['A1']['pan'], "cvv": "000", "expiry": "01/01"},
    headers={"Cookie": cookie})
ok(st == 400 or st == 402, "دفع ببطاقة شخص آخر ببيانات خاطئة → رفض", f"HTTP {st}")
st, r, _ = call("/api/cards/issue", {"brand": "VISA"}, headers={"Cookie": cookie})
empty_id, empty_pan, empty_cvv, empty_exp = r["id"], r["pan"], r["cvv"], r["expiry"]
st, r, _ = call("/api/payments/authorize", {"order_id": oid2, "idempotency_key": "LOG-2",
    "pan": empty_pan, "cvv": empty_cvv, "expiry": empty_exp}, headers={"Cookie": cookie})
ok(st == 402 and "غير كافٍ" in r.get("error", ""), "دفع ببطاقة ثانية فارغة (صفر ج.م) → رصيد البطاقة غير كافٍ", r.get("error"))
c = db()
ost = c.execute("SELECT status FROM orders WHERE id=?", (oid2,)).fetchone()[0]
ok(ost == "PENDING", "الطلب يبقى في الانتظار بعد فشل الدفع (يمكن إعادة المحاولة)", f"status={ost}")
c.close()
st, r, _ = call("/api/payments/authorize", {"order_id": oid2, "idempotency_key": "LOG-3",
    "pan": pan2, "cvv": cvv2, "expiry": exp2}, headers={"Cookie": cookie})
ok(st == 200 and r.get("status") == "APPROVED" and r.get("balance") == 135.0,
   "دفع ناجح بالبطاقة المشحونة: 500 - 365 = 135.00 متبقٍ بالبطاقة", f"balance={r.get('balance')}")
c = db()
w = c.execute("SELECT balance_piasters FROM wallets WHERE user_id=?", (uid,)).fetchone()[0]
ok(w == 150000, "المحفظة لم تتأثر بدفع البطاقة (1500 ج.م)", f"wallet={w/100:.2f}")
c.close()

# ---------------- Phase J: double-entry integrity ----------------
print("\n=== J) سلامة الدفتر ذو القيد المزدوج بعد كل العمليات ===")
c = db()
unj = c.execute("""SELECT COUNT(*) FROM (SELECT j.id FROM bank_journals j
    LEFT JOIN bank_entries e ON e.journal_id=j.id GROUP BY j.id
    HAVING SUM(CASE WHEN e.side='DEBIT' THEN e.amount_piasters ELSE 0 END)
        != SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE 0 END))""").fetchone()[0]
tot = c.execute("""SELECT SUM(CASE WHEN side='DEBIT' THEN amount_piasters ELSE 0 END),
                          SUM(CASE WHEN side='CREDIT' THEN amount_piasters ELSE 0 END)
                   FROM bank_entries""").fetchone()
bal = c.execute("""SELECT COALESCE(SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE -e.amount_piasters END),0)
                   FROM bank_entries e""").fetchone()[0]
neg = c.execute("""SELECT COUNT(*) FROM (SELECT a.id, SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE -e.amount_piasters END) b
                   FROM bank_accounts a LEFT JOIN bank_entries e ON e.account_id=a.id
                   WHERE a.account_type='CUSTOMER' GROUP BY a.id HAVING b < 0)""").fetchone()[0]
ok(unj == 0 and tot[0] == tot[1], "كل القيود متوازنة (مدين = دائن)", f"journals_ok, debit={tot[0]}, credit={tot[1]}")
ok(bal == 0, "مجموع كل أرصدة الحسابات = صفر (لا خلق أو إتلاف مال)", f"sum={bal}")
ok(neg == 0, "لا يوجد حساب عميل سالب")
c.close()

# ---------------- summary ----------------
print("\n" + "=" * 60)
print(f"النتيجة النهائية: {PASS} ناجح / {FAIL} فاشل")
print(f"عدد البطاقات المُصدرة فعلياً في هذا الاختبار: 1000 + 1 (عميل مسجّل) = 1001")
try:
    srv.terminate(); srv.wait(timeout=5)
except Exception:
    pass
sys.exit(1 if FAIL else 0)
