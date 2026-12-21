"""One-shot Intel NPU speech recognition. Importing this module never loads OpenVINO."""

import importlib.util
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import threading
import time


MAX_BYTES = 30 * 16000 * 2
FINAL_TIMEOUT = 0.300
MAX_RESPONSE = 32 * 1024
REQUIRED_FILES = (
    "config.json", "generation_config.json", "preprocessor_config.json",
    "openvino_encoder_model.xml", "openvino_encoder_model.bin",
    "openvino_decoder_model.xml", "openvino_decoder_model.bin",
    "openvino_tokenizer.xml", "openvino_tokenizer.bin",
    "openvino_detokenizer.xml", "openvino_detokenizer.bin",
)


class NpuUnavailable(RuntimeError):
    """Keep the CPU result for this utterance. Details never include speech or text."""


def voice_home():
    return Path(os.environ.get("GBOARD_VOICE_HOME") or "~/.local/share/gboard-local-voice").expanduser().absolute()


def model_path(model_dir=None):
    return Path(model_dir).expanduser().absolute() if model_dir else voice_home() / "models" / "whisper-npu"


def driver_path():
    return voice_home() / "intel-npu-1.39.1"


def worker_env():
    """Keep OpenVINO and private user-space drivers out of the IME and CPU worker."""
    env = dict(os.environ, GBOARD_VOICE_HOME=str(voice_home()), OPENVINO_TELEMETRY_OPTOUT="1",
               XDG_CACHE_HOME=str(voice_home() / "cache"))
    private = str(driver_path())
    if driver_path().is_dir():
        old = env.get("LD_LIBRARY_PATH", "").split(os.pathsep)
        env["LD_LIBRARY_PATH"] = os.pathsep.join([private, *(p for p in old if p and p != private)])
    return env


def _devices():
    devices = []
    for node in sorted(Path("/dev/accel").glob("accel[0-9]*")):
        try:
            if not node.is_char_device():
                continue
            driver_link = Path("/sys/class/accel") / node.name / "device/driver"
            driver = driver_link.resolve().name if driver_link.is_symlink() else None
            # Containers may expose just the device node, without sysfs.
            if driver and driver not in ("intel_vpu", "ivpu"):
                continue
            try:
                group = node.group()
            except KeyError:
                group = str(node.stat().st_gid)
            devices.append({"path": str(node), "driver": driver, "group": group,
                            "read_write": os.access(node, os.R_OK | os.W_OK)})
        except OSError:
            continue
    return devices


def _readable_model_file(path):
    try:
        return path.is_file() and path.stat().st_size > 0 and os.access(path, os.R_OK)
    except OSError:
        return False


def diagnose(model_dir=None):
    """Check prerequisites only. Real enumeration and compilation require --prepare."""
    directory = model_path(model_dir)
    devices = _devices()
    problems = []
    if not devices:
        problems.append("未发现 Intel NPU 设备节点")
    elif not any(node["read_write"] for node in devices):
        problems.append("当前会话没有 NPU 设备读写权限")
    missing = [name for name in ("openvino", "openvino_genai", "openvino_tokenizers")
               if importlib.util.find_spec(name) is None]
    if missing:
        problems.append("缺少 Python 模块 " + ", ".join(missing))
    unavailable = [f for f in REQUIRED_FILES if not _readable_model_file(directory / f)]
    if unavailable:
        problems.append("Whisper 模型缺失、不完整或不可读")
    else:
        try:
            config = json.loads((directory / "generation_config.json").read_text(encoding="utf-8"))
            if not config.get("is_multilingual") or not {"<|zh|>", "<|en|>"} <= config["lang_to_id"].keys():
                problems.append("需要支持中文和英文的多语 Whisper 模型")
        except (OSError, ValueError, KeyError, AttributeError):
            problems.append("无法解析 Whisper 多语配置")
    return {"devices": devices, "private_driver": driver_path().is_dir(),
            "model_dir": str(directory), "missing_model_files": unavailable,
            "problems": problems, "ready_to_probe": not problems}


def _exchange(worker, pcm16, deadline):
    """Wait for the JSON pipe's EOF, independent of native library teardown."""
    pending = memoryview(pcm16)
    output = bytearray()
    with selectors.DefaultSelector() as selector:
        os.set_blocking(worker.stdin.fileno(), False)
        os.set_blocking(worker.stdout.fileno(), False)
        selector.register(worker.stdin, selectors.EVENT_WRITE)
        selector.register(worker.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            for key, _ in selector.select(remaining):
                try:
                    if key.fileobj is worker.stdin:
                        pending = pending[os.write(key.fd, pending):]
                        if not pending:
                            selector.unregister(worker.stdin)
                            worker.stdin.close()
                    else:
                        chunk = os.read(key.fd, MAX_RESPONSE + 1)
                        if not chunk:
                            if pending or not output:
                                raise NpuUnavailable("NPU 未完成识别")
                            return output
                        output.extend(chunk)
                        if len(output) > MAX_RESPONSE:
                            raise NpuUnavailable("NPU 返回过长")
                except BlockingIOError:
                    continue


def _reap(worker):
    """Bound both normal teardown and forced cleanup, outside the input deadline."""
    try:
        worker.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        worker.kill()
        try:
            worker.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            # A kernel task in uninterruptible sleep can only finish on kernel return.
            pass


def _notify(callback, status):
    if callback is not None:
        try:
            callback(status)
        except Exception:
            pass  # Diagnostic display failures must not affect input.


class NpuWhisper:
    """One worker per utterance. The parent retains PCM and the streaming CPU result."""

    def __init__(self, directory, on_status=None):
        self._on_status = on_status
        self._lock = threading.Lock()
        self._reading = self._cancelled = False
        self._worker = subprocess.Popen(
            [sys.executable, "-sB", "-m", "npu", "--owner", str(os.getpid()), "--model", str(directory)],
            cwd=Path(__file__).resolve().parent.parent,
            env=worker_env(), bufsize=0,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        _notify(on_status, "started")

    def _finish(self, worker, status):
        if status != "ok":
            worker.kill()
        worker.stdin.close()
        worker.stdout.close()
        reaper = threading.Thread(target=_reap, args=(worker,), daemon=True, name="npu-reap")
        try:
            reaper.start()
        except RuntimeError:
            worker.kill()
            _reap(worker)
        _notify(self._on_status, status)

    def close(self):
        with self._lock:
            worker = self._worker
            if worker is None or self._cancelled:
                return
            self._cancelled = True
            if self._reading:
                # Interrupt the pipe now. Its owner will close the descriptors and reap.
                worker.kill()
                return
            self._worker = None
        self._finish(worker, "cancelled")

    def transcribe(self, pcm16: bytes) -> str:
        with self._lock:
            worker = self._worker
            if worker is None or self._reading:
                raise NpuUnavailable("NPU 会话已结束")
            self._reading = True
        deadline = time.monotonic() + FINAL_TIMEOUT
        status = "failed"
        try:
            if not pcm16 or len(pcm16) % 2 or len(pcm16) > MAX_BYTES:
                raise NpuUnavailable("NPU 需要不超过 30 秒的有效 PCM")
            text = json.loads(_exchange(worker, pcm16, deadline))
            if not isinstance(text, str) or not text.strip() or len(text) > 2048 or "\0" in text:
                raise NpuUnavailable("NPU 没有返回有效文本")
            if time.monotonic() > deadline:
                raise TimeoutError
            status = "ok"
        except TimeoutError:
            status = "timeout"
            raise NpuUnavailable("NPU 等待超时") from None
        except (OSError, ValueError, RecursionError):
            raise NpuUnavailable("NPU 进程通信失败") from None
        finally:
            with self._lock:
                self._worker = None
                if self._cancelled:
                    status = "cancelled"
            self._finish(worker, status)
        if status == "cancelled":
            raise NpuUnavailable("NPU 已取消")
        return text.strip()


def try_open(model_dir=None, *, on_fallback=None, on_status=None):
    """Start during recording. on_status receives only fixed, text-free status codes."""
    try:
        check = diagnose(model_dir)
        if not check["problems"]:
            return NpuWhisper(check["model_dir"], on_status=on_status)
        reason = "，".join(check["problems"])
    except (OSError, ValueError, ImportError, RuntimeError):
        reason = "无法启动 NPU 进程"
    _notify(on_status, "unavailable")
    if on_fallback is not None:
        on_fallback(reason)
    return None
