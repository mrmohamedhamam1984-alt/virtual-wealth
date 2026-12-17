# توثيق VirtualNet — الفهرس

توثيق مشروع **VirtualNet** (الإصدار الحالي `v0.7`؛ راجع `project-context.md` و`architecture.md` للتنفيذ والقيود، و`../CHANGELOG.md` لتاريخ الإصدارات).
كل الملفات بالعربية، والأكواد/المعرّفات بالإنجليزية.

## ابدأ من هنا

| إذا كنت… | اقرأ بهذا الترتيب |
|---|---|
| **مستخدم جديد** يريد تشغيل التطبيق | [`../README.md`](../README.md) ← [`user-guide.md`](user-guide.md) |
| **مطوّر/مساعد** يستأنف العمل على المشروع | [`project-context.md`](project-context.md) ← [`architecture.md`](architecture.md) ← [`data-model.md`](data-model.md) ← [`api-reference.md`](api-reference.md) |
| **مراجع/مقيّم** يريد فهم الطبقة المصرفية | [`banking-upgrade.md`](banking-upgrade.md) ← [`architecture.md`](architecture.md) ← [`testing.md`](testing.md) |
| **مشغّل** يريد النسخ الاحتياطي والتراجع | [`operations.md`](operations.md) |
| **مختبر** يريد تشغيل الاختبارات | [`testing.md`](testing.md) ← [`acceptance-tests.md`](acceptance-tests.md) |

## خريطة الملفات

| الملف | المحتوى | الجمهور |
|---|---|---|
| [`../README.md`](../README.md) | التشغيل السريع وملخص المشروع | الجميع |
| [`../CHANGELOG.md`](../CHANGELOG.md) | تاريخ الإصدارات حتى V0.6 | الجميع |
| [`../README-IMPROVEMENTS.md`](../README-IMPROVEMENTS.md) | ما أضافه V0.6 وكيف قُثّ بالأرقام | المطوّر/المراجع |
| [`project-context.md`](project-context.md) | **سجل الذاكرة والسياق**: القرارات المعمارية (D1–D17)، الثوابت، الاصطلاحات، خارطة الطريق، المسرد | المطوّر/المساعد |
| [`architecture.md`](architecture.md) | المعمارية العامة، الحدود، نماذج المال والدفع والبنك (Invariants) | المطوّر |
| [`data-model.md`](data-model.md) | مخطط قاعدة البيانات، العلاقات، دورة حياة الحالات، والفهارس | المطوّر |
| [`api-reference.md`](api-reference.md) | مرجع كل مسارات HTTP: الطلب، الاستجابة، الأخطاء، أمثلة curl | المطوّر/المختبر |
| [`banking-upgrade.md`](banking-upgrade.md) | مرجع تاريخي لترقية الطبقة المصرفية V0.2؛ المواصفات الحالية في `architecture.md` و`data-model.md` | المطوّر/المراجع |
| [`user-guide.md`](user-guide.md) | دليل استخدام خطوة بخطوة + الأسئلة الشائعة | المستخدم |
| [`operations.md`](operations.md) | التشغيل، النسخ الاحتياطي والاستعادة، إعادة الضبط، التراجع، استكشاف الأخطاء، الأمان | المشغّل |
| [`release-github.md`](release-github.md) | خطوات النشر على GitHub والتشغيل على ويندوز دون إنترنت | المشغّل/المطور |
| [`testing.md`](testing.md) | دليل الاختبارات وجرد الاختبارات وكيفية إضافة اختبار جديد | المختبر |
| [`acceptance-tests.md`](acceptance-tests.md) | مصفوفة القبول حتى V0.5.1 | المختبر |
| [`test-results.txt`](test-results.txt) | آخر تشغيل كامل للاختبارات | الجميع |

## حقائق سريعة

- **التشغيل:** `run.bat` أو `py -3 run.py` ثم `http://127.0.0.1:8765` (loopback فقط).
- **الاختبارات:** `test.bat` أو `py -3 -m unittest discover -s tests -v` → 91 اختباراً ناجحاً،
  إضافة إلى 125 تحققاً موسعاً في `bench/` (توافق 43 + المتجر والإنتاج 49 + إدارة البطاقة وV0.7 33).
- **التبعيات:** لا شيء خارج مكتبات Python 3.10 القياسية.
- **قاعدة البيانات:** `data/virtualnet.sqlite3` (SQLite) — تُنشأ وتُرقّى تلقائياً عند أول تشغيل.
- **إعادة الضبط:** `reset_demo.bat` (يحذف قاعدة البيانات).
- **التوزيع:** ارفع ملفات المصدر فقط؛ قواعد البيانات وملفات العمل المحلية مستثناة عبر `.gitignore`.
- **تنبيه:** كل الأرصدة والبطاقات والمنتجات افتراضية؛ لا تُدخل بيانات حقيقية.
