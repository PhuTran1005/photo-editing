"""Qt-side handle on the inference worker process."""

from __future__ import annotations

import multiprocessing as mp
import queue
import uuid

from PySide6.QtCore import QObject, QTimer, Signal

from .. import netguard
from .worker import worker_main

# Engine states shown in the UI.
# READY means a model is loaded and idle; IDLE means the process runs without a loaded model.
STOPPED, STARTING, IDLE, LOADING, READY, BUSY, CANCELING = (
    "stopped", "starting", "idle", "loading", "ready", "busy", "canceling")


class EngineClient(QObject):
    stateChanged = Signal(str)
    phaseChanged = Signal(str)          # importing | loading
    loaded = Signal(dict)
    progress = Signal(dict)
    resultReady = Signal(dict)
    jobFinished = Signal(dict)          # {"job_id", "canceled"}
    jobFailed = Signal(dict)            # {"job_id", "category", "title", "message", "hint"}
    loadFailed = Signal(dict)
    warning = Signal(dict)
    probed = Signal(dict)
    parsed = Signal(dict)              # {"request_id", "labels", "tag"}
    parseFailed = Signal(dict)
    netEvent = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ctx = mp.get_context("spawn")
        self._proc = None
        self._cmd_q = None
        self._evt_q = None
        self._cancel = None
        self._state = STOPPED
        self._loaded_key: str | None = None
        self._loading_key: str | None = None
        self._info: dict | None = None
        self._native_res: int | None = None
        self._job: str | None = None
        self._job_key: str | None = None
        self._failed_jobs: set[str] = set()
        self._pid: int | None = None
        self._guard_ok: bool | None = None
        self._expect_exit = False
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._poll)

    # -- properties --------------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    @property
    def info(self) -> dict | None:
        return self._info

    @property
    def pid(self) -> int | None:
        return self._pid if self.alive else None

    @property
    def guard_active(self) -> bool | None:
        return self._guard_ok

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    @property
    def busy(self) -> bool:
        return self._job is not None

    @property
    def loaded_key(self) -> str | None:
        return self._loaded_key

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.stateChanged.emit(state)

    # -- process management ------------------------------------------------------
    def _ensure_process(self) -> None:
        if self.alive:
            return
        self._cmd_q = self._ctx.Queue()
        self._evt_q = self._ctx.Queue()
        # Never let interpreter exit wait for commands the worker will not read (e.g. after it was stopped
        # mid-load with a large image still in the pipe).
        self._cmd_q.cancel_join_thread()
        self._evt_q.cancel_join_thread()
        self._cancel = self._ctx.Event()
        self._proc = self._ctx.Process(target=worker_main, args=(self._cmd_q, self._evt_q, self._cancel),
                                       name="lps-engine", daemon=True)
        self._expect_exit = False
        self._proc.start()
        self._loaded_key = None
        self._loading_key = None
        self._timer.start()
        self._set_state(STARTING)

    def _send(self, cmd: dict) -> None:
        self._ensure_process()
        self._cmd_q.put(cmd)

    def load(self, cfg: dict) -> None:
        key = cfg["key"]
        if self.alive and (self._loaded_key == key or self._loading_key == key):
            return
        self._send({"type": "load", **cfg})
        self._loading_key = key
        if not self._job:
            self._set_state(LOADING)

    def generate(self, cfg: dict, job: dict) -> str:
        job_id = uuid.uuid4().hex[:10]
        self.load(cfg)
        self._cancel.clear()
        self._send({"type": "generate", "job_id": job_id, **job})
        self._job = job_id
        self._job_key = cfg["key"]
        self._set_state(BUSY if self._loaded_key == cfg["key"] else LOADING)
        return job_id

    def cancel(self) -> None:
        if not self._job:
            return
        self._cancel.set()
        self._set_state(CANCELING)
        if self._loaded_key != self._job_key:
            # The job's model is still loading, which can't be interrupted cooperatively: stop the process
            # after a grace period (also when another model was loaded before).
            job = self._job
            QTimer.singleShot(1200, lambda: self._force_cancel(job))

    def _force_cancel(self, job_id: str) -> None:
        if self._job != job_id:
            return
        self._kill()
        self._job = None
        self.jobFinished.emit({"job_id": job_id, "canceled": True})
        self._set_state(STOPPED)

    def probe(self) -> None:
        self._send({"type": "probe"})

    def parse(self, image, parser_path: str, device: str = "auto", tag=None) -> str:
        """Portrait analysis (face parts / hair / clothes / background labels) in the engine process."""
        request_id = uuid.uuid4().hex[:10]
        self._send({"type": "parse", "request_id": request_id, "image": image, "parser_path": parser_path,
                    "device": device, "tag": tag})
        return request_id

    def unload(self) -> None:
        if self.alive and not self._job:
            self._cmd_q.put({"type": "unload"})
        self._loaded_key = None
        self._loading_key = None
        self._info = None
        if not self._job:
            self._set_state(IDLE if self.alive else STOPPED)

    def invalidate(self, key: str | None) -> None:
        """Drop the loaded model if it no longer matches the configuration."""
        if self._loaded_key and self._loaded_key != key and not self._job:
            self.unload()

    def _kill(self) -> None:
        self._expect_exit = True
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.join(2)
                if self._proc.is_alive():
                    self._proc.kill()
            except Exception:
                pass
        self._proc = None
        for q in (self._cmd_q, self._evt_q):
            if q is not None:
                try:
                    q.cancel_join_thread()
                    q.close()
                except Exception:
                    pass
        self._cmd_q = None
        self._evt_q = None
        self._loaded_key = None
        self._loading_key = None
        self._info = None
        self._pid = None
        self._timer.stop()

    def shutdown(self) -> None:
        if self._proc is None:
            return
        self._expect_exit = True
        try:
            if self._job:
                self._cancel.set()
            self._cmd_q.put({"type": "shutdown"})
            self._proc.join(3)
        except Exception:
            pass
        self._kill()
        self._set_state(STOPPED)

    # -- event pump --------------------------------------------------------------
    def _poll(self) -> None:
        q = self._evt_q
        if q is not None:
            for _ in range(200):
                try:
                    event = q.get_nowait()
                except (queue.Empty, EOFError, OSError, ValueError):
                    break
                self._handle(event)
                if self._evt_q is not q:  # a handler stopped the engine
                    break
        if self._proc is not None and not self._proc.is_alive() and not self._expect_exit:
            code = self._proc.exitcode
            self._kill()
            self._loaded_key = None
            self._loading_key = None
            self._info = None
            self._pid = None
            hint = ("macOS may have stopped it for using too much memory. Close other apps or turn on Memory saver."
                    if code in (-9, 137) else "Try again; if it repeats, run the offline self-check in Settings.")
            err = {"job_id": self._job, "category": "crashed", "title": "The local engine stopped unexpectedly",
                   "message": f"Engine process exited with code {code}.", "hint": hint}
            if self._job:
                self._job = None
                self.jobFailed.emit(err)
            self._set_state(STOPPED)

    def _handle(self, ev: dict) -> None:
        kind = ev.get("type")
        if kind == "hello":
            self._pid = ev.get("pid")
            self._guard_ok = bool(ev.get("guard"))
            if self._state == STARTING:
                self._set_state(LOADING if (self._loading_key or self._job) else IDLE)
        elif kind == "phase":
            if self._state not in (CANCELING,):
                self._set_state(LOADING)
            self.phaseChanged.emit(ev.get("phase", "loading"))
        elif kind == "loaded":
            self._loaded_key = ev.get("key")
            self._loading_key = None
            self._info = dict(ev.get("info") or {})
            self._native_res = ev.get("native_res")
            self.loaded.emit(self._info)
            if self._state != CANCELING:
                self._set_state(BUSY if self._job else READY)
        elif kind == "unloaded":
            pass
        elif kind == "progress":
            if ev.get("job_id") == self._job:
                self.progress.emit(ev)
        elif kind == "result":
            if ev.get("job_id") == self._job:
                self.resultReady.emit(ev)
        elif kind == "warning":
            self.warning.emit(ev)
        elif kind == "done":
            if ev.get("job_id") == self._job:
                self._job = None
                self._set_state(READY if self._loaded_key else IDLE)
                self.jobFinished.emit(ev)
        elif kind == "probe":
            self.probed.emit(ev)
        elif kind == "parsed":
            self.parsed.emit(ev)
        elif kind == "net":
            netguard.record_external(ev.get("event", {}))
            self.netEvent.emit(ev.get("event", {}))
        elif kind == "error":
            job_id = ev.get("job_id")
            if ev.get("cmd") == "load":
                self._loading_key = None
                self._loaded_key = None
                self._info = None
                self.loadFailed.emit(ev)
                if self._job:
                    failed = self._job
                    self._failed_jobs.add(failed)
                    self._job = None
                    self.jobFailed.emit({**ev, "job_id": failed})
                self._set_state(IDLE if self.alive else STOPPED)
                return
            if job_id and job_id in self._failed_jobs:
                self._failed_jobs.discard(job_id)
                return
            if job_id and job_id == self._job:
                self._job = None
                self._set_state(READY if self._loaded_key else IDLE)
                self.jobFailed.emit(ev)
            elif ev.get("cmd") == "probe":
                self.probed.emit({"info": {"error": ev.get("message")}})
            elif ev.get("cmd") == "parse":
                self.parseFailed.emit(ev)
