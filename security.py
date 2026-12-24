"""
API key doğrulama ve IP başına rate limiting.

- Anahtarlar veritabanında yalnızca SHA-256 özeti olarak tutulur.
- Rate limit: Redis üzerinde sabit pencereli (fixed window) sayaç.
"""
import hashlib
import secrets
import time

import redis
from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from config import settings
from database import SessionLocal
from models import ApiKey

KEY_PREFIX = "sk_"
RATE_LIMIT_WINDOW_SEC = 60


def generate_api_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    # Anahtarlar yüksek entropili rastgele değerler olduğu için hızlı bir
    # özet (SHA-256) yeterli; parola gibi yavaş bir KDF gerekmiyor.
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_redis_client = None


def get_redis():
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(settings.redis_url)
    return _redis_client


def client_ip(request: Request) -> str:
    # Nginx (bkz. frontend/nginx.conf) X-Real-IP'yi gerçek istemci adresiyle
    # EZER; bu yüzden Nginx arkasında güvenilirdir. API'ye doğrudan (8000)
    # erişilebiliyorsa bu başlık taklit edilebilir — production'da 8000
    # portu dışarıya açılmamalı.
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    return request.client.host if request.client else "unknown"


def rate_limit_submit(request: Request, r=Depends(get_redis)):
    """IP başına dakikada en fazla `rate_limit_submit_per_minute` istek."""
    limit = settings.rate_limit_submit_per_minute
    window = int(time.time() // RATE_LIMIT_WINDOW_SEC)
    key = f"rl:submit:{client_ip(request)}:{window}"

    count = r.incr(key)
    if count == 1:
        r.expire(key, RATE_LIMIT_WINDOW_SEC)

    if count > limit:
        retry_after = RATE_LIMIT_WINDOW_SEC - int(time.time() % RATE_LIMIT_WINDOW_SEC)
        raise HTTPException(
            status_code=429,
            detail="Çok fazla istek. Lütfen biraz sonra tekrar deneyin.",
            headers={"Retry-After": str(retry_after)},
        )


def find_active_api_key(db: Session, plain_key: str) -> ApiKey | None:
    """Anahtar kayıtlı ve iptal edilmemişse kaydını, aksi halde None döner."""
    record = db.query(ApiKey).filter(ApiKey.key_hash == hash_api_key(plain_key)).first()
    if record is None or record.revoked:
        return None
    return record


def require_api_key(
    x_api_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> ApiKey:
    if not x_api_key:
        raise HTTPException(status_code=401, detail="API anahtarı gerekli (X-API-Key başlığı).")

    record = find_active_api_key(db, x_api_key)
    if record is None:
        raise HTTPException(status_code=401, detail="Geçersiz veya iptal edilmiş API anahtarı.")
    return record
