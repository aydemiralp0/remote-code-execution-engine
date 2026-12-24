import asyncio
import datetime
import uuid

from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

import events
from database import SessionLocal
from models import STATUS_DISPLAY_TR, ApiKey, CodeSubmission, SubmissionStatus
from security import find_active_api_key, get_db, rate_limit_submit, require_api_key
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

# WebSocket sonucu Redis bildirimi gelince okur; bildirim kaybolursa diye
# ayrıca bu aralıkla (saniye) DB'ye bakar.
WS_FALLBACK_INTERVAL_SEC = 5

# WebSocket açıldıktan sonra istemcinin API anahtarını göndermesi için süre.
WS_AUTH_TIMEOUT_SEC = 5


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


def _owned_submissions(db: Session, owner: str):
    """
    Sadece bu sahibe ait gönderimler. Filtre anahtara değil sahibe göre: aynı
    kişinin farklı anahtarları (laptop, ci...) aynı geçmişi görür, anahtar
    iptal edilip yenilense de geçmiş kaybolmaz.
    """
    owner_keys = select(ApiKey.id).where(ApiKey.owner == owner)
    return db.query(CodeSubmission).filter(CodeSubmission.api_key_id.in_(owner_keys))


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
    # Rate limit önce çalışır, böylece hatalı anahtar denemeleri de sayılır.
    dependencies=[Depends(rate_limit_submit)],
)
def submit_code(
    request: CodeRequest,
    api_key: ApiKey = Depends(require_api_key),
    db: Session = Depends(get_db),
):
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
        api_key_id=api_key.id,
    )
    db.add(yeni_kayit)
    db.commit()

    run_code_in_sandbox.apply_async(args=[task_id, request.language, request.code], task_id=task_id)

    return SubmitResponse(task_id=task_id, message="Kod veritabanına kaydedildi ve kuyruğa alındı.")


@app.get("/result/{task_id}", response_model=ResultResponse)
def get_result(
    task_id: str,
    api_key: ApiKey = Depends(require_api_key),
    db: Session = Depends(get_db),
):
    kayit = _owned_submissions(db, api_key.owner).filter(CodeSubmission.id == task_id).first()

    # Başkasının kaydı için de 404: 403 dönmek kaydın var olduğunu açık ederdi.
    if not kayit:
        raise HTTPException(status_code=404, detail="Bilet numarası bulunamadı.")

    return _to_result_response(kayit)


@app.get("/history", response_model=list[HistoryItem])
def get_history(
    limit: int = Query(default=20, ge=1),
    api_key: ApiKey = Depends(require_api_key),
    db: Session = Depends(get_db),
):
    """Anahtar sahibinin son gönderimlerini, en yeniden en eskiye doğru döner."""
    kayitlar = (
        _owned_submissions(db, api_key.owner)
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


def _find_owner_sync(plain_key: str) -> str | None:
    db = SessionLocal()
    try:
        record = find_active_api_key(db, plain_key)
        return record.owner if record else None
    finally:
        db.close()


async def _authenticate_websocket(websocket: WebSocket) -> str | None:
    """
    İlk mesajdan ({"api_key": "..."}) anahtar sahibini bulur; geçersizse None.

    Tarayıcı WebSocket açarken özel başlık gönderemiyor. Anahtarı URL'ye koymak
    ise onu Nginx/uvicorn erişim loglarına yazdırırdı, bu yüzden ilk mesajda
    bekliyoruz.
    """
    try:
        message = await asyncio.wait_for(websocket.receive_json(), WS_AUTH_TIMEOUT_SEC)
    except (asyncio.TimeoutError, ValueError, KeyError):
        # Zamanında gelmedi, JSON değil ya da metin yerine binary geldi.
        return None

    plain_key = message.get("api_key") if isinstance(message, dict) else None
    if not isinstance(plain_key, str) or not plain_key:
        return None
    return await run_in_threadpool(_find_owner_sync, plain_key)


def _fetch_result_sync(task_id: str, owner: str):
    """Senkron DB sorgusu; run_in_threadpool ile async event loop'u bloklamadan çağrılır."""
    db = SessionLocal()
    try:
        kayit = _owned_submissions(db, owner).filter(CodeSubmission.id == task_id).first()
        if not kayit:
            return None
        return _to_result_response(kayit), kayit.status
    finally:
        db.close()


async def _relay_status(websocket: WebSocket, task_id: str, owner: str, wait_for_change):
    """Nihai duruma ulaşana kadar her durum değişikliğini client'a gönderir."""
    last_sent_status = None
    while True:
        result = await run_in_threadpool(_fetch_result_sync, task_id, owner)
        if result is None:
            await websocket.send_json({"error": "Bilet numarası bulunamadı."})
            return

        response, raw_status = result
        if raw_status != last_sent_status:
            await websocket.send_json(response.model_dump())
            last_sent_status = raw_status
        if raw_status in TERMINAL_STATUSES:
            return

        await wait_for_change(WS_FALLBACK_INTERVAL_SEC)


async def _wait_for_disconnect(websocket: WebSocket):
    while (await websocket.receive())["type"] != "websocket.disconnect":
        pass


@app.websocket("/ws/{task_id}")
async def websocket_result(websocket: WebSocket, task_id: str):
    """
    Frontend, /submit'ten aldığı task_id ile bu endpoint'e bağlanır ve ilk
    mesaj olarak API anahtarını gönderir (bkz. _authenticate_websocket).
    Worker her durum değişikliğinde Redis'e bildirim yayınlar; sunucu bildirimi
    alınca sonucu DB'den okuyup client'a JSON olarak gönderir. Nihai duruma
    ulaşınca bağlantıyı kapatır.
    """
    await websocket.accept()

    try:
        owner = await _authenticate_websocket(websocket)
        if owner is None:
            await websocket.send_json({"error": "Geçersiz veya eksik API anahtarı."})
            await websocket.close(code=1008)
            return

        # Sıra önemli: önce abone ol, sonra DB'yi oku (_relay_status). Tersi
        # yapılırsa ikisinin arasında biten işin bildirimi kaçar.
        async with events.listen(task_id) as wait_for_change:
            relay = asyncio.create_task(_relay_status(websocket, task_id, owner, wait_for_change))
            # Bildirim beklerken istemci ayrılırsa aboneliği hemen bırakmak için.
            gone = asyncio.create_task(_wait_for_disconnect(websocket))
            try:
                await asyncio.wait({relay, gone}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (relay, gone):
                    task.cancel()
                results = await asyncio.gather(relay, gone, return_exceptions=True)
            if isinstance(results[0], Exception):
                raise results[0]

    except WebSocketDisconnect:
        # Kullanıcı sayfadan ayrıldı / bağlantıyı kapattı — sorun değil.
        pass
    finally:
        try:
            await websocket.close()
        except (RuntimeError, WebSocketDisconnect):
            # Zaten kapanmışsa (biz ya da istemci kapattı) tekrar kapatmaya
            # çalışmak hataya yol açar, yut.
            pass
