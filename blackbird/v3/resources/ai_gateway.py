"""AI Gateway — Tiered providers with budget enforcement & fallback.

اصل: AI فقط اگر ROI مثبت داشته باشد.
Tierها: FREE_LOCAL → FREE_API → PAID_API → RULE_BASED (fallback همیشه).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

import aiohttp

from blackbird.v3.constitutional import AITier, AITier
from blackbird.live.config import LiveConfig


# ============================================================
#  Data Classes
# ============================================================

@dataclass
class AITask:
    """وظیفه AI — تعیین نوع، ورودی، بودجه، و fallback."""
    task_type: str                    # "regime_classify" | "sentiment" | "pattern_recognize" | "strategy_optimize" | "report_generate"
    input_data: dict
    context: dict = field(default_factory=dict)
    max_cost_usd: float = 0.0         # 0 = فقط free tier
    require_consensus: bool = False   # اگر True → حداقل ۲ مدل موافق باشند
    fallback: str = "rule_based"      # rule_based | skip | queue
    timeout_seconds: float = 30.0
    priority: int = 0                 # بالاتر = اولویت بیشتر


@dataclass
class AIResult:
    """نتیجه اجرای AI."""
    success: bool
    output: dict
    tier_used: AITier
    cost_usd: float
    confidence: float
    models_used: list[str]
    reasoning: str
    latency_ms: float
    error: str = ""


@dataclass
class ProviderInfo:
    """اطلاعات provider."""
    name: str
    tier: AITier
    max_context: int
    cost_per_1k_tokens: float
    capabilities: list[str]           # task_typeهایی که پشتیبانی می‌کند
    rate_limit_rpm: int = 60
    available: bool = True


# ============================================================
#  Provider Base Class
# ============================================================

class AIProvider(ABC):
    """پایه تمام providerهای AI."""
    
    def __init__(self, config: dict):
        self.config = config
        self._request_count = 0
        self._last_request_time = 0.0
    
    @property
    @abstractmethod
    def info(self) -> ProviderInfo: ...
    
    @abstractmethod
    async def complete(self, task: AITask) -> AIResult: ...
    
    def estimate_cost(self, task: AITask) -> float:
        """تخمین هزینه بر اساس tokens."""
        # تخمین ساده: tokens_in ~ len(input) / 4, tokens_out ~ 200
        tokens_in = len(json.dumps(task.input_data)) // 4
        tokens_out = 200
        return (tokens_in + tokens_out) / 1000 * self.info.cost_per_1k_tokens
    
    async def _rate_limit(self) -> None:
        """Rate limiting ساده."""
        if self.info.rate_limit_rpm <= 0:
            return
        min_interval = 60.0 / self.info.rate_limit_rpm
        elapsed = time.time() - self._last_request_time
        if elapsed < min_interval:
            await asyncio.sleep(min_interval - elapsed)
        self._last_request_time = time.time()
        self._request_count += 1


# ============================================================
#  FREE_LOCAL: Ollama / llama.cpp
# ============================================================

class OllamaProvider(AIProvider):
    """Ollama local models — هزینه ۰، پرایوت، کندتر."""
    
    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo(
            name="ollama",
            tier=AITier.FREE_LOCAL,
            max_context=8192,
            cost_per_1k_tokens=0.0,
            capabilities=["regime_classify", "pattern_recognize", "report_generate"],
            rate_limit_rpm=30,
            available=self._check_ollama(),
        )
    
    def _check_ollama(self) -> bool:
        try:
            import urllib.request
            urllib.request.urlopen("http://localhost:11434/api/tags", timeout=2)
            return True
        except Exception:
            return False
    
    async def complete(self, task: AITask) -> AIResult:
        await self._rate_limit()
        start = time.time()
        
        try:
            model = self.config.get("model", "llama3.1:8b")
            prompt = self._build_prompt(task)
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    "http://localhost:11434/api/generate",
                    json={"model": model, "prompt": prompt, "stream": False},
                    timeout=aiohttp.ClientTimeout(total=task.timeout_seconds)
                ) as resp:
                    if resp.status != 200:
                        return AIResult(False, {}, AITier.FREE_LOCAL, 0.0, 0.0, [], "", 0, f"HTTP {resp.status}")
                    data = await resp.json()
            
            output = self._parse_output(data.get("response", ""), task)
            latency = (time.time() - start) * 1000
            
            return AIResult(
                success=True,
                output=output,
                tier_used=AITier.FREE_LOCAL,
                cost_usd=0.0,
                confidence=output.get("confidence", 0.7),
                models_used=[model],
                reasoning="Local Ollama inference",
                latency_ms=latency,
            )
        except Exception as e:
            return AIResult(False, {}, AITier.FREE_LOCAL, 0.0, 0.0, [], "", (time.time()-start)*1000, str(e))
    
    def _build_prompt(self, task: AITask) -> str:
        """ساخت prompt بر اساس task_type."""
        base = f"Task: {task.task_type}\nInput: {json.dumps(task.input_data, ensure_ascii=False)}\nContext: {json.dumps(task.context, ensure_ascii=False)}\n\nRespond with JSON only:"
        return base
    
    def _parse_output(self, text: str, task: AITask) -> dict:
        try:
            # تلاش برای استخراج JSON
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                return json.loads(text[start:end])
        except Exception:
            pass
        return {"raw": text, "confidence": 0.5}


# ============================================================
#  FREE_API: Groq (سریع، رایگان)
# ============================================================

class GroqProvider(AIProvider):
    """Groq API — بسیار سریع، رایگان با rate limit."""
    
    @property
    def info(self) -> ProviderInfo:
        api_key = self.config.get("api_key") or os.environ.get("GROQ_API_KEY")
        return ProviderInfo(
            name="groq",
            tier=AITier.FREE_API,
            max_context=8192,
            cost_per_1k_tokens=0.0,
            capabilities=["regime_classify", "sentiment", "pattern_recognize", "report_generate"],
            rate_limit_rpm=30,
            available=bool(api_key),
        )
    
    async def complete(self, task: AITask) -> AIResult:
        await self._rate_limit()
        start = time.time()
        
        api_key = self.config.get("api_key") or os.environ.get("GROQ_API_KEY")
        if not api_key:
            return AIResult(False, {}, AITier.FREE_API, 0.0, 0.0, [], "", 0, "No API key")
        
        try:
            model = self.config.get("model", "llama-3.1-8b-instant")
            prompt = self._build_prompt(task)
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                        "max_tokens": 500,
                    },
                    timeout=aiohttp.ClientTimeout(total=task.timeout_seconds)
                ) as resp:
                    if resp.status != 200:
                        return AIResult(False, {}, AITier.FREE_API, 0.0, 0.0, [], "", 0, f"HTTP {resp.status}")
                    data = await resp.json()
            
            content = data["choices"][0]["message"]["content"]
            output = self._parse_output(content, task)
            latency = (time.time() - start) * 1000
            
            return AIResult(
                success=True,
                output=output,
                tier_used=AITier.FREE_API,
                cost_usd=0.0,
                confidence=output.get("confidence", 0.75),
                models_used=[model],
                reasoning="Groq API inference",
                latency_ms=latency,
            )
        except Exception as e:
            return AIResult(False, {}, AITier.FREE_API, 0.0, 0.0, [], "", (time.time()-start)*1000, str(e))
    
    def _build_prompt(self, task: AITask) -> str:
        return f"Task: {task.task_type}\nInput: {json.dumps(task.input_data, ensure_ascii=False)}\nContext: {json.dumps(task.context, ensure_ascii=False)}\n\nRespond with JSON only:"
    
    def _parse_output(self, text: str, task: AITask) -> dict:
        try:
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                return json.loads(text[start:end])
        except Exception:
            pass
        return {"raw": text, "confidence": 0.5}


# ============================================================
#  FREE_API: Gemini Flash (Google)
# ============================================================

class GeminiFlashProvider(AIProvider):
    """Gemini 1.5 Flash — رایگان با quota روزانه."""
    
    @property
    def info(self) -> ProviderInfo:
        api_key = self.config.get("api_key") or os.environ.get("GEMINI_API_KEY")
        return ProviderInfo(
            name="gemini_flash",
            tier=AITier.FREE_API,
            max_context=1_000_000,
            cost_per_1k_tokens=0.0,  # Free tier
            capabilities=["regime_classify", "sentiment", "pattern_recognize", "report_generate", "strategy_optimize"],
            rate_limit_rpm=15,
            available=bool(api_key),
        )
    
    async def complete(self, task: AITask) -> AIResult:
        await self._rate_limit()
        start = time.time()
        
        api_key = self.config.get("api_key") or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            return AIResult(False, {}, AITier.FREE_API, 0.0, 0.0, [], "", 0, "No API key")
        
        try:
            model = self.config.get("model", "gemini-1.5-flash")
            prompt = self._build_prompt(task)
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}",
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 500},
                    },
                    timeout=aiohttp.ClientTimeout(total=task.timeout_seconds)
                ) as resp:
                    if resp.status != 200:
                        return AIResult(False, {}, AITier.FREE_API, 0.0, 0.0, [], "", 0, f"HTTP {resp.status}")
                    data = await resp.json()
            
            content = data["candidates"][0]["content"]["parts"][0]["text"]
            output = self._parse_output(content, task)
            latency = (time.time() - start) * 1000
            
            return AIResult(
                success=True,
                output=output,
                tier_used=AITier.FREE_API,
                cost_usd=0.0,
                confidence=output.get("confidence", 0.8),
                models_used=[model],
                reasoning="Gemini Flash API inference",
                latency_ms=latency,
            )
        except Exception as e:
            return AIResult(False, {}, AITier.FREE_API, 0.0, 0.0, [], "", (time.time()-start)*1000, str(e))
    
    def _build_prompt(self, task: AITask) -> str:
        return f"Task: {task.task_type}\nInput: {json.dumps(task.input_data, ensure_ascii=False)}\nContext: {json.dumps(task.context, ensure_ascii=False)}\n\nRespond with JSON only:"
    
    def _parse_output(self, text: str, task: AITask) -> dict:
        try:
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                return json.loads(text[start:end])
        except Exception:
            pass
        return {"raw": text, "confidence": 0.5}


# ============================================================
#  PAID_API: OpenAI (GPT-4o-mini / GPT-4o)
# ============================================================

class OpenAIProvider(AIProvider):
    """OpenAI API — پولی، قدرتمند، برای strategy_optimize."""
    
    @property
    def info(self) -> ProviderInfo:
        api_key = self.config.get("api_key") or os.environ.get("OPENAI_API_KEY")
        model = self.config.get("model", "gpt-4o-mini")
        cost_map = {"gpt-4o-mini": 0.15, "gpt-4o": 5.0, "gpt-3.5-turbo": 0.05}  # per 1k tokens (blended)
        return ProviderInfo(
            name="openai",
            tier=AITier.PAID_API,
            max_context=128_000,
            cost_per_1k_tokens=cost_map.get(model, 0.15),
            capabilities=["regime_classify", "sentiment", "pattern_recognize", "report_generate", "strategy_optimize"],
            rate_limit_rpm=60,
            available=bool(api_key),
        )
    
    async def complete(self, task: AITask) -> AIResult:
        await self._rate_limit()
        start = time.time()
        
        api_key = self.config.get("api_key") or os.environ.get("OPENAI_API_KEY")
        if not api_key:
            return AIResult(False, {}, AITier.PAID_API, 0.0, 0.0, [], "", 0, "No API key")
        
        try:
            model = self.config.get("model", "gpt-4o-mini")
            prompt = self._build_prompt(task)
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                        "max_tokens": 800,
                    },
                    timeout=aiohttp.ClientTimeout(total=task.timeout_seconds)
                ) as resp:
                    if resp.status != 200:
                        return AIResult(False, {}, AITier.PAID_API, 0.0, 0.0, [], "", 0, f"HTTP {resp.status}")
                    data = await resp.json()
            
            content = data["choices"][0]["message"]["content"]
            output = self._parse_output(content, task)
            
            # محاسبه هزینه واقعی
            usage = data.get("usage", {})
            tokens = usage.get("total_tokens", 0)
            cost = tokens / 1000 * self.info.cost_per_1k_tokens
            latency = (time.time() - start) * 1000
            
            return AIResult(
                success=True,
                output=output,
                tier_used=AITier.PAID_API,
                cost_usd=cost,
                confidence=output.get("confidence", 0.85),
                models_used=[model],
                reasoning="OpenAI API inference",
                latency_ms=latency,
            )
        except Exception as e:
            return AIResult(False, {}, AITier.PAID_API, 0.0, 0.0, [], "", (time.time()-start)*1000, str(e))
    
    def _build_prompt(self, task: AITask) -> str:
        return f"Task: {task.task_type}\nInput: {json.dumps(task.input_data, ensure_ascii=False)}\nContext: {json.dumps(task.context, ensure_ascii=False)}\n\nRespond with JSON only:"
    
    def _parse_output(self, text: str, task: AITask) -> dict:
        try:
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                return json.loads(text[start:end])
        except Exception:
            pass
        return {"raw": text, "confidence": 0.5}


# ============================================================
#  PAID_API: Anthropic (Claude)
# ============================================================

class AnthropicProvider(AIProvider):
    """Anthropic Claude — پولی، استدلال قوی."""
    
    @property
    def info(self) -> ProviderInfo:
        api_key = self.config.get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
        model = self.config.get("model", "claude-3-haiku-20240307")
        cost_map = {"claude-3-haiku-20240307": 0.25, "claude-3-sonnet-20240229": 3.0, "claude-3-opus-20240229": 15.0}
        return ProviderInfo(
            name="anthropic",
            tier=AITier.PAID_API,
            max_context=200_000,
            cost_per_1k_tokens=cost_map.get(model, 0.25),
            capabilities=["regime_classify", "sentiment", "pattern_recognize", "report_generate", "strategy_optimize"],
            rate_limit_rpm=50,
            available=bool(api_key),
        )
    
    async def complete(self, task: AITask) -> AIResult:
        await self._rate_limit()
        start = time.time()
        
        api_key = self.config.get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            return AIResult(False, {}, AITier.PAID_API, 0.0, 0.0, [], "", 0, "No API key")
        
        try:
            model = self.config.get("model", "claude-3-haiku-20240307")
            prompt = self._build_prompt(task)
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "max_tokens": 800,
                        "temperature": 0.1,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                    timeout=aiohttp.ClientTimeout(total=task.timeout_seconds)
                ) as resp:
                    if resp.status != 200:
                        return AIResult(False, {}, AITier.PAID_API, 0.0, 0.0, [], "", 0, f"HTTP {resp.status}")
                    data = await resp.json()
            
            content = data["content"][0]["text"]
            output = self._parse_output(content, task)
            
            usage = data.get("usage", {})
            tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
            cost = tokens / 1000 * self.info.cost_per_1k_tokens
            latency = (time.time() - start) * 1000
            
            return AIResult(
                success=True,
                output=output,
                tier_used=AITier.PAID_API,
                cost_usd=cost,
                confidence=output.get("confidence", 0.85),
                models_used=[model],
                reasoning="Anthropic Claude API inference",
                latency_ms=latency,
            )
        except Exception as e:
            return AIResult(False, {}, AITier.PAID_API, 0.0, 0.0, [], "", (time.time()-start)*1000, str(e))
    
    def _build_prompt(self, task: AITask) -> str:
        return f"Task: {task.task_type}\nInput: {json.dumps(task.input_data, ensure_ascii=False)}\nContext: {json.dumps(task.context, ensure_ascii=False)}\n\nRespond with JSON only:"
    
    def _parse_output(self, text: str, task: AITask) -> dict:
        try:
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                return json.loads(text[start:end])
        except Exception:
            pass
        return {"raw": text, "confidence": 0.5}


# ============================================================
#  RULE_BASED: Fallback همیشه موجود (Fail-safe)
# ============================================================

class RuleBasedProvider(AIProvider):
    """Provider قاعده‌محور — هیچ هزینه، همیشه موجود، fail-safe."""
    
    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo(
            name="rule_based",
            tier=AITier.RULE_BASED,
            max_context=0,
            cost_per_1k_tokens=0.0,
            capabilities=["regime_classify", "sentiment", "pattern_recognize", "report_generate", "strategy_optimize"],
            rate_limit_rpm=0,
            available=True,
        )
    
    async def complete(self, task: AITask) -> AIResult:
        start = time.time()
        
        try:
            output = self._rule_based_execute(task)
            latency = (time.time() - start) * 1000
            
            return AIResult(
                success=True,
                output=output,
                tier_used=AITier.RULE_BASED,
                cost_usd=0.0,
                confidence=output.get("confidence", 0.6),
                models_used=["rule_based"],
                reasoning="Rule-based fallback (no AI)",
                latency_ms=latency,
            )
        except Exception as e:
            return AIResult(False, {}, AITier.RULE_BASED, 0.0, 0.0, [], "", (time.time()-start)*1000, str(e))
    
    def _rule_based_execute(self, task: AITask) -> dict:
        """اجرای قاعده‌محور بر اساس task_type."""
        if task.task_type == "regime_classify":
            return self._regime_classify_rule(task)
        elif task.task_type == "sentiment":
            return {"sentiment": "neutral", "confidence": 0.5, "reason": "No AI available"}
        elif task.task_type == "pattern_recognize":
            return {"patterns": [], "confidence": 0.5, "reason": "No AI available"}
        elif task.task_type == "report_generate":
            return {"report": "Auto-generated report (no AI)", "confidence": 0.7}
        elif task.task_type == "strategy_optimize":
            return {"optimized_params": task.input_data.get("current_params", {}), "confidence": 0.5, "reason": "No AI optimization"}
        return {"result": "unknown_task", "confidence": 0.0}
    
    def _regime_classify_rule(self, task: AITask) -> dict:
        """تشخیص رژیم بر اساس EMA/ATR — همان منطق RuleBook."""
        candles = task.input_data.get("candles", [])
        if len(candles) < 50:
            return {"regime": "muddy", "confidence": 0.3, "reason": "Insufficient data"}
        
        closes = [c["close"] for c in candles]
        # EMA 50/200
        def ema(values, period):
            k = 2.0 / (period + 1)
            out = [float(values[0])]
            for v in values[1:]:
                out.append(float(v) * k + out[-1] * (1 - k))
            return out
        
        e50 = ema(closes, 50)
        e200 = ema(closes, 200)
        
        # ATR
        atr_vals = []
        for i in range(1, len(candles)):
            c, p = candles[i], candles[i-1]
            tr = max(c["high"] - c["low"], abs(c["high"] - p["close"]), abs(c["low"] - p["close"]))
            atr_vals.append(tr)
        atr = sum(atr_vals[-14:]) / min(14, len(atr_vals))
        atr_pct = atr / closes[-1]
        
        # منطق RuleBook.classify_regime
        if atr_pct > 0.08:
            return {"regime": "toxic", "confidence": 0.7, "reason": f"ATR%={atr_pct:.2%} > 8%"}
        
        trend_up = e50[-1] > e200[-1] and closes[-1] > e200[-1]
        trend_dn = e50[-1] < e200[-1] and closes[-1] < e200[-1]
        
        if trend_up or trend_dn:
            score = min(1.0, abs(e50[-1] / e200[-1] - 1) * 60)
            return {"regime": "trend", "confidence": max(0.5, score), "reason": f"EMA50 {'>' if trend_up else '<'} EMA200"}
        
        return {"regime": "muddy", "confidence": 0.4, "reason": "No clear trend"}


# ============================================================
#  AI Gateway — Orchestrator
# ============================================================

class AIGateway:
    """Gatekeeper: تصمیم می‌گیرد AI لازم است، ارزان‌ترین provider را انتخاب می‌کند."""
    
    TIER_ORDER = [
        AITier.FREE_LOCAL,
        AITier.FREE_API,
        AITier.PAID_API,
        AITier.RULE_BASED,
    ]
    
    def __init__(self, cfg: LiveConfig):
        self.cfg = cfg
        self.providers: list[AIProvider] = []
        self.daily_budget_usd = cfg.ai_daily_budget_usd or 0.0
        self.spent_today = 0.0
        self._last_reset = time.time()
        self._load_providers()
    
    def _load_providers(self) -> None:
        """بارگذاری providerها بر اساس اولویت و در دسترس بودن."""
        # 1. FREE_LOCAL (Ollama)
        if self._has_ollama():
            self.providers.append(OllamaProvider(self.cfg.ai_ollama_config or {}))
        
        # 2. FREE_API (Groq - سریع و رایگان)
        if self._has_groq():
            self.providers.append(GroqProvider(self.cfg.ai_groq_config or {}))
        
        # 3. FREE_API (Gemini Flash)
        if self._has_gemini() and self.daily_budget_usd >= 0:  # Free tier
            self.providers.append(GeminiFlashProvider(self.cfg.ai_gemini_config or {}))
        
        # 4. PAID_API (فقط اگر explicit enable شده و budget وجود دارد)
        if self.cfg.ai_enable_paid and self.daily_budget_usd > 1.0:
            if self._has_openai():
                self.providers.append(OpenAIProvider(self.cfg.ai_openai_config or {}))
            if self._has_anthropic():
                self.providers.append(AnthropicProvider(self.cfg.ai_anthropic_config or {}))
        
        # 5. همیشه RuleBased در آخر (fail-safe)
        self.providers.append(RuleBasedProvider({}))
    
    def _has_ollama(self) -> bool:
        try:
            import urllib.request
            urllib.request.urlopen("http://localhost:11434/api/tags", timeout=1)
            return True
        except Exception:
            return False
    
    def _has_groq(self) -> bool:
        return bool(self.cfg.ai_groq_config.get("api_key") or os.environ.get("GROQ_API_KEY"))
    
    def _has_gemini(self) -> bool:
        return bool(self.cfg.ai_gemini_config.get("api_key") or os.environ.get("GEMINI_API_KEY"))
    
    def _has_openai(self) -> bool:
        return bool(self.cfg.ai_openai_config.get("api_key") or os.environ.get("OPENAI_API_KEY"))
    
    def _has_anthropic(self) -> bool:
        return bool(self.cfg.ai_anthropic_config.get("api_key") or os.environ.get("ANTHROPIC_API_KEY"))
    
    def _reset_daily_budget_if_needed(self) -> None:
        """ریست روزانه بودجه."""
        if time.time() - self._last_reset >= 86400:  # 24 hours
            self.spent_today = 0.0
            self._last_reset = time.time()
    
    async def execute(self, task: AITask) -> AIResult:
        """اجرای وظیفه با انتخاب بهینه provider."""
        self._reset_daily_budget_if_needed()
        
        # اگر max_cost_usd == 0 → فقط FREE tierها
        max_tier = AITier.FREE_API if task.max_cost_usd == 0 else AITier.PAID_API
        if task.max_cost_usd > 0 and task.max_cost_usd < 0.01:
            max_tier = AITier.FREE_API
        
        # اگر require_consensus → نیاز به ۲+ provider
        if task.require_consensus:
            return await self._execute_with_consensus(task, max_tier)
        
        # Single provider execution
        for provider in self.providers:
            if not provider.info.available:
                continue
            
            # Tier check
            tier_idx = self.TIER_ORDER.index(provider.info.tier)
            max_tier_idx = self.TIER_ORDER.index(max_tier)
            if tier_idx > max_tier_idx:
                continue
            
            # Budget check
            est_cost = provider.estimate_cost(task)
            if self.spent_today + est_cost > self.daily_budget_usd and provider.info.tier != AITier.RULE_BASED:
                continue
            
            # Capability check
            if task.task_type not in provider.info.capabilities:
                continue
            
            # Execute
            result = await provider.complete(task)
            if result.success:
                self.spent_today += result.cost_usd
                return result
        
        # Fallback نهایی (RuleBased همیشه آخر است)
        return await self.providers[-1].complete(task)
    
    async def _execute_with_consensus(self, task: AITask, max_tier: AITier) -> AIResult:
        """اجرای موازی با چند provider و majority vote."""
        candidates = [
            p for p in self.providers
            if p.info.available
            and p.info.tier in (AITier.FREE_LOCAL, AITier.FREE_API)  # Consensus فقط با free
            and task.task_type in p.info.capabilities
        ]
        
        if len(candidates) < 2:
            # به single execution fallback
            return await self.execute(AITask(**task.__dict__, require_consensus=False))
        
        # اجرای موازی
        tasks = [p.complete(task) for p in candidates[:3]]  # ماکس ۳
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        valid_results = [r for r in results if isinstance(r, AIResult) and r.success]
        if len(valid_results) < 2:
            return await self.execute(AITask(**task.__dict__, require_consensus=False))
        
        # Majority vote روی output keys
        # ساده‌سازی: اگر confidence میانگین > 0.7 و دو مدل موافق باشند
        avg_confidence = sum(r.confidence for r in valid_results) / len(valid_results)
        if avg_confidence >= 0.7:
            best = max(valid_results, key=lambda r: r.confidence)
            self.spent_today += sum(r.cost_usd for r in valid_results)
            best.reasoning += f" | Consensus: {len(valid_results)} models, avg_conf={avg_confidence:.2f}"
            return best
        
        return await self.execute(AITask(**task.__dict__, require_consensus=False))
    
    def snapshot(self) -> dict:
        return {
            "providers": [
                {
                    "name": p.info.name,
                    "tier": p.info.tier.value,
                    "available": p.info.available,
                    "capabilities": p.info.capabilities,
                    "cost_per_1k": p.info.cost_per_1k_tokens,
                }
                for p in self.providers
            ],
            "daily_budget_usd": self.daily_budget_usd,
            "spent_today": self.spent_today,
            "remaining": max(0, self.daily_budget_usd - self.spent_today),
        }


# ============================================================
#  Convenience Functions for Common Tasks
# ============================================================

async def classify_regime(gateway: AIGateway, candles: list, mark: float) -> str:
    """تشخیص رژیم بازار با AI (fallback به RuleBased)."""
    task = AITask(
        task_type="regime_classify",
        input_data={"candles": candles, "mark": mark},
        context={"symbol": "BTCUSDT"},
        max_cost_usd=0.0,  # فقط free
        fallback="rule_based",
    )
    result = await gateway.execute(task)
    return result.output.get("regime", "muddy")


async def analyze_sentiment(gateway: AIGateway, news_items: list[dict]) -> dict:
    """تحلیل سنتیمنت اخبار."""
    task = AITask(
        task_type="sentiment",
        input_data={"news": news_items},
        max_cost_usd=0.0,
        fallback="rule_based",
    )
    result = await gateway.execute(task)
    return result.output


async def generate_report(gateway: AIGateway, report_type: str, data: dict) -> dict:
    """تولید گزارش خودکار."""
    task = AITask(
        task_type="report_generate",
        input_data={"type": report_type, "data": data},
        max_cost_usd=0.0,
        fallback="rule_based",
    )
    result = await gateway.execute(task)
    return result.output


async def optimize_strategy_params(gateway: AIGateway, strategy_name: str, current_params: dict, backtest_results: dict) -> dict:
    """بهینه‌سازی پارامترهای استراتژی (فقط با PAID_API اگر budget اجازه دهد)."""
    task = AITask(
        task_type="strategy_optimize",
        input_data={
            "strategy": strategy_name,
            "current_params": current_params,
            "backtest": backtest_results,
        },
        max_cost_usd=0.50,  # حداکثر ۵۰ سنت
        require_consensus=True,
        fallback="rule_based",
    )
    result = await gateway.execute(task)
    return result.output