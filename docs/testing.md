# دليل الاختبارات — VirtualNet V0.5.1

## 1. التشغيل

```bash
test.bat
# أو
py -3 -m unittest discover -s tests -v
```

- **العدد الحالي:** 91 اختباراً (22 قبول + 56 طبقة مصرفية + 13 HTTP) — آخر نتيجة محفوظة في
  [`test-results.txt`](test-results.txt).
- **بيئة الاختبار:** Python 3.10.11، SQLite 3.40.1، مكتبات قياسية فقط.
- **العزل:** كل اختبار ينشئ قاعدة مؤقتة مستقلة (`tempfile.TemporaryDirectory`) ويوجّه `db.DATA`/`db.DB_PATH`
  إليها ثم يعيد القيم الأصلية في `tearDown`؛ لا يلمس `data/virtualnet.sqlite3` إطلاقاً.
- **اختبارات HTTP** تشغّل `server.Handler` الحقيقي على منفذ عشوائي (`127.0.0.1:0`) في خيط خلفي.

### تشغيل مجموعة واحدة
```bash
py -3 -m unittest tests.test_acceptance -v
py -3 -m unittest tests.test_banking -v
py -3 -m unittest tests.test_http_banking -v
py -3 -m unittest tests.test_banking.ReversalTests -v
py -3 -m unittest tests.test_banking.HoldTests.test_47_three_thread_hold_race -v
```

---

## 2. البنية والمساعدات

### `tests/test_banking.py` — `BankingBase`
| المساعد | الوظيفة |
|---|---|
| `session()` | سياق اتصال بـ SQLite يُغلق دائماً (يمنع قفل الملف على Windows) |
| `fresh_db()` | `db.init_db()` على قاعدة فارغة (منتج + demo + حسابات نظامية) |
| `legacy_db(with_sales=True, alice_balance=90000)` | يبني قاعدة V0.1 خاماً: demo(1) رصيد 0، alice(2) رصيد 900 ج.م + شراء غير مسترد 1100 ج.م، bob(3) رصيد 0 + شراء مسترد |
| `upgraded_legacy_db(...)` | `legacy_db` ثم `db.init_db()` (تشغيل الترحيل) |
| `snapshot()` | لقطة كل صفوف جداول V0.1 للمقارنة قبل/بعد الترقية |
| `fresh_users()` | قاعدة جديدة + alice (مشحونة 1000 ج.م) وbob (0) |
| `account_id(uid)` / `system_balance(code)` / `journal_by_key(op_key)` / `entries_of(jid)` / `count(table)` | استعلامات مساعدة |

`LEGACY_V01_SCHEMA` داخل الملف هو مخطط V0.1 الأصلي حرفياً (قبل وجود أي جدول `bank_*`) لمحاكاة الترقية.

### `tests/test_http_banking.py` — `HttpBankingTests`
`call(method, path, body, cookie)` عبر `http.client` (بدون مكتبات خارجية)، `register(prefix)` يسجل مستخدماً
جديداً ويعيد الكوكي، `topup(cookie, amount)`.

### `tests/test_acceptance.py`
اختبارات قبول V0.1 الأصلية؛ `setUp` فقط أضيف إليه تنظيف جداول البنك قبل حذف المستخدمين (المفاتيح الأجنبية).

---

## 3. اختبارات القبول الأساسية (10 من 22) — `tests/test_acceptance.py`

| الاختبار | يتحقق من |
|---|---|
| `test_01_seed_product_and_demo_user` | وجود المنتج `samsung-galaxy-virtual` والمستخدم demo برصيد 0 |
| `test_02_create_account_wallet_and_card` | إنشاء حساب + محفظة 0 + إصدار بطاقة `VNET-…` |
| `test_03_topup_and_balance` | شحن 900 ← الرصيد 900.0 |
| `test_04_insufficient_funds` | شحن 900 ثم محاولة شراء 1100 ← `InsufficientFunds` |
| `test_05_success_after_topup` | شحن 200 إضافية ثم نجاح الدفع |
| `test_06_idempotency_prevents_double_charge` | إعادة نفس `idempotency_key` لا تخصم مرتين |
| `test_07_invoice_order_totals` | الإجماليات 1000 + 50 + 50 = 1100 |
| `test_08_refund_successful_payment` | استرداد دفعة ناجحة يعيد المبلغ |
| `test_09_ledger_records_movements` | كشف `ledger` يسجل `TOPUP` و`PURCHASE` و`REFUND` |
| `test_10_database_persistence` | بقاء البيانات عبر إعادة فتح الاتصال/القاعدة |

تغطي الاختبارات الاثنا عشر الإضافية إصدار البطاقات العامة، الدفع كضيف، رفض اختلاف العملات،
الاستعادة والتتبع، ذرية الأحداث، وترحيل الطلبات والبطاقات القديمة؛ راجع مصفوفة
[`acceptance-tests.md`](acceptance-tests.md).

---

## 4. جرد اختبارات الطبقة المصرفية (56) — `tests/test_banking.py`

### `SchemaAndAccountTests` (4)
| الاختبار | يتحقق من |
|---|---|
| `test_01_fresh_db_creates_banking_schema` | الجداول الثمانية، الحسابات النظامية الستة، حساب demo `USR-00000001`، عمود `reverses_journal_id`، فهرس `idx_bank_journals_reverses`، توازن الدفتر |
| `test_02_parse_amount_piasters` | تحويل المبالغ لقرش ورفض 0/سالب/3 خانات عشرية/نص/Boolean/NaN/Infinity/تجاوز الحد |
| `test_03_transfer_fee_bounds` | حدود الرسم 0.5%: 1.00 (أدنى)، 5.00، 20.00، 25.00 (أقصى) |
| `test_04_account_for_user_idempotent` | إنشاء الحساب مرة واحدة، الكود `USR-%08d`، النوع CUSTOMER، رصيد 0 |

### `MigrationTests` (8)
| الاختبار | يتحقق من |
|---|---|
| `test_10_legacy_upgrade_preserves_v01_rows` | لقطة جداول V0.1 متطابقة قبل/بعد الترقية (غير مُتلِف) |
| `test_11_migration_markers_and_details` | صفّا `bank_migrations` مع `details`: المرحلة، `wallets_migrated=1`، `total=90000`، `payments_count=1`، `total=110000`، watermark |
| `test_12_opening_journal_balances` | رصيد alice 90000، `SYS-OPENING = -200000`، `SYS-MERCHANT = 110000`، `SYS-CLEARING = 0`، توازن الدفتر |
| `test_13_reinit_is_idempotent` | إعادة `init_db()` لا تضيف قيوداً/علامات/حسابات |
| `test_14_wallet_mirror_matches_ledger_after_upgrade` | المطابقة: 3 matched، فرق 0، `expected_difference=0`، `matched` |
| `test_15_new_user_gets_zero_account` | المستخدم الجديد يحصل على حساب صفري ويظهر في المطابقة (4 matched) |
| `test_16_stage1_markers_without_details_are_backfilled` | قاعدة Stage 1.0 (بلا `details`): إضافة العمود، تعليم `backfilled`، وعدم المساس بالمحافظ |
| `test_17_legacy_card_balances_move_to_currency_float_and_hash_cvv` | ترحيل الرصيد الافتتاحي حسب العملة وتجزئة CVV القديم |

### `TransferTests` (8)
| الاختبار | يتحقق من |
|---|---|
| `test_20_transfer_moves_funds_and_charges_fee` | تحويل 100 ج.م: رسوم 1.00، إجمالي خصم 101.00، أرصدة الدفتر والمرآة و`SYS-FEES` |
| `test_21_transfer_journal_entries` | أطراف القيد: مدين المرسل 10100، دائن المستقبل 10000، دائن الرسوم 100، النوع والفاعل |
| `test_22_idempotent_transfer_replay` | إعادة نفس `op_key`: `duplicate=true`، نفس القيد، لا قيد جديد، لا خصم إضافي |
| `test_23_op_key_owned_by_another_user_or_kind` | مفتاح مستخدم لدى مستخدم آخر أو لنوع آخر (حجز) ← `DuplicateOperation` |
| `test_24_invalid_transfers_rejected` | تحويل للنفس، مستهدف غير موجود، مبلغ 0 أو 3 خانات عشرية ← `ValueError` بلا أثر |
| `test_25_insufficient_available_including_fee` | 1000 ج.م لا تكفي لتحويل 1000 + رسوم 5.00؛ والحجز النشط يخفض المتاح |
| `test_26_wallet_mirror_and_reconciliation` | المرآة = الدفتر بعد التحويل، المطابقة 0 فروقات |
| `test_27_transfer_audit_has_before_after` | صف التدقيق: قبل 100000، بعد 89900، الرسوم والمستهدف في `details` |

### `LimitAndRiskTests` (6)
| الاختبار | يتحقق من |
|---|---|
| `test_28_single_transfer_max_limit` | 5000.01 ج.م ← `LimitExceeded` (قبل فحص الرصيد)؛ 5000 ج.م مسموح برسوم 25.00 |
| `test_29_daily_limit_counts_principal_only` | تحويلان 5000 ج.م يستهلكان الحد اليومي 10000 (الرسوم مستثناة)؛ الثالث ← `LimitExceeded`؛ الرصيد 995000 |
| `test_30_topup_daily_limit` | شحن 20000 ج.م ثم 0.01 ← `LimitExceeded`؛ المحفظة والقيود بلا تغيير |
| `test_31_large_transfer_alert_is_flag_only` | تحويل 3000 ج.م ← تنبيه `LARGE_TRANSFER` (MEDIUM) ولا يمنع التحويل |
| `test_32_velocity_alert_after_three_transfers` | ثلاثة تحويلات سريعة ← تنبيه `VELOCITY_TRANSFERS` (HIGH، count=3) عند الثالث فقط |
| `test_33_limits_summary_shape` | حقول `limits_summary`: الحدود، الرسوم، المستخدم اليوم، أساس اليوم UTC |

### `HoldTests` (9)
| الاختبار | يتحقق من |
|---|---|
| `test_40_authorize_reduces_available_not_balance` | الحجز يخفض المتاح فقط؛ الرصيد والمحفظة كما هما؛ الحجز في `holds` |
| `test_41_void_releases_hold` | الإلغاء يحرر المتاح ويغيّر الحالة `VOID`؛ الإعادة `duplicate=true` |
| `test_42_capture_posts_journal_and_mirrors_wallet` | الالتقاط يرحّل `HOLD_CAPTURE`، يقيّد `SYS-MERCHANT`، يخصم المرآة، والإعادة `duplicate=true` بلا قيد ثانٍ |
| `test_43_capture_voided_and_void_captured_rejected` | التقاط ملغى وإلغاء مُلتقط ← `ValueError` |
| `test_44_hold_insufficient_available` | حجز أكبر من المتاح ← `InsufficientAvailable` بلا صف |
| `test_45_hold_op_key_reuse_with_different_amount` | نفس `op_key` بمبلغ مختلف ← `DuplicateOperation`؛ بنفس المبلغ ← `duplicate=true` |
| `test_46_transfer_cannot_use_held_funds` | حجز 900 يمنع تحويل 100 (يحتاج 101) ويسمح بتحويل 99 (99 + 1.00 = 100 بالضبط) |
| `test_47_three_thread_hold_race` | 3 خيوط تحجز 600 من 1000: ينجح واحد، يفشل اثنان بـ `InsufficientAvailable`، صف واحد فقط، محجوز 600 |
| `test_48_hold_audit_actions` | صفوف التدقيق `HOLD_AUTHORIZE`/`HOLD_VOID`/`HOLD_CAPTURE` مع قبل/بعد وتفاصيل الحجز |

### `Stage2IntegrationTests` (6)
| الاختبار | يتحقق من |
|---|---|
| `test_50_topup_posts_ledger_and_mirrors_wallet` | الشحن: `SYS-CLEARING = -20000`، رصيد العميل 20000، المرآة 200.0، حركة `TOPUP`، مرجع `TOPUP-TOP-…` |
| `test_51_full_purchase_and_refund_cycle` | دورة كاملة: قيد `PAYMENT` موزّع (110000 / 100000 / 5000 / 5000)، حجز `PAY-HOLD-1` مُلتقط، ربط `bank_payment_links`، ثم استرداد يعكس الأطراف ويعيد الرصيد 2000.0 |
| `test_52_payment_idempotency` | إعادة الدفع بنفس المفتاح: `duplicate=true`، دفعة واحدة، قيد واحد، رصيد 90000 |
| `test_53_historical_v01_refund_reverses_merchant_clearing` | استرداد مبيعة V0.1: `SYS-MERCHANT` 110000 ← 0، رصيد alice 90000 ← 200000، المرآة متزامنة |
| `test_54_pay_order_blocked_by_active_hold_changes_nothing` | حجز 1900 يمنع دفع 1100: استثناء، اللقطة كما هي، لا دفعة/قيد/ربط، الطلب `PENDING`؛ بعد الإلغاء ينجح الدفع |
| `test_55_insufficient_funds_leaves_order_pending` | رصيد 500 لا يكفي 1100: الطلب `PENDING`، لا دفعات، لا قيود جديدة، مطابقة سليمة |

### `ReversalTests` (6)
| الاختبار | يتحقق من |
|---|---|
| `test_60_reverse_transfer_restores_all_accounts` | عكس تحويل: قيد `REVERSAL` بـ `reverses_journal_id`، عودة أرصدة الطرفين والرسوم، القيد الأصلي سليم، تدقيق وتوازن ومطابقة |
| `test_61_reverse_twice_rejected_and_idempotent_replay` | نفس `op_key` ← `duplicate=true`؛ مفتاح جديد لنفس القيد ← `ValueError` |
| `test_62_reverse_blocked_when_recipient_spent_funds` | المستقبل صرف جزءاً من المبلغ ← العكس يفشل بـ `InsufficientAvailable` بلا قيد |
| `test_63_only_banking_native_journals_are_reversible` | رفض عكس `TOPUP` و`PAYMENT` (للاسترداد مساره) |
| `test_64_cannot_reverse_other_users_journal` | المستقبل لا يستطيع عكس قيد المرسل ← `ValueError` |
| `test_65_reverse_hold_capture` | عكس `HOLD_CAPTURE`: عودة رصيد العميل و`SYS-MERCHANT` إلى 0 والمرآة 1000.0 |

### `StatementAndAuditTests` (3)
| الاختبار | يتحقق من |
|---|---|
| `test_70_statement_totals_and_running_balance` | كشف كامل: افتتاحي 0، ختامي 90000، إجمالي دائن 200000/مدين 110000، رصيد جارٍ بعد كل حركة، الحركات بالترتيب |
| `test_71_statement_period_filters` | `from` مستقبلي (كل الحركات قبله كافتتاحي)، `to` قديم (صفر)، فترة اليوم الحالي، `from > to` وتاريخ غير صالح ← `ValueError` |
| `test_72_audit_trail_before_after_and_isolation` | ترتيب الأحدث أولاً، قبل/بعد لكل عملية، `details` للدفع، وعزل سجل كل مستخدم |

### `IntegrityAndBoundaryTests` (6)
| الاختبار | يتحقق من |
|---|---|
| `test_80_ledger_check_balanced_after_mixed_operations` | خليط عمليات (شحن، تحويل، حجز/إلغاء/التقاط/عكس، شراء، استرداد): الدفتر متوازن، مجموع الأرصدة 0، لا سالب، مطابقة 0 فروقات |
| `test_81_tampered_wallet_is_unexplained_difference` | تعديل مباشر للمحفظة +500: فرق 500، `expected_difference=0`، `residual=500`، `unexplained_wallet_movement`؛ بعد التصحيح `matched` |
| `test_82_unbalanced_journal_rejected_without_trace` | قيد غير متوازن/بطرف واحد/مبلغ صفر ← `ValueError` ولا صف محفوظ |
| `test_83_op_key_unique_at_db_level` | `DuplicateOperation` من `post`، و`sqlite3.IntegrityError` عند إدراج مباشر مكرر في `bank_journals` و`bank_holds`، ووجود قيد UNIQUE على `op_key` |
| `test_84_bad_inputs_do_not_create_rows` | مدخلات خاطئة (مبلغ نص/سالب/صفر، قيد نصي، سبب فارغ) لا تنشئ قيوداً ولا تخلّ بالمطابقة |
| `test_85_audit_and_risk_are_per_user` | سجل التدقيق والتنبيهات معزولان لكل مستخدم (bob: TOPUP+TRANSFER وتنبيه؛ alice: TOPUP فقط) |

---

## 5. جرد اختبارات HTTP (12) — `tests/test_http_banking.py`

| الاختبار | يتحقق من |
|---|---|
| `test_01_banking_endpoints_require_login` | كل مسارات `/api/banking/*` ترجع 401 بدون جلسة (GET وPOST) |
| `test_02_register_creates_bank_account` | التسجيل ينشئ حساباً `USR-…` صفرياً، `/api/me`، ورفض اسم مكرر/كلمة قصيرة بـ 400 |
| `test_03_topup_updates_wallet_and_bank_ledger` | الشحن عبر HTTP: المحفظة، `/api/banking/account`، `/api/banking/entries`، `/api/ledger`، ورفض مبلغ سالب 400 |
| `test_04_transfer_endpoint_fee_and_idempotency` | تحويل عبر HTTP مع الرسوم، إعادة الإرسال `duplicate=true`، حساب المستلم، مرآة المرسل، حركة واحدة |
| `test_05_hold_lifecycle_endpoints` | `authorize → void` ثم `authorize → capture` عبر HTTP، أثر المرآة، والتقاط حجز ملغى/غير موجود 400 |
| `test_06_statement_limits_audit_and_risk_endpoints` | كشف الحساب والفترة وتواريخ خاطئة 400، الحدود، التدقيق و`limit=1`، التنبيهات، `limit=abc` 400، طلب غير موجود 400، مسار 404 |
| `test_07_ledger_check_and_reconciliation_endpoints` | `ledger-check` متوازن و`reconciliation` بلا فروقات وحقل `note` |
| `test_08_error_codes` | 402 `INSUFFICIENT_FUNDS`، 422 `LIMIT_EXCEEDED` للتحويل الواحد ولليومي، وتحديث `limits` |
| `test_09_topup_daily_limit_http` | 422 `LIMIT_EXCEEDED` للشحن اليومي مع بقاء المحفظة والحدود |
| `test_10_payment_and_refund_http_flow` | دورة الشراء والاسترداد عبر HTTP: `PAY-HOLD-<id>` مُلتقط في الحساب، حركة `PAYMENT` ثم `REFUND`، المطابقة والتوازن |
| `test_11_reverse_endpoint` | عكس عبر HTTP، إعادة `duplicate=true`، منع العكس الثاني 400، منع المستقبل 400، سبب مفقود 400 |
| `test_12_duplicate_operation_conflict` | 409 `DUPLICATE_OPERATION` عند إعادة استخدام `op_key` من مستخدم آخر أو لنوع آخر |

---

## 6. ما لا تغطيه الاختبارات الآلية

- **واجهة المتصفح (`web/`):** لا توجد اختبارات DOM/متصفح؛ تغطيتها عبر سيناريوهات القبول اليدوية
  في [`acceptance-tests.md`](acceptance-tests.md).
- **اختبارات حمل/أداء:** لا توجد (SQLite محلية بكاتب واحد).
- **فترات زمنية طويلة:** الحدود اليومية تُختبر داخل نفس اليوم UTC؛ لا توجد محاكاة لتقديم الساعة.
- **أمان الاختراق:** خارج النطاق.

---

## 7. إضافة اختبار جديد — الاصطلاحات

1. ضع اختبارات الوحدة/التكامل في `tests/test_banking.py` داخل الفئة المناسبة (أو فئة جديدة ترث `BankingBase`).
2. استخدم `self.fresh_db()` أو `self.fresh_users()` أو `self.upgraded_legacy_db()` لبيئة نظيفة.
3. استخدم `session()` للاستعلامات المباشرة (يُغلق الاتصال دائماً — مهم على Windows).
4. سمِّ الاختبار `test_NN_وصف_إنجليزي_مختصر` برقم في نطاق الفئة (10s ترحيل، 20s تحويل، 30s حدود،
   40s حجوزات، 50s تكامل، 60s عكس، 70s كشف/تدقيق، 80s سلامة).
5. لكل اختبار سلبي: تأكد أن الفشل **لا يترك أثراً** (عدّ القيود/الحجوزات أو مقارنة `snapshot()`).
6. اختبرات HTTP الجديدة: أضف في `tests/test_http_banking.py` عبر `self.call` و`self.register`.
7. شغّل المجموعة كاملة قبل التسليم وحدّث [`test-results.txt`](test-results.txt) وعدّ الاختبارات في
   `README.md` وهذا الملف و`project-context.md`.

```bash
{ echo "VirtualNet V0.2 stage 2 automated test run"; echo; py -3 -m unittest discover -s tests -v 2>&1; } > docs/test-results.txt
```
