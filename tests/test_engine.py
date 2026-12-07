"""The worker process: progress, results, cancellation and failure isolation (checklist 06, 07, 11)."""

import time

import numpy as np
import pytest

pytest.importorskip("PySide6")
from portrait_studio.engine.client import EngineClient  # noqa: E402


@pytest.fixture
def app(qapp):
    return qapp


def wait_until(app, predicate, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def demo_job(steps=10):
    img = np.full((512, 512, 3), 120, np.uint8)
    mask = np.zeros((512, 512), np.uint8)
    mask[300:, 100:400] = 255
    return {"image": img, "mask": mask, "res": 512, "prompt": "navy blazer", "negative_prompt": "",
            "steps": steps, "guidance": 7.5, "strength": 1.0, "seeds": [1, 2], "preview": True}


CFG = {"key": "demo", "engine": "demo", "demo_step_delay": 0.02}


def test_demo_engine_generates_and_reports_progress(app):
    client = EngineClient()
    events = {"progress": [], "results": [], "done": []}
    client.progress.connect(events["progress"].append)
    client.resultReady.connect(events["results"].append)
    client.jobFinished.connect(events["done"].append)
    client.generate(CFG, demo_job())
    assert wait_until(app, lambda: events["done"])
    assert not events["done"][0]["canceled"]
    assert len(events["results"]) == 2
    res = events["results"][0]["image"]
    assert res.shape == (512, 512, 3)
    assert np.array_equal(res[:280], demo_job()["image"][:280])  # far from the mask: unchanged
    assert events["progress"][-1]["step"] == events["progress"][-1]["total"] == 10
    assert any("preview" in p for p in events["progress"])
    client.shutdown()


def test_cancel_is_cooperative_and_keeps_engine_loaded(app):
    client = EngineClient()
    done, results = [], []
    client.jobFinished.connect(done.append)
    client.resultReady.connect(results.append)
    client.generate(CFG, demo_job(steps=200))
    assert wait_until(app, lambda: client.state == "busy")
    wait_until(app, lambda: False, timeout=0.3)
    client.cancel()
    assert wait_until(app, lambda: done, timeout=10)
    assert done[0]["canceled"] and not results
    assert client.state == "ready" and client.alive
    client.shutdown()


def test_worker_crash_is_reported_not_fatal(app):
    client = EngineClient()
    failed = []
    client.jobFailed.connect(failed.append)
    client.generate(CFG, demo_job(steps=400))
    assert wait_until(app, lambda: client.state == "busy")
    client._proc.kill()  # simulate the OS killing the engine (e.g. out of memory)
    assert wait_until(app, lambda: failed, timeout=10)
    assert failed[0]["category"] == "crashed"
    # The app can start a fresh engine afterwards.
    done = []
    client.jobFinished.connect(done.append)
    client.generate(CFG, demo_job(steps=3))
    assert wait_until(app, lambda: done)
    client.shutdown()


def test_missing_model_fails_cleanly(app, tmp_path):
    pytest.importorskip("torch")
    pytest.importorskip("diffusers")
    client = EngineClient()
    failed = []
    client.jobFailed.connect(failed.append)
    cfg = {"key": "x", "engine": "diffusion", "model_path": str(tmp_path / "nope"), "device": "cpu"}
    client.generate(cfg, demo_job(steps=2))
    assert wait_until(app, lambda: failed, timeout=180)
    assert failed[0]["category"] in ("model_files", "network_blocked", "engine")
    client.shutdown()


PARENT_SCRIPT = '''
import sys, time
import numpy as np
sys.path.insert(0, {root!r})
from PySide6.QtCore import QCoreApplication
from portrait_studio.engine.client import EngineClient


def main():
    app = QCoreApplication([])
    client = EngineClient()
    img = np.zeros((64, 64, 3), np.uint8)
    mask = np.full((64, 64), 255, np.uint8)
    client.generate({{"key": "demo", "engine": "demo", "demo_step_delay": 0.05}},
                    {{"image": img, "mask": mask, "res": 64, "prompt": "x", "steps": 100000, "guidance": 7,
                      "strength": 1.0, "seeds": [1]}})
    while True:
        app.processEvents()
        time.sleep(0.05)
        if client.state == "busy" and client.pid:
            print("WORKER", client.pid, flush=True)
            break
    while True:
        app.processEvents()
        time.sleep(0.05)


if __name__ == "__main__":
    main()
'''


def _alive(pid):
    import os
    import subprocess

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def test_worker_exits_when_editor_process_dies(tmp_path):
    """A crashed or force-quit editor must not leave the engine computing in the background."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parents[1])
    script = tmp_path / "parent.py"
    script.write_text(PARENT_SCRIPT.format(root=root))
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    line = proc.stdout.readline()
    assert line.startswith("WORKER"), line
    pid = int(line.split()[1])
    assert _alive(pid)
    proc.kill()
    proc.wait()
    deadline = time.time() + 10
    while time.time() < deadline and _alive(pid):
        time.sleep(0.1)
    assert not _alive(pid), "engine process kept running after the editor died"


CANCEL_DURING_LOAD = '''
import sys, time
import numpy as np
sys.path.insert(0, {root!r})
from PySide6.QtCore import QCoreApplication
from portrait_studio.engine.client import EngineClient


def main():
    app = QCoreApplication([])
    client = EngineClient()
    big = np.zeros((1024, 1024, 3), np.uint8)          # larger than the pipe buffer
    mask = np.full((1024, 1024), 255, np.uint8)
    done = []
    client.jobFinished.connect(done.append)
    client.generate({{"key": "demo", "engine": "demo", "demo_load_delay": 30}},
                    {{"image": big, "mask": mask, "res": 1024, "prompt": "x", "steps": 5, "guidance": 7,
                      "strength": 1.0, "seeds": [1]}})
    end = time.time() + 2
    while time.time() < end:
        app.processEvents(); time.sleep(0.02)
    client.cancel()                                      # still loading: the process gets stopped
    end = time.time() + 10
    while time.time() < end and not done:
        app.processEvents(); time.sleep(0.02)
    print("CANCELED", bool(done and done[0]["canceled"]), flush=True)
    client.shutdown()


if __name__ == "__main__":
    main()
'''


def test_cancel_during_model_load_does_not_hang_exit(tmp_path):
    """Stopping the engine mid-load must not leave a queue feeder thread blocking interpreter exit."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parents[1])
    script = tmp_path / "cancel_load.py"
    script.write_text(CANCEL_DURING_LOAD.format(root=root))
    proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert "CANCELED True" in proc.stdout, proc.stdout + proc.stderr


def test_safety_filter_misfire_is_regenerated_with_another_seed():
    """The checkpoint's filter misfires on ordinary portraits; a flagged result is generated again with another seed,
    and only a result that passed it is returned."""
    import threading

    torch = pytest.importorskip("torch")
    from portrait_studio.engine.worker import SAFETY_RETRIES, DiffusionEngine

    class Out:
        def __init__(self, flagged):
            self.images = [np.full((64, 64, 3), 0.5, np.float32)]
            self.nsfw_content_detected = [flagged]

    seeds = []

    def pipe(**kw):
        seeds.append(kw["generator"].initial_seed())
        return Out(len(seeds) < 2)                     # the first try is flagged

    eng = DiffusionEngine.__new__(DiffusionEngine)       # no model needed: the pipeline is faked
    eng.torch, eng.pipe = torch, pipe
    job = {"job_id": "j", "image": np.zeros((64, 64, 3), np.uint8), "mask": np.full((64, 64), 255, np.uint8),
           "res": 64, "steps": 2, "strength": 1.0, "guidance": 7.0, "seeds": [5], "prompt": "x", "preview": False}
    events = []
    eng.run(job, events.append, threading.Event())
    results = [e for e in events if e["type"] == "result"]
    assert len(results) == 1 and results[0]["seed"] == seeds[1] != 5
    assert [e["category"] for e in events if e["type"] == "warning"] == ["safety_retry"]

    seeds.clear()
    events.clear()
    eng.pipe = lambda **kw: seeds.append(1) or Out(True)   # always flagged: withheld after the retries
    eng.run(job, events.append, threading.Event())
    assert len(seeds) == SAFETY_RETRIES + 1
    assert not [e for e in events if e["type"] == "result"]
    assert events[-1]["category"] == "safety_filter"
