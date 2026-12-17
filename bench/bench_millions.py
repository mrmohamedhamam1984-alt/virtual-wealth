#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Million-scale benchmark for the V0.6 bulk card issuance engine.

Usage:
  python3 bench_millions.py calibrate       # fresh tree + baseline + 10k + HTTP smoke test
  python3 bench_millions.py issue <n> <b>   # issue n cards in b batches of 100k
  python3 bench_millions.py verify          # verify integrity + read/write benchmarks + report
"""
import json, os, random, shutil, sqlite3, statistics, sys, threading, time
import urllib.request, urllib.error

ROOT = "/home/z/my-project/download/virtualnet-v06-millions"
TREE = "/tmp/vnet_millions"
BASE = "http://127.0.0.1:8765"
DB = os.path.join(TREE, "data", "virtualnet.sqlite3")
LOG = os.path.join(TREE, "bench_log.txt")
REPORT = "/home/z/my-project/download/benchmark-millions.txt"

SHIP = {"full_name": "عميل قياس", "phone": "01000001234", "governorate": "القاهرة",
        "city": "القاهرة", "address": "شارع القياس 1", "notes": ""}

def log(msg, also_report=None):
    print(msg, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(msg + "\n")
    if also_report:
        with open(REPORT, "a", encoding="utf-8") as f:
            f.write(also_report + "\n")

def http_call(path, data):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())

def pctl(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p / 100))]

def stats_ms(xs):
    return {"n": len(xs), "avg": round(statistics.mean(xs), 2), "p50": round(pctl(xs, 50), 2),
            "p95": round(pctl(xs, 95), 2), "max": round(max(xs), 2)}

def fmt_stats(s):
    return "avg=%.2fms p50=%.2fms p95=%.2fms max=%.2fms (n=%d)" % (s["avg"], s["p50"], s["p95"], s["max"], s["n"])

def boot():
    sys.path.insert(0, TREE)
    from virtualnet.db import init_db, connect, session
    import virtualnet.service as service
    import virtualnet.banking as banking
    import virtualnet.security as security
    init_db()
    return service, banking, security, connect, session

def setup_fresh():
    shutil.rmtree(TREE, ignore_errors=True)
    os.makedirs(TREE)
    for item in ("run.py", "virtualnet", "web"):
        src, dst = os.path.join(ROOT, item), os.path.join(TREE, item)
        (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, dst)
    with open(LOG, "w", encoding="utf-8") as f:
        f.write("=== VirtualNet V0.6 million-scale benchmark ===\n")

def sample_manifest(k, seed=42):
    """One-pass reservoir sample of k cards across all batch manifests."""
    rng = random.Random(seed)
    exports = os.path.join(TREE, "data", "exports")
    files = sorted(f for f in os.listdir(exports) if f.endswith(".jsonl"))
    sampled, seen = [], 0
    for fname in files:
        with open(os.path.join(exports, fname), encoding="utf-8") as f:
            for line in f:
                seen += 1
                if len(sampled) < k:
                    sampled.append(line)
                else:
                    j = rng.randint(0, seen - 1)
                    if j < k:
                        sampled[j] = line
    return [json.loads(l) for l in sampled]

# --------------------------------------------------------------- calibrate
def phase_calibrate():
    setup_fresh()
    service, banking, security, connect, session = boot()
    log("BASELINE (المسار الفردي القديم V0.5):")
    t0 = time.time()
    for i in range(200):
        service.issue_card_public("عميل فردي %d" % i, "0100000%04d" % i, "عنوان", "القاهرة", "القاهرة",
                                  100, "EGP", "VISA")
    dt = time.time() - t0
    log("  200 بطاقة في %.2fs = %.1f بطاقة/ث (%.1f ms/بطاقة)" % (dt, 200 / dt, dt / 200 * 1000))

    log("BULK المحسّن (معايرة 10,000):")
    t0 = time.time()
    r = service.issue_cards_bulk(10_000, balance=500, note="calibration")
    dt = time.time() - t0
    log("  10,000 بطاقة في %.2fs = %d بطاقة/ث (%.2f ms/بطاقة) — batch_id=%s" %
        (dt, 10000 / dt, dt / 10000 * 1000, r["batch_id"]))
    assert r["issued"] == 10_000 and len(r["sample"]) == 3

    # HTTP endpoint smoke test (real server thread, real route)
    from http.server import ThreadingHTTPServer
    import virtualnet.server as srvmod
    httpd = ThreadingHTTPServer(("127.0.0.1", 8765), srvmod.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    for _ in range(60):
        try:
            with urllib.request.urlopen(BASE + "/api/products", timeout=5) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.2)
    t0 = time.time()
    st, rj = http_call("/api/cards/bulk-issue", {"count": 2000, "balance": 500, "note": "http-smoke"})
    dt = time.time() - t0
    log("HTTP /api/cards/bulk-issue: status=%s issued=%s في %.2fs (%d بطاقة/ث) — sample PAN=%s" %
        (st, rj.get("issued"), dt, 2000 / max(dt, 1e-9), (rj.get("sample") or [{}])[0].get("pan")))
    st, rj2 = http_call("/api/cards/bulk-issue", {"count": 0})
    log("HTTP تحقق من صحة المدخلات: count=0 → status=%s (%s)" % (st, str(rj2.get("error"))[:60]))
    st, rj3 = http_call("/api/cards/bulk-issue", {"count": 20_000_000})
    log("HTTP سقف الحماية: count=20M → status=%s (%s)" % (st, str(rj3.get("error"))[:60]))
    httpd.shutdown()
    log("CALIBRATE DONE")

# ------------------------------------------------------------------ issue
def phase_issue(n, batches):
    service, banking, security, connect, session = boot()
    per = n // batches
    log("ISSUE: %d بطاقة في %d دفعات × %d" % (n, batches, per))
    total_t0 = time.time()
    rates = []
    for i in range(batches):
        t0 = time.time()
        r = service.issue_cards_bulk(per, balance=500, note="million-run")
        dt = time.time() - t0
        rates.append(per / dt)
        log("  batch %d/%d: %d بطاقة في %.2fs = %d بطاقة/ث (cumulative elapsed %.0fs)" %
            (i + 1, batches, r["issued"], dt, per / dt, time.time() - total_t0))
    dt = time.time() - total_t0
    log("ISSUE DONE: %d بطاقة في %.1fs = %d بطاقة/ث متوسط" % (n, dt, n / dt))

# ------------------------------------------------------------------ verify
def phase_verify():
    service, banking, security, connect, session = boot()
    report = []
    rep = lambda s: report.append(s)

    c = connect()
    n_cards = c.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
    n_det = c.execute("SELECT COUNT(*) FROM card_details").fetchone()[0]
    n_users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    n_cust = c.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
    n_pan = c.execute("SELECT COUNT(DISTINCT pan) FROM card_details").fetchone()[0]
    n_ledger = c.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
    sums = {r["currency"]: r["s"] for r in c.execute(
        "SELECT currency, SUM(balance_piasters) AS s FROM card_details GROUP BY currency")}
    jcount = c.execute("SELECT COUNT(*) FROM bank_journals").fetchone()[0]
    ecount = c.execute("SELECT COUNT(*) FROM bank_entries").fetchone()[0]

    print("\n=== 1) حجم البيانات الفعلي ===")
    rep("=== 1) حجم البيانات الفعلي ===")
    for line in [
        "البطاقات: %s (card_details=%s، PAN فريدة=%s)" % (f"{n_cards:,}", f"{n_det:,}", f"{n_pan:,}"),
        "العملاء/المستخدمون: %s مستخدم، %s عميل" % (f"{n_users:,}", f"{n_cust:,}"),
        "صفوف كشوف العملاء (ledger): %s" % f"{n_ledger:,}",
        "قيود البنك: %s قيد فقط و %s طرف (القيود المجمعة تعمل)" % (f"{jcount:,}", f"{ecount:,}"),
    ]:
        print("  " + line); rep("  " + line)
    assert n_cards == n_det == n_pan, "PAN duplication!"

    print("\n=== 2) مطابقة البنك: أرصدة البطاقات = حساب الطفو ===")
    rep("=== 2) مطابقة البنك: أرصدة البطاقات = حساب الطفو ===")
    ok_all = True
    for cur, code in (("EGP", "SYS-CARDS"), ("USD", "SYS-CARDS-USD")):
        float_bal = c.execute("""SELECT COALESCE(SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters
                                                  ELSE -e.amount_piasters END),0)
                                 FROM bank_entries e JOIN bank_accounts a ON a.id=e.account_id
                                 WHERE a.code=?""", (code,)).fetchone()[0]
        card_bal = sums.get(cur, 0)
        line = "  %s: بطاقات=%s مقابل طفو=%s → %s" % (cur, f"{card_bal:,}", f"{float_bal:,}",
                                                     "مطابق تماماً" if card_bal == float_bal else "اختلاف!")
        print(line); rep(line)
        ok_all &= card_bal == float_bal
    assert ok_all

    print("\n=== 3) سلامة الدفتر المزدوج (ledger_check) عند المليون ===")
    rep("=== 3) سلامة الدفتر المزدوج (ledger_check) عند المليون ===")
    t0 = time.time()
    lc = banking.ledger_check()
    line = "  balanced=%s في %.2fs (قيود متوازنة، لا حساب عميل سالب، مجموع الأرصدة=0)" % (
        lc["balanced"], time.time() - t0)
    print(line); rep(line)
    assert lc["balanced"]

    print("\n=== 4) استقلالية البطاقات عند المليون (عينة عشوائية 2000 من المانيفست) ===")
    rep("=== 4) استقلالية البطاقات عند المليون (عينة عشوائية 2000 من المانيفست) ===")
    all_sample = sample_manifest(2200)
    sample = all_sample[:2000]
    pay_cards = all_sample[2000:2100]
    wrong_user = 0
    bad_cvv = 0
    luhn_bad = 0
    for s in sample:
        row = c.execute("""SELECT k.user_id, k.brand, d.cvv_hash, d.expiry, d.balance_piasters
                           FROM cards k JOIN card_details d ON d.card_id=k.id WHERE d.pan=?""",
                        (s["pan"],)).fetchone()
        if not row or row["user_id"] != s["customer"]["user_id"]:
            wrong_user += 1; continue
        if not security.verify_secret(s["cvv"], row["cvv_hash"]):
            bad_cvv += 1
        digits = s["pan"]
        t = 0
        for i, ch in enumerate(reversed(digits)):
            d = int(ch)
            if i % 2 == 1:
                d *= 2
                if d > 9: d -= 9
            t += d
        if t % 10 != 0 or len(digits) != 16:
            luhn_bad += 1
    owns = c.execute("""SELECT COUNT(*) FROM (SELECT user_id FROM cards WHERE id IN (%s)
                        GROUP BY user_id HAVING COUNT(*)>1)""" %
                     ",".join("?" * len(sample)), [s["card_id"] for s in sample]).fetchone()[0]
    lines = [
        "  2000 بطاقة عشوائية: PAN صحيحة Luhn=%d/2000، CVV مطابقة للتجزئة=%d، مالك كل بطاقة صحيح، بطاقة/عميل=1" %
        (2000 - luhn_bad, len(sample) - bad_cvv),
        "  عملاء متعددو البطاقات في العينة: %d (كل بطاقة لعميل مستقل)" % owns,
    ]
    for line in lines: print(line); rep(line)
    assert bad_cvv == 0 and luhn_bad == 0 and wrong_user == 0 and owns == 0

    # recovery token works for a bulk card
    s0 = sample[0]
    rec = service.lookup_cards(s0["recovery_token"])
    assert rec["cards"] and rec["cards"][0]["balance"], "bulk recovery failed"
    print("  استعادة بطاقة دفعة برمز الاستعادة: تعمل (balance=%s)" % rec["cards"][0]["balance"])
    rep("  استعادة بطاقة دفعة برمز الاستعادة: تعمل")

    print("\n=== 5) سرعة البحث عند مليون صف (قراءة) ===")
    rep("=== 5) سرعة البحث عند مليون صف (قراءة) ===")
    times = []
    with session() as sc:
        for s in sample[:300]:
            t0 = time.perf_counter()
            service._resolve_card_public(sc, s["pan"], s["cvv"], s["expiry"])
            times.append((time.perf_counter() - t0) * 1000)
    s_lookup = stats_ms(times)
    line = "  التحقق الكامل من البطاقة (PAN+CVV+expiry): " + fmt_stats(s_lookup)
    print(line); rep("  " + line)
    assert s_lookup["p95"] < 5, "lookup too slow"

    uid0 = s0["customer"]["user_id"]
    times = []
    for _ in range(20):
        t0 = time.perf_counter()
        service.get_cards(uid0)
        times.append((time.perf_counter() - t0) * 1000)
    with_idx = stats_ms(times)
    c.execute("DROP INDEX idx_cards_user"); c.commit()
    times = []
    for _ in range(20):
        t0 = time.perf_counter()
        service.get_cards(uid0)
        times.append((time.perf_counter() - t0) * 1000)
    no_idx = stats_ms(times)
    c.execute("CREATE INDEX IF NOT EXISTS idx_cards_user ON cards(user_id)"); c.commit()
    lines = [
        "  بطاقات عميل مع فهرس user_id: " + fmt_stats(with_idx),
        "  نفس الاستعلام بدون الفهرس (محاكاة الكود القديم): " + fmt_stats(no_idx),
        "  الفهرس أسرع ×%.0f — هذا سبب تعطيل الملايين بدون فهارس" % (no_idx["p50"] / max(with_idx["p50"], 1e-6)),
    ]
    for line in lines: print(line); rep("  " + line)

    print("\n=== 6) الشراء الفعلي بالبطاقات عند المليون (كتابة كاملة) ===")
    rep("=== 6) الشراء الفعلي بالبطاقات عند المليون (كتابة كاملة) ===")
    run_id = str(int(time.time()))
    # Pick FRESH cards by their actual DB balance (50000 piasters = 500 EGP):
    # check each sampled manifest card via the indexed PAN lookup.
    by_pan = {s["pan"]: s for s in all_sample}
    fresh = []
    for p in by_pan:
        row = c.execute("SELECT balance_piasters FROM card_details WHERE pan=?", (p,)).fetchone()
        if row and row[0] == 50000:
            fresh.append(p)
    pay_list = [by_pan[p] for p in fresh]
    assert len(pay_list) >= 101, "not enough fresh cards for section 6"
    pay_cards = pay_list[:100]
    times = []
    refs = []
    # power-bank-20k: 350 EGP + 17.50 tax + 50 shipping = 417.50, stock 150
    for i, s in enumerate(pay_cards):
        t0 = time.perf_counter()
        r = service.checkout_pay([{"product_id": "power-bank-20k", "quantity": 1}], SHIP,
                                 s["pan"], s["cvv"], s["expiry"],
                                 "BENCH-%s-PAY-%d" % (run_id, i))
        times.append((time.perf_counter() - t0) * 1000)
        assert r["status"] == "APPROVED" and r["card_balance_after"] == "82.50 ج.م", r
        refs.append(r["reference"])
    s_pay = stats_ms(times)
    line = "  100 عملية شراء حقيقية (مقبولة، خصم 417.50 من 500): " + fmt_stats(s_pay)
    print(line); rep("  " + line)

    # insufficient balance still enforced at million scale: fresh card (500 EGP)
    # vs a 10-unit basket (3,725 EGP required) → 402
    fail_card = pay_list[100]
    t0 = time.perf_counter()
    try:
        service.checkout_pay([{"product_id": "power-bank-20k", "quantity": 10}], SHIP,
                             fail_card["pan"], fail_card["cvv"], fail_card["expiry"],
                             "BENCH-%s-FAIL-1" % run_id)
        raise AssertionError("should have failed")
    except service.InsufficientFunds as err:
        dt = (time.perf_counter() - t0) * 1000
        fail_msg = str(err)
    line = "  رفض الرصيد غير الكافٍ عند المليون: 402 خلال %.2fms — %s" % (dt, fail_msg[:60])
    print(line); rep("  " + line)

    print("\n=== 7) reconciliation المحسّنة عند مليون+ عميل ===")
    rep("=== 7) reconciliation المحسّنة عند مليون+ عميل ===")
    t0 = time.time()
    rec = banking.reconciliation()
    dt = time.time() - t0
    lines = [
        "  users=%s، matched=%s، divergent=%s، cards_balanced=%s — في %.1fs" %
        (f"{len(rec['items']):,}", f"{rec['matched_count']:,}", rec["divergent_count"],
         rec["cards_balanced"], dt),
    ]
    for line in lines: print(line); rep(line)
    assert rec["divergent_count"] == 0 and rec["cards_balanced"] and dt < 60

    db_size = os.path.getsize(DB)
    wal = os.path.getsize(DB + "-wal") if os.path.exists(DB + "-wal") else 0
    exports = sum(os.path.getsize(os.path.join(TREE, "data", "exports", f))
                  for f in os.listdir(os.path.join(TREE, "data", "exports")))
    print("\n=== 8) الأحجام على القرص ===")
    rep("=== 8) الأحجام على القرص ===")
    lines = [
        "  قاعدة البيانات: %.2f GB (WAL=%d KB) — مليون بطاقة كاملة" % (db_size / 1e9, wal // 1024),
        "  ملفات أسرار البطاقات (JSONL): %.1f MB" % (exports / 1e6),
    ]
    for line in lines: print(line); rep(line)
    c.close()

    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    print("\nVERIFY DONE — التقرير محفوظ في " + REPORT)

if __name__ == "__main__":
    phase = sys.argv[1]
    if phase == "calibrate":
        phase_calibrate()
    elif phase == "issue":
        phase_issue(int(sys.argv[2]), int(sys.argv[3]))
    elif phase == "verify":
        phase_verify()
    else:
        raise SystemExit("unknown phase")
