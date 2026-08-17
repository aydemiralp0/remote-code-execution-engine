from celery import Celery
import docker

celery = Celery(
    __name__,
    broker="redis://localhost:6379/0",
    backend="redis://localhost:6379/0"
)

client = docker.from_env()

@celery.task
def run_code_in_sandbox(language: str,code :str):
    if language != "python":
        return {"status":"error","output": "Currently ,Python is only supported"}

    try:
        outcome = client.containers.run(
            "python:3.9-slim",
            command=["python","-c",code],
            remove=True,
            mem_limit="128m"
        )
        return {"status":"succes","output":outcome.decode("utf-8").strip()}

    except docker.errors.ContainerError as e:
        error_text = e.stderr.decode("utf-8") if e.stderr else str(e)
        return {"status":"error","output":error_text}
    except Exception as e:
        return {"status":"error","output":str(e)}