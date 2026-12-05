# خط فکری (Thought Process)

## فاز ۱: تحلیل و طراحی
- بررسی داشبورد موجود
- شناسایی مشکلات امنیتی: wildcard CORS، iframe *، کش 5 دقیقه
- طراحی راه‌حل: exact-origin frame policy، ETag/no-cache

## فاز ۲: پیاده‌سازی
- frame_ancestors() بدون * → پیش‌فرض DENY
- کش: no-cache + ETag + 304
- ساعت مشترک بازار: market_snapshot() + DATA_TTL_SEC = 10.0
- تم تیره: توکن‌های CSS + media query + theme.js
- رفع پیل مخفی [hidden]

## فاز ۳: احراز هویت
- Google OAuth2/OIDC با تأیید کامل JWT (RS256)
- fail-closed: هیچ حالتی امضا را رد نمی‌کند
- default-deny: همهٔ مسیرها denied مگر صریحاً مجاز

## فاز ۴: گزارش‌دهی
- گزارش ساعتی: report_YYYY-MM-DD_HH.json
- چرخش روزانهٔ تهران: راس 00:00 فایل‌ها به پوشهٔ تاریخ روز
- سرمایهٔ سازمان + سود/زیان در هر گزارش

## فاز ۵: ریسک
- محدودیت‌های سخت: 4% روزانه، 12% کل، 4 باخت متوالی → 10 دقیقه استراحت
- Kill Switch: 12% drawdown → توقف نهایی
- Stale price: 20 ثانیه → no entry

## فاز ۶: استقرار
- .env.botkeep.example با 32 کلید
- DEPLOY-BOTKEEP.md چک‌لیست
- پورت پیش‌فرض: 20089
- zip بدون .env, reference/, artifacts/, .git

## فاز ۷: آپلود GitHub
- مخزن: BlackBird-v3.3.3
- حساب: github_radian-hatted (vAHiD55555)
- شاخهٔ پیش‌فرض: master
- GitHub Pages workflow + docs/index.html
