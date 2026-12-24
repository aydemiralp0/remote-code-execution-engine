import datetime
import enum

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, Text
from sqlalchemy import Enum as SAEnum

from database import Base


class SubmissionStatus(str, enum.Enum):
    """
    Tüm olası durumlar tek yerden yönetilir. Böylece worker.py ve main.py
    arasında string'lerin (bazen Türkçe, bazen İngilizce) tutarsız yazılması
    engellenir; DB seviyesinde de geçersiz bir durum yazılamaz.
    """
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    SUCCESS = "SUCCESS"
    COMPILE_OR_RUNTIME_ERROR = "COMPILE_OR_RUNTIME_ERROR"
    TIMEOUT = "TIMEOUT"
    UNSUPPORTED_LANGUAGE = "UNSUPPORTED_LANGUAGE"
    SYSTEM_ERROR = "SYSTEM_ERROR"


# Kullanıcıya gösterilecek Türkçe metinler API katmanında (main.py) bu
# sözlük üzerinden üretilir; DB'de her zaman İngilizce/sabit enum değeri tutulur.
STATUS_DISPLAY_TR = {
    SubmissionStatus.PENDING: "Bekliyor",
    SubmissionStatus.PROCESSING: "İşleniyor",
    SubmissionStatus.SUCCESS: "Başarılı",
    SubmissionStatus.COMPILE_OR_RUNTIME_ERROR: "Derleme veya Çalışma Hatası",
    SubmissionStatus.TIMEOUT: "Zaman Aşımı (Timeout)",
    SubmissionStatus.UNSUPPORTED_LANGUAGE: "Desteklenmeyen Dil",
    SubmissionStatus.SYSTEM_ERROR: "Sistem Hatası",
}


class CodeSubmission(Base):
    __tablename__ = "submissions"

    id = Column(String, primary_key=True, index=True)
    language = Column(String)
    code = Column(Text)

    status = Column(
        SAEnum(SubmissionStatus, name="submission_status"),
        default=SubmissionStatus.PENDING,
        nullable=False,
    )

    output = Column(Text, nullable=True)

    # Gönderimi oluşturan anahtar; okuma uç noktaları sahipliği buradan
    # kontrol eder. NULL: sahiplik eklenmeden önceki (sahibi bilinmeyen) kayıt.
    api_key_id = Column(
        String,
        ForeignKey("api_keys.id", name="fk_submissions_api_key_id"),
        nullable=True,
        index=True,
    )

    # NOT: Kolon timezone-naive (migration'daki tanımla tutarlı olması için,
    # bkz. alembic/versions/0001_...); değeri üretirken timezone-aware bir
    # datetime alıp tzinfo'yu at, böylece hem `datetime.utcnow()`'un
    # deprecated uyarısından kaçınıyoruz hem şema ile tutarlı kalıyoruz.
    created_at = Column(
        DateTime,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
        nullable=False,
    )


class ApiKey(Base):
    """
    API anahtarları. Düz anahtar ASLA saklanmaz, yalnızca SHA-256 özeti
    (key_hash) tutulur; bir kullanıcının (owner) birden fazla anahtarı
    olabilir ve her biri tek tek iptal edilebilir (revoked).
    """
    __tablename__ = "api_keys"

    id = Column(String, primary_key=True)
    key_hash = Column(String(64), unique=True, nullable=False, index=True)
    owner = Column(String, nullable=False, index=True)
    name = Column(String, nullable=True)  # örn. "laptop", "ci"
    revoked = Column(Boolean, nullable=False, default=False)
    created_at = Column(
        DateTime,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
        nullable=False,
    )


# NOT: Tablo/tip oluşturma artık burada değil, Alembic migration'ları
# üzerinden yönetiliyor (bkz. alembic/versions/). Şema değiştirdiğinde
# (yeni kolon, index vb.) `alembic revision --autogenerate -m "..."` ile
# yeni bir migration üret, `alembic upgrade head` ile uygula. Bu sayede
# api ve worker container'larının aynı anda şemayı oluşturmaya çalışması
# gibi race condition'lar da ortadan kalkıyor — migration sadece tek bir
# yerden (docker-compose.yml'deki migrate servisi) çalıştırılıyor.
