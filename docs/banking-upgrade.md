# ترقية V0.2 — الطبقة المصرفية فوق VirtualNet V0.1 (المرحلة الثانية)

> **مرجع تاريخي:** يصف هذا الملف تنفيذ V0.2 ولا يمثل مواصفات V0.5.1 الحالية. راجع
> [`architecture.md`](architecture.md) و[`data-model.md`](data-model.md) و[`api-reference.md`](api-reference.md)
> للسلوك الحالي.

**إصدار الحزمة:** `v0.2-stage2.0`. هذه الحزمة لا تنشئ نظاماً موازياً ولا تستبدل بنية V0.1؛ هي نفس الطبقة
المصرفية التي أُضيفت في Stage 1، لكنها الآن **مربوطة بالكامل بمسارات V0.1**: الشحن والشراء والاسترداد
تُرحَّل إلى دفتر الأستاذ، والمحفظة القديمة `wallets.balance_piasters` أصبحت **مرآة** لرصيد الحساب المصرفي
تُحدَّث في نفس المعاملة. أُضيف فوق ذلك: رسوم تحويل، حدود يومية، كشف حساب بفترة ورصيد افتتاحي/ختامي،
عكس القيود (Reversal) منفصل عن الاسترداد، ربط الدفعات بالحجوزات، سجل تدقيق قبل/بعد، وتنبيهات مخاطر.

> **قاعدة ذهبية في هذه المرحلة:** دفتر الأستاذ هو المصدر الوحيد للحقيقة. المحفظة مرآة. أي فرق بينهما
> (`difference_piasters != 0`) ليس متوقعاً ولا مبرَّراً — هو تلاعب مباشر أو تلف بيانات.

---

## 1. ما تغيّر عن Stage 1

| البند | Stage 1 | Stage 2 |
|---|---|---|
| مصدر الحقيقة | `wallets` (الدفتر اختياري) | **الدفتر** (`bank_entries`)؛ `wallets` مرآة تُحدَّث في نفس المعاملة |
| الشحن `POST /api/wallets/topup` | لا يكتب في الدفتر | `DEBIT SYS-CLEARING` / `CREDIT` حساب العميل + فحص الحد اليومي للشحن |
| الدفع `POST /api/payments/authorize` | لا يكتب في الدفتر | قيد `PAYMENT`: `DEBIT` العميل بالإجمالي / `CREDIT` `SYS-MERCHANT` + `SYS-TAX` + `SYS-SHIPPING` |
| الاسترداد `POST /api/payments/refund` | لا يكتب في الدفتر | قيد `REFUND` يعكس قيد `PAYMENT` الأصلي (أو `SYS-MERCHANT → العميل` للمبيعات التاريخية) |
| الحجز والدفع | لا علاقة بينهما | `bank_payment_links` يربط `payment_id` بـ `hold_id` و`journal_id` و`refund_journal_id`؛ حجز `PAY-HOLD-<id>` يُنشأ `ACTIVE` ثم يصبح `CAPTURED` ذرّياً |
| التحويلات | بدون رسوم وبدون حدود | رسوم 0.5% (بحد أدنى 1.00 وأقصى 25.00 ج.م) + حد لكل تحويل + حد يومي + تنبيهات مخاطر |
| المطابقة `reconciliation` | تشرح الفرق (`expected_difference`, `unlinked_legacy_flows`, …) | `expected_difference = 0` دائماً؛ أي فرق = `unexplained_wallet_movement` |
| كشف الحساب | قائمة حركات فقط | `statement` بفترة (`from`/`to` UTC) + رصيد افتتاحي + رصيد جارٍ بعد كل حركة + رصيد ختامي + إجمالي مدين/دائن |
| عكس القيد | غير موجود | `POST /api/banking/reverse`: قيد عكسي `REVERSAL` يقلب أطراف قيد `TRANSFER` أو `HOLD_CAPTURE`، مرة واحدة فقط، ولا يعدّل القيد الأصلي |
| التدقيق | لا يوجد | `bank_audit`: كل عملية مع `balance_before` / `balance_after` / `details` |
| المخاطر | لا يوجد | `bank_risk_alerts`: `LARGE_TRANSFER` و`VELOCITY_TRANSFERS` — للتنبيه فقط ولا تمنع العملية |
| الاختبارات | 51 | **77** (10 قبول + 55 وحدة/تكامل + 12 HTTP) |

---

## 2. خريطة التعديلات

| الملف | الإجراء | التفصيل |
|---|---|---|
| `virtualnet/config.py` | إضافة ثوابت | حدود التحويل والشحن، نسبة الرسوم وحدودها، عتبات التنبيهات |
| `virtualnet/banking.py` | إعادة كتابة | محرك Stage 2 الكامل: المخطط، الترحيل، التحويلات بالرسوم والحدود، الحجوزات، العكس، كشف الحساب، سجل التدقيق، التنبيهات، المطابقة، خطافات `record_topup` / `record_payment` / `record_refund` |
| `virtualnet/db.py` | إضافة | `session()` سياق اتصال يُغلق الاتصال دائماً (يمنع قفل الملف على Windows) + استدعاء الترحيل في `init_db()` |
| `virtualnet/service.py` | ربط | `topup` / `pay_order` / `refund` تستدعي الطبقة المصرفية داخل نفس معاملة `BEGIN IMMEDIATE`؛ كل الاستعلامات تستخدم `session()` |
| `virtualnet/server.py` | مسارات | مسارات `GET` جديدة: `statement`, `limits`, `audit`, `risk-alerts` + `POST /api/banking/reverse` + تحويل `LimitExceeded` إلى 422 و`DuplicateOperation` إلى 409 |
| `tests/test_banking.py` | استبدال | 55 اختبار Stage 2 |
| `tests/test_http_banking.py` | استبدال | 12 اختبار HTTP Stage 2 |
| `tests/test_acceptance.py` | `setUp` فقط | تنظيف جداول البنك الجديدة قبل حذف المستخدمين |
| `web/` | **بدون تغيير** | شاشات البنك الجديدة في الواجهة مؤجلة؛ الـ API جاهز لها |

---

## 3. نموذج البيانات (8 جداول)

جميعها تُنشأ بـ `CREATE TABLE IF NOT EXISTS` عند `init_db()`، ولا تُعدَّل جداول V0.1 إطلاقاً.

| الجدول | الغرض | القيود المهمة |
|---|---|---|
| `bank_accounts` | دليل الحسابات | `user_id UNIQUE` (NULL للنظامية)، `code UNIQUE`، `account_type IN ('CUSTOMER','SYSTEM')` |
| `bank_journals` | رأس القيد | **`op_key UNIQUE`**، `kind`، `description`، `actor_user_id`، `reverses_journal_id` (فهرس فريد جزئي `idx_bank_journals_reverses` يضمن عكس القيد مرة واحدة فقط) |
| `bank_entries` | أطراف القيد | `side IN ('DEBIT','CREDIT')`، `CHECK(amount_piasters > 0)`، فهارس على `journal_id` و`account_id` |
| `bank_holds` | الحجوزات | **`op_key UNIQUE`**، `status IN ('ACTIVE','CAPTURED','VOID')`، `amount_piasters > 0` |
| `bank_migrations` | علامات الترحيل | `name PRIMARY KEY`، `completed_at`، `details` (JSON) |
| `bank_payment_links` | ربط الدفع بالحجز والقيد | `payment_id PRIMARY KEY`، `hold_id`، `journal_id`، `refund_journal_id` |
| `bank_audit` | سجل التدقيق | `action`، `op_key`، `journal_id`، `hold_id`، `account_id`، `amount_piasters`، `balance_before_piasters`، `balance_after_piasters`، `details` (JSON) |
| `bank_risk_alerts` | تنبيهات المخاطر | `rule`، `severity`، `journal_id`، `details` (JSON) |

القيود أعلاه على مستوى SQLite نفسه (UNIQUE / CHECK / FOREIGN KEY)، وليست فحوصاً في Python فقط؛ اختبار
`test_83_op_key_unique_at_db_level` يثبت ذلك بمحاولة إدراج مباشرة.

### أكواد `kind` في `bank_journals`

| `kind` | المصدر | الأطراف |
|---|---|---|
| `OPENING_BALANCE` | الترحيل من V0.1 | `DEBIT SYS-OPENING` / `CREDIT` العميل |
| `OPENING_MERCHANT_BALANCE` | الترحيل من V0.1 | `DEBIT SYS-OPENING` / `CREDIT SYS-MERCHANT` |
| `TOPUP` | `service.topup` | `DEBIT SYS-CLEARING` / `CREDIT` العميل |
| `PAYMENT` | `service.pay_order` | `DEBIT` العميل بالإجمالي / `CREDIT SYS-MERCHANT` + `SYS-TAX` + `SYS-SHIPPING` |
| `REFUND` | `service.refund` | عكس أطراف `PAYMENT` الأصلي (أو `DEBIT SYS-MERCHANT` / `CREDIT` العميل للمبيعات التاريخية) |
| `TRANSFER` | `banking.transfer` | `DEBIT` المرسل (المبلغ + الرسوم) / `CREDIT` المستقبل بالمبلغ / `CREDIT SYS-FEES` بالرسوم |
| `HOLD_CAPTURE` | `banking.capture` | `DEBIT` العميل / `CREDIT SYS-MERCHANT` |
| `REVERSAL` | `banking.reverse` | قلب أطراف قيد `TRANSFER` أو `HOLD_CAPTURE` |

---

## 4. دليل الحسابات

| الحساب | النوع | طبيعته | من يستخدمه |
|---|---|---|---|
| `USR-%08d` | CUSTOMER | دائن (رصيد موجب = أموال العميل) | كل مستخدم V0.1 (يُنشأ عند الترحيل أو التسجيل) |
| `SYS-OPENING` | SYSTEM | مدين بطبيعته (رصيد سالب) | الطرف المقابل للأرصدة الافتتاحية والمبيعات التاريخية |
| `SYS-CLEARING` | SYSTEM | مدين عند الشحن | الطرف المقابل لعمليات الشحن (أموال خارجية افتراضية) |
| `SYS-MERCHANT` | SYSTEM | دائن | حساب التسوية للتاجر: صافي المبيعات، ويُخصم عند الاسترداد |
| `SYS-TAX` | SYSTEM | دائن | الضريبة المستحقة (5%) |
| `SYS-SHIPPING` | SYSTEM | دائن | رسوم التوصيل المستحقة (50 ج.م) |
| `SYS-FEES` | SYSTEM | دائن | إيرادات رسوم التحويلات |

---

## 5. القواعد المصرفية

### 5.1 الرسوم
- رسم التحويل = 0.5% من المبلغ، مقيّد بين **1.00** و**25.00** ج.م (`transfer_fee()`).
- يُخصم من المرسل مع المبلغ: `DEBIT المرسل = المبلغ + الرسوم`، ويُقيَّد `CREDIT SYS-FEES` بالرسوم.
- الرسوم لا تُحتسب ضمن الحد اليومي للتحويلات.

### 5.2 الحدود (كل الأيام بتوقيت UTC عبر `date('now')`)
| الحد | القيمة | ملاحظات |
|---|---|---|
| أقصى تحويل واحد | 5,000.00 ج.م (`500_000` قرش) | يُرفض بـ `LIMIT_EXCEEDED` قبل فحص الرصيد |
| الحد اليومي للتحويلات | 10,000.00 ج.م (`1_000_000` قرش) | يُحسب أصل التحويلات فقط (بدون الرسوم)، لكل مستخدم |
| الحد اليومي للشحن | 20,000.00 ج.م (`2_000_000` قرش) | يُحسب من صفوف `ledger` من نوع `TOPUP` لليوم الحالي |

`GET /api/banking/limits` يعرض القيم والمستخدم والمتبقي اليوم.

### 5.3 الحجوزات
- `authorize` يخفض **المتاح** (`balance − held`) دون تغيير الرصيد أو المحفظة.
- `capture` يرحّل قيد `HOLD_CAPTURE` (`DEBIT` العميل / `CREDIT SYS-MERCHANT`) ويخصم من المحفظة.
- `void` يحرّر الحجز دون أي قيد.
- تكرار `capture` أو `void` على نفس الحالة يعيد النتيجة الأصلية بـ `duplicate: true`.
- في `pay_order` يُنشأ حجز `PAY-HOLD-<payment_id>` بحالة `ACTIVE` ثم يتحول إلى `CAPTURED` في نفس المعاملة،
  ويُسجَّل الربط في `bank_payment_links`.

### 5.4 العكس (Reversal) مقابل الاسترداد (Refund)
| | `POST /api/banking/reverse` | `POST /api/payments/refund` |
|---|---|---|
| المجال | قيود مصرفية أصلية: `TRANSFER` و`HOLD_CAPTURE` فقط | طلبات الشراء (`PAYMENT`) |
| الآلية | قيد جديد `kind='REVERSAL'` بأطراف معكوسة، `reverses_journal_id` يشير للأصل | قيد `kind='REFUND'` يعكس أطراف `PAYMENT` المرتبط، ويُسجَّل `refund_journal_id` في `bank_payment_links` |
| من يملكه | الطرف المُنشئ للقيد (`actor_user_id`) فقط — المستقبل لا يستطيع سحب أموال وصلته | صاحب الطلب |
| التكرار | مرة واحدة لكل قيد (فهرس فريد جزئي)؛ إعادة نفس `op_key` ترجع `duplicate: true` | مرة واحدة لكل دفعة (`refunds.payment_id UNIQUE`) |
| القيد الأصلي | لا يُعدَّل ولا يُحذف أبداً | لا يُعدَّل ولا يُحذف أبداً |
| شرط كفاية الرصيد | يجب أن يكون رصيد كل حساب عميل مدين في القيد المعكوس كافياً (`available`) | لا ينطبق (دائن للعميل) |

### 5.5 كشف الحساب
`GET /api/banking/statement?from=YYYY-MM-DD&to=YYYY-MM-DD` (التواريخ UTC، اختيارية):
- `opening_piasters`: صافي الحركات قبل `from`.
- `entries[]`: كل حركة مع `side` و`amount_piasters` و`signed_piasters` و`balance_after_piasters` (رصيد جارٍ).
- `closing_piasters`: الرصيد الختامي، و`total_debit_piasters` / `total_credit_piasters` / `entries_count`.
- `from > to` أو تاريخ غير صالح → HTTP 400.

### 5.6 سجل التدقيق
كل عملية مصرفية تكتب صفاً في `bank_audit` داخل نفس المعاملة: `action` (`TOPUP`, `PAYMENT`, `REFUND`,
`TRANSFER`, `HOLD_AUTHORIZE`, `HOLD_CAPTURE`, `HOLD_VOID`, `REVERSAL`)، `op_key`، `journal_id`، `hold_id`،
`account_id`، `amount_piasters`، `balance_before_piasters`، `balance_after_piasters`، و`details` (JSON).

### 5.7 تنبيهات المخاطر (للتنبيه فقط — لا تمنع العملية)
| القاعدة | الشرط | الشدة |
|---|---|---|
| `LARGE_TRANSFER` | مبلغ التحويل ≥ 3,000.00 ج.م (`300_000` قرش) | `MEDIUM` |
| `VELOCITY_TRANSFERS` | 3 تحويلات أو أكثر خلال 60 ثانية لنفس المستخدم | `HIGH` |

`GET /api/banking/risk-alerts` يعيد تنبيهات المستخدم الحالي.

### 5.8 المطابقة (`GET /api/banking/reconciliation`)
- لكل مستخدم: `wallet_piasters` (المرآة) مقابل `ledger_piasters` (الدفتر).
- `difference_piasters = wallet − ledger`، و`expected_difference_piasters = 0` دائماً.
- `difference_reason`: `matched` إذا كان الفرق صفراً، و`unexplained_wallet_movement` لأي فرق آخر
  (مع `residual_piasters = difference`).
- `matched_count` / `divergent_count` / `unexplained_count` + `legacy_ledger_watermark` + `note`.
- تعديل مباشر لجدول `wallets` (بدون الدفتر) يظهر فوراً كفرق غير مفسَّر؛ اختبار
  `test_81_tampered_wallet_is_unexplained_difference` يثبت ذلك.

### 5.9 التزامن و SQLite
- كل عملية كتابة داخل `BEGIN IMMEDIATE` واحد (اتصال بوقت انتظار 15 ثانية)، وSQLite يسلسل الكتّاب.
- اختبار `test_47_three_thread_hold_race`: ثلاثة خيوط تحجز 600 ج.م من رصيد 1000 ج.م → ينجح واحد فقط،
  ولا يُترك أي صف لحجز فاشل.
- `session()` في `db.py` و`_tx()` في `banking.py` يغلقان الاتصال دائماً (Windows يقفل الملف وإلا).

---

## 6. الترحيل من V0.1 (غير مُتلِف ومرة واحدة)

`init_db()` ينفّذ داخل معاملة واحدة:
1. **الأرصدة الافتتاحية:** لكل محفظة رصيدها > 0: `DEBIT SYS-OPENING` / `CREDIT` حساب العميل.
2. **المبيعات التاريخية:** مجموع الدفعات `APPROVED` غير المستردة: `DEBIT SYS-OPENING` / `CREDIT SYS-MERCHANT`،
   حتى لا يُخصم حساب التسوية عند استرداد عملية قديمة.
3. **`bank_migrations`:** صفان (`V02_OPENING_BALANCES`, `V02_HISTORICAL_MERCHANT_SALES`) مع `details` (JSON):
   `stage`, `wallets_migrated` / `payments_count`, `total_amount_piasters`, `legacy_ledger_watermark`.
4. إعادة التشغيل لا تُكرر الترحيل (علامات `bank_migrations`)؛ قواعد Stage 1.0 التي لا تحتوي عمود `details`
   تُرقّى تلقائياً وتُملأ تفاصيلها (`backfilled: true`).
5. `wallets` و`ledger` و`orders` و`payments` و`refunds` لا تُعدَّل ولا تُحذف؛ يثبت ذلك اختبار
   `test_10_legacy_upgrade_preserves_v01_rows` بمقارنة لقطة كاملة قبل الترقية وبعدها.

---

## 7. واجهات API

### قراءة (تتطلب تسجيل الدخول)
| المسار | الوصف |
|---|---|
| `GET /api/banking/account` | الحساب، الرصيد، المحجوز، المتاح، قائمة الحجوزات |
| `GET /api/banking/entries?limit=` | حركات الحساب (الأحدث أولاً) |
| `GET /api/banking/statement?from=&to=` | كشف الحساب بفترة ورصيد افتتاحي/ختامي |
| `GET /api/banking/limits` | حدود التحويل والشحن + الرسوم + المستخدم اليوم |
| `GET /api/banking/audit?limit=` | سجل التدقيق للمستخدم الحالي |
| `GET /api/banking/risk-alerts?limit=` | تنبيهات المخاطر للمستخدم الحالي |
| `GET /api/banking/ledger-check` | فحص توازن كل القيود والحسابات |
| `GET /api/banking/reconciliation` | مطابقة المحافظ مع الدفتر |

### كتابة
| المسار | الجسم | ملاحظات |
|---|---|---|
| `POST /api/banking/transfer` | `target_user_id`, `amount`, `op_key` | الرسوم تُحسب تلقائياً |
| `POST /api/banking/authorize` | `amount`, `description`, `op_key` | `op_key` اختياري (يُولَّد تلقائياً) |
| `POST /api/banking/capture` | `op_key` | |
| `POST /api/banking/void` | `op_key` | |
| `POST /api/banking/reverse` | `journal_id`, `reason`, `op_key` | للقيد `TRANSFER` أو `HOLD_CAPTURE` فقط |

### رموز الأخطاء
| الحالة | `code` | السبب |
|---|---|---|
| 400 | — | مدخل غير صالح (مبلغ، تاريخ، حجز ملغى، قيد غير قابل للعكس، …) |
| 401 | — | غير مسجل الدخول |
| 402 | `INSUFFICIENT_FUNDS` | المتاح أقل من المطلوب (المبلغ + الرسوم، أو الحجز، أو التقاط، أو عكس) |
| 409 | `DUPLICATE_OPERATION` | `op_key` مستخدم لعملية أخرى/مستخدم آخر (عبر القيود والحجوزات) |
| 422 | `LIMIT_EXCEEDED` | تجاوز حد التحويل الواحد أو اليومي أو حد الشحن اليومي |

### أمثلة
```bash
# تحويل 125.50 ج.م من المستخدم 2 إلى المستخدم 3 (الرسوم 1.00 ج.م)
curl -b cookies.txt -X POST http://127.0.0.1:8765/api/banking/transfer \
  -H "Content-Type: application/json" \
  -d '{"target_user_id":3,"amount":125.50,"op_key":"TRF-001"}'
# → {"amount":125.5,"fee":1.0,"total_debit":126.5,"balance":...,"journal_id":...}

# كشف حساب لفترة
curl -b cookies.txt "http://127.0.0.1:8765/api/banking/statement?from=2026-12-01&to=2026-12-31"

# عكس تحويل خاطئ
curl -b cookies.txt -X POST http://127.0.0.1:8765/api/banking/reverse \
  -H "Content-Type: application/json" \
  -d '{"journal_id":7,"reason":"تحويل خاطئ","op_key":"REV-001"}'
```

---

## 8. الحدود المعروفة (خارج نطاق Stage 2)

هذه ليست فجوات في الربط، بل قدرات لم تُبنَ عمداً (توصية المراجعة: التوقف عند «محاكي جدّي»):
- **تعدد العملات** — كل المبالغ بالقرش المصري فقط.
- **الفوائد** — لا حساب فوائد ولا رسوم شهرية على الحسابات.
- **التسوية الخارجية** — `SYS-CLEARING` حساب افتراضي داخلي؛ لا ملفات تسوية من شبكة بطاقات حقيقية.
- **KYC / AML / تقارير رقابية** — لا تحقق هوية ولا إبلاغ معاملات مشبوهة (تنبيهات المخاطر بسيطة وللتنبيه فقط).
- **التشفير عند التخزين** — قاعدة SQLite غير مشفّرة؛ كلمات المرور مجزّأة PBKDF2 فقط.
- **واجهة البنك الجديدة** — كل ما سبق متاح عبر API فقط؛ `web/` لم يتغيّر.
- **طابور رسائل / خدمة منفصلة** — الخادم المحلي أحادي العملية + SQLite (مناسب لسطح مكتب محلي).
- **بطاقات حقيقية / شبكات خارجية** — لا اتصال بأي جهة خارجية.

---

## 9. الاختبارات والتحقق

```
py -3 -m unittest discover -s tests -v
Ran 77 tests ... OK
```

| الملف | العدد | التغطية |
|---|---|---|
| `tests/test_acceptance.py` | 10 | سيناريوهات V0.1 الأصلية (بدون تغيير في التأكيدات) |
| `tests/test_banking.py` | 55 | المخطط، المبالغ، الرسوم، الترحيل، التحويلات، الحدود، التنبيهات، الحجوزات (مع سباق 3 خيوط)، الدورة الكاملة شراء/استرداد، الاسترداد التاريخي، العكس، كشف الحساب، التدقيق، التلاعب، قيود UNIQUE |
| `tests/test_http_banking.py` | 12 | الخادم الحقيقي: تسجيل، شحن، تحويل، حجوزات، كشف حساب، حدود، تدقيق، تنبيهات، مطابقة، رموز 402/409/422/400/401، الدفع والاسترداد عبر HTTP، العكس |

### التراجع (Rollback)
- **قبل التشغيل:** خذ نسخة من `data/virtualnet.sqlite3`.
- **تراجع كامل:** أوقف الخادم، استعد النسخة الاحتياطية، ثم استعد ملفات V0.1 الأصلية (أو احذف
  `virtualnet/banking.py` وأزل استدعاء `ensure_schema_and_migrate` من `db.py` وربط `service.py`).
- **تراجع جزئي:** لا يمكن إلغاء الترحيل تلقائياً لأن جداول `bank_*` تحتوي بيانات؛ حذفها يدوياً
  (`bank_risk_alerts`, `bank_audit`, `bank_payment_links`, `bank_holds`, `bank_entries`, `bank_journals`,
  `bank_accounts`, `bank_migrations`) يعيد قاعدة V0.1 إلى حالتها لأن جداول V0.1 لم تُعدَّل.
