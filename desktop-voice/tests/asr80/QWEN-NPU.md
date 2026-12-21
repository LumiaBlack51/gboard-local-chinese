# Qwen3-ASR 0.6B 热词与 Intel NPU

后续已完成[文字解码器 NPU 实测和功耗对照](decoder/README.md)。

本轮验证短句混合推理。卷积前端和音频编码器通过 OpenVINO 在 NPU.0 运行，频谱特征、分词、文字解码、热词提示和输入法复核仍在 CPU 运行。没有替换线上输入法，也没有启动常驻进程。

## 同一批 80 条音频

使用[上一轮的计分方法、音频指纹和词表](README.md)。每个配置独立进程、官方示例预热、单次测量，热词都来自同一个公开索引的前 32 条。所有样本都是合成短句，混说组只有 24 条。命中率只衡量目标词完整出现，忽略大小写。

|配置与逐条记录|技术词 /52|混说 /24|混说整句 /24|总命中 /80|编码中位 ms|单段中位 / P95 ms|每分钟 CPU 秒|
|---|---:|---:|---:|---:|---:|---:|---:|
|[上轮 sherpa-onnx CPU](qwen-hints.json)|45 (86.5%)|20|14|65|—|1090.7 / 1288.26|33.86|
|[本轮同代码 CPU](qwen-reference.json)|44 (84.6%)|19|14|68|212.5|876.68 / 967.19|27.14|
|[本轮 NPU 编码、CPU 解码](qwen-hybrid.json)|47 (90.4%)|22|16|70|22.0|641.21 / 735.553|19.32|

相比本轮同代码 CPU 对照，混合版单段中位等待缩短约 27%，每分钟语音的推理及复核 CPU 时间减少约 29%。处理过程中 CPU 仍约占一个逻辑核心的 96%。Semantic Analyzer 为 4/4，SPI 为 3/4，I²C 为 2/6，两条「I 方 C」都没命中。

混合版在本次测试中使用 NPU 约 1.56 秒，来自系统忙碌时间计数器的增量。两段网络编译时都强制指定 NPU 并检查设备。编码耗时从 PCM 算起，含特征、补齐和数据传输。CPU 秒按进程各线程求和，不含启动、模型加载和预热。按需启动时还需考虑加载和首次推理。混合版缓存后加载约 1.91 秒，另一次未计分的 5.1 秒预热语音用时 1.16 秒。

## 限制与复现

- [实验适配器](../qwen_hybrid.py) 只接受 20 毫秒至 6 秒的 16 kHz 单声道音频，未验证长句、流式拼接或真实麦克风。沿用原模型的热词提示方式，使用相同的 CPU 解码器权重，未加按测试答案替换的规则。
- 原 ONNX INT8 编码器直接在 NPU 编译可通过，但试转写得到空文本。实验版将 110 个动态量化线性层改为浮点激活与还原尺度的权重，并固定长度、使用有效帧掩码。CPU 对照使用原始动态形状与量化。因此结果的差异也包含计算精度、补齐方式、分词和解码实现的影响。
- [OpenVINO GenAI 文档](https://openvinotoolkit.github.io/openvino.genai/docs/use-cases/speech-recognition/)另有 Qwen3-ASR 分开导出后在 NPU 跑的路径。这里用的是本机已有的 sherpa-onnx 三个 ONNX 文件，本轮只在 CPU 上执行文字解码。
- 实验使用隔离目录中的 tokenizers 0.22.2。使用 [上一轮的基础环境](README.md) 和本机已有模型，在 desktop-voice 下运行以下命令。可先给混合版传入 --prepare 代替 --output 预编译。

```sh
base="$HOME/.local/share/gboard-local-voice"
d="$HOME/.cache/gboard-voice-bench/tech80"
out="$(mktemp -d)"
export LD_LIBRARY_PATH="$base/intel-npu-1.39.1${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PYTHONPATH="$d/qprobe/deps" TOKENIZERS_PARALLELISM=false
export OPENVINO_TELEMETRY_OPTOUT=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
for name in qwen-hybrid qwen-reference
do
  nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" "$name" --hints --output "$out/$name.json"
done
"$d/ttsenv/bin/python" -B tests/score_asr.py "$out"/*.json
```
