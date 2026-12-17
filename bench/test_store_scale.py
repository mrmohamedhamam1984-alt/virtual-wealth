#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VirtualNet V0.6 — store + card issuance + purchase comprehensive scale test.

Phases:
  A) issuance at scale (HTTP bulk 20k + single public-issue)
  B) full store behaviour over HTTP (checkout, validation, idempotency,
     tracking, operator flow, logged-in rail with refund)
  C) concurrent purchases (8 threads x 10) — exact stock, no oversell
  D) millions-of-orders simulation + read-path measurements (tracking,
     order items with/without index, admin panel)
  E) final double-entry integrity (ledger_check + reconciliation + float)
"""
import hashlib, json, os, shutil, sqlite3, statistics, sys, threading, time
import urllib.request, urllib.error

ROOT = "/home/z/my-project/download/virtualnet-v06-millions"
TREE = "/tmp/vnet_store"
PORT = 8766
BASE = "http://127.0.0.1:%d" % PORT
DB = os.path.join(TREE, "data", "virtualnet.sqlite3")
EXPORT1 = os.path.join(TREE, "data", "exports", "batch_1.jsonl")

SHIP = {"full_name": "عميل اختبار المتجر", "phone": "01111111111",
        "governorate": "القاهرة", "city": "القاهرة", "address": "شارع الاختبار 12", "notes": ""}

PASS = FAIL = 0
def ok(cond, label, extra=""):
    global PASS, FAIL
    if cond: PASS += 1; print("  PASS  %s%s" % (label, (" — " + str(extra)) if extra else ""))
    else:    FAIL += 1; print("  FAIL  %s%s" % (label, (" — " + str(extra)) if extra else ""))

def pctl(xs, p):
    xs = sorted(xs); return xs[min(len(xs) - 1, int(len(xs) * p / 100))]

def stats_ms(xs):
    return {"n": len(xs), "avg": round(statistics.mean(xs), 2), "p50": round(pctl(xs, 50), 2),
            "p95": round(pctl(xs, 95), 2), "max": round(max(xs), 2)}

def fmt(s): return "avg=%.2fms p50=%.2fms p95=%.2fms max=%.2fms (n=%d)" % (s["avg"], s["p50"], s["p95"], s["max"], s["n"])

class Client:
    """Tiny cookie-carrying HTTP client for the store API."""
    def __init__(self, base):
        self.base = base; self.cookie = None
    def call(self, path, data=None, headers=None, method=None):
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(self.base + path, data=body,
                                     method=method or ("POST" if body is not None else "GET"))
        req.add_header("Content-Type", "application/json")
        if self.cookie: req.add_header("Cookie", self.cookie)
        for k, v in (headers or {}).items(): req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                sc = r.headers.get("Set-Cookie")
                if sc and "vnet_session=" in sc and "Max-Age=0" not in sc:
                    self.cookie = sc.split(";")[0]
                return r.status, json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try: return e.code, json.loads(raw)
            except Exception: return e.code, {"raw": raw[:200]}

def setup_fresh():
    shutil.rmtree(TREE, ignore_errors=True)
    os.makedirs(TREE)
    for item in ("run.py", "virtualnet", "web"):
        src, dst = os.path.join(ROOT, item), os.path.join(TREE, item)
        (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, dst)

def boot():
    sys.path.insert(0, TREE)
    from virtualnet.db import init_db, connect, session
    import virtualnet.service as service
    import virtualnet.banking as banking
    init_db()
    return service, banking, connect, session

def product_map(cli):
    st, ps = cli.call("/api/products")
    out = {}
    for p in ps:
        minor = p.get("price_piasters", round(float(p.get("price", 0)) * 100))
        out[p["id"]] = {"minor": int(minor), "stock": int(p.get("stock", 0))}
    return st, out

def checkout(cli, card, pid, qty, key):
    return cli.call("/api/checkout/pay",
                    {"items": [{"product_id": pid, "quantity": qty}], "shipping": SHIP,
                     "pan": card["pan"], "cvv": card["cvv"], "expiry": card["expiry"],
                     "idempotency_key": key})

def expected_total(products, pid, qty):
    sub = products[pid]["minor"] * qty
    return sub + int(round(sub * 0.05)) + 5000   # 5% tax + 50 EGP shipping

def main():
    setup_fresh()
    service, banking, connect, session = boot()
    boot_token = service.create_operator_bootstrap_token()
    from http.server import ThreadingHTTPServer
    import virtualnet.server as srvmod
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), srvmod.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    anon, op, user = Client(BASE), Client(BASE), Client(BASE)
    for _ in range(60):
        try:
            if anon.call("/api/products")[0] == 200: break
        except Exception: time.sleep(0.2)

    print("=== A) الإصدار عند المقياس (HTTP) ===")
    st, _setup = op.call("/api/operator/setup", {"token": boot_token, "username": "op_store",
                                                 "password": "StoreOp!2026"})
    ok(st == 200, "إعداد المشغّل قبل إدارة الإنتاج (V0.7: إنتاج البطاقات للمشغّل فقط)", "HTTP %d" % st)
    st, _denied = anon.call("/api/cards/bulk-issue", {"count": 1})
    ok(st == 401, "رفض الإصدار الدفعي بدون صلاحية مشغّل", "HTTP %d" % st)
    t0 = time.time()
    st, bulk = op.call("/api/cards/bulk-issue", {"count": 20000, "balance": 500, "note": "store-scale"})
    dt = time.time() - t0
    ok(st == 201 and bulk.get("issued") == 20000, "إصدار دفعي 20,000 بطاقة عبر HTTP",
       "%d بطاقة/ث" % int(20000 / dt))
    ok(len(bulk.get("sample") or []) == 3, "الاستجابة تحتوي عينة 3 بطاقات", bulk.get("export_file"))
    lines = sum(1 for _ in open(EXPORT1, encoding="utf-8"))
    ok(lines == 20000, "ملف أسرار البطاقات يحوي سطراً لكل بطاقة", "%d سطر" % lines)
    st, single = anon.call("/api/cards/public-issue",
                           {"full_name": "عميل فردي", "phone": "01234567890", "address": "عنوان",
                            "governorate": "القاهرة", "city": "القاهرة", "balance": 100,
                            "currency": "EGP", "brand": "VISA"})
    ok(st == 201 and single.get("pan"), "إصدار فردي لا يزال يعمل بعد الدفعي", single.get("pan"))

    manifest = [json.loads(l) for l in open(EXPORT1, encoding="utf-8")]
    card0, conc_cards = manifest[0], manifest[100:180]

    print("=== B) سلوك المتجر الكامل (HTTP) ===")
    st, products = product_map(anon)
    ok(st == 200 and "usb-c-hub-7in1" in products, "كتالوج المنتجات يعمل",
       "%d منتجات" % len(products))
    stock0 = products["usb-c-hub-7in1"]["stock"]

    t0 = time.perf_counter()
    st, r = checkout(anon, card0, "usb-c-hub-7in1", 1, "STORE-CHECKOUT-1")
    pay_ms = (time.perf_counter() - t0) * 1000
    exp = expected_total(products, "usb-c-hub-7in1", 1)
    ok(st == 201 and r.get("status") == "APPROVED", "شراء ضيف ناجح ببطاقة الدفعة",
       "remaining=%s في %.1fms" % (r.get("card_balance_after"), pay_ms))
    ok(abs(r.get("card_balance_after_num", 0) - (50000 - exp) / 100) < 0.01 or
       r.get("card_balance_after") == "%.2f ج.م" % ((50000 - exp) / 100),
       "الخصم صحيح (500 − %.2f)" % (exp / 100), r.get("card_balance_after"))
    ok("tracking_token" in r, "رمز تتبع عاد مع الطلب")
    track_token = r["tracking_token"]; order_id = r["order_id"]

    st, r2 = checkout(anon, card0, "usb-c-hub-7in1", 1, "STORE-CHECKOUT-1")
    ok(st == 201 and r2.get("duplicate") is True and r2.get("order_id") == order_id,
       "إعادة نفس مفتاح العملية → استجابة مكررة بلا خصم جديد", "order=%s" % order_id)
    c = connect()
    pays = c.execute("SELECT COUNT(*) FROM payments WHERE order_id=?", (order_id,)).fetchone()[0]
    ok(pays == 1, "دفعة واحدة فقط للطلب رغم المحاولة المكررة", "payments=%d" % pays)

    bad = dict(card0); bad["cvv"] = "999" if card0["cvv"] != "999" else "000"
    st, _ = checkout(anon, bad, "usb-c-hub-7in1", 1, "STORE-BAD-CVV")
    ok(st == 400, "رفض CVV خاطئ", "HTTP %d" % st)
    bad2 = dict(card0); bad2["expiry"] = "13/99"
    st, _ = checkout(anon, bad2, "usb-c-hub-7in1", 1, "STORE-BAD-EXP")
    ok(st == 400, "رفض تاريخ انتهاء غير صالح", "HTTP %d" % st)
    badpan = dict(card0); badpan["pan"] = card0["pan"][:-1] + ("9" if card0["pan"][-1] != "9" else "1")
    st, _ = checkout(anon, badpan, "usb-c-hub-7in1", 1, "STORE-BAD-PAN")
    ok(st == 400, "رفض PAN فاشل في Luhn", "HTTP %d" % st)

    st, err = checkout(anon, card0, "usb-c-hub-7in1", 1, "STORE-INSUF-1")
    ok(st == 402 and "INSUFFICIENT_FUNDS" in json.dumps(err), "رفض الرصيد غير الكافي 402",
       str(err.get("error", ""))[:60])
    n_ord = c.execute("SELECT COUNT(*) FROM orders WHERE user_id=?",
                      (card0["customer"]["user_id"],)).fetchone()[0]
    ok(n_ord == 1, "لا يُنشأ طلب فاشل في قاعدة البيانات", "orders=%d" % n_ord)

    st, tr = anon.call("/api/orders/tracking", headers={"X-Tracking-Token": track_token})
    ok(st == 200 and tr.get("status") == "PAID" and len(tr.get("items", [])) == 1
       and len(tr.get("events", [])) >= 2, "تتبع الضيف: حالة + عناصر + أحداث",
       "status=%s events=%d" % (tr.get("status"), len(tr.get("events", []))))
    st, _ = anon.call("/api/orders/tracking", headers={"X-Tracking-Token": "wrong-token"})
    ok(st == 404 or st == 400, "رفض رمز تتبع خاطئ", "HTTP %d" % st)

    st, rr = op.call("/api/operator/login", {"username": "op_store", "password": "StoreOp!2026"})
    ok(st == 200 and rr.get("ok"), "تسجيل دخول المشغّل بحساب معد مسبقاً")
    st, lst = op.call("/api/admin/orders")
    ok(st == 200 and any(o["id"] == order_id for o in lst), "لوحة المشغّل تعرض الطلب",
       "%d طلبات معروضة" % len(lst))
    st, ch = op.call("/api/admin/orders/status", {"order_id": order_id, "status": "SHIPPED"})
    ok(st == 200 and ch.get("status") == "SHIPPED", "المشغّل يحدث الحالة إلى SHIPPED")
    st, ch = op.call("/api/admin/orders/status", {"order_id": order_id, "status": "DELIVERED"})
    ok(st == 200 and ch.get("status") == "DELIVERED", "ثم إلى DELIVERED")
    st, _ = op.call("/api/admin/orders/status", {"order_id": order_id, "status": "SHIPPED"})
    ok(st == 400, "رفض التراجع في تدفق الحالة", "HTTP %d" % st)
    st, _ = anon.call("/api/admin/orders/status", {"order_id": order_id, "status": "SHIPPED"})
    ok(st == 401, "رفض تغيير الحالة بدون مشغّل", "HTTP %d" % st)
    st, tr = anon.call("/api/orders/tracking", headers={"X-Tracking-Token": track_token})
    ok(tr.get("status") == "DELIVERED", "التتبع يعكس الحالة النهائية", tr.get("status"))

    print("=== B') مسار العميل المسجّل: محفظة → بطاقة → طلب → دفع → استرداد ===")
    st, rr = user.call("/api/register", {"username": "store_user_1", "password": "UserPass!2026"})
    ok(st == 200 and rr.get("ok"), "تسجيل عميل جديد")
    st, w = user.call("/api/wallets/topup", {"amount": 2000})
    ok(st == 200 and w.get("balance") == 2000.0, "شحن المحفظة 2000", w.get("balance"))
    st, ic = user.call("/api/cards/issue", {"brand": "VISA"})
    ok(st == 200 and ic.get("pan") and ic.get("cvv"), "إصدار بطاقة للعميل المسجّل")
    st, tp = user.call("/api/cards/topup", {"card_id": ic["id"], "amount": 500})
    ok(st == 200 and tp.get("card_balance") == 500.0, "شحن البطاقة 500 من المحفظة",
       "card=%s wallet=%s" % (tp.get("card_balance"), tp.get("wallet_balance", "?")))
    st, o2 = user.call("/api/orders", {"items": [{"product_id": "usb-c-hub-7in1", "quantity": 1}],
                                       "shipping": SHIP})
    ok(st == 201 and o2.get("status") == "PENDING", "إنشاء طلب بحالة انتظار", o2.get("total"))
    st, pay = user.call("/api/payments/authorize",
                        {"order_id": o2["id"], "card_token": None,
                         "idempotency_key": "STORE-PAY-1",
                         "pan": ic["pan"], "cvv": ic["cvv"], "expiry": ic["expiry"]})
    ok(st == 200 and pay.get("status") == "APPROVED", "دفع الطلب بالبطاقة", pay.get("status"))
    st, w = user.call("/api/me")
    wallet_after = w.get("wallet")
    ok(wallet_after == 1500.0, "المحفظة لم تتأثر بدفع البطاقة", wallet_after)
    st, ref = user.call("/api/payments/refund", {"order_id": o2["id"]})
    ok(st == 200 and ref.get("status") == "REFUNDED", "استرداد كامل للطلب", ref.get("amount"))
    ok(ref.get("balance") == 500.0, "رصيد البطاقة عاد 500 بعد الاسترداد", ref.get("balance"))
    st, products2 = product_map(anon)
    ok(products2["usb-c-hub-7in1"]["stock"] == stock0 - 1,
       "المخزون: −1 للشراء المحفوظ، +1 أعادها الاسترداد",
       "stock=%d (قبل=%d، شراءان، استرداد واحد)" %
       (products2["usb-c-hub-7in1"]["stock"], stock0))
    c.close()

    print("=== C) شراء متزامن: 8 خيوط × 10 عمليات على بطاقات مستقلة ===")
    ok(len(conc_cards) == 80, "80 بطاقة مستقلة للخيوط", "%d بطاقة" % len(conc_cards))
    pid_conc = "power-bank-20k"
    _, prods = product_map(anon)
    stock_before = prods[pid_conc]["stock"]
    exp_conc = expected_total(prods, pid_conc, 1)
    results, errors = [], []
    lock = threading.Lock()
    def worker(tid):
        cl = Client(BASE)
        for i in range(10):
            card = conc_cards[tid * 10 + i]
            st_r, r_r = checkout(cl, card, pid_conc, 1, "STORE-CONC-%d-%d" % (tid, i))
            with lock:
                (results if st_r == 201 and r_r.get("status") == "APPROVED" else errors).append((st_r, r_r))
    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    t0 = time.time()
    for t in threads: t.start()
    for t in threads: t.join()
    ok(len(results) == 80 and not errors, "كل الـ80 عملية الشراء المتزامنة نجحت",
       "ok=%d err=%d في %.1fs" % (len(results), len(errors), time.time() - t0))
    c = connect()
    stock_after = c.execute("SELECT stock FROM products WHERE id=?", (pid_conc,)).fetchone()[0]
    ok(stock_after == stock_before - 80, "المخزون منخفض بالضبط 80 (لا بيع زائد)",
       "%d → %d" % (stock_before, stock_after))
    balances = [c.execute("SELECT balance_piasters FROM card_details WHERE pan=?", (cc["pan"],)).fetchone()[0]
                for cc in conc_cards]
    ok(all(b == 50000 - exp_conc for b in balances),
       "كل بطاقة خُصم منها %.2f بالضبط ولا رصيد سالب" % (exp_conc / 100),
       "min=%s" % (min(balances) / 100))
    c.close()

    print("=== D) محاكاة مليون طلب + قياس قراءات المتجر ===")
    c = connect()
    t0 = time.time()
    uid_lo = c.execute("SELECT MIN(user_id) FROM cards").fetchone()[0]
    uid_hi = c.execute("SELECT MAX(user_id) FROM cards WHERE id<=20001").fetchone()[0]
    oid0 = c.execute("SELECT COALESCE(MAX(id),0) FROM orders").fetchone()[0]
    N = 1_000_000; CHUNK = 50_000
    for start in range(0, N, CHUNK):
        n = min(CHUNK, N - start)
        c.execute("BEGIN IMMEDIATE")
        ids = list(range(oid0 + start + 1, oid0 + start + n + 1))
        c.executemany("""INSERT INTO orders(id,user_id,product_id,quantity,subtotal_piasters,tax_piasters,
                         shipping_piasters,total_piasters,status,currency,tracking_token_hash)
                         VALUES(?,?, 'usb-c-hub-7in1',1,30000,1500,5000,36500,'PAID','EGP',?)""",
                      [(i, uid_lo + (i % 20000), hashlib.sha256(("SYN-%d" % i).encode()).hexdigest())
                       for i in ids])
        c.executemany("INSERT INTO order_items(order_id,product_id,quantity,unit_price_piasters,line_total_piasters) VALUES(?, 'usb-c-hub-7in1',1,30000,30000)",
                      [(i,) for i in ids])
        c.executemany("INSERT INTO order_shipping(order_id,full_name,phone,governorate,city,address) VALUES(?, 'عميل اصطناعي','01000000000','القاهرة','القاهرة','عنوان')",
                      [(i,) for i in ids])
        c.executemany("INSERT INTO order_events(order_id,status,actor_type,event_type) VALUES(?, 'PENDING','SYSTEM','ORDER_CREATED')",
                      [(i,) for i in ids])
        c.executemany("INSERT INTO order_events(order_id,status,actor_type,event_type) VALUES(?, 'PAID','SYSTEM','PAYMENT_CAPTURED')",
                      [(i,) for i in ids])
        c.commit()
    dt = time.time() - t0
    n_orders = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    ok(n_orders >= 1_000_000, "الطلبات الآن فوق المليون", "%s طلب في %.0fs (5 صفوف/طلب)" % (f"{n_orders:,}", dt))

    tokens = [track_token]
    times = []
    for i in range(99):
        tok = hashlib.sha256(("X%d" % i).encode()).hexdigest()  # wrong → 404 path timing
    for _ in range(100):
        t0 = time.perf_counter()
        try: anon.call("/api/orders/tracking", headers={"X-Tracking-Token": track_token})
        except Exception: pass
        times.append((time.perf_counter() - t0) * 1000)
    s_tr = stats_ms(times)
    ok(s_tr["p95"] < 50, "التتبع عبر 1M+ طلب سريع (HTTP كامل)", fmt(s_tr))

    t0 = time.perf_counter()
    for _ in range(5):
        st, lst = op.call("/api/admin/orders")
    admin_ms = (time.perf_counter() - t0) / 5
    ok(st == 200 and admin_ms < 500, "لوحة المشغّل عبر 1M+ طلب", "%.0fms" % (admin_ms * 1000))

    oid_real = c.execute("SELECT MIN(id) FROM order_items WHERE order_id<=20001").fetchone()[0]
    q = "SELECT oi.quantity, p.name FROM order_items oi JOIN products p ON p.id=oi.product_id WHERE oi.order_id=?"
    times = []
    for _ in range(100):
        t0 = time.perf_counter()
        c.execute(q, (oid_real,)).fetchall()
        times.append((time.perf_counter() - t0) * 1000)
    with_idx = stats_ms(times)
    c.execute("DROP INDEX idx_order_items_order"); c.commit()
    times = []
    for _ in range(100):
        t0 = time.perf_counter()
        c.execute(q, (oid_real,)).fetchall()
        times.append((time.perf_counter() - t0) * 1000)
    no_idx = stats_ms(times)
    c.execute("CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id)"); c.commit()
    ok(True, "عناصر الطلب مع الفهرس الجديد", fmt(with_idx))
    ok(True, "نفس الاستعلام بدون الفهرس (الكود القديم)", fmt(no_idx))
    speed = no_idx["p95"] / max(with_idx["p95"], 0.001)
    ok(speed > 10, "الفهرس الجديد أسرع ×%.0f (p95)" % speed, "هذه كانت ثغرة المتجر الوحيدة")

    print("=== E) السلامة المالية النهائية بعد كل العمليات ===")
    lc = banking.ledger_check()
    ok(lc["balanced"], "الدفتر المزدوج متوازن بعد: إصدار 20k + شراء + تزامن + استرداد",
       "balanced=%s" % lc["balanced"])
    sums = {r["currency"]: r["s"] for r in c.execute(
        "SELECT currency, SUM(balance_piasters) AS s FROM card_details GROUP BY currency")}
    float_bal = c.execute("""SELECT COALESCE(SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters
                            ELSE -e.amount_piasters END),0) FROM bank_entries e
                            JOIN bank_accounts a ON a.id=e.account_id WHERE a.code='SYS-CARDS'""").fetchone()[0]
    ok(sums.get("EGP", 0) == float_bal, "أرصدة البطاقات = حساب الطفو إلى القرش",
       "%s = %s" % (f"{sums.get('EGP', 0):,}", f"{float_bal:,}"))
    t0 = time.time()
    rec = banking.reconciliation()
    ok(rec["divergent_count"] == 0 and rec["cards_balanced"],
       "reconciliation كامل بدون أي انحراف في %.1fs" % (time.time() - t0),
       "matched=%s" % f"{rec['matched_count']:,}")
    c.close()
    httpd.shutdown()

    print("\n" + "=" * 60)
    print("النتيجة النهائية: %d ناجح / %d فاشل" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)

if __name__ == "__main__":
    main()
