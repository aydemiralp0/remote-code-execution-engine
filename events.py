"""
Gönderim durumu bildirimleri (Redis pub/sub).

Worker her durum değişikliğinde yayın yapar, API'deki WebSocket bu yayını
dinler. Mesaj sadece "değişti" sinyalidir; sonucun kendisi her zaman
veritabanından okunur. Pub/sub teslimatı garanti etmediği için dinleyen taraf
ayrıca seyrek bir yedek kontrol yapar (bkz. main.py WS_FALLBACK_INTERVAL_SEC).
"""
import asyncio
import logging
from contextlib import asynccontextmanager

import redis
import redis.asyncio as aioredis

from config import settings

logger = logging.getLogger(__name__)

_publisher = None


def channel_for(task_id: str) -> str:
    return f"submission:{task_id}"


def publish_change(task_id: str) -> None:
    """Durumun değiştiğini duyurur. DB commit'inden SONRA çağrılmalı."""
    global _publisher
    try:
        if _publisher is None:
            _publisher = redis.Redis.from_url(settings.redis_url)
        _publisher.publish(channel_for(task_id), "changed")
    except redis.RedisError:
        # Sonuç DB'de; dinleyenler yedek kontrolde görür. Görevi bozmaya değmez.
        logger.warning("Durum bildirimi yayınlanamadı (task_id=%s)", task_id, exc_info=True)


@asynccontextmanager
async def listen(task_id: str):
    """
    Kanala abone olur ve `wait(timeout)` fonksiyonunu verir. `wait`, bir bildirim
    gelince ya da süre dolunca döner. Redis'e ulaşılamazsa hata fırlatmaz, sadece
    süreyi bekler; böylece çağıran taraf seyrek polling ile çalışmaya devam eder.
    """
    client = aioredis.Redis.from_url(settings.redis_url)
    pubsub = client.pubsub()
    connected = False
    try:
        try:
            await pubsub.subscribe(channel_for(task_id))
            # Abonelik onayını bekle: onaydan önce DB okunursa, ikisinin arasında
            # yayınlanan bir bildirim kaçabilir.
            await pubsub.get_message(timeout=5)
            connected = True
        except (redis.RedisError, OSError):
            logger.warning("Redis aboneliği kurulamadı, yedek kontrole geçiliyor", exc_info=True)

        async def wait(timeout: float) -> None:
            nonlocal connected
            if connected:
                try:
                    await pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout)
                    return
                except (redis.RedisError, OSError):
                    connected = False
                    logger.warning("Redis aboneliği koptu, yedek kontrole geçiliyor", exc_info=True)
            await asyncio.sleep(timeout)

        yield wait
    finally:
        await pubsub.aclose()
        await client.aclose()
