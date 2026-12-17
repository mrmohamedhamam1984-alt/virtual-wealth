import json, mimetypes, secrets, urllib.parse, webbrowser, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.cookies import SimpleCookie
from pathlib import Path
from .config import HOST, PORT, WEB, SECURE_COOKIES, OPEN_BROWSER
from .db import init_db
from . import service, banking

SESSIONS={}
OPERATOR_SESSIONS={}
_RATE_ATTEMPTS={}
_RATE_LOCK=threading.Lock()

def _cookie_attrs():
    # SameSite=Strict + HttpOnly always; Secure only behind HTTPS deployments.
    return "HttpOnly; SameSite=Strict; Path=/" + ("; Secure" if SECURE_COOKIES else "")

def current_user(handler):
    cookie=SimpleCookie(handler.headers.get("Cookie",""))
    sid=cookie["vnet_session"].value if "vnet_session" in cookie else None
    return SESSIONS.get(sid)

def current_operator(handler):
    cookie=SimpleCookie(handler.headers.get("Cookie",""))
    sid=cookie["vnet_session"].value if "vnet_session" in cookie else None
    return OPERATOR_SESSIONS.get(sid)

class Handler(BaseHTTPRequestHandler):
    server_version="VirtualNet/0.7.0"
    def log_message(self, fmt, *args): pass
    def send_json(self, data, status=200):
        raw=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status); self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(raw))); self.send_header("Cache-Control","no-store")
        self.end_headers(); self.wfile.write(raw)
    def body(self):
        n=int(self.headers.get("Content-Length","0"))
        if n>1000000: raise ValueError("الطلب أكبر من الحد المسموح.")
        return json.loads(self.rfile.read(n) or b"{}")
    def rate_limited(self, scope, limit, window_seconds=60):
        now=time.monotonic()
        key=(self.client_address[0],scope)
        with _RATE_LOCK:
            recent=[stamp for stamp in _RATE_ATTEMPTS.get(key,[]) if now-stamp<window_seconds]
            if len(recent)>=limit:
                _RATE_ATTEMPTS[key]=recent
                return True
            recent.append(now)
            _RATE_ATTEMPTS[key]=recent
        return False
    def require_operator(self):
        operator_id=current_operator(self)
        if not operator_id:
            self.send_json({"error":"يلزم تسجيل الدخول بحساب مشغّل مخوّل."},401)
            return None
        return operator_id
    def do_GET(self):
        parsed=urllib.parse.urlparse(self.path); path=parsed.path
        if path.startswith("/api/"):
            try:
                self.api_get(parsed,path)
            except banking.InsufficientAvailable as e:
                self.send_json({"error":str(e),"code":e.code},402)
            except banking.LimitExceeded as e:
                self.send_json({"error":str(e),"code":e.code},422)
            except service.CurrencyMismatch as e:
                self.send_json({"error":str(e),"code":"CURRENCY_MISMATCH"},409)
            except (ValueError,KeyError,TypeError) as e:
                self.send_json({"error":str(e)},400)
            except Exception as e:
                self.send_json({"error":"خطأ داخلي: "+str(e)},500)
            return
        if path=="/" or path=="/index.html":
            path="/index.html"
        file=WEB / path.lstrip("/")
        try:
            resolved=file.resolve()
            if WEB.resolve() not in resolved.parents and resolved != WEB.resolve(): raise FileNotFoundError
            if not resolved.is_file(): raise FileNotFoundError
            data=resolved.read_bytes()
            ctype=mimetypes.guess_type(str(resolved))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",): ctype+="; charset=utf-8"
            self.send_response(200); self.send_header("Content-Type",ctype)
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-cache, must-revalidate")
            self.end_headers(); self.wfile.write(data)
        except Exception:
            self.send_error(404)
    def api_get(self, parsed, path):
        qs=urllib.parse.parse_qs(parsed.query)
        def q(name, default=None): return (qs.get(name) or [default])[0]
        uid=current_user(self)
        if path.startswith("/api/products/"):
            self.send_json(service.product_by_id(path.rsplit("/",1)[1])); return
        if path=="/api/products": self.send_json(service.products()); return
        if path=="/api/orders/tracking":
            if self.rate_limited("order-tracking",30):
                self.send_json({"error":"محاولات كثيرة. حاول لاحقاً."},429); return
            token=self.headers.get("X-Tracking-Token","")
            self.send_json(service.public_order(token)); return
        if path=="/api/admin/orders":
            operator_id=self.require_operator()
            if operator_id:
                self.send_json(service.admin_orders(int(q("limit","50"))))
            return
        if path=="/api/admin/batches":
            operator_id=self.require_operator()
            if operator_id:
                self.send_json(service.list_card_batches(int(q("limit","50"))))
            return
        if path=="/api/cards/lookup" or path.startswith("/api/orders/public/"):
            self.send_json({"error":"المسار غير موجود."},404); return
        if path=="/api/me":
            self.send_json({"user_id":uid,"wallet":service.wallet(uid) if uid else 0,
                            "cards":service.get_cards(uid) if uid else []}); return
        if not uid: self.send_json({"error":"يرجى تسجيل الدخول أولاً."},401); return
        if path=="/api/product": self.send_json(service.product()); return
        if path=="/api/orders": self.send_json(service.orders(uid)); return
        if path=="/api/ledger": self.send_json(service.get_ledger(uid)); return
        if path=="/api/transactions": self.send_json(service.transactions(uid)); return
        if path=="/api/banking/account": self.send_json(banking.user_summary(uid)); return
        if path=="/api/banking/entries": self.send_json(banking.account_entries(uid,int(q("limit","100")))); return
        if path=="/api/banking/statement": self.send_json(banking.statement(uid,q("from"),q("to"))); return
        if path=="/api/banking/limits": self.send_json(banking.limits_summary(uid)); return
        if path=="/api/banking/audit": self.send_json(banking.audit_trail(uid,int(q("limit","100")))); return
        if path=="/api/banking/risk-alerts": self.send_json(banking.risk_alerts(uid,int(q("limit","100")))); return
        if path=="/api/banking/ledger-check": self.send_json(banking.ledger_check()); return
        if path=="/api/banking/reconciliation": self.send_json(banking.reconciliation()); return
        if path=="/api/banking/users":
            self.send_json(banking.find_users(uid, q("q",""))); return
        if path.startswith("/api/orders/"):
            self.send_json(service.order(int(path.rsplit("/",1)[1]),uid)); return
        self.send_json({"error":"المسار غير موجود."},404)
    def do_POST(self):
        try:
            data=self.body(); path=urllib.parse.urlparse(self.path).path
            if path=="/api/register":
                uid=service.create_user(data.get("username"),data.get("password"))
                self.login_user(uid); return
            if path=="/api/login":
                uid=service.login(data.get("username"),data.get("password"))
                if not uid: self.send_json({"error":"بيانات الدخول غير صحيحة."},401); return
                self.login_user(uid); return
            if path=="/api/operator/setup":
                if self.rate_limited("operator-setup",5):
                    self.send_json({"error":"محاولات كثيرة. حاول لاحقاً."},429); return
                operator_id=service.setup_operator(
                    data.get("token"),data.get("username"),data.get("password")
                )
                self.login_operator_user(operator_id); return
            if path=="/api/operator/login":
                if self.rate_limited("operator-login",5):
                    self.send_json({"error":"محاولات كثيرة. حاول لاحقاً."},429); return
                operator_id=service.login_operator(data.get("username"),data.get("password"))
                if not operator_id:
                    self.send_json({"error":"بيانات الدخول غير صحيحة."},401); return
                self.login_operator_user(operator_id); return
            if path=="/api/operator/logout":
                cookie=SimpleCookie(self.headers.get("Cookie",""))
                if "vnet_session" in cookie:
                    sid=cookie["vnet_session"].value
                    OPERATOR_SESSIONS.pop(sid,None)
                    SESSIONS.pop(sid,None)
                self.send_response(200); self.send_header("Set-Cookie","vnet_session=; Max-Age=0; "+_cookie_attrs())
                self.end_headers(); return
            if path=="/api/cards/recover":
                if self.rate_limited("card-recovery",10):
                    self.send_json({"error":"محاولات كثيرة. حاول لاحقاً."},429); return
                self.send_json(service.lookup_cards(data.get("recovery_token",""))); return
            # V0.7 — desk operations on a recovered public card: recharge and
            # cancellation, both authorized by the recovery secret and rate-limited.
            if path=="/api/cards/public-topup":
                if self.rate_limited("card-topup",10):
                    self.send_json({"error":"محاولات كثيرة. حاول لاحقاً."},429); return
                self.send_json(service.public_card_topup(
                    data.get("recovery_token",""), data.get("amount"))); return
            if path=="/api/cards/public-cancel":
                if self.rate_limited("card-cancel",5):
                    self.send_json({"error":"محاولات كثيرة. حاول لاحقاً."},429); return
                self.send_json(service.public_card_cancel(data.get("recovery_token",""))); return
            # V0.5 public routes (no login): prepaid card issuance + guest checkout.
            if path=="/api/cards/public-issue":
                self.send_json(service.issue_card_public(
                    data.get("full_name"), data.get("phone"), data.get("address"),
                    data.get("governorate"), data.get("city"), data.get("balance"),
                    data.get("currency"), data.get("brand")), 201); return
            # V0.6 million-scale bulk issuance. V0.7: operator-only — card
            # production is a back-office operation, not a public desk action.
            # The response never contains the full manifest: card secrets
            # stream to data/exports/batch_<id>.jsonl and only a 3-card
            # preview comes back inline.
            if path=="/api/cards/bulk-issue":
                operator_id=self.require_operator()
                if operator_id is None: return
                if self.rate_limited("bulk-issue",6):
                    self.send_json({"error":"محاولات كثيرة. حاول لاحقاً."},429); return
                self.send_json(service.issue_cards_bulk(
                    data.get("count"), data.get("balance",100), data.get("currency","EGP"),
                    data.get("brand","VISA"), data.get("note","")), 201); return
            if path=="/api/checkout/pay":
                self.send_json(service.checkout_pay(
                    data.get("items"), data.get("shipping"),
                    data.get("pan"), data.get("cvv"), data.get("expiry"),
                    data.get("idempotency_key")), 201); return
            if path=="/api/admin/orders/status":
                operator_id=self.require_operator()
                if operator_id is None: return
                self.send_json(service.set_order_status(int(data["order_id"]),data.get("status"),operator_id)); return
            uid=current_user(self)
            if not uid: self.send_json({"error":"يرجى تسجيل الدخول أولاً."},401); return
            if path=="/api/logout":
                cookie=SimpleCookie(self.headers.get("Cookie",""))
                if "vnet_session" in cookie: SESSIONS.pop(cookie["vnet_session"].value,None)
                self.send_response(200); self.send_header("Set-Cookie","vnet_session=; Max-Age=0; "+_cookie_attrs())
                self.end_headers(); return
            if path=="/api/cards/issue":
                self.send_json(service.issue_card(uid,data.get("brand","VISA"))); return
            if path=="/api/cards/topup":
                self.send_json(service.topup_card(uid,data.get("card_id"),data.get("amount"))); return
            if path=="/api/wallets/topup":
                self.send_json(service.topup(uid,data.get("amount"))); return
            if path=="/api/orders":
                self.send_json(service.create_order(uid, data.get("quantity",1), data.get("items"), data.get("shipping")),201); return
            if path=="/api/payments/authorize":
                result=service.pay_order(uid,int(data["order_id"]),data.get("card_token"),data["idempotency_key"],
                                         pan=data.get("pan"),cvv=data.get("cvv"),expiry=data.get("expiry"))
                self.send_json(result); return
            if path=="/api/payments/refund":
                self.send_json(service.refund(uid,int(data["order_id"]))); return
            if path=="/api/banking/transfer":
                self.send_json(banking.transfer(uid,data.get("target_user_id"),data.get("amount"),data.get("op_key"))); return
            if path=="/api/banking/authorize":
                self.send_json(banking.authorize(uid,data.get("amount"),data.get("description"),data.get("op_key"))); return
            if path=="/api/banking/capture":
                self.send_json(banking.capture(uid,data.get("op_key"))); return
            if path=="/api/banking/void":
                self.send_json(banking.void(uid,data.get("op_key"))); return
            if path=="/api/banking/reverse":
                self.send_json(banking.reverse(uid,data.get("journal_id"),data.get("reason"),data.get("op_key"))); return
            self.send_json({"error":"المسار غير موجود."},404)
        except service.InsufficientFunds as e:
            self.send_json({"error":str(e),"code":"INSUFFICIENT_FUNDS"},402)
        except banking.InsufficientAvailable as e:
            self.send_json({"error":str(e),"code":e.code},402)
        except banking.DuplicateOperation as e:
            self.send_json({"error":str(e),"code":e.code},409)
        except banking.LimitExceeded as e:
            self.send_json({"error":str(e),"code":e.code},422)
        except service.CurrencyMismatch as e:
            self.send_json({"error":str(e),"code":"CURRENCY_MISMATCH"},409)
        except (ValueError,KeyError,TypeError) as e:
            self.send_json({"error":str(e)},400)
        except Exception as e:
            self.send_json({"error":"خطأ داخلي: "+str(e)},500)
    def login_user(self,uid):
        sid=secrets.token_urlsafe(24); SESSIONS[sid]=uid
        self.send_response(200); self.send_header("Set-Cookie",f"vnet_session={sid}; {_cookie_attrs()}")
        self.send_header("Content-Type","application/json; charset=utf-8")
        raw=json.dumps({"ok":True,"user_id":uid}).encode(); self.send_header("Content-Length",str(len(raw)))
        self.end_headers(); self.wfile.write(raw)
    def login_operator_user(self,operator_id):
        sid=secrets.token_urlsafe(24); OPERATOR_SESSIONS[sid]=operator_id
        self.send_response(200); self.send_header("Set-Cookie",f"vnet_session={sid}; {_cookie_attrs()}")
        self.send_header("Content-Type","application/json; charset=utf-8")
        raw=json.dumps({"ok":True,"operator_id":operator_id}).encode(); self.send_header("Content-Length",str(len(raw)))
        self.end_headers(); self.wfile.write(raw)

def run(open_browser=None):
    # open_browser=None -> follow VW_OPEN_BROWSER env (default on locally, off in containers).
    if open_browser is None:
        open_browser = OPEN_BROWSER
    init_db()
    setup_token=service.create_operator_bootstrap_token()
    if setup_token:
        print("رمز إعداد المشغّل لمرة واحدة (احتفظ به أثناء الإعداد): %s" % setup_token)
    httpd=ThreadingHTTPServer((HOST,PORT),Handler)
    url=f"http://{HOST}:{PORT}/"
    print(f"VirtualNet يعمل محلياً: {url}")
    print("أوقف الخادم باستخدام Ctrl+C.")
    if open_browser: threading.Timer(1.0,lambda:webbrowser.open(url)).start()
    try: httpd.serve_forever()
    except KeyboardInterrupt: print("\\nتم إيقاف VirtualNet.")
    finally: httpd.server_close()
