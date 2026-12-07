# BlackBird v3.4 — معماری الدستوری (Constitutional Architecture)

> **اصل بنیادین**: «بقا و سودآوری حداقلی، حتی بدون هوش مصنوعی یا شبکه (fail-safe).»
> **حاکمیت**: داده‌محور • بدون ویرایش فایل روی سرور • فرمان‌پذیری از کارفرما
> **ارزش‌ها**: صداقت (بدون تقلب) • شفافیت (پنهان‌نکردن ضعف) • خودگردانی • انطباق حقوقی

---

## ۱. سه هستهٔ مجزا (Three Cores) — ستون فقرات

```
┌─────────────────────────────────────────────────────────────────┐
│                    SUPERVISOR (سرپرست)                          │
│  orquestration، health-check، failover، lifecycle management   │
└─────────────────────────────────────────────────────────────────┘
         │                    │                    │
         ▼                    ▼                    ▼
┌──────────────────┐ ┌──────────────────┐ ┌──────────────────┐
│   CORE ALPHA     │ │   CORE BETA      │ │   CORE GAMMA     │
│   (بدن/معامله‌گر) │ │   (ذهن/شورای)    │ │   (ایمنی/دلفین)  │
│                  │ │                  │ │                  │
│ • Feed ingestion │ │ • Council debate │ │ • Dolphin veto   │
│ • RuleBook eval  │ │ • JEV arbitrate  │ │ • Witness verify │
│ • Order sizing   │ │ • Commander      │ │ • Auditor/Lawyer │
│ • Broker submit  │ │ • Crisis proto   │ │ • Immune shield  │
│ • Position mgmt  │ │ • Strategy select│ │ • IDS/noise      │
│ • KillSwitch     │ │ • Ministry gate  │ │ • Crypto shield  │
└──────────────────┘ └──────────────────┘ └──────────────────┘
         │                    │                    │
         └────────────────────┼────────────────────┘
                              ▼
                 ┌────────────────────────┐
                 │   MESSAGE BUS          │
                 │   (Redis Streams)      │
                 └────────────────────────┘
                              │
          ┌───────────────────┼───────────────────┐
          ▼                   ▼                   ▼
┌──────────────────┐ ┌──────────────────┐ ┌──────────────────┐
│  PLUGIN REGISTRY │ │  STATE STORE     │ │  OBSERVABILITY   │
│  (dynamic load)  │ │  (persistent)    │ │  (metrics/logs)  │
└──────────────────┘ └──────────────────┘ └──────────────────┘
```

### جداسازی سخت (Hard Boundaries)

| هسته | وظیفه | مجاز | ممنوع |
|------|-------|-------|-------|
| **Alpha** | اجرا، ریسک، بروکر | خواندن State، نوشتن Order، مدیریت پوزیشن | تصمیم‌گیری استراتژیک، تغییر قوانین |
| **Beta** | تصمیم، شورا، استراتژی | خواندن Proposal، نوشتن Verdict، مدیریت Bank |touch Broker، touch Feed، اجرای سفارش |
| **Gamma** | امنیت، وتو، gözlem | خواندن همه، نوشتن Veto/Audit، trigger Halt |touch Order، touch Position، touch Strategy |

**اصل**: هیچ هسته‌ای نمی‌تواند'État هسته دیگر را مستقیماً تغییر دهد. فقط از طریق **Message Bus** با kontrakts (schema) ارتباط برقرار می‌کنند.

---

## ۲. سیستم پلاگین (Plugin System) — اصل «اقتصادی‌محور»

### فلسفه
> «هر پلاگین باید ** توجیه اقتصادی** داشته باشد: یا عدم حضورش آسیب می‌زند، یا حضورش بازدهی را بالا می‌برد.»

### معماری پلاگین

```python
# blackbird/live/plugins/__init__.py
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Protocol, Optional
from enum import Enum

class PluginType(Enum):
    RISK_OVERLAY     = "risk_overlay"      # ضریب ریسک (کاهش‌دهنده)
    SIGNAL_FILTER    = "signal_filter"     # فیلتر سیگنال (تأیید/رد)
    EXECUTION_HOOK   = "execution_hook"    # pre/post submit
    REGIME_DETECTOR  = "regime_detector"   # تشخیص رژیم بازار
    FEE_MODEL        = "fee_model"         # مدل کارمزد/اسلپیج
    ALERT_HOOK       = "alert_hook"        # اطلاع‌رسانی سفارشی

@dataclass
class PluginManifest:
    name: str
    version: str
    plugin_type: PluginType
    description: str
    economic_justification: str  # الزامی: چرا این پلاگین سودآوره؟
    dependencies: list[str] = []  # نام پلاگین‌های وابسته
    config_schema: dict = {}      # JSON Schema برای کانفیگ
    requires_ai: bool = False     # اگر True → فقط در صورت فعال‌بودن AI لود میشه
    fallback_behavior: str = "pass_through"  # pass_through | reject | safe_default

class Plugin(ABC):
    """پایه تمام پلاگین‌ها — متدهای lifecycle استاندارد"""
    
    def __init__(self, config: dict, core_context: "CoreContext"):
        self.config = config
        self.ctx = core_context
        self.enabled = True
    
    @abstractmethod
    def on_load(self) -> None: ...
    
    @abstractmethod
    def on_unload(self) -> None: ...
    
    def health_check(self) -> dict:
        return {"status": "healthy", "plugin": self.manifest.name}
```

### رجیستری پلاگین (PluginRegistry)

```python
# blackbird/live/plugins/registry.py
class PluginRegistry:
    """مدیریت پلاگین‌ها: discover، validate، load/unload، dependency resolution"""
    
    def __init__(self, cfg: LiveConfig):
        self.cfg = cfg
        self._plugins: dict[str, Plugin] = {}
        self._manifests: dict[str, PluginManifest] = {}
        self._hooks: dict[PluginType, list[Plugin]] = {t: [] for t in PluginType}
    
    def discover(self, plugin_dirs: list[Path]) -> list[PluginManifest]:
        """اسکن دایرکتوری‌ها، import ماژول‌ها، manifest بخوان"""
    
    def validate_manifest(self, manifest: PluginManifest) -> tuple[bool, str]:
        """بررسی: economic_justification پر باشد، schema معتبر باشد، dependencies حل شوند"""
    
    def load(self, name: str, config: dict | None = None) -> Plugin:
        """بارگذاری پلاگین، inject context، ثبت در hooks"""
    
    def unload(self, name: str) -> None:
        """خالی‌سازی امن، gọi on_unload، حذف از hooks"""
    
    def risk_multiplier(self, symbol: str, mark: float) -> float:
        """MIN تمام risk_overlay پلاگین‌ها (پیش‌فرض 1.0)"""
        mult = 1.0
        for p in self._hooks[PluginType.RISK_OVERLAY]:
            if p.enabled:
                mult = min(mult, p.get_multiplier(symbol, mark))
        return max(self.cfg.plugin_risk_multiplier_min, mult)
    
    def filter_signal(self, proposal: Proposal) -> tuple[bool, str]:
        """AND تمام signal_filter پلاگین‌ها (هر کدام reject = reject نهایی)"""
        for p in self._hooks[PluginType.SIGNAL_FILTER]:
            if p.enabled:
                ok, reason = p.filter(proposal)
                if not ok:
                    return False, f"{p.manifest.name}: {reason}"
        return True, "ok"
    
    def on_pre_submit(self, order: Order) -> Order | None:
        """Pipeline execution_hookها (می‌تواند order تغییر دهد یا None برگرداند = cancel)"""
    
    def on_post_submit(self, order: Order, result: OrderResult) -> None: ...
```

### پلاگین‌های پیش‌فرض (Built-in — همیشه موجود)

| پلاگین | نوع | توجیه اقتصادی | AI مورد نیاز؟ |
|---------|-----|--------------|--------------|
| `vol_brake` | risk_overlay | در ATR spike، ریسک کاهش می‌یابد → جلوگیری از باخت‌های ناگهانی | خیر |
| `spread_guard` | signal_filter | رد ورود اگر اسپرد > آستانه → جلوگیری از معامله در نقدینگی کم | خیر |
| `session_filter` | signal_filter | فقط در ساعات تراکم بالا (London/NY overlap) →Win rate بالاتر | خیر |
| `funding_rate_hedge` | execution_hook | در funding rate بالا، هج کوتاه/بلند تنظیم می‌شود → درآمد carriers | خیر |
| `regime_atr` | regime_detector | ATR percentile برای تشخیص toxic/muddy/trend → انتخاب استراتژی بهتر | خیر |
| `dynamic_fee` | fee_model | کارمزد واقعی بر اساس سطح VIP/حجم → محاسبه دقیق P&L | خیر |
| `telegram_alert` | alert_hook | اطلاع‌رسانی لحظه‌ای وقفه/خطر → کاهش زمان واکنش کارفرما | خیر |

### نصب پلاگین جدید (Zero-downtime)

```bash
# 1. پلاگین را در دایرکتوری plugins/ قرار دهید
# 2. از طریق API/Dashboard:
POST /api/plugins/install
{
  "name": "my_custom_filter",
  "source": "local",  # یا git url
  "config": {"threshold": 0.02},
  "economic_justification": "فیلتر RSI > 70 در روند نزولی مانع ورود خلاف روند می‌شود، تست بک‌تست ۶ ماهه نشان‌دهنده بهبود ۱۵٪ در expectancy است"
}

# 3. Registry اعتبارسنجی می‌کند، dependencies را resolve می‌کند، لود می‌کند
# 4. اگر requires_ai=True و AI غیرفعال است → skipped با log
```

---

## ۳. چارچوب AI-اختیاری (AI-Optional Framework)

### اصل: «AI فقط если سود اقتصادی دارد، وначе fail-safe قاعده‌محور»

```python
# blackbird/resources/ai_gateway.py
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Literal
from enum import Enum

class AITier(Enum):
    FREE_LOCAL     = "free_local"      # مدل‌های محلی (Ollama, llama.cpp) - هزینه ۰
    FREE_API       = "free_api"        # APIهای رایگان (Gemini Flash, Groq) - محدودیت rate
    PAID_API       = "paid_api"        # APIهای پولی (GPT-4, Claude) - هزینه واقعی
    RULE_BASED     = "rule_based"      # بدون AI، قاعده‌محور (پیش‌فرض)

@dataclass
class AITask:
    task_type: str              # "regime_classify" | "sentiment" | "pattern_recognize" | "strategy_optimize"
    input_data: dict
    context: dict
    max_cost_usd: float = 0.0   # ۰ = فقط free tier
    require_consensus: bool = False  # اگر True → حداقل ۲ مدل باید موافق باشند
    fallback: Literal["rule_based", "skip", "queue"] = "rule_based"

@dataclass
class AIResult:
    success: bool
    output: dict
    tier_used: AITier
    cost_usd: float
    confidence: float
    models_used: list[str]
    reasoning: str

class AIProvider(ABC):
    @abstractmethod
    async def complete(self, task: AITask) -> AIResult: ...
    
    @property
    @abstractmethod
    def tier(self) -> AITier: ...
    
    @property
    @abstractmethod
    def max_context(self) -> int: ...
    
    @property
    @abstractmethod
    def cost_per_1k_tokens(self) -> float: ...

class AIGateway:
    """Gatekeeper: تصمیم می‌گیرد AI لازم است یا خیر، ارزان‌ترین provider را انتخاب می‌کند"""
    
    def __init__(self, cfg: LiveConfig):
        self.cfg = cfg
        self.providers: list[AIProvider] = []
        self.daily_budget_usd = cfg.ai_daily_budget_usd or 0.0
        self.spent_today = 0.0
        self._load_providers()
    
    def _load_providers(self):
        # اولویت: FREE_LOCAL → FREE_API → PAID_API (فقط اگر budget اجازه دهد)
        if self._has_ollama():
            self.providers.append(OllamaProvider())
        if self._has_groq_key():
            self.providers.append(GroqProvider())  #免费、سریع
        if self._has_gemini_key() and self.daily_budget_usd > 0:
            self.providers.append(GeminiFlashProvider())
        # Paid providers فقط اگر explicit enable شده و budget وجود دارد
        if self.cfg.ai_enable_paid and self.daily_budget_usd > 5.0:
            self.providers.append(OpenAIProvider())
            self.providers.append(AnthropicProvider())
        # همیشه RuleBasedProvider در آخر است (fail-safe)
        self.providers.append(RuleBasedProvider())
    
    async def execute(self, task: AITask) -> AIResult:
        # 1. اگر max_cost_usd == 0 → فقط FREE tierها
        # 2. اگر daily budget تمام شده → RuleBased
        # 3. providerهای مناسب را فیلتر کن (context، cost، tier)
        # 4. اگر require_consensus → parallel call به ۲+ provider، majority vote
        # 5. fallback به RuleBasedProvider اگر همه fail شدند
        
        for provider in self.providers:
            if provider.tier.value > task.max_cost_tier:  # skip expensive
                continue
            if self.spent_today + provider.estimate_cost(task) > self.daily_budget_usd:
                continue
            try:
                result = await provider.complete(task)
                if result.success:
                    self.spent_today += result.cost_usd
                    return result
            except Exception:
                continue
        
        # Fallback نهایی
        return await self.providers[-1].complete(task)  # RuleBased
```

### کاربرد AI در هسته‌ها (فقط جاهای با ROI مثبت)

| وظیفه | هسته | AI Type | توجیه اقتصادی | Fallback |
|--------|------|---------|--------------|----------|
| **تشخیص رژیم بازار** | Beta | FREE_LOCAL (embedding + classifier) | بهبود ۲۰٪ انتخاب استراتژی در بک‌تست | RuleBook regime (EMA slope) |
| **تحلیل سنتیمنت خبر** | Beta | FREE_API (Gemini Flash) | پیش‌بینی حرکت‌های خبری، اجتناب از ورود در noise | Skip (بدون سنتیمنت) |
| **بهینه‌سازی پارامتر استراتژی** | Beta | PAID_API (weekly batch) | اگر expectancy > ۰.۱۵ بهبود یابد → ROI مثبت | پارامترهای پیش‌فرض |
| **تشخیص الگوهای پیچیده** | Alpha | FREE_LOCAL (CNN على کندل) | اگر win rate > ۵٪ بهبود یابد | RuleBook ساده |
| **تولید گزارش وکیل/وزارت** | Gamma | FREE_API | اتوماسیون گزارش‌گیری، کاهش خطای انسانی | Template-based |

**نکته کلیدی**: تمام pathهای AI **async** و **non-blocking** هستند. هسته‌ها منتظر AI نمی‌مانند؛ اگر timeout یا خطا → بلافاصله fallback قاعده‌محور.

---

## ۴. عملیات خودمختار (Zero-Human Operation Loop)

### چرخه روزانه اتوماتیک

```mermaid
graph TD
    A[00:00 UTC - Day Rollover] --> B[KillSwitch Reset<br/>Daily Loss Limit Reset<br/>Trades Today = 0]
    B --> C[ConfigGuard: Apply Pending<br/>Changes from Yesterday]
    C --> D[Strategy Bank: Retire<br/>Underperformers<br/>Promote Candidates]
    D --> E[Researcher: Generate<br/>New Strategy Candidates]
    E --> F[Backtester: Validate<br/>Candidates on 12mo Data]
    F --> G[Ministry: Council Vote<br/>>=77% Consensus]
    G --> H[Deploy Approved to Bank<br/>Paper Mode First]
    H --> I[Lawyer: Generate Daily<br/>Compliance Report]
    I --> J[Telegram: Send Summary<br/>to Employer]
    J --> K[Supervisor: Health Check<br/>All Cores Green?]
    K --> L[Continuous Loop<br/>Every 2-5 seconds]
    
    L --> M[Alpha: Feed → RuleBook<br/>→ Proposal → Spool]
    M --> N[Beta: Council → JEV<br/>→ Verdict → Spool]
    N --> O[Gamma: Dolphin Veto<br/>→ Witness Verify<br/>→ Allow/Reject]
    O --> P[Alpha: Execute Order<br/>→ Track Position<br/>→ Manage Exit]
    P --> Q[Journal: Append<br/>Immutable Entry]
    Q --> R[State Store: Persist<br/>Equity, Risk, Position]
    R --> S[Metrics: Push to<br/>Prometheus/Influx]
    S --> L
```

### Supervisor —ordinator (پایدارترین جزء)

```python
# blackbird/cores/supervisor.py
class Supervisor:
    """نظارت بر سه هسته، failover، lifecycle، zero-human operation"""
    
    def __init__(self, cfg: LiveConfig):
        self.cfg = cfg
        self.cores = {
            "alpha": CoreAlpha(cfg),
            "beta": CoreBeta(cfg),
            "gamma": CoreGamma(cfg),
        }
        self.bus = MessageBus(cfg.redis_url)
        self.state_store = StateStore(cfg)
        self.plugin_registry = PluginRegistry(cfg)
        self.ai_gateway = AIGateway(cfg)
        self.running = False
    
    async def start(self):
        # 1. بارگذاری پلاگین‌ها
        self.plugin_registry.load_all()
        
        # 2. بازیابی state از دیسک (engine_status.json, broker_paper.json, ...)
        await self.state_store.recover_all()
        
        # 3. شروع day-rollover اگر روز جدید است
        await self._day_rollover_if_needed()
        
        # 4. запуск دو حلقه موازی
        self.running = True
        await asyncio.gather(
            self._supervision_loop(),      # هر ۱۰ ثانیه: health، restart، failover
            self._trading_loop(),          # هر cfg.poll ثانیه: Alpha→Beta→Gamma
            self._maintenance_loop(),      # هر ساعت: cleanup، metrics، config guard
            self._daily_cycle_loop(),      # روزانه در ۰۰:۰۰ UTC
        )
    
    async def _trading_loop(self):
        while self.running:
            cycle_start = time.time()
            try:
                # Alpha: 관찰 + پیشنهاد
                proposal = await self.cores["alpha"].prepare()
                if proposal:
                    pid = proposal["id"]
                    # Beta: تصمیم‌گیری (async، non-blocking)
                    verdict_task = asyncio.create_task(self.cores["beta"].decide(pid))
                    # Gamma: وتو (async، non-blocking)  
                    veto_task = asyncio.create_task(self.cores["gamma"].verify(pid))
                    
                    # انتظار با timeout
                    verdict = await asyncio.wait_for(verdict_task, timeout=self.cfg.verdict_timeout)
                    veto = await asyncio.wait_for(veto_task, timeout=self.cfg.verdict_timeout)
                    
                    # Alpha: اجرا اگر هر دو تایید
                    if verdict.approved and veto.allow:
                        await self.cores["alpha"].execute(pid)
                
            except Exception as e:
                await self._handle_core_error("trading_loop", e)
            
            # نرخ چرخه کنترل‌شده
            elapsed = time.time() - cycle_start
            await asyncio.sleep(max(0.1, self.cfg.poll - elapsed))
    
    async def _daily_cycle_loop(self):
        while self.running:
            now = datetime.utcnow()
            next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            wait_seconds = (next_midnight - now).total_seconds()
            await asyncio.sleep(wait_seconds)
            await self._run_daily_maintenance()
    
    async def _run_daily_maintenance(self):
        """همه کارهای روزانه بدون تدخل انسانی"""
        # 1. ConfigGuard: اعمال تغییرات معلق
        await self._apply_pending_config_changes()
        
        # 2. Strategy Bank: بازنشستگی/ترفیع
        self.cores["beta"].bank.daily_maintenance()
        
        # 3. Researcher: کاندیداهای جدید
        candidates = await self.cores["beta"].researcher.generate_candidates()
        
        # 4. Backtest: اعتبارسنجی
        validated = await self.cores["beta"].backtest.validate(candidates)
        
        # 5. Ministry: رأی‌گیری ۷۷٪
        for c in validated:
            await self.cores["beta"].ministry.submit_and_vote(c)
        
        # 6. Deploy تاییدشده به Bank (Paper mode)
        await self.cores["beta"].ministry.deploy_approved()
        
        # 7. Lawyer: گزارش روزانه
        report = self.cores["gamma"].lawyer.generate_daily_report()
        
        # 8. Telegram: ارسال خلاصه
        await self._send_daily_summary(report)
        
        # 9. State Store: snapshot کامل
        await self.state_store.daily_snapshot()
```

---

## ۵. ذخیره‌سازی Staat (State Persistence) — اصل «هیچ داده‌ای از دست نره»

### معماری State Store

```python
# blackbird/live/state_store.py
class StateStore:
    """ذخیره‌سازی اتمیک، versioned، crash-safe برای تمام stateهای حیاتی"""
    
    def __init__(self, cfg: LiveConfig):
        self.cfg = cfg
        self.base = cfg.var_dir / "state"
        self.base.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
    
    # --- Core Alpha State (مهم‌ترین) ---
    async def save_alpha_state(self, state: AlphaState) -> None:
        """ذخیره اتمیک هر چرخه: equity, peak, position, risk_counters, trades_today"""
        path = self.base / "alpha_state.json"
        async with self._locks["alpha"]:
            # Atomic write: write to .tmp → fsync → rename
            tmp = path.with_suffix(".tmp")
            data = {
                "version": 3,
                "timestamp": time.time(),
                "equity": state.equity,
                "peak_equity": state.peak_equity,
                "start_of_day_equity": state.start_of_day_equity,
                "trades_today": state.trades_today,
                "day_key": state.day_key,
                "consecutive_losses": state.consecutive_losses,
                "cooldown_until": state.cooldown_until,
                "halted": state.halted,
                "open_position": state.open_position.to_dict() if state.open_position else None,
                "last_trade_ts": state.last_trade_ts,
                "cycles": state.cycles,
            }
            tmp.write_text(json.dumps(data, ensure_ascii=False))
            os.fsync(tmp.open().fileno())
            os.replace(tmp, path)
    
    async def load_alpha_state(self) -> AlphaState | None:
        """بازیابی عند boot — اگر خراب/نباشد → None (fresh start)"""
    
    # --- Core Beta State ---
    async def save_beta_state(self, state: BetaState) -> None: ...
    
    # --- Core Gamma State ---
    async def save_gamma_state(self, state: GammaState) -> None: ...
    
    # --- Journal (Immutable, Append-only) ---
    async def append_journal(self, core: str, entry: JournalEntry) -> None:
        """هر هسته ژورنال خود را می‌نویسد — خطا در نوشتن = HALT سیستم"""
    
    # --- Daily Snapshot (برای Audit/Backtest) ---
    async def daily_snapshot(self) -> None:
        """فشرده‌سازی روزانه، آپلود به cold storage اگر پیکربندی شده"""
    
    # --- Recovery ---
    async def recover_all(self) -> RecoveryReport:
        """عند startup: تمام stateها را بازیابی، consistency چک کن، گزارش بده"""
```

### Consistency Guarantees

| State | Frequency | Durability | Recovery |
|-------|-----------|------------|----------|
| Alpha (equity, position, risk) | هر چرخه (۲-۵ ثانیه) | fsync + atomic rename | کامل — KillSwitch کار می‌کند |
| Beta (strategies, votes, ministry) | هر تغییر | atomic write | کامل — BankPersistent |
| Gamma (audits, vetoes, alerts) | هر رویداد | append-only journal | کامل — Immutable |
| Journal (همه رویدادها) | بلافاصله | append-only + hash chain | Tamper-evident |

---

## ۶.(Message Bus (قراردادهای ارتباطی

### Schemaها (Avro/JSON Schema — در `schemas/`)

```json
// schemas/core.alpha.proposal.v1.json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "required": ["pid", "timestamp", "proposal", "equity", "mark"],
  "properties": {
    "pid": {"type": "string", "pattern": "^prop-\\d+-[a-f0-9]{6}$"},
    "timestamp": {"type": "number"},
    "proposal": {"$ref": "#/definitions/Proposal"},
    "equity": {"type": "number", "minimum": 0},
    "mark": {"type": "number", "minimum": 0},
    "strategy_id": {"type": ["string", "null"]}
  }
}

// schemas/core.beta.verdict.v1.json
{
  "required": ["pid", "timestamp", "approved", "risk_multiplier", "reason"],
  "properties": {
    "pid": {"type": "string"},
    "timestamp": {"type": "number"},
    "approved": {"type": "boolean"},
    "risk_multiplier": {"type": "number", "minimum": 0, "maximum": 2},
    "reason": {"type": "string"},
    "council_votes": {"type": "array", "items": {"$ref": "#/definitions/Vote"}},
    "jev_note": {"type": "string"}
  }
}

// schemas/core.gamma.veto.v1.json
{
  "required": ["pid", "timestamp", "allow", "reason", "checks"],
  "properties": {
    "pid": {"type": "string"},
    "timestamp": {"type": "number"},
    "allow": {"type": "boolean"},
    "reason": {"type": "string"},
    "checks": {
      "type": "object",
      "properties": {
        "dolphin": {"type": "boolean"},
        "witness": {"type": "boolean"},
        "auditor": {"type": "boolean"},
        "lawyer": {"type": "boolean"}
      }
    }
  }
}
```

### Topics (Redis Streams)

| Topic | Producer | Consumers | Retention |
|-------|----------|-----------|-----------|
| `alpha.proposals` | Alpha | Beta, Gamma, Dashboard, Journal | 7 days |
| `beta.verdicts` | Beta | Alpha, Dashboard, Journal | 7 days |
| `gamma.vetoes` | Gamma | Alpha, Dashboard, Journal | 7 days |
| `alpha.orders` | Alpha | Broker, Dashboard, Journal, StateStore | 30 days |
| `alpha.fills` | Broker | Alpha, Dashboard, Journal, StateStore | 30 days |
| `system.events` | All | Supervisor, Dashboard, Alerting | 90 days |
| `config.changes` | ConfigGuard | All Cores, Dashboard | Forever |

---

## ۷. ConfigGuard — لایه محافظت از تنظیمات

```python
# governance/config_guard_v2.py (enhanced)
class ConfigGuardV2:
    """تغییرات تنظیمات = تراکنش‌های اتمیک با validation کامل"""
    
    PENDING_QUEUE = "config:pending"  # Redis list
    APPLIED_LOG = "config:applied"    # Redis stream
    
    async def propose_change(self, key: str, new_value: str, 
                             requested_by: str, reason: str) -> ChangeRequest:
        # 1. محاسبه impact (همان منطق قبلی)
        # 2. اگر critical + irreversible → REJECT بلافاصله (قانون اساسی)
        # 3. اگر high/critical → به صف pending اضافه کن، نیاز به تایید ادمین
        # 4. اگر low/medium → auto-approve در next day_rollover
        
        # Validation در برابر STATE جاری:
        current_state = await self.state_store.load_alpha_state()
        if current_state and current_state.open_position:
            # شبیه‌سازی اثر تغییر بر پوزیشن باز
            projected_risk = self._project_risk(key, new_value, current_state)
            if projected_risk > self.cfg.total_loss_limit * 0.8:
                return ChangeRequest(rejected=True, 
                    reason="تغییر پیشنهادی ریسک پوزیشن باز را به ۸۰٪ حد کشنده می‌رساند")
    
    async def apply_pending_at_rollover(self) -> list[ApplyResult]:
        """در day_rollover: تمام تغییرات تاییدشده را اعمال کن"""
        results = []
        for req in await self._get_approved_pending():
            # 1. Snapshot state قبل از تغییر
            # 2. اعمال تغییر در config object
            # 3. اگر requires_restart → flag برای supervisor
            # 4. Log در applied_log
            # 5. Notify جميع cores عبر message bus
            results.append(await self._apply_single(req))
        return results
```

---

## ۸. نقشه راه پیاده‌سازی (Implementation Roadmap)

### Phase 1: Foundation (هفته ۱-۲) — **P0 Critical**
- [ ] جدا کردن `CoreAlpha`، `CoreBeta`، `CoreGamma` در پراسس‌های جداگانه
- [ ] پیاده‌سازی `MessageBus` با Redis Streams + Schema validation
- [ ] `StateStore` با atomic write + recovery برای Alpha state
- [ ] `Supervisor` با health-check، restart، failover
- [ ] ConfigGuard v2 با pending queue + day_rollover apply

### Phase 2: Plugin System (هفته ۳) — **P1**
- [ ] `PluginRegistry` با discovery، validation، dependency resolution
- [ ] پلاگین‌های پیش‌فرض: `vol_brake`، `spread_guard`، `session_filter`، `regime_atr`
- [ ] API endpoints: `/api/plugins/*` (install, uninstall, configure, health)
- [ ] Dashboard UI برای مدیریت پلاگین‌ها

### Phase 3: AI Gateway (هفته ۴) — **P1 (اختیاری)**
- [ ] `AIGateway` با tierها: FREE_LOCAL → FREE_API → PAID_API → RULE_BASED
- [ ] Providerها: Ollama، Groq، Gemini Flash، RuleBased
- [ ] Integration در Beta: regime classification، sentiment (async، non-blocking)
- [ ] Budget enforcement + cost tracking

### Phase 4: Autonomous Operations (هفته ۵) — **P1**
- [ ] `Supervisor._daily_cycle_loop` کامل
- [ ] Ministry voting pipeline (submit → vote → deploy paper)
- [ ] Lawyer daily report generation + Telegram delivery
- [ ] Backtester integration برای کاندیداهای Researcher

### Phase 5: Observability & Hardening (هفته ۶) — **P2**
- [ ] Structured logging (JSON) + Correlation IDs
- [ ] Prometheus metrics export (`/metrics` endpoint)
- [ ] Distributed tracing (OpenTelemetry)
- [ ] Integration tests: feed failover، kill switch، config change، plugin hot-reload
- [ ] Chaos engineering scenarios

---

## ۹. ساختار دایرکتوری پیشنهادی

```
blackbird/
├── blackbird/
│   ├── __init__.py
│   ├── constitutional.py          # اصول، ثابت‌ها، Enums مشترک
│   ├── schemas/                   # JSON/Avro schemas برای Message Bus
│   │   ├── core.alpha.proposal.v1.json
│   │   ├── core.beta.verdict.v1.json
│   │   ├── core.gamma.veto.v1.json
│   │   └── ...
│   ├── cores/
│   │   ├── __init__.py
│   │   ├── core_alpha.py          # پراسس جداگانه (entry: alpha_main.py)
│   │   ├── core_beta.py           # پراسس جداگانه (entry: beta_main.py)
│   │   ├── core_gamma.py          # پراسس جداگانه (entry: gamma_main.py)
│   │   ├── supervisor.py          # پراسس جداگانه (entry: supervisor_main.py)
│   │   └── base.py                # CoreBase کلاس مشترک
│   ├── live/
│   │   ├── __init__.py
│   │   ├── config.py              # LiveConfig (بدون تغییر)
│   │   ├── state_store.py         # StateStore (جدید)
│   │   ├── message_bus.py         # MessageBus wrapper (جدید)
│   │   ├── plugins/
│   │   │   ├── __init__.py        # Plugin، PluginManifest، PluginType، PluginRegistry
│   │   │   ├── registry.py
│   │   │   ├── builtins/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── vol_brake.py
│   │   │   │   ├── spread_guard.py
│   │   │   │   ├── session_filter.py
│   │   │   │   ├── regime_atr.py
│   │   │   │   ├── funding_rate_hedge.py
│   │   │   │   ├── dynamic_fee.py
│   │   │   │   └── telegram_alert.py
│   │   │   └── loader.py          # Dynamic import، sandbox
│   │   └── ...
│   ├── resources/
│   │   ├── __init__.py
│   │   ├── ai_gateway.py          # AIGateway، Providers (جدید)
│   │   ├── providers/
│   │   │   ├── __init__.py
│   │   │   ├── base.py
│   │   │   ├── ollama.py
│   │   │   ├── groq.py
│   │   │   ├── gemini.py
│   │   │   ├── openai.py
│   │   │   ├── anthropic.py
│   │   │   └── rule_based.py
│   │   └── ...
│   ├── governance/
│   │   ├── config_guard_v2.py     # Enhanced با pending queue
│   │   └── ...
│   └── server.py                  # API Gateway فقط (auth، routing، static)
├── alpha_main.py                  # Entry point Core Alpha
├── beta_main.py                   # Entry point Core Beta
├── gamma_main.py                  # Entry point Core Gamma
├── supervisor_main.py             # Entry point Supervisor
├── run_dashboard.py               # Dashboard server (بدون تغییر منطق)
├── run_all.py                     # Orchestrator: start all processes
├── docker-compose.yml             # Production deployment
├── kubernetes/                    # K8s manifests
└── tests/
    ├── integration/
    │   ├── test_full_cycle.py
    │   ├── test_failover.py
    │   ├── test_config_changes.py
    │   └── test_plugin_hot_reload.py
    └── ...
```

---

## ۱۰. بررسی تطابق با مرام‌نامه (Constitutional Compliance)

| اصل مرام‌نامه | پیاده‌سازی در معماری | وضعیت |
|--------------|---------------------|-------|
| **بدون AI کار کند (fail-safe)** | همه pathها RuleBased fallback دارند، AI async/non-blocking | ✅ |
| **AI فقط اگر ROI مثبت** | AIGateway با budget، tier، cost tracking، consensus requirement | ✅ |
| **سه هسته مجزا** | Alpha/Beta/Gamma پراسس‌های جدا، Message Bus، بدون shared memory | ✅ |
| **بدون ویرایش فایل روی سرور** | ConfigGuard v2: تغییرات → pending queue → day_rollover apply | ✅ |
| **استراتژی‌ها داده هستند (JSON)** | StrategyBank append-only JSONL، پلاگین‌ها جدا از کد هسته | ✅ |
| **Proposal.rationale اجباری** | Schema validation در Message Bus، reject اگر خالی باشد | ✅ |
| **KillSwitch مستقیم به Account** | AlphaState persisted هر چرخه، recovery عند boot کامل | ✅ |
| **PaperBroker بلند/کوتاه** | در core_alpha.py broker abstraction، paper implementation کامل | ✅ |
| **بک‌تست صادقانه** | Backtester از RuleBook و CoreAlpha logic استفاده می‌کند | ✅ |
| **اجماع ۷۷٪** | Ministry voting با threshold 0.77، Schema enforcement | ✅ |
| **گزارش‌ها در reports/** | StateStore.daily_snapshot → reports/، Lawyer reports → Telegram | ✅ |
| **وزارت‌ها Integrate شده** | Ministry در Beta core، Lawyer در Gamma core، Treasurer در Alpha | ✅ |

---

## ۱۱. دستورات استقرار (Deployment)

```bash
# Development (همه در یک Prozess برای debug)
python run_all.py --mode dev

# Production (هر کدام در کانتینر/پراسس جداگانه)
docker-compose up -d
# یا Kubernetes:
kubectl apply -f kubernetes/

# پلاگین جدید نصب (Zero-downtime)
curl -X POST http://localhost:20089/api/plugins/install \
  -H "Content-Type: application/json" \
  -d '{"name": "my_filter", "source": "local", "config": {...}, "economic_justification": "..."}'

# مشاهده وضعیت
curl http://localhost:20089/api/public/status
curl http://localhost:20089/api/overview  # نیاز به auth
```

---

## ۱۲. خلاصه تصمیمات کلیدی (برای ADHD — فقط همین را بخاطر بسپار)

1. **۳ پراسس جدا** (Alpha/Beta/Gamma + Supervisor) — پیام‌بوس Redis Streams
2. **StateStore اتمیک** — Alpha state هر چرخه fsync، KillSwitch روی ری‌استارت کار می‌کند
3. **Plugin Registry** — پلاگین = داده + توجیه اقتصادی، hot-reload، dependency resolution
4. **AI Gateway** — Tierها: Local → Free API → Paid → RuleBased (fallback)، Budget enforcement
5. **ConfigGuard v2** — Pending queue، day_rollover apply، validation در برابر open position
6. **Supervisor Daily Loop** — تمام maintenanceها اتوماتیک،.zero-human
7. **Schemas + Message Bus** — kontrakts سخت، versioning، validation در producer/consumer

---

*این معماری کاملاً با **مرام‌نامه BlackBird** و **AGENTS.md** هماهنگ است. هر جزء قابل پیاده‌سازی مستقل است و می‌توان فاز به فاز Deploy کرد.*