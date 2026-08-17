from fastapi import FastAPI
from pydantic import BaseModel
from worker import run_code_in_sandbox, celery

app = FastAPI(title="Remote Code Execution Engine (Asenkron)")


class CodeRequest(BaseModel):
    language: str
    code: str


@app.post("/submit")
def submit_code(request: CodeRequest):
    # .delay() komutu sihirli kelimedir: İşlemi bekletmeden anında Redis kuyruğuna atar
    task = run_code_in_sandbox.delay(request.language, request.code)

    # Kullanıcıya Docker'ı beklemeden anında bilet (Task ID) dönüyoruz
    return {"task_id": task.id, "message": "Kod bekleme salonuna alındı."}


@app.get("/result/{task_id}")
def get_result(task_id: str):
    # Kullanıcı bilet numarasıyla gelip sonucunu soruyor
    task_result = celery.AsyncResult(task_id)

    if task_result.ready():
        return {"status": "Tamamlandı", "result": task_result.result}
    else:
        return {"status": "İşleniyor", "message": "Kod hala kuyrukta veya çalışıyor..."}