# 本机中英混合语音对比

同一组 80 个短句，共 153.784 秒。使用原始生成脚本重建音频，每次评测按 ID 核对 [上次记录](../technical-results.json) 中的 80 个 SHA-256 以及词表指纹。当前 Zipformer 的 80 条纠错前文本和 80 条首选文本均与上次相同。

最新实验见[Qwen 权重压缩、静音与 OpenVINO GenAI 实测](compact/README.md)。上轮见[按需启动和能耗](ondemand/README.md)。此前测试了 [Qwen3-ASR 文字解码器上 NPU 与能耗](decoder/README.md)。另有[上一轮仅音频编码上 NPU 的对照实验](QWEN-NPU.md)。

## 如何选

- 技术口述优先考虑 Qwen3-ASR 0.6B 加公开热词。和 Zipformer 逐条比，技术组新增 17 次正确、丢失 2 次。混说术语从 10/24 升到 20/24，其中 14 条连中文上下文都正确。Semantic Analyzer 为 4/4，SPI 为 3/4，I²C 为 2/6，两次「I 方 C」均未正确写出。相比同模型无提示，普通词从 12/12 降到 8/12，其中两条是繁体「圖書館」。转简后普通词为 10/12。
- 追求低等待时，SenseVoice Small 单线程 CPU 的混说成绩与无提示 Qwen 持平，但复核后整句命中少 3 条。NPU 版每分钟少用约 78% 的推理和复核 CPU 时间（相对 Zipformer），技术词与 Zipformer 持平。短句按需加载时，NPU 版加载耗时约 2.07 秒，消耗约 2.02 秒 CPU，这部分可能抵消推理节省。当前输入法保持不变。
- 本次没有验证自动挑选模型、长段中英切换或持续听写的效果。输入法热键的实际延迟还受启动时机、录音长度、候选和界面影响。

## 识别结果

|配置及逐条结果|技术词复核前 → 首选 /52|混说 /24|混说整句原样 → 转简 /24|普通 /12|近音 /16|总计 /80|I²C /6|SPI /4|Semantic Analyzer /4|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|[Zipformer 编码器 NPU](zipformer.json)|25 → 30 (57.7%)|10|6 → 6|8|14|52|1|1|3|
|[Whisper Tiny NPU](tiny.json)|27 → 28 (53.8%)|9|0 → 3|9|9|46|1|1|2|
|[Whisper Base NPU](base.json)|29 → 29 (55.8%)|12|2 → 6|10|9|48|1|2|2|
|[Whisper Small NPU](small.json)|25 → 25 (48.1%)|6|3 → 5|8|13|46|2|1|2|
|[SenseVoice Small CPU](sense.json)|32 → 33 (63.5%)|16|10 → 10|10|13|56|2|1|4|
|[SenseVoice Small NPU 实验版](sense-npu.json)|29 → 30 (57.7%)|13|8 → 8|10|13|53|2|1|4|
|[Paraformer CPU](paraformer.json)|16 → 22 (42.3%)|10|9 → 9|9|13|44|0|1|3|
|[Qwen3-ASR 0.6B CPU](qwen.json)|34 → 34 (65.4%)|16|13 → 13|12|12|58|1|3|4|
|[Qwen3-ASR 0.6B CPU 加 32 条热词](qwen-hints.json)|44 → 45 (86.5%)|20|14 → 14|8|12|65|2|3|4|

- 52 条技术词包括 24 条中文夹英文和 28 条纯英文。普通词 12 条，近音干扰 16 条。每条只判断一个指定词或短语是否完整出现，沿用 [原计分规则](../benchmark_terms.py)，忽略大小写、归一化空白与 Unicode，保留英文词边界。总命中包括三个组。错误可能只是拼写差异，例如 ice tea 听成 iced tea。
- 混说整句另计。先要求术语命中，再把原句英文片段换成目标拼写，与输出比较。忽略大小写、标点和空格，附加一列通过 OpenCC t2s 统一繁简后的成绩。后者仅用于分析，未更改识别输出。混说句里的中文和英文来自不同合成音色，本批开发样本涉及词表调试，结果不能推断真人准确率。
- 所有模型都通过当前输入法的文本整理和同一份公开技术词库复核。空个人词库，只加载公开汉字读音表。Zipformer 使用现有 440 条声学提示，Zipformer 与 Paraformer 使用 CT 标点，其余模型自带标点。Whisper 自动判断语言、执行转写。单独测首选，不计候选或并行二次识别。
- Qwen 的附加实验按现有公开索引顺序取前 32 条，以逗号分隔传给识别器。没有读取本轮目标选词。Whisper Base 的 NPU 路径加相同提示，在公开预热音频上出现 KV 缓存范围错误，表中所有 Whisper 均使用无提示配置。

## 速度与资源

|配置|总耗时 s|单条中位 ms|结束等待 中位 / P95 ms|每分钟 CPU 秒|运行中单核占用|加载 ms|加载 CPU ms|NPU 忙碌 s|
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|Zipformer 编码器 NPU|7.72|91.3|25.4 / 37.7|1.20|40.0%|485|481|4.52|
|Whisper Tiny NPU|3.04|37.5|37.5 / 47.6|0.67|56.1%|509|536|1.71|
|Whisper Base NPU|5.36|53.5|53.5 / 68.5|0.80|38.1%|726|795|3.74|
|Whisper Small NPU|10.81|132.1|132.1 / 166.3|0.89|21.0%|1597|1707|8.89|
|SenseVoice Small CPU|6.70|81.7|81.7 / 106.3|2.59|99.1%|750|740|0.00|
|SenseVoice Small NPU 实验版|7.16|89.1|89.1 / 91.3|0.27|9.6%|2069|2016|6.46|
|Paraformer CPU|4.44|54.1|54.1 / 70.8|1.72|99.2%|1142|1136|0.00|
|Qwen3-ASR 0.6B CPU|63.63|789.0|789.0 / 924.2|24.56|98.9%|2855|2855|0.00|
|Qwen3-ASR 0.6B CPU 加 32 条热词|87.57|1090.7|1090.7 / 1288.3|33.86|99.1%|4154|3748|0.00|

在 Core Ultra 7 258V、Intel AI Boost 上依次低优先级运行。每个配置独立进程，一次加载，一段未计分 mixed.wav 预热，随后按原顺序单次跑完 80 条。输入从内存读取，每条重置识别状态。包括特征、推理、格式化、词库复核，排除磁盘读音频、录音、界面倒计时和打分。加载耗时含对应库导入和创建模型，已准备编译缓存，不含进程启动、第一次编译和词库准备。

- 总耗时是尽快送入所有音频的墙钟时间。结束等待模拟模型已就绪时从最后一块送完到复核完成，流式 Zipformer 逐 100 ms 送入，已处理的部分不计入结束等待。离线模型收到整条后才启动推理。P95 取 80 条排序后第 76 条。
- CPU 秒是整个进程各线程的运行时间之和。每分钟用量为 CPU 秒乘 60 再除以 153.784。运行中单核占用是 CPU 秒除以总耗时，100% 代表占满一个核心。短句按需启动时还需考虑单独列出的加载成本。
- NPU 使用强制设备并检查系统累计忙碌时间的增量。此计数是整机数据，不用于推算精确进程占用。Zipformer 只把编码器放到 NPU，模型调度、特征、文字处理等仍会使用 CPU。CPU 组 sherpa-onnx 使用单线程。
- SenseVoice NPU 是独立的[短句实验适配器](../sense_npu.py)，使用同一份 ONNX 权重，将注意力掩码的范围固定为 96 个特征帧加 4 个标记，传入有效长度。采用本地特征提取及贪心 CTC 解码，与 sherpa-onnx CPU 实现有差异。仅覆盖约 5.7 秒以内的语音，未验证长句。

## 额外测试与恢复

[Whisper Large-v3 Turbo INT8](https://huggingface.co/OpenVINO/whisper-large-v3-turbo-int8-ov/tree/b568445dd5dc8c695bde596f8acbb4694fd6ba64) 在本机 NPU 首次编译及加载耗时 124 秒。预热时驱动返回 ZE_RESULT_ERROR_DEVICE_LOST，编译缓存重试也未成功，两次均触发内核超时恢复。后续在 NPU 上复测 Zipformer 的 80 条，文本与基线全部相同，技术组 30/52，NPU 忙碌增量 4.92 秒，结束等待中位 32.39 ms。Whisper Tiny 的公开示例也重新通过。Turbo 的单线程 CPU 预热耗时 15.15 秒，首条 2.817 秒音频耗时 14.07 秒，因此终止了这项额外实验，没有计入 80 条对比。

## 复现

运行环境为 Python 3.12，OpenVINO 和 GenAI 2026.5.1，sherpa-onnx 1.13.8，ONNX Runtime 1.23.2，kaldi-native-fbank 1.24.0。模型目录位于独立用户缓存，未添加到输入法启动项。每份 JSON 包含原始转写 heard、格式化 raw、首选 default、逐条计时与命中情况。

|缓存子目录|来源与版本|
|---|---|
|models/base|[OpenVINO/whisper-base-fp16-ov](https://huggingface.co/OpenVINO/whisper-base-fp16-ov/tree/84fbe975a79a8c996fd32c036558f29e2db6670f)|
|models/small|[OpenVINO/whisper-small-fp16-ov](https://huggingface.co/OpenVINO/whisper-small-fp16-ov/tree/2410d022171ca8a97343182f88eec8807a324db9)|
|models/sense|[csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07)|
|models/paraformer|[csukuangfj/sherpa-onnx-paraformer-zh-2024-03-09](https://huggingface.co/csukuangfj/sherpa-onnx-paraformer-zh-2024-03-09/tree/906992d326ebf0c5171cde675aa0902be9e5bc6c)|
|models/qwen|[csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25](https://huggingface.co/csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/tree/68818b2313fe77bd06f6a7c5068ff3ef59d02b8a)|

Zipformer 和 [Whisper Tiny](../../npu/fetch_model.py) 来自当前本机安装。Whisper 使用 openvino_* 模型文件、各配置文件和 special_tokens_map.json。SenseVoice 和 Paraformer 使用 model.int8.onnx、tokens.txt，Qwen 使用 conv_frontend.onnx、encoder.int8.onnx、decoder.int8.onnx 和 tokenizer 目录。本机下载的模型权重均按对应版本元数据核对了 SHA-256。

在 desktop-voice 下执行下列命令，指向已准备好的模型和 [测试集](../synthesize_terms.py)。每次使用新的输出目录。成功的模型权重和音频保留在本机测试缓存，已清理本次编译缓存和 Turbo 权重。若要复现表中的加载时间，先用 --prepare 代替 --output 生成 NPU 编译缓存。复核脚本使用安装了 opencc-python-reimplemented 0.1.7 的独立环境。

```sh
base="$HOME/.local/share/gboard-local-voice"
d="$HOME/.cache/gboard-voice-bench/tech80"
out="$(mktemp -d)"
export LD_LIBRARY_PATH="$base/intel-npu-1.39.1${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export OPENVINO_TELEMETRY_OPTOUT=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
for model in zipformer tiny base small sense sense-npu paraformer qwen
do
  nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" "$model" --output "$out/$model.json"
done
nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" qwen --hints --output "$out/qwen-hints.json"
"$d/ttsenv/bin/python" -B tests/score_asr.py "$out"/*.json
```
