from fastapi import FastAPI, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
import uuid

# Kendi yazdığımız modülleri içeri aktarıyoruz
from database import SessionLocal
from models import CodeSubmission
from worker import run_code_in_sandbox

app = FastAPI(title="Remote Code Execution Engine (Kalıcı Hafızalı)")


# Her istekte veritabanı bağlantısı açıp kapatan güvenli oturum yöneticisi
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class CodeRequest(BaseModel):
    language: str
    code: str


@app.post("/submit")
def submit_code(request: CodeRequest, db: Session = Depends(get_db)):
    # 1. Kendi benzersiz bilet numaramızı (UUID) üretiyoruz
    task_id = str(uuid.uuid4())

    # 2. Veritabanında (PostgreSQL) yepyeni bir kayıt oluşturuyoruz
    yeni_kayit = CodeSubmission(
        id=task_id,
        language=request.language,
        code=request.code,
        status="Bekliyor"  # İlk statü her zaman bekliyordur
    )
    db.add(yeni_kayit)
    db.commit()  # Değişiklikleri veritabanına kalıcı olarak yaz

    # 3. İşi Redis kuyruğuna (işçiye) bilet numarasıyla beraber gönderiyoruz
    run_code_in_sandbox.apply_async(args=[task_id, request.language, request.code], task_id=task_id)

    return {"task_id": task_id, "message": "Kod veritabanına kaydedildi ve kuyruğa alındı."}


@app.get("/result/{task_id}")
def get_result(task_id: str, db: Session = Depends(get_db)):
    # 4. Sonucu Celery'den değil, doğrudan veritabanımızdan sorguluyoruz
    kayit = db.query(CodeSubmission).filter(CodeSubmission.id == task_id).first()

    if not kayit:
        raise HTTPException(status_code=404, detail="Bilet numarası bulunamadı.")

    return {
        "task_id": kayit.id,
        "status": kayit.status,
        "language": kayit.language,
        "output": kayit.output
    }