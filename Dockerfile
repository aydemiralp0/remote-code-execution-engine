FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Non-root kullanıcı oluştur. Varsayılan olarak tüm servisler bu kullanıcıyla
# çalışır; worker servisi docker.sock erişimi gerektirdiği için
# docker-compose.yml içinde "user: root" ile override ediliyor (bkz. oradaki
# açıklama). api servisi Docker'a hiç dokunmadığı için non-root kalabilir.
RUN useradd --create-home --shell /bin/bash appuser
USER appuser

# Not: gerçek CMD docker-compose.yml içinde servis bazlı override ediliyor
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
