# 双语 Zipformer 的 Intel NPU 编码器

这条路径把实时语音识别中计算量较大的编码器交给 Intel NPU。CPU 继续做特征提取、解码、热词处理、停顿判断、标点与纠错。每次语音会话只加载一套主编码器。缓存缺失、设备不可用或推理失败时，主识别器会用原有的 Sherpa-ONNX CPU 模型继续处理同一句话。Whisper 第二候选是另一项可选功能。

默认采用 [Sherpa-ONNX 中英移动模型包](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20-mobile.tar.bz2) 中的原始 FP32 编码器。其版本、声学特征和分块方式与桌面 CPU 流程一致。FP32 描述源权重的存储格式，设备内部可能使用较低精度。不同精度的识别结果可能不同。原动态 INT8 图在测试机器上能通过 NPU 编译，但会出现注意力状态全零与空转写，输入时禁止直接使用。

## 准备环境

以下步骤面向 Ubuntu 24.04 系列 x86-64 和 Python 3.11 至 3.13。在源码的 `desktop-voice` 目录执行，先安装常规 CPU 语音组件。请确认当前桌面账户对 `/dev/accel/accel0` 具有读写权限，系统已加载 Intel NPU 内核模块。设备权限的检查方法见 [NPU 安装说明](../npu/README.md)。

```sh
base="${GBOARD_VOICE_HOME:-$HOME/.local/share/gboard-local-voice}"
py="$base/venv/bin/python"
"$py" -m pip install --only-binary=:all: --require-hashes -r npu/requirements.txt -r zipformer/requirements.txt
# 系统没有配套的 Intel 用户态库和 Level Zero 时执行
"$py" -sB -m npu.fetch_driver --download
```

这些命令不会修改设备权限或安装系统服务。已安装匹配的虚拟环境和私有运行库时可跳过。使用 Zipformer 无须下载 Whisper 模型。

## 只在安装或更新时编译

以下两种方式任选其一。若保留了安装 CPU 模型时使用的原始压缩包，优先复用本地文件。将路径改为实际文件位置。

```sh
archive="$HOME/Downloads/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20-mobile.tar.bz2"
nice -n 15 "$py" -sB -m zipformer.prepare --archive "$archive"
```

也可以明确允许从官方发布页下载约 347 MB 的模型包。

```sh
nice -n 15 "$py" -sB -m zipformer.prepare --download
```

安装器先核验压缩包的固定大小与 SHA-256，仅提取指定的普通文件 `encoder-epoch-99-avg-1.onnx`，再次核验编码器哈希。校验值见 [prepare.py](prepare.py)。编译后使用两个连续的合成特征窗口与同一源模型的 ONNX Runtime CPU 结果比对。任一窗口的编码结果余弦相似度低于 0.995 时拒绝发布。该检查用于发现明显的数值故障，不能证明语音准确率。

运行时只需要 `$base/cache/zipformer` 下的 `encoder.blob` 和 `metadata.json`。测试机器上的缓存约 149 MiB。临时解压文件与本次下载的压缩包会在准备结束时移除，用户提供的本地压缩包会保留。编译需额外临时空间，建议预留至少 1 GiB。准备命令与检查命令都接受 `--cache-dir` 指定其他路径。

## 检查与切换

```sh
"$py" -sB -m zipformer.encoder
printf '%s\n' npu > "$base/encoder"
# 如需仅用 CPU 运行主编码器
# printf '%s\n' cpu > "$base/encoder"
```

第一条命令只校验并导入缓存，不会编译、录音或联网。安装后也可以在任意目录执行 `~/.local/share/gboard-local-voice/bin/voice-npu --zipformer`。启用需要已部署新版 `bin/voice-worker` 和 `worker/acoustic.py`。启动器每次读取 `encoder` 文件，环境变量 `GBOARD_VOICE_ENCODER` 可临时覆盖。若希望仅用 Zipformer 识别，可把独立控制第二候选的 `$base/backend` 设为 `cpu`。

运行时会核对 OpenVINO 版本、设备架构、驱动与编译器版本和缓存 SHA-256。加载函数只调用 `import_model`，无效缓存会触发 CPU 回退。升级 OpenVINO 或驱动后，可重新执行准备命令。无需常驻模型或后台刷新进程。

## 本机验证

Core Ultra 7 258V 上，OpenVINO 2026.5.1 使用 Intel 1.39.1 用户态驱动。官方 FP32 图首次编译约 16 秒。实测同包 `test_wavs/1.wav` 的 17 个窗口，相比同源 FP32 的 CPU 结果，NPU 全局余弦相似度约 0.99994。对同包四条 16 kHz 公开语音，贪心解码的 NPU 终稿与同源 FP32 CPU 均相同，与原 INT8 CPU 有三条相同。第 2 号样本开头有差异。该样本量不足以判断整体字错率，未测实际电池续航。

在源码目录可运行 `"$py" -sB -m unittest zipformer.test_prepare zipformer.test_encoder`。这些测试使用本地小型模拟数据，覆盖下载授权、归档与缓存校验、异常回退和运行时禁止重新编译。
