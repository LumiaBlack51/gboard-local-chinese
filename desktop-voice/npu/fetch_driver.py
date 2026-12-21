"""Prepare private Intel user-space libraries, without system package installation."""

import argparse
import hashlib
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from . import driver_path
from .fetch_model import transfer


# Intel's Ubuntu 24.04 archive and the Level Zero snapshot linked by that release.
ARCHIVES = {
    "npu.tar.gz": (
        "https://github.com/intel/linux-npu-driver/releases/download/v1.39.1/"
        "linux-npu-driver-v1.39.1.20261119-44517102376-ubuntu2404.tar.gz",
        65168309, "884a461b152281f259cd6759a8ae17a77968712b939543607360ec562d4741fc",
    ),
    "ze.deb": (
        "https://snapshot.ppa.launchpadcontent.net/kobuk-team/intel-graphics/ubuntu/"
        "20261110T100000Z/pool/main/l/level-zero-loader/libze1_1.34.0-1~24.04~ppa1_amd64.deb",
        659760, "4ea0d892f5e2b82db3c15c9e9a97327b6323189972b75fe4fc8b029a3aa3d26d",
    ),
}
LIBRARIES = {
    "libze_loader.so.1.34.0": "739cc99cf40fdd53a2d7f33525d0516f2b625da5d5f8b7c45639f3954998fac7",
    "libze_intel_npu.so.1.39.1": "07ca76846c7ee1f7cd0931331263bdcf4f2bd653a3cf27f96b1acd8b94985692",
    "libopenvino_intel_npu_compiler.so": "6dfc6b413d2cd03d398ed784a65675124423efdd7588162b106cfdda6778bb95",
    "libopenvino_intel_npu_compiler_loader.so": "1718e5a80b9f6f3c2c553c6f59bd4a4c57f634e4c0dd3a0cd1836bf6592f6d38",
}
LINKS = {
    "libze_loader.so.1": "libze_loader.so.1.34.0",
    "libze_intel_npu.so": "libze_intel_npu.so.1.39.1",
    "libze_intel_npu.so.1": "libze_intel_npu.so.1.39.1",
}


def verify(directory):
    for name, digest in LIBRARIES.items():
        with (directory / name).open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError(f"{name} 校验失败")
    for name, target in LINKS.items():
        if (directory / name).readlink() != Path(target):
            raise ValueError(f"{name} 链接错误")


def _extract(tmp, directory):
    unpack = tmp / "unpack"
    packages = [tmp / "ze.deb"]
    with tarfile.open(tmp / "npu.tar.gz", "r:gz") as archive:
        for package in ("intel-driver-compiler-npu", "intel-level-zero-npu"):
            deb = tmp / f"{package}_1.39.1.20261119-44517102376~ubuntu24.04_amd64.deb"
            with archive.extractfile("./" + deb.name) as source, deb.open("xb") as out:
                shutil.copyfileobj(source, out)
            packages.append(deb)
    for deb in packages:
        # Extraction only. Do not run package maintainer scripts or install firmware.
        subprocess.run(["dpkg-deb", "--extract", deb, unpack], check=True)
    lib = tmp / "libraries"
    lib.mkdir()
    for name in LIBRARIES:
        (unpack / "usr/lib/x86_64-linux-gnu" / name).rename(lib / name)
    for name, target in LINKS.items():
        (lib / name).symlink_to(target)
    verify(lib)
    lib.rename(directory)


def install(directory):
    if directory.exists():
        verify(directory)
        return
    if platform.machine() != "x86_64" or platform.system() != "Linux" or not shutil.which("dpkg-deb"):
        raise ValueError("需要 x86-64 Linux 和 dpkg-deb")
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent, prefix=".npu-driver-") as tmp:
        for name, (url, size, digest) in ARCHIVES.items():
            print(f"下载 {name}", flush=True)
            transfer(url, Path(tmp) / name, size, digest)
        _extract(Path(tmp), directory)


def main():
    parser = argparse.ArgumentParser(description="安装或核验 Intel NPU 专用用户态库")
    parser.add_argument("--download", action="store_true", help="允许下载，默认只核验本地文件")
    args = parser.parse_args()
    directory = driver_path()
    try:
        (install if args.download else verify)(directory)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        parser.exit(1, f"驱动未就绪，现有文件保持不变。{exc}\n")
    print(f"已通过 SHA-256 校验 {directory}")


if __name__ == "__main__":
    main()
