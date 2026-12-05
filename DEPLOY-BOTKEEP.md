# DEPLOY-BOTKEEP.md

## پیش‌نیازها
- GOOGLE_CLIENT_ID را از Google Cloud Console دریافت کنید
- دامنهٔ نهایی را در Google Cloud Console ثبت کنید
- .env.botkeep را از .env.botkeep.example بسازید

## مراحل استقرار
1. cp .env.botkeep.example .env.botkeep
2. python3 -m unittest discover -s tests → 103 OK
3. python3 run_dashboard.py → smoke /healthz = 200
4. پورت پیش‌فرض: 20089
5. ورود گوگل با vAHiD.GhaziNour@gmail.com (admin)
6. گزارش‌های ساعتی در reports/
7. چرخش روزانهٔ تهران راس 00:00

## متغیرهای الزامی
| متغیر | توضیح | پیش‌فرض |
|-------|-------|---------|
| GOOGLE_CLIENT_ID | OAuth Web Client ID | (خالی) |
| GOOGLE_ALLOWED_DOMAINS | دامنه‌های مجاز | (خالی) |
| GOOGLE_AUTHORIZED_EMAILS | ایمیل‌های مجاز با نقش | vAHiD.GhaziNour@gmail.com:admin |
| BLACKBIRD_PORT | پورت سرور | 20089 |
| BLACKBIRD_FRAME_ANCESTORS | مبدأ iframe مجاز | (خالی = DENY) |

## امنیت
- frame_ancestors بدون * — فقط مبدأ دقیق https
- کش: Cache-Control: no-cache + ETag + 304
- تم تیره: @media (prefers-color-scheme: dark) + [data-theme="dark"]

## پس از استقرار
- [ ] /healthz → 200
- [ ] / → صفحهٔ کهکشان
- [ ] /dashboard → redirect به / (anonymous)
- [ ] /static/app.css → 200 با Cache-Control: no-cache
- [ ] ورود گوگل با admin email کار می‌کند
- [ ] گزارش ساعتی در reports/ تولید می‌شود
- [ ] چرخش روزانهٔ تهران کار می‌کند
