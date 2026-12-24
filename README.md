# Sandbox Runner — Kalıcı Hafızalı İzole Kod Çalıştırma Motoru

Kullanıcının gönderdiği kodu (Python, C, C++, Java, JavaScript, PHP, Go), ağ erişimi
olmayan, salt-okunur dosya sistemine sahip, kaynak sınırlı bir Docker konteynerinde
izole şekilde çalıştıran; sonucu kalıcı olarak veritabanında saklayan ve arayüze
WebSocket üzerinden canlı olarak yansıtan uçtan uca bir sistem.

![CI](https://github.com/aydemiralp0/remote-code-execution-engine/actions/workflows/ci.yml/badge.svg)

---

## İçindekiler

- [Bu proje ne yapıyor?](#bu-proje-ne-yapıyor)
- [Mimari](#mimari)
- [Kullanılan teknolojiler](#kullanılan-teknolojiler)
- [Nasıl çalışıyor?](#nasıl-çalışıyor)
- [Güvenlik / izolasyon önlemleri](#güvenlik--izolasyon-önlemleri)
- [Desteklenen diller](#desteklenen-diller)
- [Kurulum ve çalıştırma](#kurulum-ve-çalıştırma)
- [API uç noktaları](#api-uç-noktaları)
- [Proje yapısı](#proje-yapısı)
- [CI/CD](#cicd)
- [Bilinen kısıtlar](#bilinen-kısıtlar)
- [Gelecek planları](#gelecek-planları)

---

## Bu proje ne yapıyor?

Bir "online code runner" — kullanıcı bir tarayıcı arayüzünden kod yazıp
çalıştırdığında:

1. Kod, bir REST API'ye gönderilir ve veritabanına kaydedilir.
2. Bir mesaj kuyruğu üzerinden arka plan işçisine (worker) iletilir.
3. Worker, kodu **izole bir Docker konteyneri** içinde, gerçek zaman/bellek/CPU
   sınırlarıyla çalıştırır.
4. Sonuç veritabanına yazılır ve bir WebSocket bağlantısı üzerinden arayüze
   **canlı olarak** yansıtılır.

Bunu "sadece çalışan bir demo" olmaktan çıkarıp gerçek bir mühendislik projesi
yapan şey, keyfi kullanıcı kodunu çalıştırmanın getirdiği güvenlik riskini ciddiye
almış olması: ağ erişimi kapalı, dosya sistemi salt-okunur, root yetkisi yok,
kaynak limitleri var — bkz. [Güvenlik](#güvenlik--izolasyon-önlemleri).

## Mimari

```
                     ┌─────────────┐
   Tarayıcı  ───────▶│   Nginx     │  (statik React build + reverse proxy)
                     └──────┬──────┘
                            │  /submit, /result, /history, /ws
                            ▼
                     ┌─────────────┐        ┌──────────────┐
                     │  FastAPI    │───────▶│  PostgreSQL  │
                     │  (api)      │        │  (kalıcı     │
                     └──────┬──────┘        │   hafıza)    │
                            │ apply_async     └──────▲───────┘
                            ▼                        │
                     ┌─────────────┐                 │
                     │   Redis     │                 │
                     │  (kuyruk)   │                 │
                     └──────┬──────┘                 │
                            ▼                        │
                     ┌─────────────┐                 │
                     │   Celery    │─────────────────┘
                     │  (worker)   │  sonucu DB'ye yazar
                     └──────┬──────┘
                            │ docker.from_env()
                            ▼
                     ┌─────────────────────────┐
                     │  İzole sandbox konteyner │
                     │  network_disabled        │
                     │  read_only fs            │
                     │  cap_drop: ALL           │
                     │  non-root user           │
                     │  cpu/mem/pids limit      │
                     └─────────────────────────┘
```

Frontend, backend'e her zaman **aynı origin** üzerinden (Nginx reverse proxy ile)
konuşur — bu sayede production'da CORS'a hiç ihtiyaç duyulmaz.

## Kullanılan teknolojiler

**Backend**
- **FastAPI** — REST API + WebSocket endpoint'leri
- **Celery + Redis** — asenkron görev kuyruğu
- **SQLAlchemy + PostgreSQL** — kalıcı veri katmanı
- **Alembic** — veritabanı şema migration'ları
- **docker-py** — worker'ın sandbox konteynerlerini programatik olarak yönetmesi
- **Pydantic / pydantic-settings** — istek doğrulama ve `.env` tabanlı yapılandırma

**Frontend**
- **React + Vite** — SPA
- **Monaco Editor** — VS Code'un kullandığı kod editörü (syntax highlighting)
- **WebSocket** — kod çalışırken canlı durum güncellemesi
- **Nginx** — statik dosya sunumu + API/WS reverse proxy

**Altyapı / DevOps**
- **Docker + docker-compose** — tüm servislerin (api, worker, db, redis, frontend,
  migrate) tek komutla orkestrasyonu
- **GitHub Actions** — lint (ruff) + test (pytest) + build doğrulama pipeline'ı
- **pytest** — hem izole birim testleri hem gerçek Postgres/Redis ile entegrasyon
  testleri

## Nasıl çalışıyor?

1. **`POST /submit`** — kullanıcı dil + kod gönderir. API, dili whitelist'e karşı
   doğrular, veritabanında `PENDING` durumunda bir kayıt oluşturur, görevi
   Celery/Redis kuyruğuna atar ve bir `task_id` döner.
2. **Worker (Celery)**, kuyruktan görevi alır, durumu `PROCESSING`'e çeker, dile
   özgü bir Docker image'ı (`python:3.9-slim`, `gcc:latest`,
   `eclipse-temurin:21-jdk`, `node:20-slim`, `php:8.3-cli-alpine`,
   `golang:1.22-alpine`) üzerinde kodu **base64 ile güvenli şekilde** taşıyarak
   izole bir konteynerde çalıştırır.
3. Konteyner sonucu (çıktı + exit code) toplanır, `SUCCESS` / `TIMEOUT` /
   `COMPILE_OR_RUNTIME_ERROR` / `SYSTEM_ERROR` gibi bir duruma çevrilir ve
   veritabanına yazılır.
4. **`GET /ws/{task_id}`** — frontend bu WebSocket'e bağlanır ve ilk mesajda API
   anahtarını gönderir. Worker her durum değişikliğinde Redis pub/sub'a bildirim
   yayınlar; backend bildirimi alınca sonucu veritabanından okuyup client'a push
   eder, nihai duruma ulaşınca bağlantıyı kapatır. Bildirim kaybolursa 5 saniyelik
   yedek kontrol devreye girer.
5. **`GET /history`** — anahtar sahibinin geçmiş gönderimlerini kronolojik olarak
   döner (arayüzdeki üst şerit için).

## Güvenlik / izolasyon önlemleri

Keyfi kod çalıştırmak doğası gereği tehlikelidir; bu proje aşağıdaki önlemleri
bilinçli olarak uyguluyor:

| Önlem | Ne işe yarar |
|---|---|
| `network_disabled=True` | Sandbox'ın dışarıya/iç ağa hiç erişimi yok — veri sızdırma veya saldırı imkânsız |
| `read_only=True` + sınırlı `tmpfs` | Kök dosya sistemi değiştirilemez, sadece `/tmp` (16MB) yazılabilir |
| `cap_drop=["ALL"]` | Linux capability'lerinin tamamı düşürülür |
| `user="nobody"` | Konteyner içinde root yetkisi yok |
| `pids_limit` | Fork bomb koruması |
| `cpu_quota`, `mem_limit`, `memswap_limit` | Kaynak tükenmesine karşı sınır |
| `security_opt=["no-new-privileges"]` | Yetki yükseltme engellenir |
| Host-taraflı `container.wait(timeout=...)` + zorla `kill()` | Konteyner içi `timeout` komutu bir şekilde patlarsa bile worker sonsuza kadar bloklanmaz |
| Base64 ile kod taşıma | Kullanıcı kodundaki shell meta-karakterleri (`; rm -rf`, `` ` ``) hiçbir zaman doğrudan shell'e sızmaz |
| Çıktı boyutu sınırı | Devasa çıktılar veritabanını şişirmez |

## Desteklenen diller

Python · C · C++ · Java · JavaScript · PHP · Go

Yeni bir dil eklemek, `worker.py` içindeki tek bir `LANGUAGE_CONFIG` sözlüğüne
girdi eklemekten ibaret — API katmanı (`main.py`) bu listeyi doğrudan `worker.py`
üzerinden import ettiği için elle senkronize edilmesi gerekmez.

## Kurulum ve çalıştırma

```bash
git clone <bu-repo>
cd project1
cp .env.example .env        # gerekirse şifreleri değiştir
docker compose up --build
```

Servisler ayağa kalktığında:

- Arayüz: **http://localhost:3000**
- API dokümantasyonu (Swagger): **http://localhost:8000/docs**

İlk çalıştırmada dil image'larının (gcc, eclipse-temurin, node, php, golang)
indirilmesi biraz sürebilir; önceden çekmek istersen:

```bash
docker pull python:3.9-slim gcc:latest eclipse-temurin:21-jdk \
             node:20-slim php:8.3-cli-alpine golang:1.22-alpine
```

### API anahtarı oluşturmak

Kod çalıştırmak ve geçmişi görmek için bir API anahtarı gerekir:

```bash
docker compose run --rm api python manage_keys.py create --owner ali --name laptop
```

Anahtar yalnızca bir kez gösterilir; arayüzdeki "API anahtarı" alanına yapıştırın.
Aynı `--owner` ile oluşturulan anahtarlar aynı geçmişi görür.

### Testleri çalıştırmak

```bash
pip install -r requirements-dev.txt
ruff check .                        # lint
pytest tests/ -v                    # DB gerektirmeyen + gerektiren testler
```

## API uç noktaları

REST istekleri `X-API-Key` başlığı ister. WebSocket'te anahtar, bağlantı açılınca ilk
mesaj olarak gönderilir: `{"api_key": "sk_..."}`. Herkes yalnızca kendi gönderimlerini
görür; başkasının gönderimi için 404 döner.

| Metod | Yol | Açıklama |
|---|---|---|
| `POST` | `/submit` | Kod gönderir, `task_id` döner |
| `GET` | `/result/{task_id}` | Belirli bir gönderimin sonucunu döner |
| `GET` | `/history?limit=N` | Son N gönderimi kronolojik listeler |
| `WS` | `/ws/{task_id}` | Durum değişikliklerini canlı olarak push eder |

## Proje yapısı

```
project1/
├── main.py               # FastAPI uygulaması (REST + WebSocket)
├── worker.py              # Celery worker + sandbox mantığı + dil config'i
├── models.py               # SQLAlchemy modelleri, durum enum'ı
├── database.py              # DB engine/session kurulumu
├── config.py                 # .env tabanlı merkezi ayarlar
├── events.py                  # Redis pub/sub durum bildirimleri
├── security.py                 # API anahtarı doğrulama + rate limit
├── manage_keys.py               # API anahtarı yönetimi (komut satırı)
├── docker-compose.yml
├── Dockerfile                 # api/worker/migrate ortak image'ı
├── alembic/                    # veritabanı migration'ları
├── tests/                       # pytest testleri (unit + integration)
├── .github/workflows/ci.yml      # CI pipeline
└── frontend/                      # React + Vite arayüzü
    ├── src/App.jsx
    ├── src/index.css
    └── nginx.conf
```

## CI/CD

Her push/PR'da GitHub Actions şunları otomatik çalıştırır:

1. **backend-lint** — `ruff check .`
2. **backend-test** — gerçek Postgres/Redis servis konteynerleriyle `pytest`
3. **frontend-build** — gerçek `npm run build`
4. **docker-build** — yukarıdakiler geçerse, tüm Docker image'larının build
   olduğunu doğrular

## Bilinen kısıtlar

- Docker konteynerleri varsayılan runtime ile (`runc`) host'un kernel'ini paylaşır;
  gVisor veya Firecracker kadar güçlü bir izolasyon sağlamaz. Kernel paylaşımı
  Docker'ın çalışma biçiminden geldiği için uygulama kodunda giderilemez. gVisor
  kurulu bir Linux host'ta `.env` içine `CONTAINER_RUNTIME=runsc` yazarak sandbox'lar
  gVisor altında çalıştırılabilir. Bu seçenek henüz gerçek bir gVisor host'unda
  denenmedi (bkz. [#12](https://github.com/aydemiralp0/remote-code-execution-engine/issues/12)).
- Worker, sandbox konteynerlerini başlatabilmek için `docker.sock`'a erişir. Worker
  ele geçirilirse host da ele geçirilmiş sayılır; gVisor bunu tek başına çözmez.
- Sahiplik kontrolünden önce oluşturulmuş gönderimlerin sahibi bilinmediği için
  bunlar veritabanında kalır ama API üzerinden görüntülenemez.

## Gelecek planları

Her planın gerekçesi, yapılış adımları ve tamamlanma ölçütleri kendi issue'sunda yazılı.

**Tamamlananlar**

- [x] API key tabanlı kimlik doğrulama + rate limiting
- [x] Worker/sandbox mantığı için Docker'ı mock'layan birim testleri
- [x] Gönderimleri API anahtarına bağlama, okuma uç noktalarını koruma ([#3](https://github.com/aydemiralp0/remote-code-execution-engine/issues/3))
- [x] WebSocket'i DB polling yerine Redis pub/sub ile besleme ([#10](https://github.com/aydemiralp0/remote-code-execution-engine/issues/10))

**Güvenlik ve dayanıklılık**

- [ ] Kod boyutunu ve sandbox çıktısını kaynağında sınırlama ([#2](https://github.com/aydemiralp0/remote-code-execution-engine/issues/2))
- [ ] Production için port, Redis, CORS ve rate limit sertleştirmesi ([#4](https://github.com/aydemiralp0/remote-code-execution-engine/issues/4))
- [ ] Takılı kalan görevleri ve sahipsiz konteynerleri toparlama ([#5](https://github.com/aydemiralp0/remote-code-execution-engine/issues/5))
- [ ] gVisor (`runsc`) ile daha güçlü izolasyon değerlendirmesi ([#12](https://github.com/aydemiralp0/remote-code-execution-engine/issues/12))

**Yeni özellikler**

- [ ] Programlara stdin girdisi verebilme ([#7](https://github.com/aydemiralp0/remote-code-execution-engine/issues/7))
- [ ] Süre, exit code ve ayrı stdout/stderr gösterimi ([#8](https://github.com/aydemiralp0/remote-code-execution-engine/issues/8))
- [ ] Geçmişten kodu editöre geri yükleme, dil değişiminde kodu koruma ([#9](https://github.com/aydemiralp0/remote-code-execution-engine/issues/9))
- [ ] Daha fazla dil (Rust, Ruby) ([#13](https://github.com/aydemiralp0/remote-code-execution-engine/issues/13))

**Altyapı ve kalite**

- [ ] CI'da gerçek sandbox konteyneriyle uçtan uca test ([#6](https://github.com/aydemiralp0/remote-code-execution-engine/issues/6))
- [ ] `/metrics` endpoint'i (istek sayısı, ortalama süre, başarı oranı) ([#11](https://github.com/aydemiralp0/remote-code-execution-engine/issues/11))
- [ ] Destek dışı kalan imajları ve bağımlılıkları güncelleme ([#14](https://github.com/aydemiralp0/remote-code-execution-engine/issues/14))
- [ ] Geçmiş için indeks, sayfalama ve veri saklama süresi ([#15](https://github.com/aydemiralp0/remote-code-execution-engine/issues/15))
- [ ] Canlı bir demo deployment'ı (güvenlik maddelerinden sonra) ([#16](https://github.com/aydemiralp0/remote-code-execution-engine/issues/16))

---

## Lisans

[MIT](LICENSE)
