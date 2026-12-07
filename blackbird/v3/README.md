# BlackBird v3.4 — Constitutional Architecture

> **معماری سه هسته مجزا (Alpha/Beta/Gamma + Supervisor)** با Message Bus، Plugin System، AI Gateway، ConfigGuard v2، و StateStore اتمیک — طراحی برای **صفر تعامل انسانی** و **Fail-safe بدون AI**.

---

## 📋 فهرست مطالب
- [معماری کلی](#معماری-کلی)
- [اصول قانون اساسی](#اصول-قانون-اساسی)
- [مكونات اصلی](#مكونات-اصلی)
- [نحوه اجرا](#نحوه-اجرا)
- [متغیرهای محیطی](#متغیرهای-محیطی)
- [Docker Production](#docker-production)
- [تست‌ها](#تست‌ها)

---

## 🏗️ معماری کلی

```
┌─────────────────────────────────────────────────────────────────┐
│                      SUPERVISOR (Process)                        │
│  Health Monitoring • Auto-Failover • Daily 00:00 UTC Loop      │
└──────────────────────────┬──────────────────────────────────────┘
                           │ Message Bus (Redis Streams)
        ┌──────────────────┼──────────────────┐
        ▼                  ▼                  ▼
┌───────────────┐  ┌───────────────┐  ┌───────────────┐
│ CORE ALPHA    │  │ CORE BETA     │  │ CORE GAMMA    │
│ (Process)     │  │ (Process)     │  │ (Process)     │
│ Body          │  │ Mind          │  │ Immune        │
│ Feed, Rules,  │  │ Council, JEV, │  │ Dolphin,      │
│ Execution,    │  │ Commander,    │  │ Witness,      │
│ Position Mgmt │  │ Ministry,     │  │ Auditor,      │
│ Risk          │  │ Research,     │  │ Lawyer, IDS   │
└───────────────┘  └───────────────┘  └───────────────┘
        │                  │                  │
        └──────────────────┼──────────────────┘
                           ▼
              ┌───────────────────────┐
              │     STATE STORE       │
              │ (Atomic fsync + rename)│
              └───────────────────────┘
```

**ارتباط بین هسته‌ها:** فقط از طریق **Message Bus (Redis Streams)** با **JSON Schema Validation** — هیچ shared memory، هیچ فراخوانی مستقیم.

---

## ⚖️ اصول قانون اساسی (Constitutional Principles)

| ماده | اصل | پیاده‌سازی |
|------|------|-----------|
| ۱ | محدودیت‌های سخت سرمایه غیرقابل نقض | `RiskLimits` enum + validation در هر چرخه |
| ۲ | `Proposal.rationale` اجباری | Schema validation در Message Bus |
| ۳ | KillSwitch مستقیم به Account | `core_alpha._check_kill_switch()` |
| ۷ | اجماع ۷۷٪ برای استراتژی | `Consensus.STRATEGY_APPROVAL = 0.77` |
| ۹ | API پیش‌فرض‌بسته | `server.py` — فقط مسیرهای صریح عمومی |
| ۱۳ | داده صادقانه | `synthetic-paper` tag در داشبورد |
| ۱۴ | حدود ریسک در چرخه اعمال | Alpha cycle enforces daily/trade limits |
| ۱۵ | AI فقط با ROI مثبت | `AIGateway` + `RuleBasedProvider` fallback |
| ۱۶ | ۳ هسته مجزا | Alpha/Beta/Gamma process جدا |
| ۱۷ | پلاگین‌ها داده‌اند | `PluginManifest.economic_justification` اجباری |
| ۱۸ | ConfigGuard day-rollover | `apply_pending_at_rollover()` |

---

## 🧩 مكونات اصلی

### 1. Constitutional Constants (`constitutional.py`)
- **RiskLimits**: ۴٪ daily loss، ۱۲٪ kill switch، ۰.۵٪ risk/trade، ۲۰٪ position، ۳۰ trades/day
- **Consensus**: ۷۷٪ approval threshold
- **Enums**: Side, Bias, Verdict, CoreName, PluginType, AITier, EventType, Severity
- **Topics**: Redis Stream topic names + consumer groups
- **Helpers**: `validate_risk_limits()`, `is_critical_config_key()`, `requires_restart()`

### 2. JSON Schemas (`schemas/`)
| Schema | Description |
|--------|-------------|
| `core.alpha.proposal.v1.json` | Alpha proposals to Beta/Gamma |
| `core.beta.verdict.v1.json` | Beta verdicts (approved, risk_multiplier, council_votes) |
| `core.gamma.veto.v1.json` | Gamma vetoes (allow/deny, checks: dolphin/witness/auditor/lawyer) |
| `core.alpha.order.v1.json` | Alpha orders to broker |
| `core.alpha.fill.v1.json` | Fill notifications |
| `system.events.v1.json` | System events (startup, halt, config_change, etc.) |
| `config.changes.v1.json` | ConfigGuard pending queue entries |

### 3. Message Bus (`live/message_bus/__init__.py`)
- **Redis Streams** wrapper با producer/consumer groups
- **Schema validation** در publish (fail-fast)
- **Type-safe Producers**: `AlphaProducer`, `BetaProducer`, `GammaProducer`, `SystemProducer`, `ConfigGuardProducer`
- **Envelope** format با correlation_id برای tracing

### 4. State Store (`live/state_store.py`)
- **Atomic persistence**: temp file → `fsync()` → `os.rename()` (crash-safe)
- **Backends**: `FileStorageBackend` (production) + `InMemoryStateStore` (standalone/dev)
- **Per-core state**: `AlphaState`, `BetaState`, `GammaState` با versioning
- **Journals**: Append-only JSONL با hash chain (tamper-evident)
- **Recovery**: `recover_all()` در startup Supervisor
- **Daily snapshots**: Archive در `state/archives/YYYY-MM-DD/`

### 5. Plugin System (`live/plugins/__init__.py`)
- **PluginManifest** با `economic_justification` اجباری (≥۲۰ char)
- **Hook Types**: `RISK_OVERLAY` (MIN), `SIGNAL_FILTER` (AND), `EXECUTION_HOOK` (pipeline), `REGIME_DETECTOR` (first), `FEE_MODEL` (first), `ALERT_HOOK` (OR)
- **Built-in Plugins (6)**:
  - `vol_brake` — ATR spike → risk reduction (23% DD reduction, 8% expectancy cost)
  - `spread_guard` — Spread filter (15% costly trades removed, 12% net P&L improvement)
  - `session_filter` — London/NY overlap only (30% signals filtered, 9% expectancy gain)
  - `regime_atr` — ATR percentile regime detection (toxic/trend/muddy)
  - `dynamic_fee` — VIP-level fee/slippage calculation
  - `telegram_alert` — Critical alerts to Telegram

### 6. AI Gateway (`resources/ai_gateway.py`)
**Tier Order**: `FREE_LOCAL` (Ollama) → `FREE_API` (Groq, Gemini) → `PAID_API` (OpenAI, Anthropic) → `RULE_BASED` (always available)

| Feature | Description |
|---------|-------------|
| Budget enforcement | `daily_budget_usd` + per-task `max_cost_usd` |
| ROI gating | `max_cost_usd=0` → only free tiers |
| Consensus | `require_consensus=True` → 2+ models agree |
| Fallback | `RULE_BASED` provider همیشه در آخر (fail-safe) |
| Tasks | `regime_classify`, `sentiment`, `pattern_recognize`, `report_generate`, `strategy_optimize` |

### 7. ConfigGuard v2 (`governance/config_guard_v2.py`)
- **Pending Queue**: Changes → validation → day-rollover apply
- **Validation**: Against open positions, constitutional risk limits, numeric bounds
- **Critical Irreversible**: Auto-reject (Article 3) — e.g., `BLACKBIRD_TOTAL_LOSS_LIMIT`, `BLACKBIRD_MODE`
- **Restart Required**: Flagged for keys like `PORT`, `HOST`, `MODE`
- **Producer**: Emits `config.changes` events to Message Bus

### 8. Core Alpha (`cores/core_alpha.py`)
- **Feed**: `AutoFeed` (bybit/binance/synthetic)
- **RuleBook**: Strategy-specific rules
- **StrategyBank**: Regime-based selection
- **Tracker**: Position management (trailing, beAtR/lockAtR/trailAtr)
- **Plugins**: Signal filter, risk overlay, fee model, execution hooks
- **Message Bus**: Publishes proposals, orders, fills; consumes verdicts/vetoes
- **State**: Persisted every cycle

### 9. Core Beta (`cores/core_beta.py`)
- **Governance**: Council (5 biases), JEV arbitration, Commander decision, Crisis protocol
- **Immune**: Dolphin review (pre-veto)
- **Strategy & Research**: Bank maintenance, Researcher (candidates), Backtester (validation)
- **Ministry**: 3 oversight sources → 77% consensus → paper deployment
- **Legal**: Daily scan, alerts
- **Daily Loop**: 00:00 UTC — ConfigGuard apply, strategy promotion, candidate generation, backtest, ministry vote, deploy, legal scan, state snapshot

### 10. Core Gamma (`cores/core_gamma.py`)
- **Immune Checks**: Dolphin veto, Witness (cross-exchange price), Auditor, Lawyer
- **AngryBird**: Anomaly detection (mature + voting right)
- **Security**: IDS monitoring, DigitalShield health
- **NanDark Lawyer**: Telegram reports + Council copy for every trade/veto
- **Post-execution Audit**: Consumes `alpha.orders` for auditor/lawyer review
- **Security Loop**: 30s interval IDS/Shield check

### 11. Supervisor (`cores/supervisor.py`)
- **Core Lifecycle**: Start/stop/restart cores as subprocesses
- **Health Monitoring**: 10s interval — heartbeat, process status, resource usage (CPU/Mem), Message Bus ping
- **Auto-Failover**: Max 5 restarts per core, disabled in maintenance mode
- **Daily Maintenance (00:00 UTC)**: ConfigGuard apply, strategy maintenance, legal scan, state archive, Telegram summary
- **Heartbeat**: 60s supervisor state persistence
- **Graceful Shutdown**: SIGTERM/SIGINT → terminate cores → save state → disconnect bus

---

## 🚀 نحوه اجرا

### پیش‌نیازها
```bash
# Python 3.11+
pip install -r requirements.txt
# redis>=5.0.0, jsonschema>=4.20.0, aiohttp>=3.9.0, psutil>=5.9.0

# Redis Server (برای distributed mode)
docker run -d -p 6379:6379 redis:7-alpine
```

### متغیرهای محیطی ضروری
```bash
export BLACKBIRD_MODE=paper
export BLACKBIRD_REDIS_URL=redis://localhost:6379/0
export GOOGLE_CLIENT_ID=your-google-oauth-client-id
export GOOGLE_ALLOWED_DOMAINS=yourdomain.com
export TELEGRAM_BOT_TOKEN=...        # اختیاری - برای خلاصه روزانه
export TELEGRAM_CHAT_ID=...          # اختیاری
export BLACKBIRD_FORCE_HTTPS=true    # اگر پشت Reverse Proxy هستید
```

### ۱. معماری توزیع‌شده (Production)
```bash
# اجرای همه هسته‌ها + Supervisor + Dashboard
python -m blackbird.v3.run_all --mode distributed

# یا اجرای تکی
python -m blackbird.v3.cores.supervisor distributed
python -m blackbird.v3.cores.core_alpha distributed
python -m blackbird.v3.cores.core_beta distributed
python -m blackbird.v3.cores.core_gamma distributed
```

### ۲. معماری Standalone (Development - بدون Redis)
```bash
python -m blackbird.v3.run_all --mode standalone
# یا
python -m blackbird.v3.cores.core_alpha standalone
```

### ۳. فقط داشبورد (API Gateway)
```bash
python -m blackbird.server serve
# یا
python -m blackbird.v3.cores.core_alpha distributed --no-dashboard
```

---

## 🐳 Docker Production

```bash
# Build
docker build -f blackbird/v3/Dockerfile -t blackbird:v3.4 .

# Run with docker-compose
docker-compose -f blackbird/v3/docker-compose.yml up -d

# Services:
# - redis:7-alpine (Message Bus)
# - alpha, beta, gamma: Core processes
# - supervisor: Orchestrator + Daily loop
# - dashboard: API Gateway (port 20089)
# - ollama (optional, profile: ai): Local AI
```

**Environment file** (`.env`):
```env
BLACKBIRD_MODE=paper
BLACKBIRD_REDIS_URL=redis://redis:6379/0
GOOGLE_CLIENT_ID=...
GOOGLE_ALLOWED_DOMAINS=...
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
BLACKBIRD_FORCE_HTTPS=true
```

---

## 🧪 تست‌ها

```bash
# تست‌های اصلی (v3.3.3 backward compatible)
python -m pytest tests/ -v
# 122 passed

# تست‌های v3 architecture (compile check)
python -m py_compile blackbird/v3/constitutional.py \
  blackbird/v3/live/message_bus/__init__.py \
  blackbird/v3/live/state_store.py \
  blackbird/v3/live/plugins/__init__.py \
  blackbird/v3/resources/ai_gateway.py \
  blackbird/v3/governance/config_guard_v2.py \
  blackbird/v3/cores/core_alpha.py \
  blackbird/v3/cores/core_beta.py \
  blackbird/v3/cores/core_gamma.py \
  blackbird/v3/cores/supervisor.py
```

---

## 📁 ساختار پروژه

```
blackbird/
├── v3/                          # معماری قانون اساسی v3.4
│   ├── constitutional.py        # ثابت‌ها، Enumها، اصول
│   ├── schemas/                 # ۶ JSON Schema
│   ├── live/
│   │   ├── message_bus/         # Redis Streams wrapper
│   │   ├── state_store.py       # Atomic persistence
│   │   └── plugins/             # Plugin Registry + built-ins
│   ├── resources/
│   │   └── ai_gateway.py        # Tiered AI providers
│   ├── governance/
│   │   └── config_guard_v2.py   # Pending queue + day-rollover
│   ├── cores/
│   │   ├── core_alpha.py        # Body: execution, risk
│   │   ├── core_beta.py         # Mind: decisions, ministry
│   │   ├── core_gamma.py        # Immune: veto, audit
│   │   └── supervisor.py        # Orchestrator + daily loop
│   ├── *_main.py                # Entry points
│   ├── run_all.py               # Process orchestrator
│   ├── docker-compose.yml       # Production stack
│   ├── Dockerfile               # Multi-stage build
│   ├── .env.example             # Environment template
│   └── README.md                # This file
├── blackbird/                   # معماری اصلی (v3.3.3 - unchanged)
│   ├── server.py                # Dashboard + API Gateway
│   ├── cores/                   # CoreAlpha, CoreBeta, CoreGamma (original)
│   └── ...
├── tests/                       # 122 unit/integration tests
├── pyproject.toml               # Build config (v3.4.0)
├── requirements.txt             # Dependencies
└── dist/                        # Build artifacts
```

---

## 🔐 امنیت و لاگین (رفع شده در v3.4)

### مشکل قبلی
- `SameSite=Strict` کوکی را در redirectهای OAuth بلاک می‌کرد
- تشخیص HTTPS پشت Reverse Proxy کار نمی‌کرد
- Flag `Secure` ست نمی‌شد

### راه‌حل در `blackbird/server.py`
```python
# 1. SameSite=Lax (مجاز در ناوبری سطح بالا، همچنان محافظت CSRF)
parts = ["SameSite=Lax"]

# 2. تشخیص HTTPS چندلایه
def _is_https(self):
    # 1. Force via env
    if os.environ.get("BLACKBIRD_FORCE_HTTPS", "").lower() in ("1","true","yes","on"):
        return True
    # 2. X-Forwarded-Proto
    proto = self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    if proto: return proto == "https"
    # 3. X-Forwarded-Ssl
    if self.headers.get("X-Forwarded-Ssl", "").lower() in ("on","true","1"):
        return True
    # 4. Direct TLS
    return self.connection.cipher() is not None

# 3. Secure flag اتوماتیک
if self._is_https():
    parts.append("Secure")
```

**متغیر جدید:** `BLACKBIRD_FORCE_HTTPS=true` برای استقرار پشت nginx/Cloudflare/botkeep

---

## 📝 نکات مهم

1. **Backward Compatibility**: معماری اصلی در `blackbird/` بدون تغییر مانده — ۱۲۲ تست قبلی می‌گذرد
2. **Zero-Human Operation**: Supervisor روزانه در ۰۰:۰۰ UTC همه کارها را انجام می‌دهد
3. **Fail-Safe بدون AI**: `RuleBasedProvider` همیشه در Tier پایینی AI Gateway موجود است
4. **Economic Justification**: هر پلاگین باید توجیه اقتصادی داشته باشد (عدم حضور = آسیب، یا حضور = سود)
5. **Atomic Persistence**: StateStore از `fsync + rename` برای crash-safety استفاده می‌کند
6. **Constitutional Compliance**: تمام محدودیت‌های سخت در کد enforce شده‌اند (نه در config)

---

## 📄 لایسنس
MIT License —见 `LICENSE` در ریشه پروژه.

---

**نسخه:** 3.4.0  
**برنچ:** `kilo`  
**تاریخ:** 2026-12-07