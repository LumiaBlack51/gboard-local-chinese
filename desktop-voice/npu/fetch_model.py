"""Explicit installation only. No network operations in the input method."""

import argparse
import hashlib
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from . import model_path


REVISION = "44662d68573bd732e50fc295d1c1ec47e77f67df"
BASE_URL = f"https://huggingface.co/OpenVINO/whisper-tiny-fp16-ov/resolve/{REVISION}/"
# OpenVINO IR, tokenizer, detokenizer and multilingual configuration. No Python code.
FILES = {
    "config.json": (1320, "0fa6716cbf0b29c17170bd357c40392e4028839fddfe67ec15fc58a20315b567"),
    "generation_config.json": (3742, "fc88d71574a6d528db596db83093f5ad56371518e78d3e117f77951356bc0419"),
    "preprocessor_config.json": (356, "994838f1fa6462c8b9b3c90edada831f11f3dd8b4664634e18f4694d005c9dbf"),
    "special_tokens_map.json": (2194, "e67ae3a0aaa99abcd9f187138e12db1f65c16a14761c50ef10eef2c174a7a691"),
    "tokenizer_config.json": (282713, "21a4fc0483c14b87f4e0bbc177a9a357479bfa7c95aaf21ad53d71e9c5afafb9"),
    "openvino_encoder_model.xml": (165493, "8fd7714cbf8d87edd826eb058ae5cd2a82e0c568008155d78d428ef0a366d0e9"),
    "openvino_encoder_model.bin": (16416874, "3a5370a29ae8c03c1ec604414c2fafed0469ad7ff85a62c88e368ab7e1be6eb6"),
    "openvino_decoder_model.xml": (342799, "c5514c5f035c64897415377d6eeb3ca545933630f0724a5a10005ca6910c049f"),
    "openvino_decoder_model.bin": (59104668, "c396b01cec40fe6873d7aa5a367ab8204175207cef4cb829027285f6200e69cb"),
    "openvino_tokenizer.xml": (27011, "6802fb8cb1ede2b66cdfd9727f3ac712365e869b2a70aa7517a2fdeca532c942"),
    "openvino_tokenizer.bin": (1898933, "846f3c65f7a71f120fce7aaaf41b342f0767eb13e3c4e7c2a54f1d49b5c38fda"),
    "openvino_detokenizer.xml": (9699, "393c5c1f6218793aed82034ddf00c4caa124e706f7b07a9cf5143a855acba9f7"),
    "openvino_detokenizer.bin": (736181, "2542d1fe6c4c5d838e7b7c61b24996b94ae0cb54e64ff6dbaab2b9dd5ddd7ca0"),
}


def verify(directory):
    for name, (size, digest) in FILES.items():
        path = directory / name
        if not path.is_file() or path.stat().st_size != size:
            raise ValueError(f"{name} 缺失或大小错误")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError(f"{name} 校验失败")


def transfer(url, path, size, digest):
    """Retry transient connection failures. Publish only complete, checked bytes."""
    for attempt in range(3):
        try:
            with urlopen(url, timeout=25) as source, path.open("wb") as target:
                received = hashlib.sha256()
                while chunk := source.read(1024 * 1024):
                    if target.tell() + len(chunk) > size:
                        raise ValueError(f"{path.name} 大小超出预期")
                    received.update(chunk)
                    target.write(chunk)
                if target.tell() != size:
                    raise OSError(f"{path.name} 下载不完整")
                if received.hexdigest() != digest:
                    raise ValueError(f"{path.name} 校验失败")
                return
        except (HTTPException, OSError) as exc:
            if attempt == 2:
                raise OSError(f"{path.name} 下载失败") from exc


def install(directory):
    if directory.exists():
        verify(directory)
        return
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent, prefix=".whisper-") as tmp:
        staging = Path(tmp)
        for name, (size, digest) in FILES.items():
            print(f"下载 {name}", flush=True)
            transfer(BASE_URL + name, staging / name, size, digest)
        staging.rename(directory)


def main():
    parser = argparse.ArgumentParser(description="安装或核验多语 Whisper tiny FP16")
    parser.add_argument("--download", action="store_true", help="允许下载，默认只核验本地文件")
    args = parser.parse_args()
    directory = model_path()
    try:
        (install if args.download else verify)(directory)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"模型未就绪，现有文件保持不变。{exc}\n")
    print(f"已通过 SHA-256 校验 {directory}")


if __name__ == "__main__":
    main()
