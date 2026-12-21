"""Fixed-shape streaming Zipformer. Only explicit preparation may compile a graph."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory


def _runtime(core):
    import openvino as ov

    return {"version": ov.__version__, **{
        key: str(core.get_property("NPU", key)) for key in
        ("DEVICE_ARCHITECTURE", "NPU_DRIVER_VERSION", "NPU_COMPILER_VERSION")
    }}


class Encoder:
    """Raw-model compiler for preparation/experiments. Dict values remain caller-owned."""

    def __init__(self, model_path, *, cache_dir, device="NPU"):
        if device not in ("NPU", "CPU"):
            raise ValueError("Explicit NPU or CPU device required")
        import openvino as ov

        options = {"PERFORMANCE_HINT": "LATENCY"}
        if cache_dir is not None:
            directory = Path(cache_dir)
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            options["CACHE_DIR"] = str(directory)
        if device == "CPU":
            options["INFERENCE_NUM_THREADS"] = 2
        self._bind(ov.Core().compile_model(str(model_path), device, options), device)

    def _bind(self, model, device):
        import numpy as np

        self.devices = tuple(model.get_property("EXECUTION_DEVICES"))
        if not self.devices or any(dev.split(".")[0] != device for dev in self.devices):
            raise RuntimeError("Unexpected encoder execution device")
        self._np = np
        self._model = model
        self._request = model.create_infer_request()
        self._inputs = {p.any_name: (tuple(p.shape), p.element_type.to_dtype()) for p in model.inputs}
        outputs = {p.any_name: (tuple(p.shape), p.element_type.to_dtype()) for p in model.outputs}
        expected = {"new_" + k: v for k, v in self._inputs.items() if k != "x"}
        expected["encoder_out"] = ((1, 8, 512), np.dtype("float32"))
        if (self._inputs.get("x") != ((1, 39, 80), np.dtype("float32"))
                or len(self._inputs) != 36 or outputs != expected):
            raise ValueError("Expected the bilingual streaming Zipformer mobile encoder")
        self._check_cache = device == "NPU"

    def initial_state(self):
        return {k: self._np.zeros(shape, dtype=dtype)
                for k, (shape, dtype) in self._inputs.items() if k != "x"}

    def __call__(self, inputs):
        if inputs.keys() != self._inputs.keys():
            raise ValueError("Incomplete Zipformer inputs")
        for name, (shape, dtype) in self._inputs.items():
            value = inputs[name]
            if value.shape != shape or value.dtype != dtype:
                raise ValueError(f"Invalid Zipformer tensor {name}")
        result = self._request.infer(inputs, share_inputs=True, share_outputs=False)
        outputs = {port.any_name: value for port, value in result.items()}
        if not self._np.isfinite(outputs["encoder_out"]).all():
            raise RuntimeError("Non-finite Zipformer encoder output")
        if self._check_cache:
            # On Lunar Lake the original dynamic INT8 graph can return finite,
            # unusable results with all five attention value caches zero.
            if not any(self._np.any(outputs[f"new_cached_val2_{i}"]) for i in range(5)):
                raise RuntimeError("Invalid Zipformer attention state")
            self._check_cache = False
        return outputs


def _check_against_cpu(encoder, model_path):
    """Check two consecutive synthetic windows, including the recurrent state."""
    import numpy as np
    from .stream import ReferenceEncoder

    reference = ReferenceEncoder(model_path)
    a, b = encoder.initial_state(), reference.initial_state()
    similarity = []
    rng = np.random.default_rng(20230220)
    for _ in range(2):
        x = rng.uniform(-15, 3, size=(1, 39, 80)).astype(np.float32)
        left = encoder(dict(a, x=x))
        right = reference(dict(b, x=x))
        if not all(np.isfinite(value).all() for value in left.values()):
            raise RuntimeError("Non-finite Zipformer state")
        a = {name: left["new_" + name] for name in a}
        b = {name: right["new_" + name] for name in b}
        u, v = left["encoder_out"].ravel(), right["encoder_out"].ravel()
        score = float(np.dot(u, v) / max(float(np.linalg.norm(u) * np.linalg.norm(v)), 1e-12))
        if not 0.995 <= score <= 1.00001:
            raise RuntimeError("NPU encoder differs from ONNX Runtime reference")
        similarity.append(score)
    return similarity


def prepare(model_path, cache_dir, *, compilation_cache=None):
    """Compile and validate once. The published cache does not require the ONNX file."""
    import openvino as ov

    source, dest = Path(model_path), Path(cache_dir)
    with source.open("rb") as file:
        model_hash = hashlib.file_digest(file, "sha256").hexdigest()
    runtime = _runtime(ov.Core())
    encoder = Encoder(source, cache_dir=compilation_cache)
    scores = _check_against_cpu(encoder, source)
    data = encoder._model.export_model()
    blob = data.getbuffer() if hasattr(data, "getbuffer") else data
    metadata = {
        "format": 1, "runtime": runtime, "model_sha256": model_hash, "bytes": len(blob),
        "blob_sha256": hashlib.sha256(blob).hexdigest(), "cosine": scores,
    }
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest) as tmp:
        staging = Path(tmp)
        (staging / "encoder.blob").write_bytes(blob)
        (staging / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        # Readers reject mismatched pairs during the two atomic replacements.
        for name in ("encoder.blob", "metadata.json"):
            (staging / name).replace(dest / name)
    return metadata


def load_prepared(cache_dir):
    """Import only. A missing, obsolete or corrupt cache must trigger CPU fallback."""
    try:
        directory = Path(cache_dir)
        meta = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
        path = directory / "encoder.blob"
        if (meta["format"] != 1 or path.stat().st_size != meta["bytes"]
                or len(meta["cosine"]) != 2 or not all(0.995 <= x <= 1.00001 for x in meta["cosine"])):
            raise ValueError("Invalid Zipformer cache")
        import openvino as ov

        core = ov.Core()
        if meta["runtime"] != _runtime(core):
            raise ValueError("Stale Zipformer cache")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != meta["blob_sha256"]:
            raise ValueError("Zipformer cache checksum mismatch")
        encoder = Encoder.__new__(Encoder)
        encoder._bind(core.import_model(data, "NPU"), "NPU")
        return encoder
    except Exception as exc:
        raise RuntimeError("Prepared NPU Zipformer unavailable") from exc


def main():
    import argparse
    from npu import voice_home, worker_env
    import os
    import sys

    parser = argparse.ArgumentParser(description="Prepare or verify the NPU streaming Zipformer encoder")
    parser.add_argument("--prepare", metavar="ONNX", help="compile an ONNX encoder and compare against CPU")
    parser.add_argument("--cache-dir", type=Path, default=voice_home() / "cache" / "zipformer")
    args = parser.parse_args()
    env = worker_env()
    if env != dict(os.environ):
        os.execve(sys.executable, [sys.executable, "-sB", "-m", "zipformer.encoder", *sys.argv[1:]], env)
    if args.prepare:
        print(json.dumps(prepare(args.prepare, args.cache_dir), indent=2))
    model = load_prepared(args.cache_dir)
    print("Verified encoder cache on", *model.devices)


if __name__ == "__main__":
    main()
