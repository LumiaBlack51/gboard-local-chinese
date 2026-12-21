#!/usr/bin/python3
"""Exercise real pw-record on a private PipeWire graph, without ALSA or desktop access.

From desktop-voice, use python3 -B tests/check_pipewire.py for the installed worker,
or add --launcher ./bin/voice-worker for the checkout. Add --invert-right to feed
the channels with opposite polarities. Requires WirePlumber 0.4's policy.conf.
"""
import argparse
from array import array
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import select
import statistics
import subprocess
import tempfile
import time
import wave


SOURCE = "voice-fixture-only"
CONFIG = """
context.objects = [
    { factory = metadata args = { metadata.name = default } }
    { factory = adapter args = {
        factory.name = support.null-audio-sink
        node.name = voice-fixture-only
        media.class = "Audio/Source/Virtual"
        audio.position = "FL,FR"
        monitor.passthrough = true
        priority.session = 2000
    } }
]
"""


@contextmanager
def child(args, env, **kwargs):
    proc = subprocess.Popen(args, env=env, **kwargs)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        for stream in (proc.stdout, proc.stdin, proc.stderr):
            if stream:
                stream.close()


def wait_for(check, description, timeout=3):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for {description}")
        time.sleep(.02)


def output(env, *args):
    return subprocess.check_output(args, env=env, text=True, timeout=2)


@contextmanager
def virtual_source(install):
    # Use just the 0.4 policy component. Never start a device manager that can
    # enumerate ALSA devices. Refuse to fall back to the desktop PipeWire graph.
    if not Path("/usr/share/wireplumber/policy.conf").is_file():
        raise RuntimeError("WirePlumber 0.4 policy.conf is required")
    with tempfile.TemporaryDirectory(prefix="voice-pw-") as folder, ExitStack() as stack:
        root = Path(folder)
        address = "unix:path=" + str(root / "bus")
        env = dict(PATH="/usr/bin:/bin", HOME=folder, LANG="C.UTF-8", GIO_USE_VFS="local",
                   DBUS_SESSION_BUS_ADDRESS=address, DBUS_SYSTEM_BUS_ADDRESS=address,
                   XDG_RUNTIME_DIR=folder, XDG_CONFIG_HOME=folder + "/config",
                   XDG_STATE_HOME=folder + "/state", PIPEWIRE_RUNTIME_DIR=folder,
                   PIPEWIRE_REMOTE="pipewire-0", PULSE_SERVER="unix:" + folder + "/no-pulse",
                   GBOARD_VOICE_HOME=folder, GBOARD_VOICE_RIME=folder + "/rime",
                   GBOARD_VOICE_BACKEND="cpu", GBOARD_VOICE_LEVELS="1")
        for name in ("models", "venv"):
            (root / name).symlink_to(install / name)
        conf = root / "config/pipewire/pipewire.conf.d/10-test.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text(CONFIG)
        stack.enter_context(child(["dbus-daemon", "--session", "--nofork", "--address=" + address], env))
        wait_for((root / "bus").is_socket, "private D-Bus")
        stack.enter_context(child(["pipewire"], env, stderr=subprocess.DEVNULL))
        wait_for((root / "pipewire-0").is_socket, "private PipeWire socket")
        stack.enter_context(child(["wireplumber", "-c", "policy.conf"], env, stderr=subprocess.DEVNULL))
        wait_for(lambda: SOURCE + ":capture_FL" in output(env, "pw-link", "-o"), "synthetic source")
        nodes = [o["info"]["props"] for o in json.loads(output(env, "pw-dump"))
                 if o["type"] == "PipeWire:Interface:Node"]
        names = {n.get("node.name") for n in nodes}
        if names != {SOURCE, "Dummy-Driver", "Freewheel-Driver"} or any("api.alsa.path" in n for n in nodes):
            raise RuntimeError("Unexpected graph. Refusing to start any audio streams")
        output(env, "pw-metadata", "-n", "default", "0", "default.audio.source",
               json.dumps({"name": SOURCE}), "Spa:String:JSON")
        wait_for(lambda: SOURCE in output(env, "wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"),
                 "virtual source selection")
        yield root, env


def startup(env):
    for direct in (False, True):
        times, sizes = [], []
        args = ["setpriv", "--pdeathsig", "SIGKILL"]
        if direct:
            args.extend(["stdbuf", "-o0"])
        args.extend(["pw-record", "--rate=16000", "--channels=1", "--format=s16", "--latency=50ms", "-"])
        for _ in range(4):
            start = time.monotonic()
            with child(args, env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as recorder:
                if not select.select([recorder.stdout], [], [], 2)[0]:
                    raise RuntimeError("No PCM from virtual source")
                block = os.read(recorder.stdout.fileno(), 8192)
                if not block or any(block):
                    raise RuntimeError("Expected only silence before synthetic playback")
                times.append(1000 * (time.monotonic() - start))
                sizes.append(len(block))
            time.sleep(.05)
        print(f"First PCM, stdbuf -o0={direct}: median {statistics.median(times):.1f} ms, bytes {sizes}")


def stereo_file(root, invert):
    with wave.open(str(root / "models/mixed.wav"), "rb") as src:
        mono = array("h", src.readframes(src.getnframes()))
    stereo = array("h")
    for x in mono:
        stereo.extend((x, min(-x, 32767) if invert else x))
    path = root / "stereo.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((2, 2, 16000, 0, "NONE", ""))
        out.writeframes(stereo.tobytes())
    return path


def check(root, env, launcher, invert):
    path = stereo_file(root, invert)
    with child([launcher], env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as worker:
        wait_for(lambda: "pw-record:input_" in output(env, "pw-link", "-l"), "worker capture")
        # No automatic playback routing. Both output channels go to the virtual input.
        with child(["pw-play", "--target=0", path], env) as player:
            wait_for(lambda: "pw-play:output_FR" in output(env, "pw-link", "-o"), "fixture ports")
            for ch in ("FL", "FR"):
                output(env, "pw-link", "pw-play:output_" + ch, SOURCE + ":input_" + ch)
            if player.wait(timeout=10):
                raise RuntimeError("Synthetic playback failed")
        time.sleep(.15)
        start = time.monotonic()
        worker.stdin.write(b"stop\n")
        worker.stdin.flush()
        data = b""
        deadline = start + 5
        while time.monotonic() < deadline:
            if not select.select([worker.stdout], [], [], .1)[0]:
                continue
            block = os.read(worker.stdout.fileno(), 8192)
            if not block:
                break
            data += block
            if b"final\t" in data and data.endswith(b"\n"):
                break
        latency = 1000 * (time.monotonic() - start)
        lines = data.decode().splitlines()
        results = [line.split("\t")[1] for line in lines if line.startswith("final\t")]
        if (len(results) != 1 or "第一" not in results[0] or "always" not in results[0].lower()
                or not any(line.startswith("partial\t") for line in lines)):
            raise RuntimeError(f"Expected synthetic bilingual speech, got {lines[-2:]}")
        worker.stdin.write(b"cancel\n")
        worker.stdin.flush()
        if worker.wait(timeout=3):
            raise RuntimeError("Voice worker did not exit cleanly")
        report = root / "gboard-local-voice/last.json"
        if report.is_file():
            levels = [int(line.split("\t")[1]) for line in lines if line.startswith("level\t")]
            stats = json.loads(report.read_text())
            if not levels or max(levels) == 0 or stats["peak"] <= 0 or stats["audio_ms"] < 4500:
                raise RuntimeError("The worker did not detect the synthetic signal")
            print(f"Meter: peak {stats['peak']}, first audio {stats['first_audio_ms']} ms, "
                  f"duration {stats['audio_ms']} ms, max level {max(levels)}")
        print(f"PASS private PipeWire, inverted={invert}, stop to final {latency:.0f} ms: {results[0]}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path.home() / ".local/share/gboard-local-voice")
    parser.add_argument("--launcher", type=Path)
    parser.add_argument("--invert-right", action="store_true")
    args = parser.parse_args()
    with virtual_source(args.home.resolve()) as (directory, environment):
        startup(environment)
        check(directory, environment, (args.launcher or args.home / "bin/voice-worker").resolve(),
              args.invert_right)
