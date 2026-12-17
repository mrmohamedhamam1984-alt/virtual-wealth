"""HTTP-level tests for the V0.2 Stage 2 banking endpoints.

Runs the real ``server.Handler`` on an ephemeral port against a temporary
database and drives it with plain HTTP requests (no third-party client).
"""
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from virtualnet import db, server, service


class HttpBankingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._old_paths = (db.DATA, db.DB_PATH)
        db.DATA = Path(cls._tmp.name)
        db.DB_PATH = Path(cls._tmp.name) / "http.sqlite3"
        db.init_db()
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        server.SESSIONS.clear()
        db.DATA, db.DB_PATH = cls._old_paths
        cls._tmp.cleanup()

    # -- helpers ----------------------------------------------------------
    def call(self, method, path, body=None, cookie=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        try:
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            set_cookie = resp.getheader("Set-Cookie")
            status = resp.status
        finally:
            conn.close()
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            data = raw.decode("utf-8", "replace")
        return status, data, set_cookie

    def register(self, prefix="httpuser"):
        type(self)._seq += 1
        username = "%s%d" % (prefix, self._seq)
        status, data, set_cookie = self.call(
            "POST", "/api/register", {"username": username, "password": "secret123"}
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        cookie = set_cookie.split(";")[0]
        self.assertTrue(cookie.startswith("vnet_session="))
        return cookie, data["user_id"]

    def topup(self, cookie, amount):
        status, data, _ = self.call("POST", "/api/wallets/topup", {"amount": amount}, cookie)
        self.assertEqual(status, 200, data)
        return data

    # -- tests ------------------------------------------------------------
    def test_01_banking_endpoints_require_login(self):
        for path in ("/api/banking/account", "/api/banking/entries", "/api/banking/statement",
                     "/api/banking/limits", "/api/banking/audit", "/api/banking/risk-alerts",
                     "/api/banking/ledger-check", "/api/banking/reconciliation"):
            status, data, _ = self.call("GET", path)
            self.assertEqual(status, 401, path)
            self.assertIn("error", data)
        status, data, _ = self.call("POST", "/api/banking/transfer", {"target_user_id": 1, "amount": 1})
        self.assertEqual(status, 401, data)

    def test_02_register_creates_bank_account(self):
        cookie, uid = self.register()
        status, me, _ = self.call("GET", "/api/me", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(me["user_id"], uid)
        self.assertEqual(me["wallet"], 0)
        status, acc, _ = self.call("GET", "/api/banking/account", cookie=cookie)
        self.assertEqual(status, 200, acc)
        self.assertEqual(acc["account"]["code"], "USR-%08d" % uid)
        self.assertEqual(acc["account"]["account_type"], "CUSTOMER")
        self.assertEqual(acc["balance_piasters"], 0)
        self.assertEqual(acc["available_piasters"], 0)
        self.assertEqual(acc["holds"], [])
        # duplicate username / short password -> 400 (not 500)
        status, data, _ = self.call(
            "POST", "/api/register", {"username": "httpuser%d" % self._seq, "password": "secret123"}
        )
        self.assertEqual(status, 400, data)
        status, data, _ = self.call(
            "POST", "/api/register", {"username": "shortpw%d" % self._seq, "password": "123"}
        )
        self.assertEqual(status, 400, data)

    def test_03_topup_updates_wallet_and_bank_ledger(self):
        cookie, uid = self.register()
        res = self.topup(cookie, 500)
        self.assertEqual(res["balance"], 500.0)
        self.assertTrue(res["reference"].startswith("TOP-"))
        status, acc, _ = self.call("GET", "/api/banking/account", cookie=cookie)
        self.assertEqual(acc["balance_piasters"], 50000)
        self.assertEqual(acc["available_piasters"], 50000)
        status, entries, _ = self.call("GET", "/api/banking/entries", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "TOPUP")
        self.assertEqual(entries[0]["side"], "CREDIT")
        self.assertEqual(entries[0]["amount_piasters"], 50000)
        status, ledger, _ = self.call("GET", "/api/ledger", cookie=cookie)
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0]["kind"], "TOPUP")
        # invalid top-up input -> 400
        status, data, _ = self.call("POST", "/api/wallets/topup", {"amount": -5}, cookie)
        self.assertEqual(status, 400)

    def test_04_transfer_endpoint_fee_and_idempotency(self):
        alice_cookie, alice_id = self.register("alice")
        bob_cookie, bob_id = self.register("bob")
        self.topup(alice_cookie, 500)
        status, r1, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 100, "op_key": "HTTP-TRF-1"}, alice_cookie,
        )
        self.assertEqual(status, 200, r1)
        self.assertFalse(r1["duplicate"])
        self.assertEqual(r1["amount_piasters"], 10000)
        self.assertEqual(r1["fee_piasters"], 100)
        self.assertEqual(r1["total_debit_piasters"], 10100)
        self.assertEqual(r1["balance_piasters"], 39900)
        # replay with the same op_key returns the original result
        status, r2, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 100, "op_key": "HTTP-TRF-1"}, alice_cookie,
        )
        self.assertEqual(status, 200, r2)
        self.assertTrue(r2["duplicate"])
        self.assertEqual(r2["journal_id"], r1["journal_id"])
        # bob sees the credited amount, alice's wallet mirrors the ledger
        status, bob_acc, _ = self.call("GET", "/api/banking/account", cookie=bob_cookie)
        self.assertEqual(bob_acc["balance_piasters"], 10000)
        status, alice_me, _ = self.call("GET", "/api/me", cookie=alice_cookie)
        self.assertEqual(alice_me["wallet"], 399.0)
        status, entries, _ = self.call("GET", "/api/banking/entries", cookie=alice_cookie)
        kinds = [e["kind"] for e in entries]
        self.assertEqual(kinds.count("TRANSFER"), 1)
        self.assertEqual(entries[0]["kind"], "TRANSFER")
        self.assertEqual(entries[0]["side"], "DEBIT")
        self.assertEqual(entries[0]["amount_piasters"], 10100)

    def test_05_hold_lifecycle_endpoints(self):
        cookie, uid = self.register("holder")
        self.topup(cookie, 500)
        status, h1, _ = self.call(
            "POST", "/api/banking/authorize",
            {"amount": 100, "description": "حجز HTTP", "op_key": "HTTP-H1"}, cookie,
        )
        self.assertEqual(status, 200, h1)
        self.assertEqual(h1["status"], "ACTIVE")
        self.assertEqual(h1["balance_piasters"], 50000)
        self.assertEqual(h1["held_piasters"], 10000)
        self.assertEqual(h1["available_piasters"], 40000)
        status, v1, _ = self.call("POST", "/api/banking/void", {"op_key": "HTTP-H1"}, cookie)
        self.assertEqual(status, 200, v1)
        self.assertEqual(v1["status"], "VOID")
        self.assertEqual(v1["held_piasters"], 0)
        self.assertEqual(v1["available_piasters"], 50000)
        # authorize then capture moves funds to merchant clearing and mirrors the wallet
        status, h2, _ = self.call(
            "POST", "/api/banking/authorize",
            {"amount": 100, "description": "حجز HTTP", "op_key": "HTTP-H2"}, cookie,
        )
        self.assertEqual(status, 200, h2)
        status, c2, _ = self.call("POST", "/api/banking/capture", {"op_key": "HTTP-H2"}, cookie)
        self.assertEqual(status, 200, c2)
        self.assertEqual(c2["status"], "CAPTURED")
        self.assertEqual(c2["balance_piasters"], 40000)
        self.assertEqual(c2["held_piasters"], 0)
        self.assertIsNotNone(c2["journal_id"])
        status, me, _ = self.call("GET", "/api/me", cookie=cookie)
        self.assertEqual(me["wallet"], 400.0)
        # capturing a voided hold is a 400, not a 500
        status, data, _ = self.call("POST", "/api/banking/capture", {"op_key": "HTTP-H1"}, cookie)
        self.assertEqual(status, 400, data)
        # capturing an unknown hold is a 400
        status, data, _ = self.call("POST", "/api/banking/capture", {"op_key": "NOPE"}, cookie)
        self.assertEqual(status, 400, data)

    def test_06_statement_limits_audit_and_risk_endpoints(self):
        cookie, uid = self.register("stmt")
        self.topup(cookie, 500)
        status, h, _ = self.call(
            "POST", "/api/banking/authorize",
            {"amount": 100, "description": "x", "op_key": "HTTP-H6"}, cookie,
        )
        self.assertEqual(status, 200)
        status, c, _ = self.call("POST", "/api/banking/capture", {"op_key": "HTTP-H6"}, cookie)
        self.assertEqual(status, 200)

        status, st, _ = self.call("GET", "/api/banking/statement", cookie=cookie)
        self.assertEqual(status, 200, st)
        self.assertEqual(st["opening_piasters"], 0)
        self.assertEqual(st["closing_piasters"], 40000)
        self.assertEqual(st["total_credit_piasters"], 50000)
        self.assertEqual(st["total_debit_piasters"], 10000)
        self.assertEqual([e["kind"] for e in st["entries"]], ["TOPUP", "HOLD_CAPTURE"])
        self.assertEqual(st["entries"][1]["balance_after_piasters"], 40000)

        status, st2, _ = self.call("GET", "/api/banking/statement?from=2999-01-01", cookie=cookie)
        self.assertEqual(status, 200, st2)
        self.assertEqual(st2["opening_piasters"], 40000)
        self.assertEqual(st2["entries_count"], 0)
        self.assertEqual(st2["closing_piasters"], 40000)
        status, bad, _ = self.call("GET", "/api/banking/statement?from=not-a-date", cookie=cookie)
        self.assertEqual(status, 400, bad)
        status, bad, _ = self.call(
            "GET", "/api/banking/statement?from=2999-01-02&to=2999-01-01", cookie=cookie
        )
        self.assertEqual(status, 400, bad)

        status, lim, _ = self.call("GET", "/api/banking/limits", cookie=cookie)
        self.assertEqual(status, 200, lim)
        self.assertEqual(lim["transfer_max_piasters"], 500000)
        self.assertEqual(lim["transfer_daily_limit_piasters"], 1000000)
        self.assertEqual(lim["topup_daily_limit_piasters"], 2000000)
        self.assertEqual(lim["topup_used_today_piasters"], 50000)
        self.assertEqual(lim["transfer_used_today_piasters"], 0)
        self.assertEqual(lim["transfer_fee"]["min_piasters"], 100)

        status, audit, _ = self.call("GET", "/api/banking/audit", cookie=cookie)
        self.assertEqual(status, 200, audit)
        self.assertEqual([a["action"] for a in audit], ["HOLD_CAPTURE", "HOLD_AUTHORIZE", "TOPUP"])
        self.assertEqual(audit[0]["balance_before_piasters"], 50000)
        self.assertEqual(audit[0]["balance_after_piasters"], 40000)
        status, audit1, _ = self.call("GET", "/api/banking/audit?limit=1", cookie=cookie)
        self.assertEqual(len(audit1), 1)

        status, alerts, _ = self.call("GET", "/api/banking/risk-alerts", cookie=cookie)
        self.assertEqual(status, 200, alerts)
        self.assertEqual(alerts, [])

        status, bad, _ = self.call("GET", "/api/banking/entries?limit=abc", cookie=cookie)
        self.assertEqual(status, 400, bad)
        status, bad, _ = self.call("GET", "/api/orders/999999", cookie=cookie)
        self.assertEqual(status, 400, bad)
        status, bad, _ = self.call("GET", "/api/nope", cookie=cookie)
        self.assertEqual(status, 404, bad)

    def test_07_ledger_check_and_reconciliation_endpoints(self):
        cookie, uid = self.register("recon")
        self.topup(cookie, 200)
        status, chk, _ = self.call("GET", "/api/banking/ledger-check", cookie=cookie)
        self.assertEqual(status, 200, chk)
        self.assertTrue(chk["balanced"])
        self.assertEqual(chk["sum_of_account_balances_piasters"], 0)
        self.assertEqual(chk["negative_customer_accounts"], [])
        status, rec, _ = self.call("GET", "/api/banking/reconciliation", cookie=cookie)
        self.assertEqual(status, 200, rec)
        self.assertEqual(rec["divergent_count"], 0)
        self.assertEqual(rec["unexplained_count"], 0)
        self.assertIn("note", rec)
        for item in rec["items"]:
            self.assertEqual(item["difference_piasters"], 0)
            self.assertEqual(item["expected_difference_piasters"], 0)
            self.assertEqual(item["difference_reason"], "matched")

    def test_08_error_codes(self):
        alice_cookie, alice_id = self.register("err")
        bob_cookie, bob_id = self.register("errbob")
        self.topup(alice_cookie, 500)

        # insufficient funds -> 402 INSUFFICIENT_FUNDS (500 + 2.50 fee > 500 available)
        status, data, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 500, "op_key": "HTTP-ERR-1"}, alice_cookie,
        )
        self.assertEqual(status, 402, data)
        self.assertEqual(data["code"], "INSUFFICIENT_FUNDS")

        # per-transfer max -> 422 LIMIT_EXCEEDED (checked before balance)
        status, data, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": "5000.01", "op_key": "HTTP-ERR-2"}, alice_cookie,
        )
        self.assertEqual(status, 422, data)
        self.assertEqual(data["code"], "LIMIT_EXCEEDED")

        # daily transfer limit -> 422 LIMIT_EXCEEDED
        self.topup(alice_cookie, 19000)
        status, ok1, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 5000, "op_key": "HTTP-ERR-3"}, alice_cookie,
        )
        self.assertEqual(status, 200, ok1)
        status, ok2, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 5000, "op_key": "HTTP-ERR-4"}, alice_cookie,
        )
        self.assertEqual(status, 200, ok2)
        status, data, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 1, "op_key": "HTTP-ERR-5"}, alice_cookie,
        )
        self.assertEqual(status, 422, data)
        self.assertEqual(data["code"], "LIMIT_EXCEEDED")
        status, lim, _ = self.call("GET", "/api/banking/limits", cookie=alice_cookie)
        self.assertEqual(lim["transfer_used_today_piasters"], 1000000)
        self.assertEqual(lim["transfer_remaining_today_piasters"], 0)
        # a rejected transfer leaves no journal behind
        status, rec, _ = self.call("GET", "/api/banking/reconciliation", cookie=alice_cookie)
        self.assertEqual(rec["divergent_count"], 0)

    def test_09_topup_daily_limit_http(self):
        cookie, uid = self.register("cap")
        self.topup(cookie, 20000)
        status, data, _ = self.call("POST", "/api/wallets/topup", {"amount": 0.01}, cookie)
        self.assertEqual(status, 422, data)
        self.assertEqual(data["code"], "LIMIT_EXCEEDED")
        status, me, _ = self.call("GET", "/api/me", cookie=cookie)
        self.assertEqual(me["wallet"], 20000.0)
        status, lim, _ = self.call("GET", "/api/banking/limits", cookie=cookie)
        self.assertEqual(lim["topup_used_today_piasters"], 2000000)
        self.assertEqual(lim["topup_remaining_today_piasters"], 0)

    def test_10_payment_and_refund_http_flow(self):
        cookie, uid = self.register("buyer")
        self.topup(cookie, 2000)
        status, card, _ = self.call("POST", "/api/cards/issue", {"brand": "VISA"}, cookie)
        self.assertEqual(status, 200, card)
        status, order, _ = self.call("POST", "/api/orders", {"quantity": 1}, cookie)
        self.assertEqual(status, 201, order)
        self.assertEqual(order["total_piasters"], 110000)
        oid = order["id"]
        status, pay, _ = self.call(
            "POST", "/api/payments/authorize",
            {"order_id": oid, "card_token": card["token"], "idempotency_key": "http-pay-1"}, cookie,
        )
        self.assertEqual(status, 200, pay)
        self.assertEqual(pay["status"], "APPROVED")
        self.assertFalse(pay["duplicate"])
        self.assertEqual(pay["balance"], 900.0)
        pid = pay["payment_id"]

        status, acc, _ = self.call("GET", "/api/banking/account", cookie=cookie)
        self.assertEqual(acc["balance_piasters"], 90000)
        self.assertEqual(acc["held_piasters"], 0)
        pay_hold = [h for h in acc["holds"] if h["op_key"] == "PAY-HOLD-%d" % pid]
        self.assertEqual(len(pay_hold), 1)
        self.assertEqual(pay_hold[0]["status"], "CAPTURED")
        status, entries, _ = self.call("GET", "/api/banking/entries", cookie=cookie)
        self.assertEqual(entries[0]["kind"], "PAYMENT")
        self.assertEqual(entries[0]["side"], "DEBIT")
        self.assertEqual(entries[0]["amount_piasters"], 110000)
        status, me, _ = self.call("GET", "/api/me", cookie=cookie)
        self.assertEqual(me["wallet"], 900.0)

        status, ref, _ = self.call("POST", "/api/payments/refund", {"order_id": oid}, cookie)
        self.assertEqual(status, 200, ref)
        self.assertEqual(ref["status"], "REFUNDED")
        self.assertEqual(ref["amount"], 1100.0)
        self.assertEqual(ref["balance"], 2000.0)
        status, entries, _ = self.call("GET", "/api/banking/entries", cookie=cookie)
        self.assertEqual(entries[0]["kind"], "REFUND")
        self.assertEqual(entries[0]["side"], "CREDIT")
        self.assertEqual(entries[0]["amount_piasters"], 110000)
        status, rec, _ = self.call("GET", "/api/banking/reconciliation", cookie=cookie)
        self.assertEqual(rec["divergent_count"], 0)
        status, chk, _ = self.call("GET", "/api/banking/ledger-check", cookie=cookie)
        self.assertTrue(chk["balanced"])

    def test_11_reverse_endpoint(self):
        alice_cookie, alice_id = self.register("revalice")
        bob_cookie, bob_id = self.register("revbob")
        self.topup(alice_cookie, 500)
        status, tr, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 100, "op_key": "HTTP-REV-T1"}, alice_cookie,
        )
        self.assertEqual(status, 200, tr)
        jid = tr["journal_id"]
        status, rev, _ = self.call(
            "POST", "/api/banking/reverse",
            {"journal_id": jid, "reason": "تحويل خاطئ", "op_key": "HTTP-REV-1"}, alice_cookie,
        )
        self.assertEqual(status, 200, rev)
        self.assertEqual(rev["kind"], "REVERSAL")
        self.assertEqual(rev["reverses_journal_id"], jid)
        self.assertEqual(rev["balance_piasters"], 50000)
        status, me, _ = self.call("GET", "/api/me", cookie=alice_cookie)
        self.assertEqual(me["wallet"], 500.0)
        status, bob_acc, _ = self.call("GET", "/api/banking/account", cookie=bob_cookie)
        self.assertEqual(bob_acc["balance_piasters"], 0)
        # same key replays, a new key for the same journal is rejected with 400
        status, replay, _ = self.call(
            "POST", "/api/banking/reverse",
            {"journal_id": jid, "reason": "تحويل خاطئ", "op_key": "HTTP-REV-1"}, alice_cookie,
        )
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["duplicate"])
        status, data, _ = self.call(
            "POST", "/api/banking/reverse",
            {"journal_id": jid, "reason": "مرة ثانية", "op_key": "HTTP-REV-2"}, alice_cookie,
        )
        self.assertEqual(status, 400, data)
        # the recipient cannot reverse the sender's journal
        status, data, _ = self.call(
            "POST", "/api/banking/reverse",
            {"journal_id": jid, "reason": "ليس حسابي", "op_key": "HTTP-REV-3"}, bob_cookie,
        )
        self.assertEqual(status, 400, data)
        # missing reason -> 400
        status, data, _ = self.call(
            "POST", "/api/banking/reverse", {"journal_id": jid, "op_key": "HTTP-REV-4"}, alice_cookie
        )
        self.assertEqual(status, 400, data)
        status, chk, _ = self.call("GET", "/api/banking/ledger-check", cookie=alice_cookie)
        self.assertTrue(chk["balanced"])

    def test_12_duplicate_operation_conflict(self):
        alice_cookie, alice_id = self.register("dupa")
        bob_cookie, bob_id = self.register("dupb")
        carol_cookie, carol_id = self.register("dupc")
        self.topup(alice_cookie, 100)
        self.topup(carol_cookie, 100)
        status, tr, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 10, "op_key": "HTTP-DUP-1"}, alice_cookie,
        )
        self.assertEqual(status, 200, tr)
        # another user reusing the same op_key -> 409 DUPLICATE_OPERATION
        status, data, _ = self.call(
            "POST", "/api/banking/transfer",
            {"target_user_id": bob_id, "amount": 10, "op_key": "HTTP-DUP-1"}, carol_cookie,
        )
        self.assertEqual(status, 409, data)
        self.assertEqual(data["code"], "DUPLICATE_OPERATION")
        # reusing a transfer key for a hold -> 409 as well
        status, data, _ = self.call(
            "POST", "/api/banking/authorize",
            {"amount": 10, "description": "x", "op_key": "HTTP-DUP-1"}, alice_cookie,
        )
        self.assertEqual(status, 409, data)
        self.assertEqual(data["code"], "DUPLICATE_OPERATION")

    def test_13_guest_secrets_and_operator_only_shipping_updates(self):
        status, denied, _ = self.call("GET", "/api/admin/orders")
        self.assertEqual(status, 401, denied)

        status, card, _ = self.call("POST", "/api/cards/public-issue", {
            "full_name":"HTTP Customer","phone":"01099887766","address":"private address",
            "governorate":"Cairo","city":"Cairo","balance":2000,"currency":"EGP","brand":"VISA",
        })
        self.assertEqual(status, 201, card)
        status, legacy_lookup, _ = self.call("GET", "/api/cards/lookup?phone=01099887766")
        self.assertEqual(status, 404, legacy_lookup)
        status, recovered, _ = self.call("POST", "/api/cards/recover", {
            "recovery_token":card["recovery_token"],
        })
        self.assertEqual(status, 200, recovered)
        self.assertNotIn("cvv", recovered["cards"][0])
        for _ in range(9):
            limited_status, limited_data, _ = self.call(
                "POST","/api/cards/recover",{"recovery_token":"x"*40}
            )
            self.assertEqual(limited_status,200,limited_data)
            self.assertEqual(limited_data,{"cards":[]})
        limited_status, _, _ = self.call(
            "POST","/api/cards/recover",{"recovery_token":"x"*40}
        )
        self.assertEqual(limited_status,429)

        shipping={"full_name":"HTTP Customer","phone":"01099887766","governorate":"Cairo",
                  "city":"Cairo","address":"private address"}
        status, checkout, _ = self.call("POST","/api/checkout/pay",{
            "items":[{"product_id":"aurora-buds","quantity":1}],"shipping":shipping,
            "pan":card["pan"],"cvv":card["cvv"],"expiry":card["expiry"],
            "idempotency_key":"http-guest-security-1",
        })
        self.assertEqual(status,201,checkout)
        status, legacy_track, _ = self.call("GET","/api/orders/public/"+str(checkout["order_id"]))
        self.assertEqual(status,404,legacy_track)
        status, tracked, _ = self.call(
            "GET","/api/orders/tracking",
            headers={"X-Tracking-Token":checkout["tracking_token"]},
        )
        self.assertEqual(status,200,tracked)
        self.assertNotIn("shipping_address",tracked)
        self.assertNotIn("phone",tracked)

        user_cookie,_=self.register("nonoperator")
        status, denied_status, _=self.call(
            "POST","/api/admin/orders/status",{"order_id":checkout["order_id"],"status":"SHIPPED"},user_cookie
        )
        self.assertEqual(status,401,denied_status)
        status, denied_list, _=self.call("GET","/api/admin/orders",cookie=user_cookie)
        self.assertEqual(status,401,denied_list)

        bootstrap=service.create_operator_bootstrap_token()
        status, setup, operator_cookie=self.call("POST","/api/operator/setup",{
            "token":bootstrap,"username":"http-operator","password":"operator-test-password",
        })
        self.assertEqual(status,200,setup)
        operator_cookie=operator_cookie.split(";")[0]
        status, updated, _=self.call(
            "POST","/api/admin/orders/status",{"order_id":checkout["order_id"],"status":"SHIPPED"},operator_cookie
        )
        self.assertEqual(status,200,updated)
        status, tracked_after, _=self.call(
            "GET","/api/orders/tracking",
            headers={"X-Tracking-Token":checkout["tracking_token"]},
        )
        self.assertEqual(status,200,tracked_after)
        self.assertEqual(tracked_after["status"],"SHIPPED")
        self.assertEqual(tracked_after["events"][-1]["actor_type"],"OPERATOR")


if __name__ == "__main__":
    unittest.main()
