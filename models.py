import enum

from sqlalchemy import Column, String, Text, Enum as SAEnum
from sqlalchemy.exc import ProgrammingError, IntegrityError
from database import Base, engine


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


# NOT: create_all() import anında değil, uygulama başlatılırken (main.py'de
# bir startup adımında) ya da Alembic migration ile çağrılmalı. Şimdilik
# geriye dönük uyumluluk için burada bırakıyoruz ama production'da Alembic'e
# geçmen önerilir.
#
# api ve worker container'ları aynı anda başladığı için ikisi de bu satırı
# neredeyse eşzamanlı çalıştırıyor: her ikisi de "submission_status" enum
# tipi/tablo yok mu diye bakıyor, ikisi de "yok" görüp oluşturmaya çalışıyor
# (TOCTOU race condition). Biri kazanır, diğeri "already exists" hatası alır.
# Bu durum zararsız olduğu için (tip zaten oluşturulmuş demektir) burada
# yutuyoruz. Kalıcı/doğru çözüm: create_all'ı Alembic migration'a taşımak ve
# sadece tek bir yerden (örn. bir init container) çalıştırmak.
try:
    Base.metadata.create_all(bind=engine)
except (ProgrammingError, IntegrityError) as e:
    if "already exists" not in str(e):
        raise