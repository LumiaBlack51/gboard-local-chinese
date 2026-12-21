"""Explicit installation of the original bilingual FP32 encoder on Intel NPU.

Only the --download command needs a network connection. No installation code is
used by the input worker, which can import already compiled models only.
"""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory

from npu import voice_home, worker_env
from .encoder import load_prepared, prepare


PACKAGE = "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20-mobile"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{PACKAGE}.tar.bz2"
ARCHIVE_SIZE = 346965352
ARCHIVE_SHA256 = "45b8d04fe8faf5146397ff2e71d90ca8effdfcbe9adc30fdce769e92cabd6b03"
MEMBER = f"{PACKAGE}/encoder-epoch-99-avg-1.onnx"
ENCODER_SIZE = 252953622
ENCODER_SHA256 = "92ed2ee31fdb81f1d5e4800e21a3ae2456b22ebe655446381bddaf0ec74bdab0"


def _extract(archive, target):
    """Verify the package before parsing. Never create files from tar paths."""
    if not archive.is_file():
        raise ValueError("找不到本地模型包")
    with archive.open("rb") as source:
        if (os.fstat(source.fileno()).st_size != ARCHIVE_SIZE
                or hashlib.file_digest(source, "sha256").hexdigest() != ARCHIVE_SHA256):
            raise ValueError("模型包与固定版本的大小或 SHA-256 不符")
        source.seek(0)
        with tarfile.open(fileobj=source, mode="r|bz2") as bundle:
            for member in bundle:
                if member.name != MEMBER:
                    continue
                if not member.isfile() or member.size != ENCODER_SIZE:
                    raise ValueError("模型包中的编码器无效")
                with bundle.extractfile(member) as data, target.open("xb") as out:
                    shutil.copyfileobj(data, out, length=1024 * 1024)
                break
            else:
                raise ValueError("模型包缺少指定编码器")
    with target.open("rb") as data:
        if hashlib.file_digest(data, "sha256").hexdigest() != ENCODER_SHA256:
            raise ValueError("FP32 编码器 SHA-256 校验失败")


def install(cache_dir, *, archive=None, download=False):
    if bool(archive) == bool(download):
        raise ValueError("请选择一个本地模型包或明确允许下载")
    directory = Path(cache_dir)
    directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(prefix=".zipformer-", dir=directory.parent) as tmp:
        staging = Path(tmp)
        if download:
            from npu.fetch_model import transfer
            archive = staging / "mobile.tar.bz2"
            print("正在下载 Sherpa-ONNX 官方模型包", flush=True)
            transfer(URL, archive, ARCHIVE_SIZE, ARCHIVE_SHA256)
        model = staging / "encoder.onnx"
        print("正在校验模型包并提取原始 FP32 编码器", flush=True)
        _extract(Path(archive), model)
        print("正在编译 NPU 模型并与 CPU 参考结果比对", flush=True)
        metadata = prepare(model, directory)
    encoder = load_prepared(directory)
    print("已验证", *encoder.devices, directory)
    return metadata


def main():
    parser = argparse.ArgumentParser(description="从 Sherpa-ONNX 双语移动模型包准备 Intel NPU 缓存")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--archive", type=Path, help="使用本地官方 tar.bz2 文件，离线运行")
    source.add_argument("--download", action="store_true", help="从官方发布页下载约 347 MB")
    parser.add_argument("--cache-dir", type=Path, default=voice_home() / "cache" / "zipformer")
    args = parser.parse_args()
    os.umask(0o077)
    env = worker_env()
    if env != dict(os.environ):
        os.execve(sys.executable, [sys.executable, "-sB", "-m", "zipformer.prepare", *sys.argv[1:]], env)
    try:
        import openvino as ov
        import onnxruntime  # noqa: F401 - fail before a large download
        import kaldi_native_fbank  # noqa: F401 - also required for the live stream

        if not any(device.split(".")[0] == "NPU" for device in ov.Core().available_devices):
            raise RuntimeError("未找到可访问的 NPU，请检查设备权限、Intel 驱动和 Level Zero")
        install(args.cache_dir, archive=args.archive, download=args.download)
    except (ImportError, RuntimeError, OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, f"NPU 准备失败，仍可使用 CPU。{exc}\n")


if __name__ == "__main__":
    main()
