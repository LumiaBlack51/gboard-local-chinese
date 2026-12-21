"""Hardware preflight, explicit cache preparation and the private one-shot worker."""

import argparse
from array import array
import ctypes
import json
import os
import signal
import sys
import time

from . import MAX_BYTES, NpuUnavailable, diagnose, voice_home, worker_env


def _load(directory):
    import openvino
    import openvino_genai

    devices = openvino.Core().available_devices
    if not any(device.split(".")[0] == "NPU" for device in devices):
        raise NpuUnavailable("OpenVINO 未枚举到 NPU，请检查 Intel 驱动和 Level Zero")
    cache = voice_home() / "cache" / "whisper-npu"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    return openvino_genai.WhisperPipeline(str(directory), "NPU", CACHE_DIR=str(cache))


def _decode(pipeline, pcm):
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_BYTES:
        raise NpuUnavailable("PCM 长度无效")
    samples = array("h", pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    if not any(samples):
        raise NpuUnavailable("音频为空")
    # Leave language unset for multilingual detection. Never translate user speech.
    result = pipeline.generate([value / 32768.0 for value in samples],
                               task="transcribe", return_timestamps=False)
    return result.texts[0] if result.texts else ""


def _session(owner, directory):
    # Linux PR_SET_PDEATHSIG. Recheck parent after arming to cover startup races.
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != owner:
        return 1
    # Native library logs must never become text inserted into the editor.
    with os.fdopen(os.dup(1), "wb") as response:
        os.dup2(2, 1)
        try:
            pipeline = _load(directory)
            text = _decode(pipeline, sys.stdin.buffer.read(MAX_BYTES + 1))
            response.write(json.dumps(text).encode("ascii"))
        except Exception:
            return 1
    return 0


def _sample():
    """Only the official Zipformer demo, never an arbitrary recording."""
    import hashlib
    import io
    import wave

    with (voice_home() / "models/mixed.wav").open("rb") as audio:
        data = audio.read(163245)
    if hashlib.sha256(data).hexdigest() != "8bfb42c963e623ebab31b81ff4404867d07d3102507c87ac14577c4c61663b8c":
        raise NpuUnavailable("未找到经过核验的官方 mixed.wav")
    with wave.open(io.BytesIO(data)) as wav:
        return wav.readframes(wav.getnframes())


def main():
    parser = argparse.ArgumentParser(description="检查 Intel NPU 环境，不调用麦克风")
    parser.add_argument("--model", help="本地多语 Whisper OpenVINO IR 目录")
    parser.add_argument("--prepare", action="store_true", help="枚举设备并编译模型缓存，不推理")
    parser.add_argument("--test", action="store_true", help="在 NPU 上转写本地官方 mixed.wav 并计时")
    parser.add_argument("--owner", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.owner is not None:
        return _session(args.owner, args.model)
    report = diagnose(args.model)
    if (args.prepare or args.test) and report["ready_to_probe"]:
        # The Linux linker reads LD_LIBRARY_PATH when a process starts.
        env = worker_env()
        if env != dict(os.environ):
            os.execve(sys.executable, [sys.executable, "-sB", "-m", "npu", *sys.argv[1:]], env)
        try:
            start = time.monotonic()
            pipeline = _load(report["model_dir"])
            report["load_ms"] = round((time.monotonic() - start) * 1000)
            report["compiled"] = True
            if args.test:
                pcm = _sample()
                start = time.monotonic()
                result = _decode(pipeline, pcm).strip()
                report["decode_ms"] = round((time.monotonic() - start) * 1000)
                if not result:
                    raise NpuUnavailable("NPU 返回空文本")
                report["mixed_wav"] = result
        except Exception as exc:
            report.setdefault("compiled", False)
            report["problems"].append(f"{type(exc).__name__} {exc}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["problems"]))


if __name__ == "__main__":
    raise SystemExit(main())
