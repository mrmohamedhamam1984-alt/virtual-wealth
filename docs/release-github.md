# النشر على GitHub والتشغيل دون إنترنت

دليل عملي لجعل هذا المستودع مستنسخاً من GitHub ويعمل مباشرة على ويندوز
دون اتصال. الملفات المطلوبة للنشر موجودة أصلاً في المشروع: `.gitignore`
في الجذر، و`LICENSE`، و`run.bat`/`test.bat`/`reset_demo.bat`.

## 1) خطوات النشر

```bash
git init
git add .
git commit -m "VirtualNet V0.6: million-scale issuance + store hardening"
git branch -M main
git remote add origin https://github.com/<user>/virtualnet.git
git push -u origin main
```

وصف المستودع المقترح: «Prepaid card bank + store on pure-stdlib
Python/SQLite — million-card scale». موضوعات: `python`, `sqlite`,
`banking`, `prepaid-cards`, `ecommerce`.

## 2) القاعدة الذهبية: `data/` لا تُنشر أبداً

عند أول تشغيل ينشئ البرنامج مجلد `data/` وبداخله:

| الملف | المحتوى | التصنيف |
|---|---|---|
| `data/virtualnet.sqlite3` | البطاقات والمحافظ والطلبات والقيود | محلي فقط |
| `data/card_pepper.key` | 32 بايت عشوائية تُوقّع CVV البطاقات | **سر بالغ** |
| `data/exports/batch_*.jsonl` | أرقام البطاقات وأسرارها صريحة | محلي فقط |

`.gitignore` المرفق يمنع الثلاثة. فقدان `card_pepper.key` لا يفسد الأرصدة
لكنه يمنع التحقق من CVV المصدرة سابقاً — خذ نسخة احتياطية خارج المستودع،
وإذا تسرب يوماً فأعد إنشاء البطاقات.

## 3) لا اعتماديات خارجية

كل الاستيرادات من مكتبة Python القياسية (sqlite3, http.server, hashlib,
hmac, secrets, pathlib, webbrowser, ...) — لا يوجد `requirements.txt`
لأنه لا حاجة له: يتطلب Python 3.8+ فقط، بلا `pip install`.

## 4) ويندوز دون إنترنت

- `run.bat` للتشغيل و`test.bat` للاختبارات و`reset_demo.bat` لإعادة الضبط.
- لا استدعاءات `subprocess/fork/chmod/signal` ولا مسارات يونكس في الكود.
- كل المسارات عبر `pathlib.Path` (محايدة للنظام)، وملفات `web/` بلا أي
  رابط CDN خارجي — تعمل قطعاً بلا إنترنت.
- الخادم على `127.0.0.1:8765` ويفتح المتصفح تلقائياً (`webbrowser`).

## 5) قرارات قبل النشر العام

- **الرخصة:** MIT مرفقة في `LICENSE` — عدّل اسم صاحب الحق إن أردت.
- **تنبيه أخلاقي:** الـREADME ينص أن المشروع تعليمي/محاكاة وليس مؤسسة
  مالية — أبقِ هذه الجملة عند النشر.
- **تقارير القياس:** إن أردت نشر `bench/benchmark-millions.txt` فأنظف
  مسارات المجلد المنزلي منها أولاً.
