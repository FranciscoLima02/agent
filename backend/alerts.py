"""
External alert delivery for live trading health events.
"""

import logging
import time
from typing import Any, Dict

import aiohttp

from config import settings

logger = logging.getLogger(__name__)


class AlertManager:
    def __init__(self) -> None:
        self.last_heartbeat_at = 0.0

    async def send(self, event: str, payload: Dict[str, Any], severity: str = "info") -> bool:
        if not settings.alert_webhook_url:
            logger.info("Alert skipped (%s): ALERT_WEBHOOK_URL is not configured", event)
            return False

        body = {
            "event": event,
            "severity": severity,
            "timestamp": time.time(),
            "paper_trading": settings.paper_trading,
            "payload": payload,
        }

        try:
            timeout = aiohttp.ClientTimeout(total=5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(settings.alert_webhook_url, json=body) as response:
                    if response.status >= 400:
                        text = await response.text()
                        logger.warning("Alert webhook failed: HTTP %s %s", response.status, text[:300])
                        return False
            return True
        except Exception as exc:
            logger.warning("Alert webhook error for %s: %s", event, exc)
            return False

    async def heartbeat(self, payload: Dict[str, Any]) -> bool:
        interval = max(settings.alert_heartbeat_minutes, 1) * 60
        now = time.time()
        if now - self.last_heartbeat_at < interval:
            return False
        self.last_heartbeat_at = now
        return await self.send("heartbeat", payload, severity="info")
