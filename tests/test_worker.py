"""
Worker/sandbox mantığı için birim testleri. Docker, Postgres ve Redis'e
hiç dokunmaz: Docker client'ı ve DB oturumu sahte nesnelerle değiştirilir.
"""
import base64
from types import SimpleNamespace
from unittest.mock import MagicMock

import docker
import pytest

import worker
from models import SubmissionStatus

# --------------------------------------------------------------------------
# Yardımcılar
# --------------------------------------------------------------------------


class FakeSession:
    """SessionLocal() yerine geçen, tek bir kaydı tutan sahte DB oturumu."""

    def __init__(self, record):
        self.record = record
        self.commits = 0
        self.published = []  # her bildirim anındaki commit edilmiş durum
        self.committed_status = None
        self.closed = False

    def query(self, *_):
        return self

    def filter(self, *_):
        return self

    def first(self):
        return self.record

    def commit(self):
        self.commits += 1
        self.committed_status = self.record.status

    def close(self):
        self.closed = True


def make_record():
    return SimpleNamespace(status=SubmissionStatus.PENDING, output=None)


@pytest.fixture
def db(monkeypatch):
    session = FakeSession(make_record())
    monkeypatch.setattr(worker, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        worker.events,
        "publish_change",
        lambda task_id: session.published.append(session.committed_status),
    )
    return session


def run_task(language="python", code="print(1)"):
    worker.run_code_in_sandbox("task-1", language, code)


# --------------------------------------------------------------------------
# _normalize_php_code
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code, expected",
    [
        ("echo 1;", "echo 1;"),
        ("<?php echo 1;", "echo 1;"),
        ("<?php echo 1; ?>", "echo 1;"),
        ("<? echo 1; ?>", "echo 1;"),
        ("  <?PHP\n echo 1;\n?>  ", "echo 1;"),
    ],
)
def test_normalize_php_code(code, expected):
    assert worker._normalize_php_code(code) == expected


# --------------------------------------------------------------------------
# _build_run_command (saf fonksiyon)
# --------------------------------------------------------------------------


def test_interpreted_command_passes_code_as_single_argument():
    evil = "print(1); import os; os.system('rm -rf /')"
    image, command = worker._build_run_command("python", evil)
    assert image == "python:3.9-slim"
    # Kod shell'e girmez: tek bir argv öğesi olarak yorumlayıcıya gider.
    assert command == ["timeout", "2", "python", "-c", evil]


def test_php_tags_are_stripped_in_command():
    _, command = worker._build_run_command("php", "<?php echo 'hi'; ?>")
    assert command[-1] == "echo 'hi';"
    assert command[:4] == ["timeout", "2", "php", "-r"]


def test_compiled_command_encodes_source_as_base64():
    code = 'int main(){ puts("a\'b; rm -rf /"); }'
    _, command = worker._build_run_command("c", code)
    assert command[:2] == ["sh", "-c"]
    script = command[2]
    encoded = base64.b64encode(code.encode()).decode()
    assert encoded in script
    # Ham kullanıcı kodu shell metnine sızmamalı.
    assert "rm -rf" not in script
    assert "gcc main.c -o program" in script
    assert script.endswith("timeout 2 ./program")


def test_java_uses_longer_timeout_and_main_filename():
    _, command = worker._build_run_command("java", "public class Main {}")
    script = command[2]
    assert "base64 -d > Main.java" in script
    assert "javac Main.java" in script
    assert script.endswith("timeout 4 java Main")


def test_go_has_no_separate_compile_step():
    _, command = worker._build_run_command("go", "package main")
    script = command[2]
    assert "go run main.go" in script
    assert "&&" in script and "gcc" not in script and "javac" not in script


@pytest.mark.parametrize("language", sorted(worker.SUPPORTED_LANGUAGES))
def test_every_language_builds_a_command(language):
    image, command = worker._build_run_command(language, "x")
    assert image == worker.LANGUAGE_CONFIG[language]["image"]
    assert isinstance(command, list) and command


# --------------------------------------------------------------------------
# _run_hardened_container (sahte Docker client)
# --------------------------------------------------------------------------


@pytest.fixture
def fake_docker(monkeypatch):
    container = MagicMock()
    container.wait.return_value = {"StatusCode": 0}
    container.logs.return_value = b"ok"
    container.attrs = {"State": {"OOMKilled": False}}
    client = MagicMock()
    client.containers.run.return_value = container
    monkeypatch.setattr(worker, "_get_docker_client", lambda: client)
    return client, container


def test_container_is_started_with_hardening_options(fake_docker):
    client, container = fake_docker
    exit_code, logs, oom_killed = worker._run_hardened_container("python", ["echo"])

    kwargs = client.containers.run.call_args.kwargs
    assert kwargs["network_disabled"] is True
    assert kwargs["read_only"] is True
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["security_opt"] == ["no-new-privileges"]
    assert kwargs["user"] == "nobody"
    assert kwargs["pids_limit"] == worker.PIDS_LIMIT
    assert kwargs["mem_limit"] == kwargs["memswap_limit"]
    assert "/tmp" in kwargs["tmpfs"]
    assert (exit_code, logs, oom_killed) == (0, b"ok", False)
    container.remove.assert_called_once_with(force=True)


def test_language_specific_limits_override_defaults(fake_docker):
    client, _ = fake_docker
    worker._run_hardened_container("go", ["x"])
    kwargs = client.containers.run.call_args.kwargs
    assert kwargs["mem_limit"] == "256m"
    assert kwargs["pids_limit"] == 128
    assert kwargs["environment"]["GOMAXPROCS"] == "1"


@pytest.mark.parametrize("setting, expected", [("", None), ("runsc", "runsc")])
def test_container_runtime_is_configurable(fake_docker, monkeypatch, setting, expected):
    client, _ = fake_docker
    monkeypatch.setattr(worker.settings, "container_runtime", setting)
    worker._run_hardened_container("python", ["x"])
    assert client.containers.run.call_args.kwargs["runtime"] == expected


def test_oom_flag_is_read_from_container_state(fake_docker):
    _, container = fake_docker
    container.attrs = {"State": {"OOMKilled": True}}
    assert worker._run_hardened_container("python", ["x"])[2] is True


def test_host_side_timeout_kills_and_removes_container(fake_docker):
    _, container = fake_docker
    container.wait.side_effect = Exception("read timeout")

    with pytest.raises(TimeoutError):
        worker._run_hardened_container("python", ["x"])

    container.kill.assert_called_once()
    container.remove.assert_called_once_with(force=True)


# --------------------------------------------------------------------------
# run_code_in_sandbox: sonuç -> durum eşlemesi
# --------------------------------------------------------------------------


def stub_container(monkeypatch, exit_code, logs=b"", oom_killed=False):
    monkeypatch.setattr(
        worker, "_run_hardened_container", lambda language, command: (exit_code, logs, oom_killed)
    )


def test_success(db, monkeypatch):
    stub_container(monkeypatch, 0, b"  hello\n")
    run_task()
    assert db.record.status == SubmissionStatus.SUCCESS
    assert db.record.output == "hello"
    assert db.closed


def test_each_status_change_is_published_after_commit(db, monkeypatch):
    stub_container(monkeypatch, 0, b"ok")
    run_task()
    assert db.published == [SubmissionStatus.PROCESSING, SubmissionStatus.SUCCESS]


@pytest.mark.parametrize("exit_code", [124, 137, 143])
def test_timeout_exit_codes(db, monkeypatch, exit_code):
    stub_container(monkeypatch, exit_code)
    run_task()
    assert db.record.status == SubmissionStatus.TIMEOUT


@pytest.mark.parametrize("language, limit", [("python", worker.MEM_LIMIT), ("java", "256m")])
def test_oom_is_reported_as_memory_error_not_timeout(db, monkeypatch, language, limit):
    stub_container(monkeypatch, 137, b"once", oom_killed=True)
    run_task(language=language)
    assert db.record.status == SubmissionStatus.COMPILE_OR_RUNTIME_ERROR
    assert f"Bellek sınırı aşıldı ({limit})" in db.record.output
    assert db.record.output.endswith("once")


def test_nonzero_exit_is_runtime_error_with_output(db, monkeypatch):
    stub_container(monkeypatch, 1, b"Traceback: boom")
    run_task()
    assert db.record.status == SubmissionStatus.COMPILE_OR_RUNTIME_ERROR
    assert db.record.output == "Traceback: boom"


def test_nonzero_exit_without_output_mentions_exit_code(db, monkeypatch):
    stub_container(monkeypatch, 2, b"")
    run_task()
    assert db.record.status == SubmissionStatus.COMPILE_OR_RUNTIME_ERROR
    assert "2 exit koduyla" in db.record.output


def test_long_output_is_truncated(db, monkeypatch):
    stub_container(monkeypatch, 0, b"a" * (worker.MAX_OUTPUT_CHARS + 500))
    run_task()
    assert db.record.output.endswith("[çıktı kesildi]")
    assert len(db.record.output) < worker.MAX_OUTPUT_CHARS + 50


def test_invalid_utf8_output_does_not_crash(db, monkeypatch):
    stub_container(monkeypatch, 0, b"\xff\xfeok")
    run_task()
    assert db.record.status == SubmissionStatus.SUCCESS
    assert "ok" in db.record.output


def test_nul_bytes_in_output_are_replaced(db, monkeypatch):
    """PostgreSQL NUL kabul etmez; kalırsa commit patlar, kayıt PROCESSING'de takılır."""
    stub_container(monkeypatch, 0, b"a\x00b")
    run_task()
    assert db.record.status == SubmissionStatus.SUCCESS
    assert db.record.output == "a\ufffdb"


def test_unsupported_language_is_rejected_without_docker(db, monkeypatch):
    called = MagicMock()
    monkeypatch.setattr(worker, "_run_hardened_container", called)
    run_task(language="brainfck-9000")
    assert db.record.status == SubmissionStatus.UNSUPPORTED_LANGUAGE
    called.assert_not_called()
    assert db.closed


def test_host_timeout_error_maps_to_timeout(db, monkeypatch):
    def boom(language, command):
        raise TimeoutError("host timeout")

    monkeypatch.setattr(worker, "_run_hardened_container", boom)
    run_task()
    assert db.record.status == SubmissionStatus.TIMEOUT
    assert db.record.output == "host timeout"


@pytest.mark.parametrize(
    "error, expected_text",
    [
        (docker.errors.ImageNotFound("no image"), "Sandbox imajı bulunamadı"),
        (docker.errors.APIError("daemon down"), "Docker API hatası"),
        (RuntimeError("beklenmeyen"), "beklenmeyen"),
    ],
)
def test_docker_failures_map_to_system_error(db, monkeypatch, error, expected_text):
    def boom(language, command):
        raise error

    monkeypatch.setattr(worker, "_run_hardened_container", boom)
    run_task()
    assert db.record.status == SubmissionStatus.SYSTEM_ERROR
    assert expected_text in db.record.output
    assert db.closed


def test_missing_record_is_ignored(monkeypatch):
    session = FakeSession(None)
    monkeypatch.setattr(worker, "SessionLocal", lambda: session)
    called = MagicMock()
    monkeypatch.setattr(worker, "_run_hardened_container", called)
    run_task()
    called.assert_not_called()
    assert session.closed
