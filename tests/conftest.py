import os

# Settings (config.py) postgres_user/postgres_password için varsayılan
# değer istemiyor — production'da bunun zorunlu olması doğru bir güvenlik
# tercihi, ama testlerin gerçek bir .env dosyasına ihtiyaç duymadan
# çalışabilmesi için burada zararsız sahte değerler set ediyoruz.
# NOT: Bu testler gerçek bir Postgres/Redis/Docker bağlantısı KURMUYOR —
# SQLAlchemy engine'i oluşturmak bağlantıyı hemen açmaz (lazy), ve test
# ettiğimiz endpoint'ler (bkz. test_main.py) DB'ye dokunmadan önce
# doğrulama yapıp erken dönüyor.
os.environ.setdefault("POSTGRES_USER", "test")
os.environ.setdefault("POSTGRES_PASSWORD", "test")
os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("POSTGRES_DB", "test_db")
os.environ.setdefault("REDIS_HOST", "localhost")
