# مرجع واجهة API — VirtualNet V0.5.1

الخادم: `http://127.0.0.1:8765` (loopback فقط). كل الطلبات والاستجابات JSON بترميز UTF-8
(`ensure_ascii=False`)، عدا الملفات الثابتة و`POST /api/logout` (استجابة فارغة).

- **مصادقة العميل:** كوكي جلسة `vnet_session` (HttpOnly, SameSite=Strict, Path=/) يُصدره `/api/register` أو `/api/login`.
  الجلسات في ذاكرة الخادم وتنتهي بإعادة تشغيله. أرسل الكوكي في ترويسة `Cookie`.
- **المشغّل:** إعداد أولي برمز لمرة واحدة يطبعه الخادم في نافذة التشغيل؛ بعدها الدخول عبر `/api/operator/login`.
  تسجيل الدخول العادي لا يمنح صلاحية إدارة الطلبات.
- **المبالغ:** حقول `*_piasters` أعداد صحيحة بالقرش (1 جنيه = 100 قرش). حقول العرض (`amount`, `balance`, …)
  بالجنيه (عدد عشري). المدخلات `amount` تقبل رقماً أو نصاً بخانتين عشريتين على الأكثر، أكبر من صفر
  ولا يتجاوز `100,000,000` قرش (1,000,000 ج.م).
- **الأخطاء:** الشكل الموحّد `{"error": "رسالة عربية", "code": "اختياري"}`.

| HTTP | `code` | متى |
|---|---|---|
| 400 | — | مدخل غير صالح، حالة غير مسموحة، طلب/قيد غير موجود، تاريخ غير صالح |
| 401 | — | غير مسجّل الدخول (أو بيانات دخول خاطئة في `/api/login`) |
| 402 | `INSUFFICIENT_FUNDS` | المتاح أقل من المطلوب (دفع، تحويل + رسوم، حجز، التقاط، عكس) |
| 404 | — | مسار API غير معروف |
| 409 | `DUPLICATE_OPERATION` | `op_key` مستخدم لعملية أخرى/مستخدم آخر (عبر القيود والحجوزات) |
| 409 | `CURRENCY_MISMATCH` | عملة البطاقة لا تطابق عملة الطلب؛ لا تحويل تلقائياً |
| 422 | `LIMIT_EXCEEDED` | تجاوز حد التحويل الواحد/اليومي أو حد الشحن اليومي |
| 429 | — | تجاوز حد محاولات استعادة البطاقة/تتبع الطلب/دخول المشغّل |
| 500 | — | خطأ داخلي غير متوقع |

---

## 1. المصادقة والحساب

### `GET /api/me`
يعمل بدون تسجيل دخول. الاستجابة: `{"user_id": 2, "wallet": 399.0, "cards": [...]}` أو
`{"user_id": null, "wallet": 0, "cards": []}` للزائر. `wallet` هو رصيد المحفظة (المرآة) بالجنيه.

### `POST /api/register`
الجسم: `{"username": "medhat", "password": "secret123"}`.
الشروط: اسم المستخدم ≥ 3 أحرف وغير مكرر، كلمة المرور ≥ 6 أحرف.
- `200`: `{"ok": true, "user_id": 2}` + `Set-Cookie: vnet_session=…`
- `400`: اسم قصير/مكرر أو كلمة مرور قصيرة.

ينشئ التسجيل: صف `users` + `wallets` برصيد 0 + حساب مصرفي `USR-%08d` برصيد 0.

### `POST /api/login`
الجسم: `{"username": "...", "password": "..."}`.
- `200`: `{"ok": true, "user_id": 2}` + كوكي جلسة.
- `401`: بيانات دخول غير صحيحة.

### `POST /api/logout`
يتطلب جلسة. يحذف الجلسة ويعيد `200` مع `Set-Cookie: vnet_session=; Max-Age=0` (بدون جسم JSON).

---

## 2. المتجر والدفع (V0.1)

### `GET /api/products` (V0.3، بدون تسجيل دخول)
كتالوج المتجر الكامل:
```json
[{"id":"aurora-buds","name":"Aurora Buds Pro","description":"…","price_piasters":45000,"stock":60,
  "category":"audio","icon":"🎧","accent":"#0ea5e9","price":450.0}]
```
`category` ∈ `phones, audio, wearables, accessories, displays, general`. `price` بالجنيه.

### `GET /api/products/<id>`
منتج واحد بنفس الشكل، أو `400` («المنتج غير موجود.»).

### `GET /api/orders` 🔒
قائمة طلبات المستخدم (الأحدث أولاً): `[{id, status, total_piasters, created_at, total}]`.

### `GET /api/product` 🔒
`{"id":"samsung-galaxy-virtual","name":"Samsung Galaxy Virtual","description":"…","price_piasters":100000,"stock":100}`

### `POST /api/cards/issue` 🔒
الجسم: `{"brand": "VISA"}` (أو `MASTERCARD`، الافتراضي VISA).
- `200`: يتضمن PAN وCVV ورمز استعادة عشوائياً؛ تعرض هذه الأسرار مرة واحدة فقط.
- `400`: نوع بطاقة غير مدعوم.
- V0.3: `pan` رقم 16 خانة حقيقي البنية (Visa تبدأ 4 / Mastercard تبدأ 5، فحص Luhn)،
  `cvv` ثلاث خانات، `expiry` بصيغة `MM/YY` — تُخزَّن في جدول `card_details`.
  لا يُحفظ CVV كنص صريح ولا يعاد عبر `/api/me` أو استعادة البطاقة؛ `/api/me` يعيد PAN مقنّعاً ورصيد البطاقة.
- V0.4: كل بطاقة لها **رصيد مستقل** (`card_details.balance_piasters`) يبدأ صفراً؛
  يُشحن من حساب العميل عبر `POST /api/cards/topup`، وتُخصم منه المشتريات المدفوعة بـ PAN.
- V0.5: البطاقات **عامة بدون تسجيل** — يصدر كل إصدار رمز استعادة عشوائياً عالي القوة؛ تخزن بصمته فقط.
  الهاتف ليس وسيلة استعادة، والسجلات القديمة التي لا تملك رمزاً لا تُتاح للعامة.

### `POST /api/cards/public-issue` 🌐 (بدون تسجيل)
الجسم: `{"full_name":"محمد أحمد","phone":"0100…","address":"…","governorate":"القاهرة","city":"…",
"balance":500,"currency":"EGP","brand":"VISA"}` — يصدر بطاقة مسبقة الدفع برصيد ابتدائي.
- `201`: يتضمن بيانات البطاقة ورمز الاستعادة والرصيد. انسخ CVV ورمز الاستعادة؛ لن يعرضهما البنك لاحقاً.
- `400`: بيانات ناقصة/غير صالحة (اسم < 3، هاتف < 8، رصيد ≤ 0 أو > 10,000,000، عملة غير EGP/USD).
- نفس الهاتف يعيد استخدام نفس العميل (`customers`) ويصدر بطاقات إضافية برصيد مستقل — يدعم آلاف البطاقات.

### `POST /api/cards/recover` 🌐 (بدون تسجيل)
الجسم: `{"recovery_token":"…"}`. يقرأ البطاقة المطابقة للسر ويعيد PAN/expiry/الرصيد دون CVV أو هاتف أو عنوان.
تُحد المحاولات بـ 10 في الدقيقة لكل عميل؛ الرمز الخاطئ يعيد `200 {"cards":[]}` ولا يكشف وجود بطاقة.

### `POST /api/checkout/pay` 🌐 (بدون تسجيل)
الجسم: `{"items":[{"product_id":"…","quantity":1}],"shipping":{…},"pan":"…","cvv":"…","expiry":"MM/YY",
"idempotency_key":"…"}` — ينشئ الطلب ويدفع ببطاقة مسبقة الدفع في معاملة واحدة (rail='CARD').
- `201`: `{"status":"APPROVED","order_id":…,"tracking_token":"…","total":522.5,"reference":"PAY-…","currency":"EGP",
  "card_balance_after":"1477.50 ج.م"}`
- `402 INSUFFICIENT_FUNDS`: «عملية غير مكتملة — رصيد البطاقة غير كافٍ…» (لا يتغير أي شيء).
- `409 CURRENCY_MISMATCH`: المتجر مسعّر حالياً بـ EGP، وبطاقة USD تُرفض دون تحويل أو خصم.
- `400`: بطاقة غير معروفة/CVV/expiry خاطئ، سلة فارغة، شحن ناقص.

### `GET /api/orders/tracking` 🌐 (بدون تسجيل)
يرسل رمز الوصول في الترويسة `X-Tracking-Token`، لا في URL. يعيد الحالة والأحداث والأصناف والإجمالي فقط؛ لا يعيد
عنوان الشحن أو الهاتف أو بيانات البطاقة. أرقام الطلبات القديمة لا تمنح وصولاً عاماً. الحد 30 محاولة/دقيقة لكل عميل.

### `POST /api/operator/setup` و`POST /api/operator/login`
الإعداد لمرة واحدة: `{"token":"رمز-النافذة","username":"operator","password":"كلمة مرور طويلة"}`؛ كلمة المرور 12 حرفاً على الأقل.
ينشئ الإعداد حساب مشغّل واحداً ويصدر كوكي الجلسة. تسجيل الدخول اللاحق يقبل `username/password`.
رمز الإعداد لا يُخزن إلا كتجزؤ ويُحذف بعد نجاح الاستخدام.

### `POST /api/operator/logout`
يحذف جلسة المشغّل الحالية ويلغي كوكي `vnet_session`.

### `POST /api/admin/orders/status` 🔐 للمشغّل فقط
الجسم: `{"order_id":12,"status":"SHIPPED"}` (أو `DELIVERED`) — تقدّم حالة الشحن (PAID→SHIPPED→DELIVERED).

### `GET /api/admin/orders?limit=50` 🔐 للمشغّل فقط
آخر الطلبات ومعلومات الشحن وسجل الأحداث للوحة المشغّل. لا يكفي تسجيل مستخدم عادي.

### `POST /api/cards/topup` 🔒
الجسم: `{"card_id": 1, "amount": 500}` — يشحن البطاقة المسبقة الدفع من حساب العميل.
قيد مزدوج: `DEBIT` حساب العميل / `CREDIT SYS-CARDS` (حساب عائم البطاقات).
- `200`: `{"reference":"CTOP-…","card_balance":500.0,"wallet_balance":…}`
- `400`: مبلغ غير صالح أو بطاقة غير موجودة/غير نشطة.
- `402 INSUFFICIENT_FUNDS`: رصيد الحساب أقل من مبلغ الشحن.

### `POST /api/wallets/topup` 🔒
الجسم: `{"amount": 900}` (رقم أو نص). يُرحَّل قيد `TOPUP`: `DEBIT SYS-CLEARING` / `CREDIT` حساب العميل،
وتُحدَّث المحفظة (المرآة) ويُكتب صف `ledger` قديم وصف تدقيق.
- `200`: `{"reference": "TOP-XXXXXXXXXX", "balance": 900.0}`
- `400`: مبلغ غير صالح (≤ 0، > 1,000,000 ج.م، غير رقمي).
- `422 LIMIT_EXCEEDED`: تجاوز الحد اليومي للشحن (20,000 ج.م بتوقيت UTC).

### `POST /api/orders` 🔒
الجسم (أحد الشكلين):
- `{"quantity": 1}` (1–10، الافتراضي 1) — منتج `PRODUCT_ID` التقليدي.
- `{"items": [{"product_id": "aurora-buds", "quantity": 2}, ...]}` (V0.3) — سلة متعددة المنتجات؛
  تُدمج الكميات المكررة، كل صنف 1–10، والمجموع ≤ 50 صنفاً. المخزون يُفحص عند الإنشاء
  ويُخصم عند نجاح الدفع ويُستعاد عند الاسترداد.
- `shipping` (اختياري، V0.3): `{"full_name","phone","governorate","city","address","notes"}` —
  الحقول الخمسة الأولى إلزامية إن وُجد الكائن؛ يُخزَّن في `order_shipping` ويظهر في تفاصيل الطلب.
- `201`: كائن الطلب (مع `items`) — `subtotal/tax/shipping/total` تُحسب على مجموع البنود
  (ضريبة 5% على الإجمالي الفرعي + توصيل 50 ج.م ثابت).
- `400`: كمية/صنف غير صالح، منتج غير موجود، أو مخزون غير كافٍ.

### `GET /api/orders/<id>` 🔒
كائن الطلب إن كان يخص المستخدم الحالي، وإلا `400` («الطلب غير موجود.»).
يتضمن `items`: `[{product_id, name, description, quantity, unit_price, line_total}]` —
لبنود الطلب متعددة المنتجات (V0.3)، أو بنداً واحداً مُشتقاً من `orders` للطلبات القديمة.

### `POST /api/payments/authorize` 🔒
الجسم: `{"order_id": 1, "card_token": "VNET-…", "idempotency_key": "ORDER-1"}`.
أو بنمط الدفع الحقيقي (V0.3): `{"order_id": 1, "pan": "4111…", "cvv": "123", "expiry": "MM/YY",
"idempotency_key": "ORDER-1"}` — يُتحقق من PAN+CVV+expiry ضد `card_details` (`card_token` اختياري حينها).
- V0.4: الدفع بـ PAN يخصم من **رصيد البطاقة** (`rail='CARD'`، قيد `DEBIT SYS-CARDS`)؛
  الدفع بـ `card_token` يخصم من **حساب العميل** مباشرة (`rail='ACCOUNT'`).
  الاسترداد يعيد المبلغ لنفس المسار الذي دُفع منه.
يفحص أن الطلب `PENDING` ويخص المستخدم، والبطاقة نشطة وتخص المستخدم، و**المتاح** ≥ الإجمالي،
ثم في معاملة واحدة: يُنشئ `payments` + قيد `PAYMENT` (مدين العميل بالإجمالي / دائن `SYS-MERCHANT` بالصافي،
`SYS-TAX` بالضريبة، `SYS-SHIPPING` بالشحن) + حجز `PAY-HOLD-<payment_id>` (`CAPTURED`) + `bank_payment_links`
+ صف `ledger` (`PURCHASE` بالسالب) + `orders.status='PAID'`.
- `200` (جديد): `{"status":"APPROVED","payment_id":1,"reference":"PAY-XXXXXXXXXX","duplicate":false,"balance":900.0}`
- `200` (إعادة بنفس `idempotency_key`): `{"status":"APPROVED","payment_id":1,"duplicate":true}`
  (الحالة المعادة هي حالة الدفعة الحالية؛ قد تكون `REFUNDED` بعد الاسترداد).
- `400`: مفتاح غير صالح، طلب غير موجود/ليس `PENDING`، بطاقة غير معروفة/غير نشطة.
- `402 INSUFFICIENT_FUNDS`: المتاح أقل من الإجمالي (يشمل أثر الحجوزات النشطة). **لا يتغير أي شيء**؛ الطلب يبقى `PENDING`.

### `POST /api/payments/refund` 🔒
الجسم: `{"order_id": 1}`. يتطلب دفعة `APPROVED` غير مستردة للطلب.
يُنشئ `refunds`، يحدّث `payments/orders` إلى `REFUNDED`، ويكتب قيد `REFUND` يعكس أطراف قيد `PAYMENT` المرتبط
(أو `DEBIT SYS-MERCHANT` / `CREDIT` العميل للمبيعات التاريخية من V0.1)، ويحدّث المرآة.
- `200`: `{"status":"REFUNDED","amount":1100.0,"balance":2000.0}`
- `400`: لا توجد دفعة ناجحة قابلة للاسترداد، أو سبق استردادها.

### `GET /api/ledger` 🔒
حركات كشف الحساب القديم (الأحدث أولاً): `[{kind, amount_piasters, reference, note, created_at, amount}]`.
`kind` ∈ `TOPUP`, `PURCHASE` (مبلغ سالب), `REFUND`.

### `GET /api/transactions` 🔒
عمليات الدفع: `[{id, order_id, amount_piasters, status, created_at, amount}]`.

---

## 3. الطبقة المصرفية (V0.2) 🔒

كل مسارات `/api/banking/*` تتطلب تسجيل الدخول (`401` بدون جلسة).

### `GET /api/banking/account`
```json
{
  "account": {"id": 2, "user_id": 2, "code": "USR-00000002", "name": "Wallet account — alice",
              "account_type": "CUSTOMER", "created_at": "2026-12-15 20:00:00"},
  "balance_piasters": 89900, "balance": 899.0,
  "held_piasters": 0, "held": 0.0,
  "available_piasters": 89900, "available": 899.0,
  "holds": [{"op_key": "H-1", "amount_piasters": 10000, "amount": 100.0, "description": "…",
             "status": "ACTIVE", "journal_id": null, "created_at": "…", "updated_at": "…"}]
}
```

### `GET /api/banking/entries?limit=100`
حركات الحساب (الأحدث أولاً). `limit` بين 1 و500 (الافتراضي 100؛ قيمة غير رقمية → `400`).
```json
[{"journal_id": 5, "reference": "TRF-1", "kind": "TRANSFER", "description": "تحويل داخلي إلى المستخدم #3",
  "side": "DEBIT", "amount_piasters": 10100, "amount": 101.0, "signed_piasters": -10100,
  "created_at": "2026-12-15 21:00:00"}]
```
`signed_piasters`: موجب للدائن وسالب للمدين.

### `GET /api/banking/statement?from=YYYY-MM-DD&to=YYYY-MM-DD`
التواريخ اختيارية وبتوقيت UTC. `from > to` أو تاريخ غير صالح → `400`.
```json
{
  "account": {"id": 1, "user_id": 1, "code": "USR-00000001", "name": "Wallet account — demo"},
  "from": null, "to": null,
  "opening_piasters": 0, "opening": 0.0,
  "closing_piasters": 90000, "closing": 900.0,
  "total_debit_piasters": 110000, "total_credit_piasters": 200000,
  "entries_count": 2,
  "entries": [
    {"journal_id": 1, "reference": "TOPUP-TOP-…", "kind": "TOPUP", "description": "شحن افتراضي للمحفظة",
     "created_at": "…", "side": "CREDIT", "amount_piasters": 200000, "amount": 2000.0,
     "signed_piasters": 200000, "balance_after_piasters": 200000, "balance_after": 2000.0},
    {"journal_id": 2, "reference": "PAYMENT-idem-70", "kind": "PAYMENT", "description": "دفع الطلب #1",
     "created_at": "…", "side": "DEBIT", "amount_piasters": 110000, "amount": 1100.0,
     "signed_piasters": -110000, "balance_after_piasters": 90000, "balance_after": 900.0}
  ]
}
```
`opening` = صافي الحركات قبل `from`؛ الحركات مرتّبة تصاعدياً بترتيب التسجيل مع رصيد جارٍ بعد كل حركة.

### `GET /api/banking/limits`
```json
{
  "transfer_max_piasters": 500000, "transfer_max": 5000.0,
  "transfer_daily_limit_piasters": 1000000, "transfer_daily_limit": 10000.0,
  "transfer_used_today_piasters": 0, "transfer_used_today": 0.0,
  "transfer_remaining_today_piasters": 1000000, "transfer_remaining_today": 10000.0,
  "topup_daily_limit_piasters": 2000000, "topup_daily_limit": 20000.0,
  "topup_used_today_piasters": 0, "topup_used_today": 0.0,
  "topup_remaining_today_piasters": 2000000, "topup_remaining_today": 20000.0,
  "transfer_fee": {"rate": "0.5%", "min_piasters": 100, "min": 1.0, "max_piasters": 2500, "max": 25.0},
  "day_basis": "UTC (date('now') in SQLite)"
}
```

### `GET /api/banking/users?q=<text>` 🔒
بحث مستخدمين بالاسم المستعار لواجهة التحويل (V0.3). يعيد `[{"id": 3, "username": "bob"}]`
(بدون المستخدم الحالي، حد أقصى 10 نتائج). `q` اختياري — فارغ يعيد أول 10 مستخدمين.

### `GET /api/banking/audit?limit=100`
سجل تدقيق المستخدم الحالي (الأحدث أولاً):
```json
[{"id": 3, "created_at": "…", "actor_user_id": 1, "action": "PAYMENT", "op_key": "PAYMENT-idem-72",
  "journal_id": 2, "hold_id": 1, "account_id": 1, "amount_piasters": 110000,
  "balance_before_piasters": 200000, "balance_after_piasters": 90000,
  "details": {"order_id": 1, "payment_id": 1, "hold_op_key": "PAY-HOLD-1"}}]
```
`action` ∈ `TOPUP`, `PAYMENT`, `REFUND`, `TRANSFER`, `HOLD_AUTHORIZE`, `HOLD_CAPTURE`, `HOLD_VOID`, `REVERSAL`.

### `GET /api/banking/risk-alerts?limit=100`
تنبيهات المخاطر للمستخدم الحالي (الأحدث أولاً):
```json
[{"id": 1, "created_at": "…", "user_id": 2, "rule": "LARGE_TRANSFER", "severity": "MEDIUM",
  "journal_id": 4, "details": {"amount_piasters": 300000, "threshold_piasters": 300000}}]
```
`rule` ∈ `LARGE_TRANSFER` (≥ 3,000 ج.م، `MEDIUM`)، `VELOCITY_TRANSFERS` (≥ 3 تحويلات في 60 ثانية، `HIGH`).
تنبيه فقط — لا يمنع العملية.

### `GET /api/banking/ledger-check`
```json
{
  "balanced": true, "journals": 6, "entries": 17,
  "total_debit_piasters": 512500, "total_credit_piasters": 512500,
  "sum_of_account_balances_piasters": 0,
  "unbalanced_journals": [], "negative_customer_accounts": [],
  "accounts": [{"id": 1, "code": "SYS-OPENING", "name": "…", "account_type": "SYSTEM",
                "user_id": null, "balance_piasters": -200000, "balance": -2000.0}]
}
```
`balanced = true` يتطلب: إجمالي المدين = إجمالي الدائن، لا قيود غير متوازنة، مجموع أرصدة كل الحسابات = 0،
ولا حساب عميل سالب.

### `GET /api/banking/reconciliation`
```json
{
  "items": [{"user_id": 2, "username": "alice", "wallet_piasters": 90000, "wallet": 900.0,
             "ledger_piasters": 90000, "ledger": 900.0, "opening_piasters": 90000, "opening": 900.0,
             "difference_piasters": 0, "difference": 0.0,
             "expected_difference_piasters": 0, "expected_difference": 0.0,
             "residual_piasters": 0, "residual": 0.0, "difference_reason": "matched"}],
  "matched_count": 3, "divergent_count": 0, "unexplained_count": 0,
  "legacy_ledger_watermark": 1, "note": "…"
}
```
`difference_reason`: `matched` أو `unexplained_wallet_movement` (أي فرق غير صفري = تلاعب/تلف).

### `POST /api/banking/transfer`
الجسم: `{"target_user_id": 3, "amount": 125.50, "op_key": "TRF-001"}` (`op_key` اختياري — يُولَّد تلقائياً).
الرسوم = 0.5% مقيّدة بين 1.00 و25.00 ج.م، تُخصم من المرسل مع المبلغ وتُقيَّد في `SYS-FEES`.
```json
{"duplicate": false, "reference": "TRF-001", "journal_id": 5,
 "amount_piasters": 12550, "amount": 125.5, "fee_piasters": 100, "fee": 1.0,
 "total_debit_piasters": 12650, "total_debit": 126.5,
 "target_user_id": 3, "balance_piasters": 87350, "balance": 873.5,
 "available_piasters": 87350, "available": 873.5}
```
- إعادة إرسال نفس `op_key` لنفس المستخدم: `200` مع `"duplicate": true` ونفس النتيجة (بدون قيد جديد).
- `400`: مبلغ غير صالح، تحويل للنفس، مستخدم مستهدف غير موجود.
- `402 INSUFFICIENT_FUNDS`: المتاح < المبلغ + الرسوم.
- `409 DUPLICATE_OPERATION`: `op_key` يخص عملية/مستخدم آخر أو حجزاً.
- `422 LIMIT_EXCEEDED`: المبلغ > 5,000 ج.م، أو يتجاوز الحد اليومي (10,000 ج.م على الأصل فقط).

### `POST /api/banking/authorize`
الجسم: `{"amount": 200, "description": "حجز بطاقة", "op_key": "HOLD-1"}` (`description` و`op_key` اختياريان).
يخفض المتاح دون تغيير الرصيد. الاستجابة:
```json
{"duplicate": false, "op_key": "HOLD-1", "status": "ACTIVE",
 "amount_piasters": 20000, "amount": 200.0, "description": "حجز بطاقة", "journal_id": null,
 "balance_piasters": 100000, "balance": 1000.0,
 "held_piasters": 20000, "held": 200.0,
 "available_piasters": 80000, "available": 800.0}
```
- `402 INSUFFICIENT_FUNDS`: المتاح أقل من المبلغ.
- `409 DUPLICATE_OPERATION`: نفس `op_key` بمبلغ مختلف أو لحساب آخر، أو `op_key` يخص قيداً.
- إعادة نفس `op_key` بنفس المبلغ: `"duplicate": true`.

### `POST /api/banking/capture`
الجسم: `{"op_key": "HOLD-1"}`. يحوّل الحجز `ACTIVE → CAPTURED`، يرحّل قيد `HOLD_CAPTURE`
(`DEBIT` العميل / `CREDIT SYS-MERCHANT`) ويخصم من المرآة. الاستجابة بنفس شكل الحجز مع `journal_id` و`status: "CAPTURED"`.
- إعادة الالتقاط: `"duplicate": true`.
- `400`: حجز غير موجود/لا يخص المستخدم، أو ملغى (`VOID`).
- `402 INSUFFICIENT_FUNDS`: الرصيد أقل من مبلغ الحجز.

### `POST /api/banking/void`
الجسم: `{"op_key": "HOLD-1"}`. يحرّر الحجز `ACTIVE → VOID` دون أي قيد. إعادة الإلغاء: `"duplicate": true`.
`400`: حجز غير موجود/لا يخص المستخدم، أو مُلتقط (`CAPTURED`).

### `POST /api/banking/reverse`
الجسم: `{"journal_id": 5, "reason": "تحويل خاطئ", "op_key": "REV-1"}` (`op_key` اختياري، `reason` مطلوب).
ينشئ قيد `REVERSAL` بأطراف معكوسة لقيد `TRANSFER` أو `HOLD_CAPTURE`، ويعيد المرآة.
```json
{"duplicate": false, "reference": "REV-1", "journal_id": 8, "reverses_journal_id": 5,
 "kind": "REVERSAL", "reason": "تحويل خاطئ",
 "balance_piasters": 100000, "balance": 1000.0,
 "available_piasters": 100000, "available": 1000.0,
 "entries": [{"account_id": 2, "side": "CREDIT", "amount_piasters": 10100, "amount": 101.0}, …]}
```
- إعادة نفس `op_key` لنفس القيد: `"duplicate": true` (استجابة مختصرة).
- `400`: قيد غير موجود، نوع غير قابل للعكس (`TOPUP`/`PAYMENT`/`REFUND`/`OPENING_*`)، ليس للمستخدم
  (`actor_user_id` مختلف — حتى لو كان المستخدم طرفاً مستلماً)، أو معكوس مسبقاً، أو `reason` فارغ.
- `402 INSUFFICIENT_FUNDS`: أحد الحسابات العملاء المدينين في القيد المعكوس لا يملك متاحاً كافياً.
- `409 DUPLICATE_OPERATION`: `op_key` مستخدم لعملية أخرى.

---

## 4. أمثلة كاملة (curl)

```bash
BASE=http://127.0.0.1:8765

# تسجيل مستخدمين
curl -s -c alice.txt -X POST $BASE/api/register -H "Content-Type: application/json" \
  -d '{"username":"alice","password":"secret123"}'
curl -s -c bob.txt -X POST $BASE/api/register -H "Content-Type: application/json" \
  -d '{"username":"bob","password":"secret123"}'

# شحن alice بـ 1000 ج.م
curl -s -b alice.txt -X POST $BASE/api/wallets/topup -H "Content-Type: application/json" -d '{"amount":1000}'

# تحويل 100 ج.م إلى bob (المستخدم 3) — الرسوم 1.00
curl -s -b alice.txt -X POST $BASE/api/banking/transfer -H "Content-Type: application/json" \
  -d '{"target_user_id":3,"amount":100,"op_key":"TRF-1"}'

# حجز 200 ثم إلغاؤه
curl -s -b alice.txt -X POST $BASE/api/banking/authorize -H "Content-Type: application/json" \
  -d '{"amount":200,"description":"حجز","op_key":"H-1"}'
curl -s -b alice.txt -X POST $BASE/api/banking/void -H "Content-Type: application/json" -d '{"op_key":"H-1"}'

# كشف الحساب والحدود والتدقيق والمطابقة
curl -s -b alice.txt "$BASE/api/banking/statement"
curl -s -b alice.txt "$BASE/api/banking/limits"
curl -s -b alice.txt "$BASE/api/banking/audit?limit=10"
curl -s -b alice.txt "$BASE/api/banking/ledger-check"
curl -s -b alice.txt "$BASE/api/banking/reconciliation"

# عكس التحويل
curl -s -b alice.txt -X POST $BASE/api/banking/reverse -H "Content-Type: application/json" \
  -d '{"journal_id":2,"reason":"تحويل خاطئ","op_key":"REV-1"}'
```

## 5. ملاحظات سلوكية

- **الذرّية:** كل عملية كتابة داخل معاملة SQLite واحدة (`BEGIN IMMEDIATE`)؛ إما تنجح كاملة أو لا يتغير شيء.
- **الطلبات المتزامنة:** SQLite يسلسل الكتّاب؛ في سباق حجز على نفس الرصيد ينجح طلب واحد فقط.
- **التوقيت:** كل التواريخ UTC بصيغة `YYYY-MM-DD HH:MM:SS` (و`date('now')` للحدود اليومية).
- **الحد الأقصى للمبلغ:** `100,000,000` قرش لكل عملية إدخال؛ حد التحويل الواحد `500,000` قرش.
- **`limit`** في مسارات القوائم يُقصّ إلى المدى `1..500`؛ القيمة غير الرقمية → `400`.
- **المسارات غير المعروفة:** تحت `/api/` → `404 {"error":"المسار غير موجود."}`.
