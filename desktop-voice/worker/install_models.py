"""Fetch the exact Android model files, plus the upstream mixed-language test WAV."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import urllib.request


HOME = Path(os.environ.get("GBOARD_VOICE_HOME") or "~/.local/share/gboard-local-voice").expanduser()
REPO = Path(__file__).resolve().parents[2]
RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
ASR = "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20-mobile"
PUNCT = "sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8"
MODEL_PACKAGES = (
    ("asr-models", ASR, "45b8d04fe8faf5146397ff2e71d90ca8effdfcbe9adc30fdce769e92cabd6b03", {
        "encoder-epoch-99-avg-1.int8.onnx": "encoder.int8.onnx",
        "decoder-epoch-99-avg-1.onnx": "decoder.onnx",
        "joiner-epoch-99-avg-1.int8.onnx": "joiner.int8.onnx",
        "tokens.txt": "tokens.txt",
        "test_wavs/1.wav": "mixed.wav",
    }),
    ("punctuation-models", PUNCT, "c0d5aa5f8eeb686032345e180bedf39319dc2e0556781c6264bcadba8328a6e1", {
        "model.int8.onnx": "model.int8.onnx",
    }),
)


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def install(directory, archives=None):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    dependencies = json.loads((REPO / "dependency-manifest.json").read_text(encoding="utf-8"))
    expected = {Path(d["file"]).name: d["sha256"] for d in dependencies
                if d["file"].startswith(("enhanced/voice-data/", "enhanced/punctuation-data/"))}
    expected["mixed.wav"] = "8bfb42c963e623ebab31b81ff4404867d07d3102507c87ac14577c4c61663b8c"
    for tag, name, checksum, members in MODEL_PACKAGES:
        if all((directory / dest).is_file() and digest(directory / dest) == expected[dest]
               for dest in members.values()):
            continue
        with tempfile.TemporaryDirectory(dir=directory) as scratch:
            staging = Path(scratch)
            filename = f"{name}.tar.bz2"
            archive = (archives or staging) / filename
            if archives is None:
                print(f"Downloading {filename}…", flush=True)
                with urllib.request.urlopen(f"{RELEASES}/{tag}/{filename}", timeout=90) as remote:
                    if not remote.url.startswith("https://"):
                        raise ValueError("Model download requires HTTPS")
                    with archive.open("wb") as file:
                        shutil.copyfileobj(remote, file, length=1024 * 1024)
            if digest(archive) != checksum:
                raise ValueError(f"Archive SHA-256 mismatch: {filename}")
            # Never extract archive paths or links. Only read the named regular files.
            with tarfile.open(archive, "r|bz2") as bundle:
                for member in bundle:
                    dest = members.get(member.name.removeprefix(name + "/"))
                    if not dest or not member.isfile():
                        continue
                    with bundle.extractfile(member) as data, (staging / dest).open("xb") as file:
                        shutil.copyfileobj(data, file)
            for dest in members.values():
                if digest(staging / dest) != expected[dest]:
                    raise ValueError(f"Model SHA-256 mismatch: {dest}")
            for dest in members.values():
                (staging / dest).replace(directory / dest)
    print("Verified voice models:", directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", type=Path, help="Read upstream .tar.bz2 files from this directory")
    install(HOME / "models", parser.parse_args().archives)
