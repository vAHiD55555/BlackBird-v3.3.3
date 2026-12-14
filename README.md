[![BlackBird CI and BotKeep build](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/blackbird-ci.yml/badge.svg)](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/blackbird-ci.yml)
[![Deploy Jekyll with GitHub Pages dependencies preinstalled](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/jekyll-gh-pages.yml/badge.svg)](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/jekyll-gh-pages.yml)
[![Deploy to GitHub Pages](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/pages.yml/badge.svg)](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/pages.yml)
[![Dependabot Updates](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/dependabot/dependabot-updates/badge.svg)](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/dependabot/dependabot-updates)
[![Dependency Graph](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/dependabot/update-graph/badge.svg)](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/dependabot/update-graph)
[![pages-build-deployment](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/pages/pages-build-deployment/badge.svg)](https://github.com/vAHiD55555/BlackBird-v3.3.3/actions/workflows/pages/pages-build-deployment)


# BlackBird 3.1

داشبورد عملیات سازمان بلک‌برد — بازطراحی‌شده با زبان بصری اپل و معماری تعاملی
مایکروسافت (ریل ناوبری، نوار فرمان، بازرس جزئیات، نوار وضعیت)، همراه با
احراز هویت واقعی گوگل و دموی کهکشان برای افراد غیرعضو.

بدون وابستگی خارجی؛ فقط Python standard library. فرانت‌اند بدون CDN و
بدون فریم‌ورک است (CSS/JS محلی + فونت Vazirmatn خودمیزبان).

## اجرا

```bash
cp .env.example .env    # مقادیر را در .env تنظیم کنید
python3 run_dashboard.py          # http://127.0.0.1:20089
PORT=5000 python3 run_dashboard.py
```

`run_dashboard.py` فایل `.env` کنار خودش را می‌خواند؛ متغیرهای محیطی موجود
همیشه بر آن اولویت دارند.

### پیش‌نمایش داخل iframe

پیش‌فرض امن است: `X-Frame-Options: DENY` و `frame-ancestors 'none'`.
اگر می‌خواهید صفحه در پنل/iframe یک میزبان دیده شود، فقط برای همان اجرا و
فقط «مبدأ دقیق» همان پنل را بنویسید (بدون مسیر و بدون `*`):

```bash
BLACKBIRD_FRAME_ANCESTORS="https://panel.example.com" PORT=3000 python3 run_dashboard.py
```

`*` پذیرفته نمی‌شود؛ تنها مبدأ ذکرشده در iframe مجاز است. در تولید این
متغیر را تنظیم نکنید.

### کش دارایی‌ها

CSS/JS با `Cache-Control: no-cache` و `ETag` سرو می‌شوند: مرورگر هر بار
بازاعتبارسنجی می‌کند (پاسخ ۳۰۴ سبک است) و هر اصلاح ظاهری فوراً دیده می‌شود.
پیوند دارایی‌ها در HTML نسخهٔ `?v=` دارد؛ برای تغییر بعدی `ASSET_VERSION`
در `blackbird/server.py` را بالا ببرید.

### تم روشن / تیره

تم تیره به‌صورت خودکار از تنظیم سیستم (`prefers-color-scheme`) پیروی می‌کند.
دکمهٔ خورشید/ماه در نوار فرمان، انتخاب دستی را در `localStorage` نگه می‌دارد
و رنگ نوار مرورگر (`theme-color`) را هم هم‌راستا می‌کند. همهٔ رنگ‌ها توکن‌های
`app.css` هستند؛ تم تیره فقط همان توکن‌ها را بازتعریف می‌کند.

- `/` → دموی کهکشان برای ناشناس‌ها؛ عضو واردشده به `/dashboard` هدایت می‌شود.
- `/dashboard` → داشبورد موبایل تک‌فایلی `dashboard/mobile.html` (فقط عضو سازمانی).
- `/guide` → راهنمای جامع (فقط عضو).
- `/healthz` → سلامت سرویس.
- `/api/news` → سرخط‌های کریپتو (عمومی، کش ۶۰ ثانیه، در خطا آرایهٔ خالی).
- `/api/mobile/status` → داده‌های داشبورد موبایل (نیازمند جلسه).
- `POST /api/kill` → توقف امن موتور و نوشتن پرچم `kill.flag` (فقط admin).
- `GET/POST /api/panel` → داده و تنظیمات پنل ادمین (فقط admin).

داشبورد موبایل و مسیرهای آن در [docs/MOBILE_DASHBOARD.md](docs/MOBILE_DASHBOARD.md)
و قرارداد اخبار در [docs/NEWS_API_CONTRACT.md](docs/NEWS_API_CONTRACT.md) آمده است.

## فعال‌سازی ورود گوگل

۱. در Google Cloud Console یک **OAuth 2.0 Client ID** از نوع *Web* بسازید.
۲. مبدأ سایت را در *Authorized JavaScript origins* ثبت کنید (مثلاً `https://dash.example.com`).
۳. متغیرها را تنظیم کنید:

```bash
export GOOGLE_CLIENT_ID="xxxxx.apps.googleusercontent.com"
export GOOGLE_ALLOWED_DOMAINS="blackbird.ir"
export GOOGLE_AUTHORIZED_EMAILS="owner@blackbird.ir:admin"
export BLACKBIRD_OWNER_EMAIL="owner@blackbird.ir"
```

بدون `GOOGLE_CLIENT_ID` ورود غیرفعال می‌ماند و همه فقط دمو را می‌بینند؛ این
حالت امن است. اگر هیچ عضوی تعریف نشود، حتی حساب گوگل معتبر هم فقط دمو می‌بیند.

## مدل دسترسی

| نقش | اختیارات |
|---|---|
| `user` | مشاهدهٔ داشبورد، اجرای چرخه، بانک استراتژی |
| `employer` | همان + گزارش‌های سازمانی |
| `admin` | توقف/ادامه، پیکربندی، وضعیت امنیتی و نشست‌ها |

- تأیید توکن ID گوگل با **RS256** و پیاده‌سازی خالص پایتون؛ در نبود کلید یا
  خطای شبکه، احراز هویت **fail-closed** شکست می‌خورد.
- نشست در کوکی `HttpOnly` + `SameSite=Strict`؛ هیچ توکنی در `localStorage` نیست.
- APIها **default-deny** هستند؛ فقط `/healthz`، `/api/public/status`،
  `/api/session`، `/api/auth/google` و فایل‌های ایستا عمومی‌اند.
- درخواست‌های تغییردهنده باید هم‌مبدأ باشند؛ بدنه حداکثر ۶۴KB.
- مسیر فایل ایستا با `resolve` امن محدود می‌شود (بدون path traversal).
- مقادیر حساس در فهرست متغیرها ماسک می‌شوند.

## داده

این نمونه با `SyntheticProvider` (Paper) کار می‌کند و این موضوع در داشبورد،
نوار وضعیت و `/api/overview` با برچسب `synthetic-paper` اعلام می‌شود. هیچ
عدد بازاری جعل نمی‌شود. مسیر اجرای زندهٔ صرافی در `run_live.py` است.

## حدود اعمال‌شده در چرخه

ضرر روزانه ۴٪، دراوداون ۱۲٪ (Kill Switch)، ریسک هر معامله ۰.۵٪، سقف هر پوزیشن
۲۰٪، سقف هر نماد ۲۵٪، سقف ۳۰ معامله در روز، کول‌داون ۶۰۰ ثانیه پس از ۴ باخت
متوالی، حداقل نوشنال ۱۵ دلار و رد دادهٔ کهنه. سقف پوزیشن باز/مواجههٔ خالص به
سبد پوزیشن نیاز دارد و در مسیر `run_live` اعمال می‌شود.

## تست

```bash
python3 -m unittest discover -s tests -v
```

پوشش: احراز هویت (امضا، aud/iss/exp، non-member)، default-deny، پیمایش مسیر،
هدرهای امنیتی، CSRF، ماسک اسرار، انقضای نشست، توقف/ادامه، کول‌داون و حدود ریسک.

## ساختار

```
blackbird/            موتور، سازمان، امنیت، وزارت‌ها
dashboard/            mobile.html (داشبورد)، guide.html، demo.html
dashboard/static/     app.css، guide.js، galaxy.js، brand/ (نشان و بافت سنگ)
tests/                تست‌های واحد و امنیتی
```

## متغیرهای محیطی جدید (Paper auto-runner)

- `PAPER_AUTORUN` (پیش‌فرض `1`): اجرای خودکار چرخهٔ paper روی دادهٔ زنده.
- `PAPER_CYCLE_SEC` (پیش‌فرض `60`): فاصلهٔ چرخه‌ها (ثانیه).
- `BLACKBIRD_MODE=paper` (پیش‌فرض): فقط paper؛ `live` فقط با کلیدهای صرافی.
- `BLACKBIRD_FEED=auto` (bybit → okx → bitget → mexc؛ همه عمومی و بدون کلید).
  حالت صریح (`bybit`/`okx`/`bitget`/`mexc`) فقط همان منبع را می‌پذیرد و در خطا
  بالا می‌رود؛ سقوط پنهان به سنتتیک وجود ندارد. `synthetic` فقط با درخواست صریح.
  وضعیت فید (منبع، زمان آخرین تیک، آخرین خطا، کهنگی) در `/healthz`، حالت موتور و داشبورد می‌آید.
- `BLACKBIRD_SYMBOL=BTCUSDT`, `BLACKBIRD_INTERVAL=5`.
