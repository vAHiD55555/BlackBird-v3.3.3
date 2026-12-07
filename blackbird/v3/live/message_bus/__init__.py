"""Message Bus — Redis Streams wrapper with schema validation.

قرارداد: تمام هسته‌ها فقط از طریق این لایه ارتباط برقرار می‌کنند.
هیچ shared memory، هیچ فراخوانی مستقیم، فقط پیام‌های اتمیک با schema validation.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Optional
from urllib.parse import urlparse

import redis.asyncio as redis
from jsonschema import Draft7Validator, ValidationError

from blackbird.v3.constitutional import (
    Topics, SchemaVersions, CoreName, EventType, Severity, ConfigChangeStatus
)
from blackbird.live.config import LiveConfig


# ============================================================
#  Schema Registry
# ============================================================

_SCHEMA_CACHE: dict[str, Draft7Validator] = {}
_SCHEMA_PATHS = {
    "core.alpha.proposal": "core.alpha.proposal.v1.json",
    "core.beta.verdict": "core.beta.verdict.v1.json",
    "core.gamma.veto": "core.gamma.veto.v1.json",
    "core.alpha.order": "core.alpha.order.v1.json",
    "core.alpha.fill": "core.alpha.fill.v1.json",
    "system.events": "system.events.v1.json",
    "config.changes": "config.changes.v1.json",
}


def _load_validator(schema_name: str) -> Draft7Validator:
    """بارگذاری و کش کردن validator."""
    if schema_name in _SCHEMA_CACHE:
        return _SCHEMA_CACHE[schema_name]
    
    schema_file = _SCHEMA_PATHS.get(schema_name)
    if not schema_file:
        raise ValueError(f"Unknown schema: {schema_name}")
    
    # مسیر از ریشه پروژه
    base = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    path = os.path.join(base, "schemas", schema_file)
    
    with open(path, "r", encoding="utf-8") as f:
        schema = json.load(f)
    
    validator = Draft7Validator(schema)
    _SCHEMA_CACHE[schema_name] = validator
    return validator


def validate_message(schema_name: str, data: dict) -> tuple[bool, list[str]]:
    """اعتبارسنجی پیام در برابر schema. خروجی: (valid, errors)."""
    validator = _load_validator(schema_name)
    errors = [f"{e.json_path}: {e.message}" for e in validator.iter_errors(data)]
    return len(errors) == 0, errors


# ============================================================
#  Message Envelope
# ============================================================

@dataclass
class Envelope:
    """ظرف پیام استاندارد برای تمام تاپیک‌ها."""
    topic: str
    schema: str
    payload: dict
    message_id: str = field(default_factory=lambda: f"msg-{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}")
    timestamp: float = field(default_factory=time.time)
    source: CoreName = CoreName.SUPERVISOR
    correlation_id: str = ""
    
    def to_stream_entry(self) -> tuple[str, dict]:
        """تبدیل به فرمت Redis Stream entry."""
        return self.message_id, {
            "topic": self.topic,
            "schema": self.schema,
            "payload": json.dumps(self.payload, ensure_ascii=False),
            "message_id": self.message_id,
            "timestamp": str(self.timestamp),
            "source": self.source.value,
            "correlation_id": self.correlation_id,
        }
    
    @classmethod
    def from_stream_entry(cls, msg_id: str, data: dict) -> "Envelope":
        return cls(
            topic=data["topic"],
            schema=data["schema"],
            payload=json.loads(data["payload"]),
            message_id=msg_id,
            timestamp=float(data["timestamp"]),
            source=CoreName(data["source"]),
            correlation_id=data.get("correlation_id", ""),
        )


# ============================================================
#  Message Bus Interface
# ============================================================

class MessageBus:
    """Redis Streams wrapper با producer/consumer group support."""
    
    def __init__(self, cfg: LiveConfig):
        self.cfg = cfg
        self._client: Optional[redis.Redis] = None
        self._connected = False
    
    async def connect(self) -> None:
        if self._connected:
            return
        url = self.cfg.redis_url or "redis://localhost:6379/0"
        self._client = redis.from_url(url, decode_responses=True)
        await self._client.ping()
        self._connected = True
        
        # اطمینان از وجود تاپیک‌ها (Redis Streams lazy create)
        # consumer groups ایجاد می‌شوند عند اولین subscribe
    
    async def disconnect(self) -> None:
        if self._client:
            await self._client.close()
            self._client = None
        self._connected = False
    
    @asynccontextmanager
    async def connection(self):
        await self.connect()
        try:
            yield self
        finally:
            await self.disconnect()
    
    # ---- Producer ----
    async def publish(self, envelope: Envelope) -> str:
        """انتشار پیام به تاپیک با اعتبارسنجی schema."""
        if not self._connected:
            await self.connect()
        
        # Validate
        valid, errors = validate_message(envelope.schema, envelope.payload)
        if not valid:
            raise ValueError(f"Schema validation failed for {envelope.schema}: {errors}")
        
        msg_id, entry = envelope.to_stream_entry()
        await self._client.xadd(envelope.topic, entry)
        return msg_id
    
    async def publish_batch(self, envelopes: list[Envelope]) -> list[str]:
        """انتشار دسته‌ای (pipeline)."""
        if not self._connected:
            await self.connect()
        
        pipe = self._client.pipeline()
        ids = []
        for env in envelopes:
            valid, errors = validate_message(env.schema, env.payload)
            if not valid:
                raise ValueError(f"Schema validation failed for {env.schema}: {errors}")
            msg_id, entry = env.to_stream_entry()
            pipe.xadd(env.topic, entry)
            ids.append(msg_id)
        await pipe.execute()
        return ids
    
    # ---- Consumer ----
    async def consume(
        self,
        topic: str,
        consumer_group: str,
        consumer_name: str,
        handler: Callable[[Envelope], Any],
        block_ms: int = 5000,
        count: int = 10,
    ) -> None:
        """مصرف پیام‌ها از consumer group."""
        if not self._connected:
            await self.connect()
        
        # ایجاد consumer group اگر وجود نداشته باشد
        try:
            await self._client.xgroup_create(topic, consumer_group, id="0", mkstream=True)
        except redis.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise
        
        while True:
            try:
                messages = await self._client.xreadgroup(
                    consumer_group, consumer_name,
                    {topic: ">"}, count=count, block=block_ms
                )
                
                for stream, entries in messages:
                    for msg_id, data in entries:
                        try:
                            envelope = Envelope.from_stream_entry(msg_id, data)
                            await handler(envelope)
                            await self._client.xack(topic, consumer_group, msg_id)
                        except Exception as e:
                            # Log error but don't ack — retry later
                            print(f"[MessageBus] Handler error for {msg_id}: {e}")
                            # Optionally: move to DLQ after max retries
            
            except redis.ConnectionError:
                await self.connect()  # Reconnect
            except Exception as e:
                print(f"[MessageBus] Consumer error: {e}")
                await asyncio.sleep(1)
    
    # ---- Utility ----
    async def get_latest(self, topic: str, count: int = 1) -> list[Envelope]:
        """دریافت جدیدترین پیام‌ها (بدون consumer group)."""
        if not self._connected:
            await self.connect()
        entries = await self._client.xrevrange(topic, count=count)
        return [Envelope.from_stream_entry(msg_id, data) for msg_id, data in entries]
    
    async def get_pending_count(self, topic: str, consumer_group: str) -> int:
        """تعداد پیام‌های pending در consumer group."""
        if not self._connected:
            await self.connect()
        info = await self._client.xpending_range(topic, consumer_group, min="-", max="+", count=1)
        return len(info)


# ============================================================
#  High-level Producers (Type-safe)
# ============================================================

class AlphaProducer:
    """Producerهای مخصوص Core Alpha."""
    
    def __init__(self, bus: MessageBus):
        self.bus = bus
    
    async def publish_proposal(self, pid: str, proposal: dict, equity: float, mark: float, strategy_id: str | None = None) -> str:
        envelope = Envelope(
            topic=Topics.ALPHA_PROPOSALS,
            schema="core.alpha.proposal",
            payload={
                "pid": pid,
                "timestamp": time.time(),
                "proposal": proposal,
                "equity": equity,
                "mark": mark,
                "strategy_id": strategy_id,
            },
            source=CoreName.ALPHA,
            correlation_id=pid,
        )
        return await self.bus.publish(envelope)
    
    async def publish_order(self, pid: str, order: dict, risk_multiplier: float, overlay_multiplier: float, strategy_id: str | None = None) -> str:
        envelope = Envelope(
            topic=Topics.ALPHA_ORDERS,
            schema="core.alpha.order",
            payload={
                "pid": pid,
                "timestamp": time.time(),
                "order": order,
                "risk_multiplier": risk_multiplier,
                "overlay_multiplier": overlay_multiplier,
                "strategy_id": strategy_id,
            },
            source=CoreName.ALPHA,
            correlation_id=pid,
        )
        return await self.bus.publish(envelope)
    
    async def publish_fill(self, pid: str, fill: dict, pnl: float, r_multiple: float) -> str:
        envelope = Envelope(
            topic=Topics.ALPHA_FILLS,
            schema="core.alpha.fill",
            payload={
                "pid": pid,
                "timestamp": time.time(),
                "fill": fill,
                "pnl": pnl,
                "r_multiple": r_multiple,
            },
            source=CoreName.ALPHA,
            correlation_id=pid,
        )
        return await self.bus.publish(envelope)


class BetaProducer:
    """Producerهای مخصوص Core Beta."""
    
    def __init__(self, bus: MessageBus):
        self.bus = bus
    
    async def publish_verdict(self, pid: str, approved: bool, risk_multiplier: float, reason: str, council_votes: list[dict], jev_note: str) -> str:
        envelope = Envelope(
            topic=Topics.BETA_VERDICTS,
            schema="core.beta.verdict",
            payload={
                "pid": pid,
                "timestamp": time.time(),
                "approved": approved,
                "risk_multiplier": risk_multiplier,
                "reason": reason,
                "council_votes": council_votes,
                "jev_note": jev_note,
            },
            source=CoreName.BETA,
            correlation_id=pid,
        )
        return await self.bus.publish(envelope)


class GammaProducer:
    """Producerهای مخصوص Core Gamma."""
    
    def __init__(self, bus: MessageBus):
        self.bus = bus
    
    async def publish_veto(self, pid: str, allow: bool, reason: str, checks: dict, details: dict | None = None) -> str:
        envelope = Envelope(
            topic=Topics.GAMMA_VETOES,
            schema="core.gamma.veto",
            payload={
                "pid": pid,
                "timestamp": time.time(),
                "allow": allow,
                "reason": reason,
                "checks": checks,
                "details": details or {},
            },
            source=CoreName.GAMMA,
            correlation_id=pid,
        )
        return await self.bus.publish(envelope)


class SystemProducer:
    """Producer برای رویدادهای سیستمی."""
    
    def __init__(self, bus: MessageBus, source: CoreName):
        self.bus = bus
        self.source = source
    
    async def emit(self, event_type: EventType, payload: dict, severity: Severity = Severity.INFO) -> str:
        envelope = Envelope(
            topic=Topics.SYSTEM_EVENTS,
            schema="system.events",
            payload={
                "event_id": f"evt-{int(time.time()*1000)}-{uuid.uuid4().hex[:6]}",
                "timestamp": time.time(),
                "source": self.source.value,
                "event_type": event_type.value,
                "payload": payload,
                "severity": severity.value,
            },
            source=self.source,
        )
        return await self.bus.publish(envelope)


class ConfigGuardProducer:
    """Producer برای تغییرات تنظیمات."""
    
    def __init__(self, bus: MessageBus):
        self.bus = bus
    
    async def publish_change(self, change_id: str, key: str, old_value: str, new_value: str, requested_by: str, reason: str, status: ConfigChangeStatus, risk_level: str, requires_restart: bool, validation_errors: list[str] | None = None) -> str:
        envelope = Envelope(
            topic=Topics.CONFIG_CHANGES,
            schema="config.changes",
            payload={
                "change_id": change_id,
                "timestamp": time.time(),
                "key": key,
                "old_value": old_value,
                "new_value": new_value,
                "requested_by": requested_by,
                "reason": reason,
                "status": status.value,
                "risk_level": risk_level,
                "requires_restart": requires_restart,
                "applied_at": None,
                "validation_errors": validation_errors or [],
            },
            source=CoreName.SUPERVISOR,
            correlation_id=change_id,
        )
        return await self.bus.publish(envelope)
    
    async def update_status(self, change_id: str, status: ConfigChangeStatus, applied_at: float | None = None) -> str:
        envelope = Envelope(
            topic=Topics.CONFIG_CHANGES,
            schema="config.changes",
            payload={
                "change_id": change_id,
                "timestamp": time.time(),
                "key": "",
                "old_value": "",
                "new_value": "",
                "requested_by": "",
                "reason": "",
                "status": status.value,
                "risk_level": "",
                "requires_restart": False,
                "applied_at": applied_at,
                "validation_errors": [],
            },
            source=CoreName.SUPERVISOR,
            correlation_id=change_id,
        )
        return await self.bus.publish(envelope)


# ============================================================
#  Convenience Factory
# ============================================================

async def create_message_bus(cfg: LiveConfig) -> MessageBus:
    """ساخت و اتصال Message Bus."""
    bus = MessageBus(cfg)
    await bus.connect()
    return bus