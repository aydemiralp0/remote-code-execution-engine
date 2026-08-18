from celery import Celery
import docker
import base64

from database import SessionLocal
from models import CodeSubmission

celery = Celery(
    __name__,
    broker="redis://localhost:6379/0",
    backend="redis://localhost:6379/0"
)

client = docker.from_env()


@celery.task
def run_code_in_sandbox(task_id: str, language: str, code: str):
    db = SessionLocal()
    kayit = db.query(CodeSubmission).filter(CodeSubmission.id == task_id).first()

    if not kayit:
        db.close()
        return

    kayit.status = "İşleniyor"
    db.commit()

    try:
        if language not in ["python", "c", "cpp"]:
            kayit.status = "Hata"
            kayit.output = "Desteklenmeyen dil! Sadece python, c veya cpp kullanabilirsiniz."
            db.commit()
            db.close()
            return

        if language == "python":
            imaj_adi = "python:3.9-slim"
            komut = ['timeout', '2s', 'python', '-c', code]

        else:
            # C ve C++ için ortak derleyici imajı
            imaj_adi = "gcc:latest"

            # Dile göre uzantı ve derleyici seçimi
            uzanti = "c" if language == "c" else "cpp"
            derleyici = "gcc" if language == "c" else "g++"

            # Kodu Base64 ile güvenli bir string'e çeviriyoruz
            encoded_code = base64.b64encode(code.encode('utf-8')).decode('utf-8')

            # Linux kabuğunda (shell) sırayla: Base64'ü çöz -> Dosyaya yaz -> Derle -> Çalıştır
            shell_komutu = f"echo {encoded_code} | base64 -d > main.{uzanti} && {derleyici} main.{uzanti} -o program && timeout 2s ./program"
            komut = ['bash', '-c', shell_komutu]

        # Zırhlı kutuyu seçilen imaj ve komutla ayağa kaldır
        sonuc = client.containers.run(
            imaj_adi,
            command=komut,
            remove=True,
            mem_limit="128m"
        )

        kayit.status = "Başarılı"
        kayit.output = sonuc.decode("utf-8").strip()

    except docker.errors.ContainerError as e:
        if e.exit_status == 124:
            kayit.status = "Zaman Aşımı (Timeout)"
            kayit.output = "Güvenlik İhlali: Kodunuz maksimum süreyi (2 saniye) aştığı için sonlandırıldı."
        else:
            kayit.status = "Derleme veya Çalışma Hatası"
            kayit.output = e.stderr.decode("utf-8") if e.stderr else str(e)

    except Exception as e:
        kayit.status = "Sistem Hatası"
        kayit.output = str(e)

    finally:
        db.commit()
        db.close()