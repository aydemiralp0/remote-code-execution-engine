import base64

import docker
from celery import Celery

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


def _run_hardened_container(image: str, command):
    """
    Ortak, sertleştirilmiş Docker container çalıştırma fonksiyonu.
    Tüm dillerin (python, c, cpp) aynı izolasyon seviyesinden geçmesini sağlar.
    """
    client = _get_docker_client()
    container = client.containers.run(
        image,
        command=command,
        detach=True,
        remove=False,
        mem_limit=MEM_LIMIT,
        memswap_limit=MEM_LIMIT,
        pids_limit=PIDS_LIMIT,
        cpu_period=CPU_PERIOD,
        cpu_quota=CPU_QUOTA,
        network_disabled=True,
        read_only=True,
        # exec eklenmediğinde bazı Docker/WSL2 kombinasyonlarında /tmp altına
        # yazılan derlenmiş binary'ler "Permission denied" hatasıyla
        # çalıştırılamıyor (noexec varsayılan davranış olabiliyor). C/C++
        # derlemesi tam olarak bu dizine yazıp çalıştırdığı için exec şart.
        tmpfs={"/tmp": "size=16m,mode=1777,exec"},
        cap_drop=["ALL"],
        security_opt=["no-new-privileges"],
        user="nobody",
        environment={},
    )

    try:
        result = container.wait(timeout=CONTAINER_TIMEOUT_SEC)
        exit_code = result.get("StatusCode", 1)
        logs = container.logs(stdout=True, stderr=True)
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

    return exit_code, logs


@celery.task
def run_code_in_sandbox(task_id: str, language: str, code: str):
    db = SessionLocal()
    kayit = db.query(CodeSubmission).filter(CodeSubmission.id == task_id).first()

    if not kayit:
        db.close()
        return

    kayit.status = SubmissionStatus.PROCESSING
    db.commit()

    try:
        if language not in ["python", "c", "cpp"]:
            kayit.status = SubmissionStatus.UNSUPPORTED_LANGUAGE
            kayit.output = "Desteklenmeyen dil! Sadece python, c veya cpp kullanabilirsiniz."
            db.commit()
            db.close()
            return

        if language == "python":
            imaj_adi = "python:3.9-slim"
            komut = ['timeout', '2s', 'python', '-c', code]

        else:
            imaj_adi = "gcc:latest"
            uzanti = "c" if language == "c" else "cpp"
            derleyici = "gcc" if language == "c" else "g++"

            encoded_code = base64.b64encode(code.encode('utf-8')).decode('utf-8')

            shell_komutu = (
                f"cd /tmp && echo {encoded_code} | base64 -d > main.{uzanti} && "
                f"{derleyici} main.{uzanti} -o program && timeout 2s ./program"
            )
            komut = ['bash', '-c', shell_komutu]

        exit_code, logs = _run_hardened_container(imaj_adi, komut)
        output_text = logs.decode("utf-8", errors="replace").strip()

        if len(output_text) > MAX_OUTPUT_CHARS:
            output_text = output_text[:MAX_OUTPUT_CHARS] + "\n...[çıktı kesildi]"

        if exit_code == 0:
            kayit.status = SubmissionStatus.SUCCESS
            kayit.output = output_text
        elif exit_code == 124:
            kayit.status = SubmissionStatus.TIMEOUT
            kayit.output = "Güvenlik İhlali: Kodunuz maksimum süreyi (2 saniye) aştığı için sonlandırıldı."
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
        db.commit()
        db.close()
