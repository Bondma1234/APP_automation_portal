"""按 adb serial 的公平互斥队列：进程内 FIFO + 主机级跨进程文件锁。"""
from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from collections import defaultdict, deque
from contextlib import contextmanager
from pathlib import Path

_condition = threading.Condition()
_queues: dict[str, deque[str]] = defaultdict(deque)
_active: dict[str, str] = {}
_quarantined: dict[str, str] = {}
_LOCK_ROOT = Path(tempfile.gettempdir()) / "jdo_automation_portal_device_locks"


def _open_global_lock(serial: str):
    """打开 serial 对应的主机级锁文件；不同 DATA_DIR/端口仍会命中同一把锁。"""
    _LOCK_ROOT.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(serial.encode("utf-8")).hexdigest()
    handle = open(_LOCK_ROOT / f"{digest}.lock", "a+b")
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
    return handle


def _try_global_lock(handle) -> bool:
    """非阻塞获取 1 字节文件锁；锁随进程崩溃由操作系统自动释放。"""
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (BlockingIOError, OSError):
        return False


def _release_global_lock(handle) -> None:
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class QueueCancelled(RuntimeError):
    """等待设备锁期间收到取消信号。"""


class DeviceQuarantined(RuntimeError):
    """上一个进程树未确认退出，设备被安全隔离。"""


def quarantine(serial: str, reason: str) -> None:
    """隔离 serial 并唤醒所有等待者；服务重启会清空进程内隔离状态。"""
    with _condition:
        _quarantined[serial] = reason
        _condition.notify_all()


def snapshot() -> dict[str, str]:
    with _condition:
        states = {serial: "running" for serial in _active}
        for serial, queue in _queues.items():
            if queue and serial not in states:
                states[serial] = "queued"
        states.update({serial: "quarantined" for serial in _quarantined})
        return states


@contextmanager
def acquire(serial: str, token: str, on_wait=None, cancel_event=None):
    """同 serial 串行；不同 serial 可并行，按入队顺序公平唤醒。

    取消必须在条件锁内原子移除 token，避免已经显示“已取消”的任务随后又
    获得设备锁并启动预检。运行中的持有者仍只在 ``finally`` 释放设备。
    """
    acquired = False
    global_acquired = False
    lock_handle = _open_global_lock(serial)
    try:
        with _condition:
            if cancel_event is not None and cancel_event.is_set():
                raise QueueCancelled(token)
            if serial in _quarantined:
                raise DeviceQuarantined(_quarantined[serial])
            queue = _queues[serial]
            queue.append(token)
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise QueueCancelled(token)
                    if serial in _quarantined:
                        raise DeviceQuarantined(_quarantined[serial])
                    is_head = bool(queue) and queue[0] == token
                    if serial not in _active and is_head and _try_global_lock(lock_handle):
                        global_acquired = True
                        # 消除“取消请求”和“出队拿锁”同时发生的竞态。
                        if cancel_event is not None and cancel_event.is_set():
                            raise QueueCancelled(token)
                        if serial in _quarantined:
                            raise DeviceQuarantined(_quarantined[serial])
                        queue.popleft()
                        _active[serial] = token
                        acquired = True
                        break
                    if on_wait:
                        position = list(queue).index(token) + (1 if serial in _active else 0)
                        # 外部进程持锁时本进程看不到 active，队首仍应展示“前方 1 个任务”。
                        on_wait(max(1, position))
                    _condition.wait(timeout=0.2)
            except BaseException:
                if token in queue:
                    queue.remove(token)
                if not queue:
                    _queues.pop(serial, None)
                _condition.notify_all()
                raise
        try:
            yield
        finally:
            # 先释放主机锁、再唤醒本进程队列，避免下一个任务越过跨进程保护。
            if global_acquired:
                _release_global_lock(lock_handle)
                global_acquired = False
            with _condition:
                if acquired and _active.get(serial) == token:
                    _active.pop(serial, None)
                if not _queues.get(serial):
                    _queues.pop(serial, None)
                _condition.notify_all()
    finally:
        if global_acquired:
            _release_global_lock(lock_handle)
        lock_handle.close()
