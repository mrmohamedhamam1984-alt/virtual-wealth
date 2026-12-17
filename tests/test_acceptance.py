import sqlite3, tempfile, unittest
from pathlib import Path
from virtualnet import banking, db, service
from virtualnet.config import PRODUCT_ID

class AcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        db.DB_PATH=Path(cls.tmp.name)/"test.sqlite3"
        db.DATA=Path(cls.tmp.name)
        db.init_db()
    def setUp(self):
        with db.connect() as c:
            # V0.2: banking rows reference users/payments/journals, so clear them first.
            for t in ("bank_risk_alerts","bank_audit","bank_payment_links","bank_holds",
                      "bank_entries","bank_journals"):
                c.execute("DELETE FROM %s" % t)
            c.execute("DELETE FROM bank_accounts WHERE user_id>1")
            c.execute("DELETE FROM refunds"); c.execute("DELETE FROM payments")
            c.execute("DELETE FROM order_events"); c.execute("DELETE FROM order_shipping"); c.execute("DELETE FROM order_items")
            c.execute("DELETE FROM orders"); c.execute("DELETE FROM ledger")
            c.execute("DELETE FROM card_details"); c.execute("DELETE FROM cards"); c.execute("DELETE FROM wallets WHERE user_id>1")
            c.execute("DELETE FROM customers")
            c.execute("DELETE FROM users WHERE id>1")
            c.execute("UPDATE wallets SET balance_piasters=0 WHERE user_id=1")
    def test_01_seed_product_and_demo_user(self):
        self.assertEqual(service.product()["id"],PRODUCT_ID)
        self.assertEqual(service.wallet(1),0)
    def test_02_create_account_wallet_and_card(self):
        uid=service.create_user("tester01","secret123")
        self.assertEqual(service.wallet(uid),0)
        card=service.issue_card(uid,"VISA")
        self.assertTrue(card["token"].startswith("VNET-"))
        self.assertEqual(len(service.get_cards(uid)),1)
    def test_03_topup_and_balance(self):
        service.topup(1,900)
        self.assertEqual(service.wallet(1),900)
    def test_04_insufficient_funds(self):
        service.topup(1,900); card=service.issue_card(1)
        o=service.create_order(1)
        with self.assertRaises(service.InsufficientFunds):
            service.pay_order(1,o["id"],card["token"],"test-low-funds")
        self.assertEqual(service.wallet(1),900)
    def test_05_success_after_topup(self):
        service.topup(1,900); card=service.issue_card(1); o=service.create_order(1)
        service.topup(1,200)
        result=service.pay_order(1,o["id"],card["token"],"test-success")
        self.assertEqual(result["status"],"APPROVED")
        self.assertEqual(service.wallet(1),0)
        self.assertEqual(service.order(o["id"],1)["status"],"PAID")
    def test_06_idempotency_prevents_double_charge(self):
        service.topup(1,1200); card=service.issue_card(1); o=service.create_order(1)
        first=service.pay_order(1,o["id"],card["token"],"same-key")
        second=service.pay_order(1,o["id"],card["token"],"same-key")
        self.assertFalse(first["duplicate"]); self.assertTrue(second["duplicate"])
        self.assertEqual(service.wallet(1),100)
    def test_07_invoice_order_totals(self):
        o=service.create_order(1)
        self.assertEqual(o["subtotal"],1000)
        self.assertEqual(o["tax"],50)
        self.assertEqual(o["shipping"],50)
        self.assertEqual(o["total"],1100)
    def test_08_refund_successful_payment(self):
        service.topup(1,1200); card=service.issue_card(1); o=service.create_order(1)
        service.pay_order(1,o["id"],card["token"],"refund-key")
        result=service.refund(1,o["id"])
        self.assertEqual(result["status"],"REFUNDED")
        self.assertEqual(service.wallet(1),1200)
        with db.session() as c:
            self.assertEqual(c.execute(
                "SELECT status FROM order_events WHERE order_id=? ORDER BY id DESC LIMIT 1",(o["id"],)
            ).fetchone()["status"],"REFUNDED")
        with self.assertRaises(ValueError): service.refund(1,o["id"])
    def test_09_ledger_records_movements(self):
        service.topup(1,900)
        self.assertTrue(any(x["kind"]=="TOPUP" for x in service.get_ledger(1)))
    def test_10_database_persistence(self):
        service.topup(1,77)
        self.assertEqual(service.wallet(1),77)
    def test_11_card_topup_and_pan_payment(self):
        service.topup(1,2000); card=service.issue_card(1,"MASTERCARD")
        r=service.topup_card(1,card["id"],1500)
        self.assertEqual(r["card_balance"],1500.0); self.assertEqual(r["wallet_balance"],500.0)
        self.assertEqual(service.wallet(1),500)
        cards=service.get_cards(1)
        self.assertEqual(cards[0]["balance"],1500.0)
        o=service.create_order(1)
        res=service.pay_order(1,o["id"],None,"card-pay-1",pan=card["pan"],cvv=card["cvv"],expiry=card["expiry"])
        self.assertEqual(res["status"],"APPROVED")
        self.assertEqual(res["balance"],400.0)  # 1500 - 1100
        self.assertEqual(service.wallet(1),500)  # wallet untouched by card payment
        self.assertEqual(service.get_cards(1)[0]["balance"],400.0)
    def test_12_card_insufficient_balance(self):
        service.topup(1,2000); card=service.issue_card(1)
        service.topup_card(1,card["id"],500)
        o=service.create_order(1)
        with self.assertRaises(service.InsufficientFunds):
            service.pay_order(1,o["id"],None,"card-pay-low",pan=card["pan"],cvv=card["cvv"],expiry=card["expiry"])
        self.assertEqual(service.order(o["id"],1)["status"],"PENDING")
        self.assertEqual(service.get_cards(1)[0]["balance"],500.0)
    def test_13_card_refund_returns_to_card(self):
        service.topup(1,2000); card=service.issue_card(1)
        service.topup_card(1,card["id"],1500)
        o=service.create_order(1)
        service.pay_order(1,o["id"],None,"card-pay-ref",pan=card["pan"],cvv=card["cvv"],expiry=card["expiry"])
        res=service.refund(1,o["id"])
        self.assertEqual(res["status"],"REFUNDED")
        self.assertEqual(res["balance"],1500.0)
        self.assertEqual(service.get_cards(1)[0]["balance"],1500.0)
        self.assertEqual(service.wallet(1),500)
    def test_14_card_topup_requires_wallet_funds(self):
        card=service.issue_card(1)
        with self.assertRaises(service.InsufficientFunds):
            service.topup_card(1,card["id"],100)
    # ---- V0.5: public prepaid cards & guest checkout ----
    def test_15_public_card_issue_and_lookup(self):
        r=service.issue_card_public("محمد أحمد","01001234567","شارع 1","القاهرة","مدينة نصر",500,"EGP","VISA")
        self.assertEqual(r["currency"],"EGP"); self.assertEqual(r["balance"],"500.00 ج.م")
        self.assertEqual(len(r["pan"]),16)
        lk=service.lookup_cards(r["recovery_token"])
        self.assertEqual(len(lk["cards"]),1)
        self.assertEqual(lk["cards"][0]["pan"],r["pan"])
        self.assertNotIn("cvv",lk["cards"][0])
        r2=service.issue_card_public("محمد أحمد","01001234567","","","",100,"USD","MASTERCARD")
        lk2=service.lookup_cards(r2["recovery_token"])
        self.assertEqual(len(lk2["cards"]),1)
        self.assertEqual(lk2["cards"][0]["currency"],"USD")
        with db.session() as c:
            row=c.execute("SELECT cvv,cvv_hash FROM card_details WHERE card_id=?",(r["id"],)).fetchone()
            self.assertEqual(row["cvv"],"")
            self.assertTrue(row["cvv_hash"])
        self.assertTrue(banking.reconciliation()["cards_balanced"])
    def test_16_guest_checkout_egp_card(self):
        r=service.issue_card_public("سارة","01112223334","","","",2000,"EGP","VISA")
        ship={"full_name":"سارة","phone":"01112223334","governorate":"القاهرة","city":"مدينة نصر","address":"شارع 5","notes":"الاتصال عند الوصول"}
        items=[{"product_id":"aurora-buds","quantity":1}]
        res=service.checkout_pay(items,ship,r["pan"],r["cvv"],r["expiry"],"guest-1")
        self.assertEqual(res["status"],"APPROVED"); self.assertFalse(res["duplicate"])
        self.assertEqual(res["total"],522.5)  # 450 + 5% + 50 shipping
        o=service.public_order(res["tracking_token"])
        self.assertEqual(o["status"],"PAID")
        self.assertNotIn("shipping_address",o)
        self.assertEqual([event["status"] for event in o["events"]],["PENDING","PAID"])
        lk=service.lookup_cards(r["recovery_token"])
        self.assertEqual(lk["cards"][0]["balance"],"1477.50 ج.م")  # 2000 - 522.50
    def test_17_guest_checkout_rejects_currency_mismatch(self):
        r=service.issue_card_public("عمر","01223334445","","","",50,"USD","MASTERCARD")
        ship={"full_name":"عمر","phone":"01223334445","governorate":"الجيزة","city":"6 أكتوبر","address":"شارع 9"}
        items=[{"product_id":"aurora-buds","quantity":1}]
        with self.assertRaises(service.CurrencyMismatch):
            service.checkout_pay(items,ship,r["pan"],r["cvv"],r["expiry"],"guest-2")
        self.assertEqual(service.lookup_cards(r["recovery_token"])["cards"][0]["balance"],"$50.00")
        with db.session() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM payments").fetchone()[0],0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM orders").fetchone()[0],0)
    def test_18_guest_checkout_insufficient_balance(self):
        r=service.issue_card_public("ليلى","01334445556","","","",100,"EGP","VISA")
        ship={"full_name":"ليلى","phone":"01334445556","governorate":"الإسكندرية","city":"سموحة","address":"شارع 1"}
        items=[{"product_id":"monitor-4k-27","quantity":1}]
        with self.assertRaises(service.InsufficientFunds) as ctx:
            service.checkout_pay(items,ship,r["pan"],r["cvv"],r["expiry"],"guest-3")
        self.assertIn("غير مكتملة", str(ctx.exception))
        lk=service.lookup_cards(r["recovery_token"])
        self.assertEqual(lk["cards"][0]["balance"],"100.00 ج.م")  # unchanged
    def test_19_guest_checkout_idempotency(self):
        r=service.issue_card_public("كريم","01445556667","","","",2000,"EGP","VISA")
        ship={"full_name":"كريم","phone":"01445556667","governorate":"القاهرة","city":"مصر الجديدة","address":"شارع 2"}
        items=[{"product_id":"aurora-buds","quantity":1}]
        first=service.checkout_pay(items,ship,r["pan"],r["cvv"],r["expiry"],"guest-4")
        second=service.checkout_pay(items,ship,r["pan"],r["cvv"],r["expiry"],"guest-4")
        self.assertFalse(first["duplicate"]); self.assertTrue(second["duplicate"])
        self.assertEqual(second["order_id"],first["order_id"])
        self.assertEqual(service.public_order(first["tracking_token"])["id"],first["order_id"])
    def test_20_order_status_flow(self):
        r=service.issue_card_public("نور","01556667778","","","",2000,"EGP","VISA")
        ship={"full_name":"نور","phone":"01556667778","governorate":"القاهرة","city":"التجمع","address":"شارع 3"}
        items=[{"product_id":"aurora-buds","quantity":1}]
        res=service.checkout_pay(items,ship,r["pan"],r["cvv"],r["expiry"],"guest-5")
        oid=res["order_id"]
        with self.assertRaises(ValueError):
            service.set_order_status(oid,"SHIPPED",1)
        token=service.create_operator_bootstrap_token()
        operator_id=service.setup_operator(token,"shipadmin","test-password-123")
        with db.session() as c:
            c.execute("""CREATE TRIGGER fail_shipping_event BEFORE INSERT ON order_events
                         WHEN NEW.status='SHIPPED' BEGIN SELECT RAISE(ABORT,'event write failed'); END""")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                service.set_order_status(oid,"SHIPPED",operator_id)
        finally:
            with db.session() as c:
                c.execute("DROP TRIGGER fail_shipping_event")
        self.assertEqual(service.order(oid)["status"],"PAID")
        self.assertEqual(service.set_order_status(oid,"SHIPPED",operator_id)["status"],"SHIPPED")
        self.assertEqual(service.set_order_status(oid,"DELIVERED",operator_id)["status"],"DELIVERED")
        with self.assertRaises(ValueError): service.set_order_status(oid,"SHIPPED",operator_id)
        tracked=service.public_order(res["tracking_token"])
        self.assertEqual(tracked["status"],"DELIVERED")
        self.assertEqual(tracked["events"][-1]["actor_type"],"OPERATOR")
        with db.session() as c:
            event=c.execute("SELECT actor_id FROM order_events WHERE order_id=? ORDER BY id DESC LIMIT 1",(oid,)).fetchone()
        self.assertEqual(event["actor_id"],operator_id)
    def test_21_failed_event_insert_rolls_back_guest_payment(self):
        card=service.issue_card_public("سامي","01667778899","","","",2000,"EGP","VISA")
        shipping={"full_name":"سامي","phone":"01667778899","governorate":"القاهرة","city":"المعادي","address":"شارع 4"}
        with db.session() as c:
            c.execute("""CREATE TRIGGER fail_paid_event BEFORE INSERT ON order_events
                         WHEN NEW.status='PAID' BEGIN SELECT RAISE(ABORT,'event write failed'); END""")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                service.checkout_pay([{"product_id":"aurora-buds","quantity":1}],shipping,
                                      card["pan"],card["cvv"],card["expiry"],"atomic-event-failure")
        finally:
            with db.session() as c:
                c.execute("DROP TRIGGER fail_paid_event")
        self.assertEqual(service.lookup_cards(card["recovery_token"])["cards"][0]["balance"],"2000.00 ج.م")
        with db.session() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM payments").fetchone()[0],0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM orders").fetchone()[0],0)
    def test_22_legacy_orders_get_snapshot_without_public_access(self):
        with db.session() as c:
            cur=c.execute("""INSERT INTO orders(user_id,product_id,quantity,subtotal_piasters,tax_piasters,
                              shipping_piasters,total_piasters,status)
                              VALUES(1,'samsung-galaxy-virtual',1,100000,5000,5000,110000,'SHIPPED')""")
            order_id=cur.lastrowid
        db.init_db()
        with db.session() as c:
            event=c.execute("SELECT * FROM order_events WHERE order_id=?",(order_id,)).fetchone()
        self.assertEqual(event["event_type"],"MIGRATION_SNAPSHOT")
        self.assertEqual(event["actor_type"],"SYSTEM")
        self.assertIsNone(event["actor_id"])
        with self.assertRaises(ValueError): service.public_order(str(order_id))

if __name__=="__main__": unittest.main(verbosity=2)
