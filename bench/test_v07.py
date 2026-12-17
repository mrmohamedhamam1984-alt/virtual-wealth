#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VirtualNet V0.7 — recovered-card management + card production test suite.

Phases (all over HTTP against a fresh tree):
  A) recovery view + desk recharge (balanced double-entry funding)
  B) validation errors (bad token, bad amounts)
  C) checkout with the topped-up card still works
  D) cancellation: freeze, payment rejected, re-charge rejected, double-cancel
  E) card production: operator-only bulk issuance + batches console
  F) repeat purchases (continue shopping) + final ledger integrity
"""
import json, os, shutil, sys, threading, time
import urllib.request, urllib.error

ROOT = os.environ.get("VNET_ROOT", "/home/z/my-project/download/virtualnet-v06-millions")
TREE = "/tmp/vnet_v07"
PORT = 8767
BASE = "http://127.0.0.1:%d" % PORT
SHIP = {"full_name": "عميل V0.7", "phone": "01000777000",
        "governorate": "القاهرة", "city": "القاهرة", "address": "شارع التحسين 7", "notes": ""}

PASS = FAIL = 0
def ok(cond, label, extra=""):
    global PASS, FAIL
    if cond: PASS += 1; print("  PASS  %s%s" % (label, (" — " + str(extra)) if extra else ""))
    else:    FAIL += 1; print("  FAIL  %s%s" % (label, (" — " + str(extra)) if extra else ""))

def unfmt(s):
    """'4,400.00 ج.م' / '$44.00' -> float in major units."""
    s = str(s).replace("ج.م", "").replace("$", "").replace(",", "").strip()
    return float(s)

class Client:
    def __init__(self, base): self.base = base; self.cookie = None
    def call(self, path, data=None, headers=None):
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(self.base + path, data=body,
                                     method="POST" if body is not None else "GET")
        req.add_header("Content-Type", "application/json")
        if self.cookie: req.add_header("Cookie", self.cookie)
        for k, v in (headers or {}).items(): req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                sc = r.headers.get("Set-Cookie")
                if sc and "vnet_session=" in sc and "Max-Age=0" not in sc:
                    self.cookie = sc.split(";")[0]
                return r.status, json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try: return e.code, json.loads(raw)
            except Exception: return e.code, {"raw": raw[:200]}

def main():
    shutil.rmtree(TREE, ignore_errors=True)
    os.makedirs(TREE)
    for item in ("run.py", "virtualnet", "web"):
        src = os.path.join(ROOT, item)
        (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, os.path.join(TREE, item))
    sys.path.insert(0, TREE)
    from virtualnet.db import init_db
    import virtualnet.service as service
    import virtualnet.banking as banking
    init_db()
    boot_token = service.create_operator_bootstrap_token()
    from http.server import ThreadingHTTPServer
    import virtualnet.server as srvmod
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), srvmod.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    anon, op = Client(BASE), Client(BASE)
    for _ in range(60):
        try:
            if anon.call("/api/products")[0] == 200: break
        except Exception: time.sleep(0.2)

    print("=== A) الاستعادة والشحن (V0.7) ===")
    st, card = anon.call("/api/cards/public-issue",
                         {"full_name": "عميل الاستعادة", "phone": "01000777000", "address": "عنوان",
                          "governorate": "القاهرة", "city": "القاهرة",
                          "balance": 300, "currency": "EGP", "brand": "VISA"})
    ok(st == 201 and bool(card.get("recovery_token")), "إصدار بطاقة عامة برصيد 300 ج.م", "HTTP %d" % st)
    rec = card["recovery_token"]
    st, r = anon.call("/api/cards/recover", {"recovery_token": rec})
    c0 = (r.get("cards") or [{}])[0]
    ok(st == 200 and c0.get("status") == "ACTIVE" and c0.get("pan") == card["pan"]
       and c0.get("currency") == "EGP", "الاستعادة تعرض البطاقة كاملة (رقم/حالة/عملة)",
       str(c0.get("balance")))
    st, t = anon.call("/api/cards/public-topup", {"recovery_token": rec, "amount": 250})
    ok(st == 200 and abs(unfmt(t.get("balance", "0")) - 550.0) < 0.01,
       "شحن المكتب +250 → 550.00", t.get("balance"))
    ok(str(t.get("reference", "")).startswith("CTOP-P-"), "قيد تمويل متوازن بمرجع CTOP-P",
       t.get("reference"))
    st, r = anon.call("/api/cards/recover", {"recovery_token": rec})
    ok(abs(unfmt((r.get("cards") or [{}])[0].get("balance", "0")) - 550.0) < 0.01,
       "إعادة العرض تُظهر الرصيد بعد الشحن")
    ok(banking.ledger_check()["balanced"], "الدفتر المزدوج متوازن بعد التمويل")

    print("=== B) أخطاء التحقق ===")
    st, _ = anon.call("/api/cards/public-topup", {"recovery_token": "x" * 40, "amount": 100})
    ok(st == 400, "رفض شحن برمز استعادة خاطئ", "HTTP %d" % st)
    st, _ = anon.call("/api/cards/public-topup", {"recovery_token": rec, "amount": 0})
    ok(st == 400, "رفض مبلغ شحن غير صالح (صفر)", "HTTP %d" % st)

    print("=== C) الشراء بالبطاقة المشحونة ===")
    st, ps = anon.call("/api/products")
    pid = ps[0]["id"]
    price = int(ps[0].get("price_piasters", round(float(ps[0]["price"]) * 100)))
    sub = price
    total = sub + int(round(sub * 0.05)) + 5000
    st, t2 = anon.call("/api/cards/public-topup", {"recovery_token": rec, "amount": 1000})
    bal_before = unfmt(t2["balance"])
    st, pay = anon.call("/api/checkout/pay",
                        {"items": [{"product_id": pid, "quantity": 1}], "shipping": SHIP,
                         "pan": card["pan"], "cvv": card["cvv"], "expiry": card["expiry"],
                         "idempotency_key": "V07-PAY-1"})
    ok(st == 201 and pay.get("status") == "APPROVED", "شراء ناجح بالبطاقة المستعادة",
       str(pay.get("total")))
    ok(abs(unfmt(pay.get("card_balance_after", "0")) - (bal_before - total / 100.0)) < 0.01,
       "رصيد البطاقة بعد الدفع صحيح", pay.get("card_balance_after"))
    ok(banking.ledger_check()["balanced"], "الدفتر متوازن بعد الدفع")

    print("=== D) الإلغاء والتجميد ===")
    st, cx = anon.call("/api/cards/public-cancel", {"recovery_token": rec})
    ok(st == 200 and cx.get("status") == "CANCELLED", "إلغاء البطاقة ينجح", str(cx.get("frozen_balance")))
    ok(abs(unfmt(cx.get("frozen_balance", "0")) - (bal_before - total / 100.0)) < 0.01,
       "الرصيد المجمّد مطابق للمتبقي", cx.get("frozen_balance"))
    st, _ = anon.call("/api/checkout/pay",
                      {"items": [{"product_id": pid, "quantity": 1}], "shipping": SHIP,
                       "pan": card["pan"], "cvv": card["cvv"], "expiry": card["expiry"],
                       "idempotency_key": "V07-PAY-2"})
    ok(st == 400, "رفض الدفع بالبطاقة الملغاة", "HTTP %d" % st)
    st, _ = anon.call("/api/cards/public-topup", {"recovery_token": rec, "amount": 100})
    ok(st == 400, "رفض شحن بطاقة ملغاة", "HTTP %d" % st)
    st, _ = anon.call("/api/cards/public-cancel", {"recovery_token": rec})
    ok(st == 400, "رفض الإلغاء المزدوج", "HTTP %d" % st)
    st, r = anon.call("/api/cards/recover", {"recovery_token": rec})
    ok((r.get("cards") or [{}])[0].get("status") == "CANCELLED", "الاستعادة تُظهر الحالة ملغاة")

    print("=== E) إنتاج البطاقات (للمشغّل فقط) ===")
    st, _ = anon.call("/api/cards/bulk-issue", {"count": 1})
    ok(st == 401, "رفض الإصدار الدفعي للمجهول (عملية مكتب خلفي)", "HTTP %d" % st)
    st, _ = anon.call("/api/admin/batches")
    ok(st == 401, "رفض قائمة الدفعات للمجهول", "HTTP %d" % st)
    st, rr = op.call("/api/operator/setup", {"token": boot_token, "username": "op_v07",
                                             "password": "V07Operator!2026"})
    ok(st == 200 and rr.get("ok"), "إعداد المشغّل", "HTTP %d" % st)
    st, bulk = op.call("/api/cards/bulk-issue",
                       {"count": 120, "balance": 50, "currency": "EGP", "brand": "VISA",
                        "note": "دفعة اختبار V0.7"})
    ok(st == 201 and bulk.get("issued") == 120, "إصدار دفعة 120 بطاقة من لوحة المشغّل",
       str(bulk.get("issued")))
    st, bl = op.call("/api/admin/batches")
    top = (bl.get("batches") or [{}])[0]
    ok(st == 200 and top.get("issued") == 120 and top.get("balance_minor") == 5000
       and top.get("brand") == "VISA", "لوحة الدفعات تعرض الدفعة بتفاصيلها",
       "issued=%s balance_minor=%s" % (top.get("issued"), top.get("balance_minor")))
    ok(banking.ledger_check()["balanced"], "الدفتر متوازن بعد تمويل الدفعة")

    print("=== F) الشراء المتكرر (مواصلة التسوق) ===")
    st, card2 = anon.call("/api/cards/public-issue",
                          {"full_name": "عميل التسوق المتكرر", "phone": "01000777001", "address": "عنوان",
                           "governorate": "الجيزة", "city": "الجيزة",
                           "balance": 3000, "currency": "EGP", "brand": "MASTERCARD"})
    ok(st == 201, "بطاقة ثانية برصيد 3000", "HTTP %d" % st)
    pid2 = ps[1]["id"] if len(ps) > 1 else pid
    price2 = int(ps[1].get("price_piasters", round(float(ps[1]["price"]) * 100))) if len(ps) > 1 else price
    total2 = price2 + int(round(price2 * 0.05)) + 5000
    st, p1 = anon.call("/api/checkout/pay",
                       {"items": [{"product_id": pid, "quantity": 1}], "shipping": SHIP,
                        "pan": card2["pan"], "cvv": card2["cvv"], "expiry": card2["expiry"],
                        "idempotency_key": "V07-PAY-3"})
    ok(st == 201 and p1.get("status") == "APPROVED", "الشراء الأول ينتهي بنجاح", str(p1.get("total")))
    st, p2 = anon.call("/api/checkout/pay",
                       {"items": [{"product_id": pid2, "quantity": 1}], "shipping": SHIP,
                        "pan": card2["pan"], "cvv": card2["cvv"], "expiry": card2["expiry"],
                        "idempotency_key": "V07-PAY-4"})
    ok(st == 201 and p2.get("status") == "APPROVED", "مواصلة التسوق وشراء منتج آخر ينتهي بنجاح",
       str(p2.get("total")))
    ok(abs(unfmt(p2.get("card_balance_after", "0")) - (3000 - (total + total2) / 100.0)) < 0.01,
       "رصيد البطاقة يعكس الشراءين معاً", p2.get("card_balance_after"))
    ok(banking.ledger_check()["balanced"], "الدفتر متوازن في النهاية (صفر انحراف)")

    print("=== G) ربط اسم حامل البطاقة ===")
    ok(card.get("customer", {}).get("full_name") == "عميل الاستعادة",
       "الاسم المُدخل محفوظ ويُعاد مع البطاقة", str(card.get("customer", {}).get("full_name")))
    st, k1 = anon.call("/api/cards/public-issue",
                       {"full_name": "المالك الأصلي", "phone": "01000777002", "address": "عنوان",
                        "governorate": "القاهرة", "city": "القاهرة",
                        "balance": 100, "currency": "EGP", "brand": "VISA"})
    ok(st == 201 and k1.get("customer", {}).get("full_name") == "المالك الأصلي",
       "إصدار أول باسم المالك الأصلي", "HTTP %d" % st)
    st, k2 = anon.call("/api/cards/public-issue",
                       {"full_name": "المالك المحدَّث", "phone": "01000777002", "address": "عنوان جديد",
                        "governorate": "الجيزة", "city": "الجيزة",
                        "balance": 100, "currency": "EGP", "brand": "VISA"})
    ok(st == 201 and k2.get("customer", {}).get("full_name") == "المالك المحدَّث",
       "نفس الهاتف باسم جديد → تحديث سجل العميل (KYC بالأحدث)",
       str(k2.get("customer", {}).get("full_name")))
    st, r = anon.call("/api/cards/recover", {"recovery_token": k2["recovery_token"]})
    ok((r.get("cards") or [{}])[0].get("full_name") == "المالك المحدَّث",
       "الاستعادة تعرض اسم الحامل الصحيح (لا اسم عميل آخر)")
    ok(banking.ledger_check()["balanced"], "الدفتر ما زال متوازناً بعد إصدارات الاختبار")

    print("\n" + "=" * 60)
    print("النتيجة النهائية: %d ناجح / %d فاشل" % (PASS, FAIL))
    return 1 if FAIL else 0

if __name__ == "__main__":
    sys.exit(main())
