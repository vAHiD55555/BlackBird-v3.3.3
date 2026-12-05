# خلاصهٔ گفتگوها

## درخواست اولیه
- بازطراحی و سخت‌سازی داشبورد BlackBird
- بستهٔ استقرار botkeep
- مخزن GitHub
- گزارش‌های ساعتی با چرخش روزانهٔ تهران
- اجرای ۲ سالهٔ سیستم
- آپلود کامل پروژه + پوشهٔ Idea + گفتگوها + خط فکری به ریپو

## تصمیمات کلیدی
- frame_ancestors() بدون *؛ پیش‌فرض DENY/'none'؛ فقط مبدأ دقیق https
- کش: Cache-Control: no-cache + ETag + 304 به‌جای max-age=300
- ساعت مشترک بازار با market_snapshot() و DATA_TTL_SEC = 10.0 + STATE["data_slot"]
- تم تیره: توکن‌های CSS + @media (prefers-color-scheme: dark) + [data-theme="dark"] + theme.js
- پورت پیش‌فرض: 20089
- ایمیل ورود: vAHiD.GhaziNour@gmail.com (admin)
- گزارش‌های ساعتی: report_YYYY-MM-DD_HH.json در ریشهٔ reports/
- چرخش روزانهٔ تهران: راس 00:00 فایل‌های ساعتی به پوشهٔ تاریخ روز منتقل می‌شوند

## نتایج شبیه‌سازی ۲ ساله
- Seed 1: بازده +38.70%، برد 88.7%، MaxDD 1.05%
- Seed 2: بازده +39.71%، برد 88.0%، MaxDD 0.54%
- Seed 3: بازده +35.05%، برد 81.6%، MaxDD 1.05%
- KillSwitch فعال نشد
- ژورنال OK

## تست‌ها
- 103 تست OK
- smoke /healthz = 200
