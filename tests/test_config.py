"""Ayarların (config.py) doğru üretildiğini doğrular; dış servis gerektirmez."""
import pytest
from sqlalchemy.engine import make_url

from config import Settings


@pytest.mark.parametrize("password", ["basit", "a@b/c", "p#x:y", "p%40x", "50%"])
def test_database_url_preserves_special_characters_in_password(password):
    settings = Settings(
        _env_file=None, postgres_password=password, postgres_host="db", postgres_port=5432
    )
    assert settings.database_url.startswith("postgresql+psycopg2://")
    url = make_url(settings.database_url)
    assert url.password == password
    assert (url.host, url.port) == ("db", 5432)
