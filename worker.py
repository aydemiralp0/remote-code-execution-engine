import base64

import docker
from celery import Celery

import events
from config import settings
from database import SessionLocal
from models import CodeSubmission, SubmissionStatus

celery = Celery(
    __name__,
    broker=settings.redis_url,
    backend=settings.redis_url,
)

# Docker client'ı import anında DEĞİL, ilk gerçek kullanımda (lazy) oluşturuyoruz.
# Sebep: main.py (api container'ı), run_code_in_sandbox fonksiyonuna referans
# vermek için bu dosyayı import ediyor. Eğer client = docker.from_env() burada,
# modül seviyesinde çalışsaydı, api container'ının da (hiç ihtiyacı olmadığı
# halde) docker.sock'a erişimi olması gerekirdi. Sadece worker container'ında
# docker.sock mount edili — api container'ında yok, ve olmaması güvenlik
# açısından da doğru (API katmanının Docker'a doğrudan erişimi olmamalı).
_docker_client = None


def _get_docker_client():
    global _docker_client
    if _docker_client is None:
        _docker_client = docker.from_env()
    return _docker_client


# --- Güvenlik / kaynak limitleri (config.py / .env üzerinden ayarlanabilir) ---
MEM_LIMIT = settings.container_mem_limit
PIDS_LIMIT = settings.container_pids_limit
CPU_PERIOD = 100_000
CPU_QUOTA = 50_000             # 0.5 CPU çekirdeği
CONTAINER_TIMEOUT_SEC = settings.container_timeout_sec
MAX_OUTPUT_CHARS = settings.max_output_chars

# İçerideki `timeout Ns` ile programın kendisi sınırlanıyor; bu, host-side
# container.wait() timeout'undan (CONTAINER_TIMEOUT_SEC) daha kısa olmalı
# ki "Zaman Aşımı" durumu düzgün ayırt edilebilsin (derleme dahil toplam
# süre host-side limiti aşmasın).
RUN_TIMEOUT_SEC = 2

# --------------------------------------------------------------------------
# Dil yapılandırması — TEK doğruluk kaynağı. main.py buradan
# SUPPORTED_LANGUAGES'i import ediyor, böylece iki dosyada ayrı ayrı
# tanımlanan listelerin birbirinden sapması (önceki bir hatamızda olduğu
# gibi) artık mümkün değil.
#
# "kind" alanı üç dağıtım yolundan birini seçer:
#   - interpreted: kod doğrudan bir bayrakla (-c / -e / -r) yorumlayıcıya
#     verilir, shell'e hiç uğramaz (injection riski yok).
#   - compiled: kaynak dosyaya yazılır, derlenir, sonra çalıştırılır
#     (iki ayrı adım, C/C++/Java).
#   - compiled_inline: derleme ve çalıştırma tek komutta birleşik (Go'nun
#     `go run` komutu gibi).
# --------------------------------------------------------------------------
LANGUAGE_CONFIG = {
    "python": {
        "image": "python:3.9-slim",
        "kind": "interpreted",
        "run_argv": ["python", "-c"],
    },
    "javascript": {
        "image": "node:20-slim",
        "kind": "interpreted",
        "run_argv": ["node", "-e"],
    },
    "php": {
        "image": "php:8.3-cli-alpine",
        "kind": "interpreted",
        "run_argv": ["php", "-r"],
    },
    "c": {
        "image": "gcc:latest",
        "kind": "compiled",
        "filename": "main.c",
        "compile_cmd": "gcc main.c -o program",
        "run_cmd": "./program",
    },
    "cpp": {
        "image": "gcc:latest",
        "kind": "compiled",
        "filename": "main.cpp",
        "compile_cmd": "g++ main.cpp -o program",
        "run_cmd": "./program",
    },
    "java": {
        "image": "eclipse-temurin:21-jdk",
        "kind": "compiled",
        # Basit bir online-judge kuralı: kullanıcı kodu `public class Main`
        # içermeli. javac dosya adının sınıf adıyla eşleşmesini şart koşar.
        "filename": "Main.java",
        "compile_cmd": "javac Main.java",
        "run_cmd": "java Main",
        "run_timeout_sec": 4,       # JVM açılışı + derleme daha yavaş
        "container_timeout_sec": 10,
        "mem_limit": "256m",         # JVM 128m ile sık sık OOM oluyor
    },
    "go": {
        "image": "golang:1.22-alpine",
        "kind": "compiled_inline",
        "filename": "main.go",
        # `go run`, derleme+çalıştırmayı tek komutta birleştiriyor.
        "run_cmd": "go run main.go",
        "run_timeout_sec": 4,
        "container_timeout_sec": 10,
        "mem_limit": "256m",
        # Go derleyicisi $HOME altında bir cache dizini ister; salt-okunur
        # dosya sisteminde bu patlar. tmpfs olan /tmp altına yönlendiriyoruz.
        # HOME'u da /tmp'e çekiyoruz — bazı go alt komutları (örn. config
        # dosyası için os.UserConfigDir()) $HOME'a bakıyor; container'daki
        # "nobody" kullanıcısının home dizini olmadığı için bu ayarlanmazsa
        # beklenmedik bir "permission denied" ile karşılaşma riski var.
        #
        # GOMAXPROCS=1: Go derleyicisi varsayılan olarak HOST'un CPU sayısı
        # kadar paralel worker process/thread açmaya çalışıyor (host'ta 8+
        # çekirdek varsa bu sayı hızla artıyor). Bizim cgroup pids_limit
        # sınırımız buna yetişmeyince derleyici "fork/exec: resource
        # temporarily unavailable" (EAGAIN) hatasıyla patlıyordu — sandbox
        # zaten tek bir küçük programı derleyip çalıştırdığı için paralel
        # derlemeye hiç ihtiyaç yok, GOMAXPROCS=1 ile sorunu kökten çözüyoruz.
        "environment": {
            "GOCACHE": "/tmp/.gocache",
            "GOPATH": "/tmp/go",
            "HOME": "/tmp",
            "GOMAXPROCS": "1",
        },
        # GOMAXPROCS=1 kök nedeni gideriyor, ama yine de küçük bir güvenlik
        # payı bırakmak için pids_limit'i diğer dillerden biraz yüksek
        # tutuyoruz (go build/run zaten birkaç yardımcı process açıyor).
        # GOMAXPROCS=1 kök nedenin büyük kısmını gideriyor, ama elle yapılan
        # tekil testte (boşta bir sistemde) sorun görülmemesine rağmen,
        # Celery worker'ın concurrency=12 ile aynı anda birden fazla
        # container/process çalıştırabildiği gerçek kullanımda "fork/exec:
        # resource temporarily unavailable" tekrar görülebiliyordu (exit
        # code 2). Bu, host üzerindeki eşzamanlı yükün, Go runtime'ının
        # açtığı yardımcı thread'lerle (GC, sysmon, netpoller vb.) birlikte
        # sınırı zorlamasından kaynaklanıyor olabilir. Payı yükseltiyoruz.
        "pids_limit": 128,
    },
}

SUPPORTED_LANGUAGES = set(LANGUAGE_CONFIG.keys())


def _normalize_php_code(code: str) -> str:
    """
    `php -r` modu, kodun `<?php` etiketi OLMADAN, doğrudan PHP context'inde
    yazıldığını varsayar — `<?php echo 1;` gibi tag içeren, PHP'de son derece
    doğal/yaygın bir kod verilirse "unexpected token" parse hatasıyla patlar.
    Kullanıcı deneyimini bu sandbox kısıtına göre şaşırtmamak için, baştaki
    `<?php`/`<?` ve sondaki `?>` etiketlerini (varsa) burada temizliyoruz —
    böylece hem tag'li hem tag'siz kod aynı şekilde çalışır.
    """
    stripped = code.strip()
    lower = stripped.lower()
    if lower.startswith("<?php"):
        stripped = stripped[len("<?php"):]
    elif lower.startswith("<?"):
        stripped = stripped[len("<?"):]

    stripped = stripped.strip()
    if stripped.endswith("?>"):
        stripped = stripped[: -len("?>")]

    return stripped.strip()


def _build_run_command(language: str, code: str):
    """
    Dil + kaynak koddan, Docker'a verilecek (image, command) çiftini üretir.
    Bu fonksiyon saf (pure) — Docker'a hiç dokunmaz, sadece komut oluşturur.
    Bu sayede birim testlerle Docker olmadan da doğrulanabilir.
    """
    cfg = LANGUAGE_CONFIG[language]
    image = cfg["image"]
    run_timeout = cfg.get("run_timeout_sec", RUN_TIMEOUT_SEC)

    if cfg["kind"] == "interpreted":
        if language == "php":
            code = _normalize_php_code(code)

        # Liste formunda komut kullanıyoruz (shell'e hiç uğramıyor), bu
        # yüzden kullanıcı kodundaki `; rm -rf` gibi shell meta-karakterleri
        # zaten zararsız — doğrudan yorumlayıcıya tek bir argüman olarak
        # gidiyor, shell tarafından ayrıştırılmıyor.
        #
        # NOT: `timeout`'a süreyi birim son eki OLMADAN (`"2"`, `"2s"` değil)
        # veriyoruz — GNU coreutils'in timeout'u "2s" gibi son ekleri kabul
        # eder, ama Alpine tabanlı image'larda (php, go) bulunan BusyBox'un
        # timeout'u yalnızca düz sayı kabul ediyor. Son ek olmadan her ikisi
        # de değeri saniye olarak yorumluyor, yani düz sayı iki tarafta da
        # güvenli/taşınabilir seçim.
        command = ["timeout", str(run_timeout), *cfg["run_argv"], code]

    else:
        # compiled / compiled_inline: kaynak kod base64 ile encode edilip
        # shell içinde dosyaya yazılıyor (kod içindeki tırnak/özel
        # karakterlerin shell'i bozmasını engellemek için).
        #
        # NOT: `bash` değil `sh` kullanıyoruz — gcc/eclipse-temurin (Debian
        # tabanlı) image'larında ikisi de var, ama golang:1.22-alpine gibi
        # Alpine tabanlı image'larda `bash` YOK, sadece BusyBox `sh` var.
        # Komut zincirimiz (`cd`, `&&`, `echo | base64 -d >`, `timeout`)
        # tamamen POSIX uyumlu olduğu için bash'e özgü bir sözdizimine
        # ihtiyacımız yok — `sh` her iki image ailesinde de çalışıyor.
        encoded = base64.b64encode(code.encode("utf-8")).decode("utf-8")
        parts = [f"cd /tmp && echo {encoded} | base64 -d > {cfg['filename']}"]
        if cfg["kind"] == "compiled":
            parts.append(cfg["compile_cmd"])
        parts.append(f"timeout {run_timeout} {cfg['run_cmd']}")
        command = ["sh", "-c", " && ".join(parts)]

    return image, command


def _was_oom_killed(container) -> bool:
    """Konteynerde bellek sınırı yüzünden bir süreç öldürüldü mü?"""
    try:
        container.reload()
    except docker.errors.APIError:
        return False
    return bool(container.attrs.get("State", {}).get("OOMKilled"))


def _run_hardened_container(language: str, command):
    """
    Ortak, sertleştirilmiş Docker container çalıştırma fonksiyonu.
    Tüm dillerin aynı izolasyon seviyesinden geçmesini sağlar; sadece
    bellek limiti ve host-side timeout dile göre override edilebiliyor
    (bkz. LANGUAGE_CONFIG — örn. Java/Go daha fazla belleğe/süreye ihtiyaç
    duyuyor).
    """
    cfg = LANGUAGE_CONFIG[language]
    mem_limit = cfg.get("mem_limit", MEM_LIMIT)
    pids_limit = cfg.get("pids_limit", PIDS_LIMIT)
    container_timeout = cfg.get("container_timeout_sec", CONTAINER_TIMEOUT_SEC)
    extra_env = cfg.get("environment", {})

    client = _get_docker_client()
    image = cfg["image"]
    container = client.containers.run(
        image,
        command=command,
        detach=True,
        remove=False,
        mem_limit=mem_limit,
        memswap_limit=mem_limit,
        pids_limit=pids_limit,
        cpu_period=CPU_PERIOD,
        cpu_quota=CPU_QUOTA,
        network_disabled=True,
        read_only=True,
        # exec eklenmediğinde bazı Docker/WSL2 kombinasyonlarında /tmp altına
        # yazılan derlenmiş binary'ler "Permission denied" hatasıyla
        # çalıştırılamıyor (noexec varsayılan davranış olabiliyor). C/C++/
        # Java/Go derlemesi tam olarak bu dizine yazıp çalıştırdığı için
        # exec şart.
        tmpfs={"/tmp": "size=64m,mode=1777,exec"},
        cap_drop=["ALL"],
        security_opt=["no-new-privileges"],
        user="nobody",
        environment=extra_env,
        # Ayarlanan runtime host'ta kurulu değilse Docker hata verir ve iş
        # SYSTEM_ERROR olur; sessizce daha zayıf izolasyona DÜŞÜLMEZ.
        runtime=settings.container_runtime or None,
    )

    try:
        result = container.wait(timeout=container_timeout)
        exit_code = result.get("StatusCode", 1)
        logs = container.logs(stdout=True, stderr=True)
        oom_killed = _was_oom_killed(container)
    except Exception:
        try:
            container.kill()
        except docker.errors.APIError:
            pass
        raise TimeoutError("Container host-side timeout aşıldı, süreç zorla sonlandırıldı.")
    finally:
        try:
            container.remove(force=True)
        except docker.errors.APIError:
            pass

    return exit_code, logs, oom_killed


@celery.task
def run_code_in_sandbox(task_id: str, language: str, code: str):
    db = SessionLocal()
    kayit = db.query(CodeSubmission).filter(CodeSubmission.id == task_id).first()

    if not kayit:
        db.close()
        return

    kayit.status = SubmissionStatus.PROCESSING
    db.commit()
    events.publish_change(task_id)

    try:
        if language not in SUPPORTED_LANGUAGES:
            desteklenenler = ", ".join(sorted(SUPPORTED_LANGUAGES))
            kayit.status = SubmissionStatus.UNSUPPORTED_LANGUAGE
            kayit.output = f"Desteklenmeyen dil! Sadece {desteklenenler} kullanabilirsiniz."
            db.commit()
            db.close()
            return

        image, command = _build_run_command(language, code)
        exit_code, logs, oom_killed = _run_hardened_container(language, command)
        output_text = logs.decode("utf-8", errors="replace").strip()

        if len(output_text) > MAX_OUTPUT_CHARS:
            output_text = output_text[:MAX_OUTPUT_CHARS] + "\n...[çıktı kesildi]"

        # Bazı arıza türlerinde (örn. OCI runtime seviyesinde komutun hiç
        # başlatılamaması, disk/izin sorunları) konteyner sıfır olmayan bir
        # exit code ile biter ama container.logs() hiçbir bayt döndürmez —
        # bu durumda kullanıcıya tamamen boş bir mesaj göstermek yerine en
        # azından exit code'u belirtiyoruz, ki hata sessizce kaybolmasın.
        if not output_text and exit_code != 0 and not oom_killed:
            output_text = (
                f"[İşlem {exit_code} exit koduyla sonlandı ancak herhangi bir "
                f"çıktı (stdout/stderr) yakalanamadı. Bu genelde sandbox "
                f"seviyesinde bir sorunu işaret eder — worker container "
                f"loglarını (`docker compose logs worker`) kontrol edin.]"
            )

        # GNU coreutils'in `timeout`'u süre aşımında 124 döner. Alpine tabanlı
        # image'larda (php, go) kullanılan BusyBox'un `timeout`'u ise farklı
        # bir exit code (SIGTERM/SIGKILL ile öldürüldüğü için 137/143)
        # döndürebilir. İkisini de "Zaman Aşımı" olarak tanıyoruz; aksi halde
        # BusyBox tabanlı dillerde gerçek bir timeout, yanlışlıkla "Çalışma
        # Hatası" gibi görünebilirdi.
        TIMEOUT_EXIT_CODES = {124, 137, 143}

        if exit_code == 0:
            kayit.status = SubmissionStatus.SUCCESS
            kayit.output = output_text
        elif oom_killed:
            # OOM killer da süreci SIGKILL (137) ile öldürdüğü için bu kontrol
            # zaman aşımı kontrolünden ÖNCE yapılmalı.
            mem_limit = LANGUAGE_CONFIG[language].get("mem_limit", MEM_LIMIT)
            kayit.status = SubmissionStatus.COMPILE_OR_RUNTIME_ERROR
            kayit.output = (
                f"Bellek sınırı aşıldı ({mem_limit}), program sonlandırıldı.\n{output_text}"
            ).strip()
        elif exit_code in TIMEOUT_EXIT_CODES:
            kayit.status = SubmissionStatus.TIMEOUT
            kayit.output = "Güvenlik İhlali: Kodunuz maksimum süreyi aştığı için sonlandırıldı."
        else:
            kayit.status = SubmissionStatus.COMPILE_OR_RUNTIME_ERROR
            kayit.output = output_text

    except TimeoutError as e:
        kayit.status = SubmissionStatus.TIMEOUT
        kayit.output = str(e)

    except docker.errors.ImageNotFound as e:
        kayit.status = SubmissionStatus.SYSTEM_ERROR
        kayit.output = f"Sandbox imajı bulunamadı: {e}"

    except docker.errors.APIError as e:
        kayit.status = SubmissionStatus.SYSTEM_ERROR
        kayit.output = f"Docker API hatası: {e}"

    except Exception as e:
        kayit.status = SubmissionStatus.SYSTEM_ERROR
        kayit.output = str(e)

    finally:
        # PostgreSQL metin kolonları NUL (0x00) kabul etmez; temizlenmezse
        # commit patlar ve kayıt sonsuza dek PROCESSING durumunda kalır.
        if kayit.output:
            kayit.output = kayit.output.replace("\x00", "\ufffd")
        try:
            db.commit()
        finally:
            db.close()
        events.publish_change(task_id)
