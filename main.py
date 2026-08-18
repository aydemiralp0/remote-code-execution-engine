from fastapi import FastAPI, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
import uuid

from database import SessionLocal
from models import CodeSubmission, SubmissionStatus, STATUS_DISPLAY_TR
from worker import run_code_in_sandbox

app = FastAPI(title="Remote Code Execution Engine (Kalıcı Hafızalı)")

SUPPORTED_LANGUAGES = {"python", "c", "cpp"}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class CodeRequest(BaseModel):
    language: str
    code: str


class SubmitResponse(BaseModel):
    task_id: str
    message: str


class ResultResponse(BaseModel):
    task_id: str
    status: str          # kullanıcıya gösterilecek Türkçe metin
    status_code: str      # makine tarafından okunabilir enum değeri
    language: str
    output: str | None


@app.post("/submit", response_model=SubmitResponse)
def submit_code(request: CodeRequest, db: Session = Depends(get_db)):
    # Dil kontrolünü kuyruğa göndermeden önce API katmanında yapıyoruz,
    # geçersiz istekler worker'a kadar gitmesin.
    if request.language not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Desteklenmeyen dil! Sadece {', '.join(SUPPORTED_LANGUAGES)} kullanabilirsiniz.",
        )

    task_id = str(uuid.uuid4())

    yeni_kayit = CodeSubmission(
        id=task_id,
        language=request.language,
        code=request.code,
        status=SubmissionStatus.PENDING,
    )
    db.add(yeni_kayit)
    db.commit()

    run_code_in_sandbox.apply_async(args=[task_id, request.language, request.code], task_id=task_id)

    return SubmitResponse(task_id=task_id, message="Kod veritabanına kaydedildi ve kuyruğa alındı.")


@app.get("/result/{task_id}", response_model=ResultResponse)
def get_result(task_id: str, db: Session = Depends(get_db)):
    kayit = db.query(CodeSubmission).filter(CodeSubmission.id == task_id).first()

    if not kayit:
        raise HTTPException(status_code=404, detail="Bilet numarası bulunamadı.")

    return ResultResponse(
        task_id=kayit.id,
        status=STATUS_DISPLAY_TR.get(kayit.status, kayit.status.value),
        status_code=kayit.status.value,
        language=kayit.language,
        output=kayit.output,
    )