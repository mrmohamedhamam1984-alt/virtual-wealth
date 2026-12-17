# نموذج البيانات — VirtualNet V0.5.1

قاعدة البيانات: **SQLite 3** في `data/virtualnet.sqlite3` (تُنشأ عند أول `init_db()`).
كل الاتصالات تُفعّل `PRAGMA foreign_keys=ON`، والتواريخ نصوص UTC بصيغة `YYYY-MM-DD HH:MM:SS`
(`CURRENT_TIMESTAMP`). كل المبالغ أعداد صحيحة بالقرش (`*_piasters`).

- **جداول V0.1 (8):** `users, wallets, cards, ledger, products, orders, payments, refunds` — لم تُعدَّل بنيتها في V0.2.
- **جداول V0.2 (8):** `bank_accounts, bank_journals, bank_entries, bank_holds, bank_migrations,
  bank_payment_links, bank_audit, bank_risk_alerts` — تُنشأ بـ `CREATE TABLE IF NOT EXISTS` في `banking.SCHEMA`.
- **جداول V0.3 (4):** `order_items, product_meta, card_details, order_shipping` — متجر متعدد
  المنتجات وبطاقات كاملة البيانات وعناوين شحن؛ تُنشأ في `db.init_db`. لا تُضاف صفوف جديدة إلى
  `products`/`cards`/`orders` عند الترقية (حفاظاً على سلامة الترحيل)، بينما تُزرع منتجات الكتالوج
  التجريبي فقط في القواعد الجديدة.
- **ترقية V0.4:** `card_details.balance_piasters` (رصيد لكل بطاقة) و`payments.rail`
  (`CARD`/`ACCOUNT`) تُضافان بـ `ALTER TABLE` للقواعد الموجودة؛ حساب نظامي جديد
  `SYS-CARDS` (عائم البطاقات مسبقة الدفع) في طبقة البنك.
- **ترقية V0.5:** جدول `customers` (عملاء البطاقات العامة: اسم/هاتف/عنوان) +
  `card_details.currency` (`EGP`/`USD`) بـ `ALTER TABLE`. الطلبات العامة تُنسب لحساب
  «ظلي» (`users` بكلمة مرور `!card-holder-no-login`) لكل عميل بطاقة.
- **ترقية V0.5.1:** أعمدة بصمات الاستعادة والتتبع، بصمة CVV، عملة المنتجات والطلبات والمدفوعات،
  جدول `order_events`، وجداول `operators` و`app_settings`. ترحّل أرصدة البطاقات القديمة إلى
  قيود افتتاحية في حسابات العائم حسب العملة، ويضاف حدث `MIGRATION_SNAPSHOT` للطلبات التي لا سجل لها.

> تظل بيانات العملاء والبطاقات والطلبات القديمة محفوظة. السجلات القديمة التي لا تملك رمز استعادة أو تتبع لا تمنح وصولاً عاماً. راجع [`architecture.md`](architecture.md) للحدود التشغيلية.

## `order_events` — أحداث الطلبات

| العمود | النوع المقترح | المعنى |
|---|---|---|
| `id` | INTEGER PK | معرّف الحدث |
| `order_id` | INTEGER FK → `orders(id)` | الطلب المعني |
| `status` | TEXT NOT NULL | الحالة الناتجة |
| `created_at` | TEXT UTC | وقت تسجيل الحدث |
| `actor_type` | TEXT NOT NULL | نوع الجهة التي سجلت الحدث |
| `actor_id` | INTEGER NULL | معرّف الجهة عند وجوده؛ `NULL` للأحداث الآلية |
| `event_type` | TEXT NOT NULL | مثل `STATUS_CHANGED` أو `MIGRATION_SNAPSHOT` |
| `metadata` | TEXT NOT NULL DEFAULT `'{}'` | JSON اختياري لبيانات تشغيلية غير حساسة |

تُفهرس الأحداث حسب الطلب والترتيب الزمني. إنشاء الحدث وتغيير الحالة يتمان داخل معاملة واحدة. `MIGRATION_SNAPSHOT` يسجل الحالة وقت الترحيل الفعلي فقط، ولا يدّعي تمثيل تاريخ سابق. `metadata` اختيارية ويجب ألا تحتوي بيانات البطاقة أو العنوان أو الهاتف أو أسرار التتبع.

---

## 1. العلاقات العامة

```mermaid
erDiagram
    users ||--|| wallets : "wallet (mirror)"
    users ||--o| bank_accounts : "USR-%08d"
    users ||--o{ cards : owns
    users ||--o{ orders : places
    orders ||--o| payments : "paid by"
    cards ||--o{ payments : used_for
    payments ||--o| refunds : "refunded by"
    payments ||--o| bank_payment_links : links
    bank_accounts ||--o{ bank_entries : posts
    bank_journals ||--o{ bank_entries : contains
    bank_accounts ||--o{ bank_holds : reserves
    bank_journals ||--o| bank_journals : "reverses_journal_id"
    bank_payment_links ||--o| bank_holds : hold_id
    bank_payment_links ||--o| bank_journals : journal_id
    users ||--o{ bank_audit : acts
    users ||--o{ bank_risk_alerts : triggers
    users ||--o{ ledger : "V0.1 statement"
```

> `wallets` جدول V0.1 منفصل عن `bank_accounts` (لا مفتاح أجنبي بينهما)؛ العلاقة منطقية: رصيد المحفظة = رصيد
> حساب العميل في الدفتر، ويُحدَّثان معاً في نفس المعاملة.

---

## 2. جداول V0.1 (8)

### `users`
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | المستخدم `1` = `demo` (بدون كلمة مرور قابلة للدخول) |
| `username` | TEXT | UNIQUE NOT NULL | 3 أحرف على الأقل |
| `password_hash` | TEXT | NOT NULL | PBKDF2-HMAC-SHA256 (180,000 دورة، ملح ثابت `VirtualNet-v1-local`) |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `wallets`
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `user_id` | INTEGER | UNIQUE NOT NULL, FK → `users(id)` | محفظة واحدة لكل مستخدم |
| `balance_piasters` | INTEGER | NOT NULL DEFAULT 0 | **مرآة** لرصيد حساب العميل في الدفتر |

### `cards`
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `user_id` | INTEGER | NOT NULL, FK → `users(id)` | |
| `brand` | TEXT | NOT NULL | `VISA` أو `MASTERCARD` |
| `public_token` | TEXT | UNIQUE NOT NULL | `VNET-` + 12 خانة hex؛ رمز اختباري وليس رقم بطاقة |
| `recovery_token_hash` | TEXT | UNIQUE NULL | بصمة رمز الاستعادة؛ الرمز الخام لا يُخزن |
| `status` | TEXT | NOT NULL DEFAULT 'ACTIVE' | |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `ledger` (كشف حساب V0.1)
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | `legacy_ledger_watermark` = أعلى `id` وقت الترحيل |
| `user_id` | INTEGER | NOT NULL, FK → `users(id)` | |
| `kind` | TEXT | NOT NULL | `TOPUP`, `PURCHASE` (مبلغ سالب), `REFUND` |
| `amount_piasters` | INTEGER | NOT NULL | |
| `reference` | TEXT | NOT NULL | `TOP-…`, `PAY-…`, `REF-…` |
| `note` | TEXT | NOT NULL | وصف عربي |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `products`
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | TEXT | PK | `samsung-galaxy-virtual` |
| `name` | TEXT | NOT NULL | |
| `description` | TEXT | NOT NULL | |
| `price_piasters` | INTEGER | NOT NULL | 100,000 قرش = 1000 ج.م |
| `stock` | INTEGER | NOT NULL | 100 |

### `orders`
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `user_id` | INTEGER | NOT NULL, FK → `users(id)` | |
| `product_id` | TEXT | NOT NULL, FK → `products(id)` | |
| `quantity` | INTEGER | NOT NULL | 1–10 |
| `subtotal_piasters` | INTEGER | NOT NULL | 100,000 × الكمية |
| `tax_piasters` | INTEGER | NOT NULL | 5% من المجموع الفرعي (5,000) |
| `shipping_piasters` | INTEGER | NOT NULL | 5,000 |
| `total_piasters` | INTEGER | NOT NULL | 110,000 للكمية 1 |
| `status` | TEXT | NOT NULL | `PENDING → PAID → REFUNDED` |
| `payment_ref` | TEXT | UNIQUE | `PAY-…` بعد الدفع |
| `currency` | TEXT | NOT NULL DEFAULT 'EGP' | عملة الطلب |
| `tracking_token_hash` | TEXT | UNIQUE NULL | بصمة رمز التتبع؛ الرمز الخام لا يُخزن |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `payments`
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `order_id` | INTEGER | UNIQUE NOT NULL, FK → `orders(id)` | دفعة واحدة لكل طلب |
| `user_id` | INTEGER | NOT NULL, FK → `users(id)` | |
| `card_id` | INTEGER | NOT NULL, FK → `cards(id)` | |
| `amount_piasters` | INTEGER | NOT NULL | = `orders.total_piasters` |
| `status` | TEXT | NOT NULL | `APPROVED` ثم `REFUNDED` |
| `idempotency_key` | TEXT | UNIQUE NOT NULL | يمنع الخصم المزدوج |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `refunds`
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `payment_id` | INTEGER | UNIQUE NOT NULL, FK → `payments(id)` | استرداد واحد لكل دفعة |
| `user_id` | INTEGER | NOT NULL | |
| `amount_piasters` | INTEGER | NOT NULL | كامل مبلغ الدفعة |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `order_items` (V0.3) — بنود الطلب
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `order_id` | INTEGER | NOT NULL, FK → `orders(id)` | |
| `product_id` | TEXT | NOT NULL, FK → `products(id)` | |
| `quantity` | INTEGER | NOT NULL | 1–10 لكل بند |
| `unit_price_piasters` | INTEGER | NOT NULL | سعر الوحدة وقت الطلب |
| `line_total_piasters` | INTEGER | NOT NULL | `unit_price × quantity` |

### `product_meta` (V0.3) — بيانات عرض الكتالوج
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `product_id` | TEXT | PK, FK ضمني → `products(id)` | |
| `category` | TEXT | NOT NULL DEFAULT 'general' | `phones, audio, wearables, accessories, displays` |
| `icon` | TEXT | NOT NULL DEFAULT '▣' | أيقونة العرض |
| `accent` | TEXT | NOT NULL DEFAULT '#7c5cff' | لون هوية المنتج |
| `specs` | TEXT | NOT NULL DEFAULT '{}' | JSON لمواصفات المنتج |

### `card_details` (V0.3) — بيانات البطاقة الكاملة
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `card_id` | INTEGER | PK, FK → `cards(id)` | |
| `pan` | TEXT | NOT NULL | رقم 16 خانة (Visa 4… / MC 5…، فحص Luhn) |
| `cvv` | TEXT | NOT NULL | فارغ بعد ترحيل V0.5.1؛ عمود توافق قديم |
| `cvv_hash` | TEXT | NULL | تجزئة salted PBKDF2؛ لا يعاد CVV بعد الإصدار |
| `expiry` | TEXT | NOT NULL | `MM/YY` |
| `balance_piasters` | INTEGER | NOT NULL DEFAULT 0 | رصيد البطاقة المسبق الدفع (V0.4) |
| `currency` | TEXT | NOT NULL DEFAULT 'EGP' | عملة الرصيد: EGP (قرش) أو USD (سنت) — V0.5 |

### `customers` (V0.5) — عملاء البطاقات العامة
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK | |
| `user_id` | INTEGER | UNIQUE, FK → `users(id)` | حساب «ظلي» بدون دخول |
| `full_name` | TEXT | NOT NULL | |
| `phone` | TEXT | NOT NULL | مفتاح البحث («بطاقاتي») — فهرس `idx_customers_phone` |
| `address` / `governorate` / `city` | TEXT | DEFAULT '' | عنوان العميل |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `order_shipping` (V0.3) — عنوان التوصيل
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `order_id` | INTEGER | PK, FK → `orders(id)` | |
| `full_name` | TEXT | NOT NULL | |
| `phone` | TEXT | NOT NULL | |
| `governorate` | TEXT | NOT NULL | |
| `city` | TEXT | NOT NULL | |
| `address` | TEXT | NOT NULL | |
| `notes` | TEXT | NOT NULL DEFAULT '' | |

---

## 3. جداول V0.2 (8)

### `bank_accounts` — دليل الحسابات
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `user_id` | INTEGER | UNIQUE, FK → `users(id)` | `NULL` للحسابات النظامية |
| `code` | TEXT | UNIQUE NOT NULL | `USR-%08d` أو `SYS-…` |
| `name` | TEXT | NOT NULL | |
| `account_type` | TEXT | NOT NULL, CHECK IN ('CUSTOMER','SYSTEM') | |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

الحسابات النظامية الستة (تُزرع عند كل `init_db` بـ `INSERT OR IGNORE`):

| `code` | الاسم | الطبيعة |
|---|---|---|
| `SYS-OPENING` | VirtualNet Opening Balance Equity | مدين بطبيعته (رصيد سالب) |
| `SYS-CLEARING` | VirtualNet Synthetic Clearing | مقاصة الشحن (مدين عند الشحن) |
| `SYS-MERCHANT` | VirtualNet Merchant Clearing | تسوية التاجر (دائن) |
| `SYS-TAX` | VirtualNet Tax Payable | الضريبة المستحقة |
| `SYS-SHIPPING` | VirtualNet Shipping Payable | الشحن المستحق |
| `SYS-FEES` | VirtualNet Fee Income | إيرادات رسوم التحويل |

### `bank_journals` — رأس القيد
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `op_key` | TEXT | **UNIQUE NOT NULL** | فريد عبر القيود والحجوزات معاً (فحص تطبيقي متقاطع) |
| `kind` | TEXT | NOT NULL | انظر جدول الأنواع أدناه |
| `description` | TEXT | NOT NULL | |
| `actor_user_id` | INTEGER | FK → `users(id)` | منشئ العملية (NULL لقيود الترحيل) |
| `reverses_journal_id` | INTEGER | FK → `bank_journals(id)` | للقيد `REVERSAL` أو `REFUND` المرتبط بدفعة |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `bank_entries` — أطراف القيد
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `journal_id` | INTEGER | NOT NULL, FK → `bank_journals(id)` | |
| `account_id` | INTEGER | NOT NULL, FK → `bank_accounts(id)` | |
| `side` | TEXT | NOT NULL, CHECK IN ('DEBIT','CREDIT') | |
| `amount_piasters` | INTEGER | NOT NULL, CHECK > 0 | |

### `bank_holds` — الحجوزات
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `account_id` | INTEGER | NOT NULL, FK → `bank_accounts(id)` | حساب العميل الحاجز |
| `op_key` | TEXT | **UNIQUE NOT NULL** | |
| `amount_piasters` | INTEGER | NOT NULL, CHECK > 0 | |
| `description` | TEXT | NOT NULL | |
| `status` | TEXT | NOT NULL DEFAULT 'ACTIVE', CHECK IN ('ACTIVE','CAPTURED','VOID') | |
| `journal_id` | INTEGER | FK → `bank_journals(id)` | يُملأ عند الالتقاط |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |
| `updated_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `bank_migrations` — علامات الترحيل
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `name` | TEXT | PK | `V02_OPENING_BALANCES`, `V02_HISTORICAL_MERCHANT_SALES` |
| `completed_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |
| `details` | TEXT | JSON | `stage`, `wallets_migrated`/`payments_count`, `total_amount_piasters`, `legacy_ledger_watermark` (و`backfilled: true` لقواعد Stage 1.0 المرقّاة) |

### `bank_payment_links` — ربط الدفع بالحجز والقيد
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `payment_id` | INTEGER | PK, FK → `payments(id)` | |
| `hold_id` | INTEGER | FK → `bank_holds(id)` | حجز `PAY-HOLD-<payment_id>` |
| `journal_id` | INTEGER | FK → `bank_journals(id)` | قيد `PAYMENT` |
| `refund_journal_id` | INTEGER | FK → `bank_journals(id)` | يُملأ عند الاسترداد |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |

### `bank_audit` — سجل التدقيق
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |
| `actor_user_id` | INTEGER | FK → `users(id)` | |
| `action` | TEXT | NOT NULL | `TOPUP, PAYMENT, REFUND, TRANSFER, HOLD_AUTHORIZE, HOLD_CAPTURE, HOLD_VOID, REVERSAL` |
| `op_key` | TEXT | | |
| `journal_id` | INTEGER | FK → `bank_journals(id)` | |
| `hold_id` | INTEGER | FK → `bank_holds(id)` | |
| `account_id` | INTEGER | FK → `bank_accounts(id)` | حساب المستخدم المتأثر |
| `amount_piasters` | INTEGER | NOT NULL DEFAULT 0 | |
| `balance_before_piasters` | INTEGER | | رصيد الحساب قبل |
| `balance_after_piasters` | INTEGER | | رصيد الحساب بعد |
| `details` | TEXT | JSON | تفاصيل حسب العملية |

### `bank_risk_alerts` — تنبيهات المخاطر
| العمود | النوع | القيود | ملاحظات |
|---|---|---|---|
| `id` | INTEGER | PK AUTOINCREMENT | |
| `created_at` | TEXT | DEFAULT CURRENT_TIMESTAMP | |
| `user_id` | INTEGER | NOT NULL, FK → `users(id)` | |
| `rule` | TEXT | NOT NULL | `LARGE_TRANSFER` أو `VELOCITY_TRANSFERS` |
| `severity` | TEXT | NOT NULL | `MEDIUM` أو `HIGH` |
| `journal_id` | INTEGER | FK → `bank_journals(id)` | القيد الذي أطلق التنبيه |
| `details` | TEXT | JSON | `{amount_piasters, threshold_piasters}` أو `{count, window_seconds}` |

---

## 4. الفهارس والقيود الفريدة

| الفهرس/القيد | الجدول | النوع | الغرض |
|---|---|---|---|
| `sqlite_autoindex_users_1` | `users` | UNIQUE(`username`) | منع تكرار الأسماء |
| `sqlite_autoindex_wallets_1` | `wallets` | UNIQUE(`user_id`) | محفظة واحدة لكل مستخدم |
| `sqlite_autoindex_cards_1` | `cards` | UNIQUE(`public_token`) | |
| `sqlite_autoindex_orders_1` | `orders` | UNIQUE(`payment_ref`) | |
| `sqlite_autoindex_payments_1/2` | `payments` | UNIQUE(`order_id`), UNIQUE(`idempotency_key`) | منع الدفع المزدوج |
| `sqlite_autoindex_refunds_1` | `refunds` | UNIQUE(`payment_id`) | استرداد واحد |
| `sqlite_autoindex_bank_journals_1` | `bank_journals` | UNIQUE(`op_key`) | منع تكرار القيد |
| `sqlite_autoindex_bank_holds_1` | `bank_holds` | UNIQUE(`op_key`) | منع تكرار الحجز |
| `idx_bank_journals_reverses` | `bank_journals` | UNIQUE جزئي(`reverses_journal_id`) WHERE NOT NULL | عكس القيد مرة واحدة |
| `idx_bank_entries_journal` | `bank_entries` | عادي(`journal_id`) | تسريع أطراف القيد |
| `idx_bank_entries_account` | `bank_entries` | عادي(`account_id`) | تسريع كشف الحساب |
| `idx_bank_holds_account_status` | `bank_holds` | عادي(`account_id, status`) | حساب المحجوز |
| `idx_bank_audit_actor` | `bank_audit` | عادي(`actor_user_id, id`) | سجل التدقيق |
| `idx_bank_risk_alerts_user` | `bank_risk_alerts` | عادي(`user_id, id`) | التنبيهات |

> ملاحظة: القيد `idx_bank_journals_reverses` يشمل أيضاً قيود `REFUND` المرتبطة بدفعة (`reverses_journal_id`
> = قيد `PAYMENT` الأصلي)، لذا لا يمكن استرداد الدفعة نفسها بقيدين مرتبطين.

---

## 5. أنواع القيود ومصفوفة الترحيل

| العملية | `kind` | `DEBIT` | `CREDIT` |
|---|---|---|---|
| ترحيل رصيد محفظة | `OPENING_BALANCE` | `SYS-OPENING` بالمبلغ | حساب العميل بالمبلغ |
| ترحيل مبيعات V0.1 غير المستردة | `OPENING_MERCHANT_BALANCE` | `SYS-OPENING` بالإجمالي | `SYS-MERCHANT` بالإجمالي |
| شحن | `TOPUP` | `SYS-CLEARING` بالمبلغ | حساب العميل بالمبلغ |
| دفع طلب | `PAYMENT` | حساب العميل بالإجمالي | `SYS-MERCHANT` بالصافي + `SYS-TAX` بالضريبة + `SYS-SHIPPING` بالشحن |
| استرداد (دفعة مرتبطة) | `REFUND` | عكس أطراف `PAYMENT` (التاجر/الضريبة/الشحن) | حساب العميل بالإجمالي |
| استرداد (مبيعة V0.1 تاريخية) | `REFUND` | `SYS-MERCHANT` بالمبلغ | حساب العميل بالمبلغ |
| تحويل داخلي | `TRANSFER` | حساب المرسل بالمبلغ + الرسوم | حساب المستقبل بالمبلغ + `SYS-FEES` بالرسوم |
| التقاط حجز | `HOLD_CAPTURE` | حساب العميل بمبلغ الحجز | `SYS-MERCHANT` بمبلغ الحجز |
| عكس قيد | `REVERSAL` | عكس أطراف القيد الأصلي | عكس أطراف القيد الأصلي |

---

## 6. دورة حياة الحالات

### الطلب `orders.status`
```
PENDING ──(pay_order ناجح)──► PAID ──(refund)──► REFUNDED
   ▲
   └──(فشل الدفع: لا تغيير، يبقى PENDING ويمكن إعادة المحاولة)
```

### الدفعة `payments.status`
```
APPROVED ──(refund)──► REFUNDED
```

### الحجز `bank_holds.status`
```
ACTIVE ──(capture)──► CAPTURED   (ينشئ قيد HOLD_CAPTURE ويربط journal_id)
   │
   └──(void)────────► VOID       (لا قيد، يحرر المتاح)
```

### القيد `bank_journals.kind`
```
OPENING_BALANCE, OPENING_MERCHANT_BALANCE, TOPUP, PAYMENT, REFUND, TRANSFER, HOLD_CAPTURE, REVERSAL
```
قابل للعكس عبر `reverse()`: `TRANSFER` و`HOLD_CAPTURE` فقط.

---

## 7. استعلامات تحقق مفيدة

```sql
-- 1) القيود غير المتوازنة (المتوقع: صفر صفوف)
SELECT j.id, j.op_key,
       SUM(CASE WHEN e.side='DEBIT'  THEN e.amount_piasters ELSE 0 END) AS debit,
       SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE 0 END) AS credit
FROM bank_journals j LEFT JOIN bank_entries e ON e.journal_id = j.id
GROUP BY j.id
HAVING debit != credit OR debit = 0;

-- 2) مطابقة المحفظة (المرآة) مع الدفتر (المتوقع: صفر صفوف)
SELECT u.id, u.username, w.balance_piasters AS wallet,
       COALESCE((SELECT SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE -e.amount_piasters END)
                 FROM bank_entries e JOIN bank_accounts a ON a.id = e.account_id
                 WHERE a.user_id = u.id), 0) AS ledger
FROM users u LEFT JOIN wallets w ON w.user_id = u.id
WHERE wallet != ledger;

-- 3) الحجوزات النشطة لكل حساب
SELECT a.code, SUM(h.amount_piasters) AS held
FROM bank_holds h JOIN bank_accounts a ON a.id = h.account_id
WHERE h.status='ACTIVE' GROUP BY a.code;

-- 4) سجل الترحيل
SELECT name, completed_at, details FROM bank_migrations ORDER BY name;

-- 5) أرصدة الحسابات النظامية (المتوقع: مجموعها + أرصدة العملاء = 0)
SELECT code, account_type,
       COALESCE((SELECT SUM(CASE WHEN e.side='CREDIT' THEN e.amount_piasters ELSE -e.amount_piasters END)
                 FROM bank_entries e WHERE e.account_id = a.id), 0) AS balance
FROM bank_accounts a ORDER BY id;
```

نفس الفحوص 1–2 و5 متاحة عبر `GET /api/banking/ledger-check` و`GET /api/banking/reconciliation`.
