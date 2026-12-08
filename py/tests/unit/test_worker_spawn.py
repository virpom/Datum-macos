"""Изолированные вычисления на macOS запускаются в чистом интерпретаторе."""

from __future__ import annotations

import os
import subprocess
import sys
from functools import partial
import tempfile
from pathlib import Path

import pytest

from datum.build.worker import BuildWorker, WorkerLimits


def _geometry_in_parent() -> None:
    """Та самая подготовка, после которой fork ломается."""
    from datum.geom import box, diff
    from datum.geom.measure import vol

    vol(diff(box(0, 10, 0, 20, 0, 5), [box(2, 8, 2, 18, 3, 6)]))


@pytest.mark.skipif(sys.platform != "darwin", reason="spawn нужен только на macOS")
def test_an_unpicklable_job_fails_closed_without_leaking_files():
    """На macOS непикляющаяся работа не откатывается на fork и чистит temp.

    Иначе скрытая лямбда в новом production-вызове снова включает опасный fork
    после Accelerate, а отказ сериализации оставляет каталог результата.
    """
    temp = Path(tempfile.gettempdir())
    before = {p.name for p in temp.glob("datum-worker-*")}
    worker = BuildWorker(lambda: ({"status": "ok"}, b""), limits=WorkerLimits(wall_seconds=10))
    with pytest.raises(TypeError, match="обязан передаваться через spawn"):
        worker.start()
    after = {p.name for p in temp.glob("datum-worker-*")}
    assert after == before
    assert worker.pid is None


@pytest.mark.skipif(sys.platform != "darwin", reason="spawn нужен только на macOS")
def test_a_production_job_runs_after_the_parent_counted_geometry():
    """Production partial от модуля запускается после BLAS в родителе.

    Используем то же тело задания, что и сервер.
    """
    from datum.server.jobs import _run_job_body

    _geometry_in_parent()
    fn = partial(_run_job_body, "datum_status", {}, None)
    out = BuildWorker(fn, limits=WorkerLimits(wall_seconds=60.0)).start().wait()
    assert out.ok, out.message
    assert isinstance(out.payload.get("result"), dict)
    assert "error" not in out.payload["result"]


@pytest.mark.skipif(sys.platform != "darwin", reason="spawn нужен только на macOS")
def test_finished_workers_are_reaped():
    from datum.server.jobs import _run_job_body

    for _ in range(3):
        worker = BuildWorker(partial(_run_job_body, "datum_status", {}, None)).start()
        pid = worker.pid
        assert worker.wait().ok
        with pytest.raises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)


@pytest.mark.skipif(sys.platform != "darwin", reason="spawn нужен только на macOS")
def test_clean_worker_does_not_rerun_callers_main(tmp_path):
    marker = tmp_path / "main.txt"
    script = tmp_path / "run.py"
    script.write_text(f"""
from pathlib import Path
from functools import partial
from datum.build.worker import run_in_worker
from datum.server.jobs import _run_job_body
with Path({str(marker)!r}).open('a') as f:
    f.write('main\\n')
out = run_in_worker(partial(_run_job_body, 'datum_status', {{}}, None))
assert out.ok, out.message
""", encoding="utf-8")
    subprocess.run([sys.executable, str(script)], check=True, timeout=30)
    assert marker.read_text() == "main\n"


def test_unpicklable_job_never_forks_on_macos(monkeypatch):
    """На macOS непиклящееся задание должно отказать до fork, а не падать в BLAS.

    У некоторых задач в родителе уже был прогрет Accelerate; после fork потомок
    падал SIGSEGV внутри libdispatch/cblas_dgemv. На Linux быстрый fork остаётся
    допустимым. Симулируем платформу и непиклящуюся лямбду, сам os.fork заменяем
    запретом — тест доказывает, что до него macOS-путь не доходит.
    """
    import datum.build.worker as module

    worker = module.BuildWorker(lambda: ({"status": "ok"}, b""))
    monkeypatch.setenv("DATUM_WORKER_SPAWN", "0")  # даже явный override не возвращает macOS fork
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(module.os, "fork", lambda: pytest.fail("macOS не должен делать fork"))
    with pytest.raises(TypeError, match="обязан передаваться через spawn"):
        worker._spawn(123)


def test_a_signal_does_not_reach_the_callers_process_group(monkeypatch):
    """Отмена не должна бить по группе ВЫЗЫВАЮЩЕГО.

    Своя группа появляется у потомка только после `setsid()`. До этого
    `getpgid(pid)` — группа родителя, и `killpg` по ней гасит не воркер, а
    приложение: у pytest это был весь прогон (SIGTERM), у окна — оно само.
    Проверяется без процессов: подменяем замер группы так, будто потомок ещё
    не ушёл в свою, и смотрим, куда пойдёт сигнал.
    """
    import os
    import signal

    import datum.build.worker as module

    sent: list[tuple[str, int]] = []
    own = os.getpgid(0)                              # своя группа — до подмены
    fake = 424242                                    # выдуманный pid потомка

    worker = module.BuildWorker(lambda: None)
    worker.pid = fake
    monkeypatch.setattr(module.os, "getpgid",
                        lambda pid: own if pid in (0, fake) else pid)
    monkeypatch.setattr(module.os, "kill", lambda pid, sig: sent.append(("kill", pid)))
    monkeypatch.setattr(module.os, "killpg", lambda pg, sig: sent.append(("killpg", pg)))

    worker._signal_group(signal.SIGTERM)

    assert sent == [("kill", fake)], (
        f"сигнал ушёл в {sent}: своя группа есть только после setsid, "
        f"до него killpg бьёт по вызывающему")
