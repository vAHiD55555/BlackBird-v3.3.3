# فرایند تفکر تا اجرا

## ۱. شناسایی نیاز
کاربر خواستار طراحی مجدد داشبورد با سبک اپل/مایکروسافت، ورود واقعی گوگل،
دموی کهکشان برای غیراعضا، تم تیره و بستهٔ zip برای سرور.

## ۲. تحلیل ریسک و امنیت
- APIها default-deny؛ فقط مسیرهای عمومی مشخص.
- توکن گوگل RS256 با پیاده‌سازی خالص پایتون، fail-closed.
- کوکی HttpOnly + SameSite=Strict؛ بدون localStorage.
- مبدأ دقیق iframe (رد `*`).

## ۳. طراحی UI
- توکن‌های CSS (روشن/تیره)، متغیرهای شیشه/دراور/هیرو.
- `@media (prefers-color-scheme: dark)` + `[data-theme="dark"]`.
- `theme.js` برای انتخاب دستی و `theme-color`.

## ۴. همگام‌سازی ساعت
- `market_snapshot()` با `DATA_TTL_SEC=10.0` و `STATE["data_slot"]`.
- `generated_at` = زمان تولید داده؛ راهنما ۱۵ث.

## ۵. تست و بسته‌بندی
- `python3 -m unittest discover -s tests` → ۱۰۳ تست OK.
- zip ۳۱۶KB، SHA-256 ثبت شد.
- استخراج تمیز + smoke `/healthz` = 200.

## ۶. استقرار botkeep
- `.env.botkeep.example` با مقادیر پیش‌فرض و جاهای خالی مشخص.
- `DEPLOY-BOTKEEP.md` چک‌لیست ۶ مرحله‌ای.
