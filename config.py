from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Tüm ortam değişkenleri buradan tek noktadan okunur.
    .env dosyasından otomatik yüklenir, kod içinde asla sabit
    (hardcoded) credential bulunmaz.
    """

    # --- PostgreSQL ---
    postgres_user: str
    postgres_password: str
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "sandbox_db"

    # --- Redis / Celery ---
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0

    # --- Sandbox limitleri (istersen .env'den override edilebilir) ---
    container_mem_limit: str = "128m"
    container_pids_limit: int = 64
    container_timeout_sec: int = 5
    max_output_chars: int = 10_000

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
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"


settings = Settings()
