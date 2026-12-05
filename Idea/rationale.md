# چرایی ساخت BlackBird

## هدف
ساخت یک داشبورد/سیستم معاملاتی با احراز هویت واقعی گوگل، پیش‌فرض deny، مسیر ایستا امن، کش فوری، تم تیره، گزارش‌های ساعتی با چرخش روزانهٔ تهران، محدودیت‌های سخت ریسک.

## چرا اینگونه ساخته شد؟
- امنیت: هیچ اعتماد به پیش‌فرض، همهٔ مسیرها باید صریحاً مجاز شوند
- کش: max-age=300 باعث می‌شد CSS/JS قدیمی بماند → ETag/no-cache
- iframe: * باعث می‌شد هر سایتی iframe را embed کند → exact origin only
- گزارش: ساعتی با سرمایه و سود/زیان → چرخش روزانهٔ تهران
- ریسک: حدود سخت (4% روزانه، 12% کل، 4 باخت متوالی → 10 دقیقه استراحت)

## معماری
- blackbird/security: google_auth.py, access.py
- blackbird/live: config.py, risk_limits.py
- blackbird/reporting.py: گزارش ساعتی + چرخش روزانه
- blackbird/server.py: HTTP server + frame policy + ETag
- dashboard/: index.html, demo.html, guide.html, static/
- tests/: 103 تست
