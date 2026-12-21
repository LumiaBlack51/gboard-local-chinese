# 按需语音输入的加载与能耗

本次只改测试工具。Qwen3-ASR 0.6B 沿用[上次两端 NPU 的权重、精度与解码方式](../decoder/README.md)。新增 `qwen-demand` 直接导入音频前端、编码器和文字解码器的设备编译结果，按文件从大到小复用一块读取缓冲区，省去重复读取 ONNX、改写编码图和反复分配大块内存。每次按需启动都建新进程，转写结束退出。保留磁盘编译缓存，操作系统可回收文件页。没有开机预加载、空闲保活、录音或输入法配置变更。

## 单独启动一次的成本

每次执行一次 5.1 秒公开示例，含进程创建和退出，不含麦克风、界面等待、首次模型编译。顺序为旧、新、新、旧，每组连续启动三次，各版本共六次。以进程冷启动为口径，操作系统文件缓存可能已热。每组前后保留至少 11 秒空隙。脚本以低优先级串行执行。

|六次均值|原版 Qwen NPU|直接加载|
|---|---:|---:|
|模型加载|2.139 秒|1.533 秒|
|加载 CPU 时间|2.186 秒|1.530 秒|
|首次转写时间|698 毫秒|720 毫秒|
|进程启动至退出|3.165 秒|2.574 秒|
|封装总能量 / 次|48.79 J|38.01 J|
|扣背景额外能量 / 次|28.70 J|27.16 J|
|100 次额外电量|0.797 Wh|0.755 Wh|
|占 64.52 Wh 满充容量|1.24%|1.17%|

加载时间下降约 28%，进程全程缩短约 19%。收益集中在启动。扣背景后，原版两组为 31.22 和 26.17 J/次，新版两组为 29.59 和 24.73 J/次。背景功率从 3.34 W 到 8.89 W，组间波动超过新旧均值差。估计每次减少约 5%，节电幅度仍需验证。原始封装能量下降 22% 包括运行时间缩短期间其他程序的用电，不应全归功于语音输入。

接电测试，用单次临时只读授权，每 100 ms 采样 Intel RAPL。以 package-0 为准，不重复叠加子域。用每组开始前与结束后各 8 秒均值估计背景，排除最近 2 秒。只估算封装增量，不代表实际整机掉电。未按 80 段连续推理折算每次热键开销。该组测量仅覆盖这两种 Qwen 启动方式。

可核对[启动分项](startup.json)、[封装原始计数](energy.tsv)、[进程起止](events.jsonl)和[四组统计](power.json)。时间以采样起点为零，单位为纳秒，三个能量计数单位为微焦耳。

## 同一批 80 条开发短句

[原来 80 段的生成、指纹和评分规则](../README.md)保持一致。32 条公开热词取自现有技术索引，不加载私人记录。技术词命中代表整条中有完整目标词，中英混说整句还要匹配上下文。测试使用合成短句，无法推断真人长句正确率。等待和 CPU 数据来自模型预热后，另外单测加载。每一项只跑一轮。

|配置|技术词 /52|混说术语 /24|混说整句 /24|普通 /12|近音 /16|总命中 /80|结束等待中位数|CPU 秒 / 分钟语音|
|---|---:|---:|---:|---:|---:|---:|---:|---:|
|[Qwen 直接加载，加热词](qwen-demand.json)|46|21|14|12|12|70|257 ms|1.99|
|[Qwen 直接加载，无热词](qwen-nohints.json)|40|19|12|12|12|64|267 ms|2.36|
|[X-ASR-zh-en CPU，加热词](xasr-hints.json)|35|17|13|11|13|59|97 ms|8.08|
|[X-ASR-zh-en CPU，无热词](xasr.json)|30|13|10|11|13|54|88 ms|7.34|

直接加载的热词版与[上轮原版](../decoder/qwen-npu.json)的 80 条原始转写、格式化和首选结果逐条相同。对照无提示版本，热词版多命中 6 条技术词，其中混说和纯英文分别增加 2 条和 4 条。这只验证了提示词的价值，尚未改变逐步选词算法。

[X-ASR-zh-en 480 ms 版本](https://huggingface.co/GilgameshWind/X-ASR-zh-en/tree/689ff18c584d29910da37b6fe904db0c1489c9d1/deployment/models/chunk-480ms-model)使用同一版本的 encoder、decoder、joiner 和 tokens.txt，校验下载文件后放入独立的 models/xasr 目录。通过 Sherpa-ONNX 单线程 CPU 识别，每次送入 100 ms，末尾补 1 秒零值，计入结束等待。模型在录音过程中即可处理语音，等待时间只计算最后一块送完至首选生成。Qwen 从收齐语音后才开始推理，二者的等待差不能等同于处理总耗时差。

X-ASR 无热词版采用贪心解码。加热词版采用四路径 modified beam search、1.5 热词分，其词表只有符号和编号，按编号先后近似 BPE 合并顺序，仅用于编码 32 条公开提示。相比无热词版还改变了搜索方法，差异无法单独归因于热词。两版加载分别为 1.14 秒和 1.27 秒，未测 X-ASR 的 NPU 版本或能耗。

## 复算与运行

在 desktop-voice 目录使用[上一轮环境](../decoder/README.md)中的 base、d、PYTHONPATH 和驱动路径。音频编译结果导出一次，约 366 MiB，正式打包时只需保留直接导入的一份。解码图缓存仍为约 2.2 GiB。模型、驱动或 OpenVINO 版本变化后需要重新准备匹配的编译文件。该短句测试器仍限 6 秒。

```sh
python3 tests/asr_energy.py tests/asr80/ondemand
out="$(mktemp -d)"
nice -n 15 "$base/venv/bin/python" -sB tests/qwen_decoder_npu.py "$d" --export-audio
nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" qwen-demand --hints --output "$out/qwen-demand.json"
nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" qwen-demand --output "$out/qwen-nohints.json"
nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" xasr --output "$out/xasr.json"
nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" xasr --hints --output "$out/xasr-hints.json"
"$d/ttsenv/bin/python" -B tests/score_asr.py "$out"/*.json
```
