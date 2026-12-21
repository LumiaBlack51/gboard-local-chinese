# Qwen3-ASR 热词版的文字解码与能耗

在 Intel Core Ultra 7 258V 上，这个[短句适配器](../../qwen_decoder_npu.py)把卷积前端、音频编码器、文字解码器的 28 层注意力和前馈网络、输出词表投影都放到了 Intel AI Boost。分词、输入词向量查表、音频特征提取、缓存搬运、逐字选取最高分和输入法复核仍由 CPU 执行。本次只改实验代码，未接入正在使用的输入法。

**主要结论**　与同轮音频编码上 NPU、文字解码留在 CPU 的版本相比，两个计算阶段都在 NPU 的版本将单段等待缩短约 60%，每分钟语音的 CPU 时间减少约 88%，连续识别扣背景后封装耗电减少约 61%。两轮首选文字 80/80 一致，均比混合版少命中一条技术词。连续使用期间两轮平均折合每 10 分钟短句额外用电 0.257 Wh，约占满充容量的 0.40%。按三次独立启动测试外推，每次都开新进程的 100 次短句估算约为 1.53%。建议技术口述优先使用 NPU 解码，日常短句保留 Zipformer 的低等待优势。

## 识别与等待

沿用[原测试集与评分](../README.md)。核对了 80 个文件的 SHA-256，共 153.784 秒。每个模型都用独立进程依次识别，各个 Qwen 版本使用同一份 32 条公开热词。运行前用单独的 5.1 秒样本预热。24 条中英文混说是 52 条技术短句的子集。共 80 条的总分还包括 12 条普通词和 16 条近音干扰句。只统计首选，样本是开发用合成语音，无法由此推断真人听写正确率。

|配置与逐条记录|技术词 /52|混说 /24|混说整句 /24|普通 /12|近音 /16|总命中 /80|
|---|---:|---:|---:|---:|---:|---:|
|[Qwen 两端 NPU](qwen-npu.json)|46 (88.5%)|21|14|12|12|70|
|[Qwen 两端 NPU 复测](qwen-npu-2.json)|46 (88.5%)|21|14|12|12|70|
|[Qwen 编码 NPU、解码 CPU](qwen-hybrid.json)|47 (90.4%)|22|16|11|12|70|
|[Qwen 纯 CPU](qwen-reference.json)|44 (84.6%)|19|14|12|12|68|
|[现用 Zipformer 主模型](zipformer.json)|30 (57.7%)|10|6|8|14|52|

混说整句还要求中文上下文匹配，忽略大小写、空白、标点。相对同轮混合版，NPU 版少命中一条 SPI（听成 sti），多命中一条 mountain lake。两版 Semantic Analyzer 都是 4/4，I²C 都是 2/6。NPU 版 SPI 为 2/4。两版都漏掉了两次读作「I 方 C」的 I²C。

|配置|加载 ms|80 条耗时 s|结束等待中位 / P95 ms|CPU 秒 / 分钟语音|运行中单核占用|NPU 忙碌 s|
|---|---:|---:|---:|---:|---:|---:|
|Qwen 两端 NPU|2409|22.10|272 / 320|2.60|30.2%|15.43|
|Qwen 两端 NPU 复测|2231|22.11|273 / 317|2.54|29.5%|15.60|
|Qwen 编码 NPU、解码 CPU|2066|54.70|685 / 759|20.70|97.0%|1.58|
|Qwen 纯 CPU|2078|76.17|956 / 1053|29.71|100.0%|0.00|
|现用 Zipformer 主模型|449|8.81|32 / 39|1.51|43.9%|4.90|

计时从内存中的 PCM 开始，含格式化和复核。结束等待是送完最后一块到得到首选的时间，流式 Zipformer 在说话过程中已处理大部分音频，其余模型为离线整段识别。CPU 秒计入进程各线程。运行中占用 100% 代表一个逻辑核心。未计入界面、麦克风、候选等待和首次模型编译。

## 能耗与电池

|配置|识别时封装 W|前后背景 W|80 条封装 J|扣背景 J|每 10 分钟语音额外 Wh|满充容量占比|
|---|---:|---:|---:|---:|---:|---:|
|Qwen 两端 NPU|15.30|3.98 / 5.43|338.3|234.3|0.254|0.39%|
|Qwen 两端 NPU 复测|15.21|3.23 / 5.56|336.4|239.3|0.259|0.40%|
|Qwen 编码 NPU、解码 CPU|16.72|4.74 / 6.63|914.6|603.6|0.654|1.01%|
|Qwen 纯 CPU|17.00|6.56 / 3.24|1294.7|921.0|0.998|1.55%|
|现用 Zipformer 主模型|9.74|5.78 / 5.04|85.9|38.2|0.041|0.06%|

- 接电状态下电池功率为 0 W，满充容量 64.52 Wh。以 200 毫秒间隔只读采集 Intel RAPL 的 package-0、core 和 dram 累计能量。包功率由 package-0 的能量差除以时间得到，避免把子域重复相加。计量接口见 [Linux powercap 文档](https://www.kernel.org/doc/html/latest/power/powercap/powercap.html)。
- 背景功率取进程启动前、退出后各 8 秒的均值，各跳过最近 2 秒。估计额外电量为识别期间封装能量减去同等时长的背景能量。按语音总时长折算到 10 分钟的累计短句。测试期间前台活动、功耗策略和温度都可能改变背景值。这里只是接电时的处理器封装估计，不包含整机所有部件或电源转换损耗，不能直接换算出掉电实测值或续航小时数。
- NPU 设备选择由每个编译网络的 EXECUTION_DEVICES 检查，强制 NPU，无自动回退。NPU 时间取系统 npu_busy_time_us 增量，包含其他进程可能的设备活动。该计数器不提供独立 NPU 瓦数。

## 按需启动

|单次启动与转写|平均用时 s|封装 W|前后背景 W|每次额外 J|100 次额外 Wh|满充容量占比|
|---|---:|---:|---:|---:|---:|---:|
|Qwen 两端 NPU|3.35|16.08|5.53 / 5.44|35.5|0.985|1.53%|
|Qwen 编码 NPU、解码 CPU|3.61|16.42|5.44 / 4.19|41.9|1.163|1.80%|
|现用 Zipformer 主模型|0.97|13.22|4.19 / 3.97|8.9|0.247|0.38%|

[各次加载与首条推理耗时](startup.json)。每种配置连续启动三个独立进程，每次从加载模型到完成一次 5.1 秒公开示例转写并退出，复用磁盘编译缓存。上表按三次的整个时间窗口计算、扣除前后背景后取平均。这里已包括一次解码，不能和上面的连续识别耗电直接相加。未测试录音与加载重叠的真实按键体验，也未打开额外的 Whisper 备选。频繁用热键输入短句时，主要关注这一组。

## 实验范围与复核

沿用本机 [Qwen3-ASR 0.6B INT8 权重和依赖](../QWEN-NPU.md)。将投影权重还原到 FP16，固定预填充长度 160、缓存长度 256，以 7 层为一组编译。数值精度和执行图与 CPU 版有差异。输入最长 6 秒，未验证长句切分。新增本地编译缓存约 2.2 GiB，只在实验脚本运行时加载。

[能耗原始采样](energy.tsv)与[进程区间](events.jsonl)使用同一相对时钟，时间单位为纳秒，后三列依次为封装、核心和内存域的微焦耳数。[结果摘要](summary.json)可用以下命令复算。在 desktop-voice 目录执行，重测转写时会在独立目录写入新报告，不需要管理员权限。

```sh
python3 tests/asr_energy.py tests/asr80/decoder
base="$HOME/.local/share/gboard-local-voice"
d="$HOME/.cache/gboard-voice-bench/tech80"
export LD_LIBRARY_PATH="$base/intel-npu-1.39.1${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PYTHONPATH="$d/qprobe/deps" TOKENIZERS_PARALLELISM=false
export OPENVINO_TELEMETRY_OPTOUT=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
out="$(mktemp -d)"
nice -n 15 "$base/venv/bin/python" -sB tests/qwen_decoder_npu.py "$d"
for name in qwen-npu qwen-hybrid qwen-reference
do
  nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" "$name" --hints --output "$out/$name.json"
done
nice -n 15 "$base/venv/bin/python" -sB tests/compare_asr.py "$d" zipformer --output "$out/zipformer.json"
"$d/ttsenv/bin/python" -B tests/score_asr.py "$out"/*.json
```
