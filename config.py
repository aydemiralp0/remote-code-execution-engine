from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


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
    # Sandbox konteynerlerinin OCI runtime'ı. Boşsa Docker'ın varsayılanı (runc)
    # kullanılır; gVisor kurulu bir Linux host'ta "runsc" verilebilir.
    container_runtime: str = ""

    # --- Rate limiting (/submit, IP başına) ---
    rate_limit_submit_per_minute: int = 10

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # SQLAlchemy 2.1'den itibaren düz `postgresql://` varsayılan olarak psycopg (v3)
    # sürücüsünü arıyor; projede psycopg2 kullanıldığı için sürücüyü açıkça belirtiyoruz.
    @property
    def database_url(self) -> str:
        # URL.create, şifredeki `@`, `/`, `%` gibi özel karakterleri kodlar.
        return URL.create(
            "postgresql+psycopg2",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"


settings = Settings()
