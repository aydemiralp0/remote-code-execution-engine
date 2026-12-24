import asyncio
import datetime
import uuid

from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import desc
from sqlalchemy.orm import Session

from database import SessionLocal
from models import STATUS_DISPLAY_TR, CodeSubmission, SubmissionStatus
from security import get_db, rate_limit_submit, require_api_key
from worker import SUPPORTED_LANGUAGES, run_code_in_sandbox

app = FastAPI(title="Remote Code Execution Engine (Kalıcı Hafızalı)")

# Geliştirme aşamasında frontend (Vite dev server, örn. localhost:5173) ile
# backend (localhost:8000) farklı portlarda çalıştığı için CORS gerekiyor.
# Production'da frontend Nginx üzerinden aynı origin'den servis edilirse bu
# gerekmeyebilir, ama zararı olmadığı için genel bırakıyoruz.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# NOT: SUPPORTED_LANGUAGES burada tanımlanmıyor, worker.py'den import
# ediliyor (yukarıda). Böylece "desteklenen diller" listesi TEK bir yerde
# (worker.py'deki LANGUAGE_CONFIG) tanımlı kalıyor; bu dosyanın kendi
# kopyasını tutup worker.py'den bağımsız sürüklenmesi (drift) — daha önce
# yaşadığımız bir sınıf hata — artık mimari olarak mümkün değil.

# WebSocket, sonucu bu aralıkla (saniye) DB'den tekrar okuyup client'a gönderir.
WS_POLL_INTERVAL_SEC = 0.5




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


class HistoryItem(BaseModel):
    task_id: str
    status: str
    status_code: str
    language: str
    created_at: str


def _to_result_response(kayit: CodeSubmission) -> ResultResponse:
    return ResultResponse(
        task_id=kayit.id,
        status=STATUS_DISPLAY_TR.get(kayit.status, kayit.status.value),
        status_code=kayit.status.value,
        language=kayit.language,
        output=kayit.output,
    )


@app.post(
    "/submit",
    response_model=SubmitResponse,
    dependencies=[Depends(rate_limit_submit), Depends(require_api_key)],
)
def submit_code(request: CodeRequest, db: Session = Depends(get_db)):
    # Dil kontrolünü kuyruğa göndermeden önce API katmanında yapıyoruz,
    # geçersiz istekler worker'a kadar gitmesin.
    if request.language not in SUPPORTED_LANGUAGES:
        desteklenenler = ", ".join(sorted(SUPPORTED_LANGUAGES))
        raise HTTPException(
            status_code=400,
            detail=f"Desteklenmeyen dil! Sadece {desteklenenler} kullanabilirsiniz.",
        )

    # PostgreSQL metin kolonları NUL (0x00) kabul etmez.
    if "\x00" in request.code:
        raise HTTPException(status_code=400, detail="Kod NUL (0x00) karakteri içeremez.")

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

    return _to_result_response(kayit)


@app.get("/history", response_model=list[HistoryItem])
def get_history(limit: int = Query(default=20, ge=1), db: Session = Depends(get_db)):
    """Son gönderimleri, en yeniden en eskiye doğru döner (üstteki zaman çizelgesi için)."""
    kayitlar = (
        db.query(CodeSubmission)
        .order_by(desc(CodeSubmission.created_at))
        .limit(min(limit, 100))
        .all()
    )
    return [
        HistoryItem(
            task_id=k.id,
            status=STATUS_DISPLAY_TR.get(k.status, k.status.value),
            status_code=k.status.value,
            language=k.language,
            # DB'de timezone-naive UTC tutuluyor; ofset eklenmezse tarayıcı
            # değeri yerel saat sanıp yanlış "x saat önce" gösterir.
            created_at=k.created_at.replace(tzinfo=datetime.timezone.utc).isoformat(),
        )
        for k in kayitlar
    ]


# Terminal (nihai) durumlar — WebSocket bu durumlardan birine ulaşınca
# son mesajı gönderip bağlantıyı kendisi kapatır.
TERMINAL_STATUSES = {
    SubmissionStatus.SUCCESS,
    SubmissionStatus.COMPILE_OR_RUNTIME_ERROR,
    SubmissionStatus.TIMEOUT,
    SubmissionStatus.UNSUPPORTED_LANGUAGE,
    SubmissionStatus.SYSTEM_ERROR,
}


def _fetch_result_sync(task_id: str):
    """Senkron DB sorgusu; run_in_threadpool ile async event loop'u bloklamadan çağrılır."""
    db = SessionLocal()
    try:
        kayit = db.query(CodeSubmission).filter(CodeSubmission.id == task_id).first()
        if not kayit:
            return None
        return _to_result_response(kayit), kayit.status
    finally:
        db.close()


@app.websocket("/ws/{task_id}")
async def websocket_result(websocket: WebSocket, task_id: str):
    """
    Frontend, /submit'ten aldığı task_id ile bu endpoint'e bağlanır.
    Sunucu, durum nihai (SUCCESS/ERROR/TIMEOUT/...) bir değere ulaşana kadar
    DB'yi periyodik olarak (WS_POLL_INTERVAL_SEC) kontrol edip her değişikliği
    client'a JSON olarak gönderir; nihai duruma ulaşınca son mesajı gönderip
    bağlantıyı kapatır.

    NOT: Bu, Redis pub/sub ile worker'ın anlık "push" yapması yerine, DB
    üzerinden "poll edip relay etme" yaklaşımıdır — daha az hareketli parça
    içerdiği için (ekstra pub/sub altyapısı gerektirmiyor) tercih edildi ve
    bu ölçekte (tek kullanıcı, düşük trafik) performans farkı ihmal
    edilebilir düzeyde. İleride yüksek eşzamanlılık gerekirse, worker'ın
    Redis'e publish ettiği, bu endpoint'in subscribe ettiği bir modele
    geçilebilir.
    """
    await websocket.accept()

    last_sent_status = None
    try:
        while True:
            result = await run_in_threadpool(_fetch_result_sync, task_id)

            if result is None:
                await websocket.send_json({"error": "Bilet numarası bulunamadı."})
                break

            response, raw_status = result

            if raw_status != last_sent_status:
                await websocket.send_json(response.model_dump())
                last_sent_status = raw_status

            if raw_status in TERMINAL_STATUSES:
                break

            await asyncio.sleep(WS_POLL_INTERVAL_SEC)

    except WebSocketDisconnect:
        # Kullanıcı sayfadan ayrıldı / bağlantıyı kapattı — sorun değil.
        pass
    finally:
        try:
            await websocket.close()
        except RuntimeError:
            # Zaten kapanmışsa (örn. yukarıda break ile) tekrar kapatmaya
            # çalışmak hataya yol açabilir, sessizce yut.
            pass
