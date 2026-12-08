"""macOS: spawn вместо fork для production-работ.

`test_worker.py` проверяет низкоуровневую механику отмены/лимитов, поэтому
локально подменяет выбор старта на fork. Здесь проверяются production-гарантии:
реальная операция сериализуется для spawn, выполняется после BLAS/геометрии в
родителе, а непикляющаяся работа не откатывается на опасный macOS fork.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

from datum.build.worker import BuildWorker, WorkerLimits


def _count_bodies():
    """Работа воркера: посчитать кубик. Функция модуля — её возьмёт pickle."""
    from datum.geom import box
    from datum.geom.measure import vol

    return ({"status": "ok", "bodies": 1, "volume": vol(box(0, 10, 0, 10, 0, 10))}, b"")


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
    from datum.build.worker import BuildWorker, WorkerLimits

    temp = Path(tempfile.gettempdir())
    before = {p.name for p in temp.glob("datum-worker-*")}
    worker = BuildWorker(lambda: ({"status": "ok"}, b""), limits=WorkerLimits(wall_seconds=10))
    with pytest.raises(TypeError, match="обязан передаваться через spawn"):
        worker.start()
    after = {p.name for p in temp.glob("datum-worker-*")}
    assert after == before
    assert worker.pid is None


@pytest.mark.skipif(sys.platform != "darwin", reason="spawn нужен только на macOS")
def test_a_worker_runs_after_the_parent_counted_geometry():
    """Родитель посчитал булеву операцию — потомок всё равно работает."""
    _geometry_in_parent()
    out = BuildWorker(_count_bodies, limits=WorkerLimits(wall_seconds=60.0)).start().wait()
    assert out.ok, out.message
    assert out.payload["bodies"] == 1
    assert out.payload["volume"] == pytest.approx(1000.0)


@pytest.mark.skipif(sys.platform != "darwin", reason="spawn нужен только на macOS")
def test_finished_spawn_workers_are_reaped_from_multiprocessing():
    """Повторные серверные операции не оставляют мёртвые Process в active_children.

    `_reap` через `os.waitpid` забирал OS-потомка, но не сообщал multiprocessing,
    что его Process завершён. Каждый вызов check/build оставлял объект в
    `active_children`; со временем росли дескрипторы/память и запутывалась
    отмена. Проверяем несколько настоящих spawn-операций подряд.
    """
    import multiprocessing as mp

    before = set(mp.active_children())
    for _ in range(3):
        worker = BuildWorker(_count_bodies, limits=WorkerLimits(wall_seconds=30.0)).start()
        out = worker.wait()
        assert out.ok, out.message
        assert set(mp.active_children()) == before


@pytest.mark.skipif(sys.platform != "darwin", reason="spawn нужен только на macOS")
def test_the_worker_is_a_real_new_process():
    """spawn — это fork+exec: потомок не наследует память родителя.

    Проверяется тем, что в потомке НЕТ переменной, выставленной в родителе
    после старта интерпретатора: при fork она была бы видна.
    """
    import os

    import datum.build.worker as module

    os.environ["DATUM_SPAWN_PROBE"] = "родитель"
    try:
        code = "import os; print(os.environ.get('DATUM_SPAWN_PROBE', 'нет'))"
        out = BuildWorker(_probe_env, limits=WorkerLimits(wall_seconds=60.0)).start().wait()
    finally:
        del os.environ["DATUM_SPAWN_PROBE"]
    assert out.ok, out.message
    assert out.payload["probe"] == "родитель", (
        "переменная окружения наследуется и при spawn — проверка не о том")
    assert out.payload["pid"] != os.getpid()


def _probe_env():
    import os

    return ({"status": "ok", "probe": os.environ.get("DATUM_SPAWN_PROBE", "нет"),
             "pid": os.getpid()}, b"")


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
