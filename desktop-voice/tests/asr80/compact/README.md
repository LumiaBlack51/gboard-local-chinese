# Qwen3-ASR 在本机 NPU 上的压缩与按需输入实验

目前短句首选 **0.6B 直接加载 8 位权重**。压缩前后两套短句的 120 条原始转写、格式化结果和首选结果逐条相同。需要节省磁盘时，可改用共享文字权重。两个版本都保留原来的音频前端和编码器。本目录只记录实验，系统输入法、热键、用户词库和开机启动项保持原样。

## 识别质量和运行成本

Intel Core Ultra 7 258V，Intel AI Boost，OpenVINO GenAI 2026.5.1。所有配置共用原先的 32 个公开热词，使用相同的纠错和评分代码，未读取个人学习记录。基准取自[上一轮按需加载](../ondemand/README.md)，这里重新跑了一次。每个配置单独启动进程，首条 5.1 秒示例用于预热，之后测 80 段，低优先级串行运行。报告中的每条记录保留了模型输出、格式化文本、首选和耗时。

|原 80 条，合计 153.78 秒|技术词 /52|混说术语 /24|混说整句 /24|总命中 /80|中位数 / P95 毫秒|CPU 秒 / 分钟语音|NPU 忙碌秒数|
|---|---:|---:|---:|---:|---:|---:|---:|
|[原版](qwen-demand.json)|46|21|14|70|279 / 314|2.60|15.26|
|[直接加载 8 位](qwen-w8.json)|46|21|14|70|213 / 254|2.46|10.88|
|[共享文字权重](qwen-bank.json)|46|21|14|70|221 / 255|2.61|11.21|
|[共享并按 3/6 秒选择](qwen-window.json)|46|21|14|70|215 / 260|2.51|10.81|
|[按需加载所选窗口](qwen-lazy.json)|46|21|14|70|213 / 250|2.92|10.81|
|[GenAI 0.6B INT8](genai-06.json)|44|20|14|68|255 / 288|8.45|14.23|
|[GenAI 1.7B INT8](genai-17.json)|47|22|10|72|429 / 499|10.39|26.76|

目标词按完整拼写匹配，归一化大小写、Unicode 和空白。混说整句还要求中文上下文一致。原 80 条含 12 条普通、16 条近音对照。GenAI 0.6B 与直接加载版在纠错前均命中 68 条，后者复核后多命中两条。GenAI 把一条英文总线口述识别成 ITU C，另一条把英文术语翻译成中文。保留英文术语和还原整句分别计分。

新增[40 条独立合成短句](validation/manifest.jsonl)，其中 24 条中英混说、8 条纯英文技术词、8 条普通句。先固定文本及音频，再跑模型。所有配置共用这批样本，未为它们调整提示或纠错规则。这组含超过 3 秒的句子，两种窗口都能覆盖。与原来 80 条共用合成音色，不能据此推断真人转写准确率。

|新 40 条|技术词 /32|混说术语 /24|混说整句 /24|总命中 /40|中位数毫秒|CPU 秒 / 分钟语音|
|---|---:|---:|---:|---:|---:|---:|
|[原版](validation/qwen-demand.json)|29|21|15|37|326|2.33|
|[直接加载 8 位](validation/qwen-w8.json)|29|21|15|37|261|2.38|
|[共享文字权重](validation/qwen-bank.json)|29|21|15|37|267|2.32|
|[共享并按 3/6 秒选择](validation/qwen-window.json)|29|21|15|37|261|2.35|
|[按需加载所选窗口](validation/qwen-lazy.json)|29|21|15|37|261|2.86|
|[GenAI 0.6B INT8](validation/genai-06.json)|30|22|15|38|298|7.71|
|[GenAI 1.7B INT8](validation/genai-17.json)|29|21|17|37|523|10.53|

只试了量化的 1.7B。原 80 条里它新增命中 I²C、SPI 和 I see 各一条，丢了 cache hit 一条。两次说“下一步实现 semantic analyzer”都只留下了英文术语，另有中文被翻译成英文。新 40 条里多还原两条混说整句，目标词总命中与自定义 0.6B 相同。两组的混说整句合计分别为 27/48 和 29/48。考虑到等待和 CPU 成本，1.7B 仅保留为质量对照。

短句延迟含解码和复核。CPU 按进程用时累加，不含加载。NPU 时间来自设备累计忙碌计数，可能包括其他进程的工作。直接加载版在原 80 条上的中位数下降约 24%，NPU 忙碌时间下降约 29%。新 40 条上的 CPU 时间略有增加。单轮计时受前台负载影响。实际封装能量另测，见下表。

## 按一次快捷键的近似成本

[每种长度各三次独立进程](startup.json)，交替顺序，复用磁盘编译缓存。取均值，单位为秒。总时间含启动、模型加载、第一次推理、复核和退出，未加录音及 UI 时间。系统文件缓存可能已热。

|配置|2.82 秒短句全程|5.10 秒示例全程|5.10 秒模型加载|加载后首次推理与复核|5.10 秒全程 CPU|
|---|---:|---:|---:|---:|---:|
|原版|2.53|2.64|1.67|0.66|2.23|
|直接加载 8 位|2.35|2.57|1.67|0.62|2.09|
|共享文字权重|2.60|2.75|1.90|0.53|2.31|
|预载短窗口|2.71|3.81|1.88|1.53|3.28|
|延后选择窗口|2.57|2.65|0.90|1.45|2.19|
|GenAI 0.6B INT8|2.27|2.45|0.92|1.07|3.02|
|GenAI 1.7B INT8|3.29|3.63|1.51|1.59|4.78|

GenAI 0.6B 进程全程略短，加载后首条转写慢，CPU 开销较大。若录音与加载重叠，加载后的处理时间更值得关注。固定窗口的直接加载版适合先做按需测试。延后选择窗口避免先加载小模型再加载大模型，首次推理仍要等待窗口加载。连续跑 80 条时首次从长窗口切换到短窗口的代价计入 CPU 和总时间，中位数体现不出这个开销。

## 处理器封装能耗

接电状态下只读采样 Intel RAPL package-0，约每 100 毫秒记录一次。扣除各组前后 8 秒的背景功率均值，剔除最靠近负载的 2 秒。未叠加核心和内存子域。按 64.52 Wh 满充容量换算百分比，不包含屏幕、音频外设等整机耗电。采样时有模型下载，其他进程的功耗也会随时间波动。单次授权已结束。

独立进程按原版、压缩版、压缩版、原版交替跑，每组 3 次，每次使用同一段 5.1 秒语音。原版两组每次额外能量为 29.75 和 28.86 J，压缩版为 17.75 和 20.76 J。每次冷启动扣背景后平均下降约 34%，这是本轮观测，未测真实电池放电。

|6 次均值|全程秒数|封装总能量 / 次|扣背景增量 / 次|100 次额外用电|满充占比|
|---|---:|---:|---:|---:|---:|
|原版|2.61|41.20 J|29.30 J|0.814 Wh|1.26%|
|直接加载 8 位|2.27|31.75 J|19.26 J|0.535 Wh|0.83%|

另起进程各跑一次 80 条，转写逐条复现。下表只取模型预热后的推理区间，按音频时长折算。压缩版每 10 分钟语音的封装增量约低 28%。两种口径有重合，不能直接相加。1.7B 在采样结束后才准备好，未测能量。

|连续 80 条|推理期封装平均功率|扣背景增量|每 10 分钟音频|满充占比|
|---|---:|---:|---:|---:|
|[原版](power/qwen-demand.json)|15.13 W|236.96 J|0.257 Wh|0.40%|
|[直接加载 8 位](power/qwen-w8.json)|13.76 W|171.35 J|0.186 Wh|0.29%|
|[GenAI 0.6B](power/genai-06.json)|18.43 W|298.94 J|0.324 Wh|0.50%|

核对[能量汇总](power/summary.json)、[采样计数](power/energy.tsv)、[起止时间](power/events.jsonl)及[单次启动记录](power/startup.json)。用 `python3 tests/asr_energy.py tests/asr80/compact/power` 复算，无需管理员权限。

## 四项优化

1. [8 位文字权重](../../qwen_compact.py)保留既有 ONNX 权重的逐通道无符号 8 位编码与零点，将缩放因子转为 FP16，激活值保持浮点。NPU 编译器仍会将部分预填充权重展开。含嵌入表的文字缓存从 2164 MiB 降到 1604 MiB，加上音频约 365 MiB，共约 1969 MiB。
2. 共享版将逐字解码、112 和 160 位置预填充图中相同的常量合并至同一份 OpenVINO IR 权重文件。各图引用相应偏移，使用 OPTIMIZE_SIZE 缓存。文字文件和两种长度编译缓存合计约 823 MiB。按相同文件只计一次，采用原音频 6 秒图时约 1188 MiB，加 3 秒图再增加 343 MiB。以上只计运行所需文件，不计下载源文件、其他实验版本和分词器。磁盘共享不保证设备运行内存也共享。对照实验中，[音频也改为共享 IR](qwen-shared.json)以及[对应的双窗口](qwen-adaptive.json)均有两条原始输出发生变化，目标词命中不变。恢复原音频图后差异消失。
3. [保守的静音处理](../../qwen_session.py)只跳过整段样本绝对值均小于 4 的 PCM16，沿用输入电平表的数字静音标准。60 秒全零 PCM 未加载模型，NPU 计数增量为零。给 80 个已有片段各追加 12 秒独立静音，整次会话加载一次、推理 80 次，跳过 960 秒，转写逐条相同，见[保留边界测试](gate.json)。没有计时取消或自动上屏。真实房间底噪可能高于这个阈值。另试了[连续流中压缩停顿](pauses.json)，每侧保留 200 毫秒，该实验有 11 条转写变化，直接对模型原文计分为 65/80，保守版为 68/80。两种输入边界不同，主动压缩未采用。
4. 3 秒内用 39 个音频位置和 112 个预填充位置，超过 3 秒用 78 和 160。如果提示太长则禁用短窗口。与固定 6 秒的共享版相比，原 80 条中位数仅快约 5 毫秒，延后加载还会增加首条等待，暂时保留为实验选项。

## 连续口述与提示词复述

将原 80 段重排成 20 组，每组 4 段，中间间隔 400 毫秒，每组 7.69 至 10.75 秒。单组目标词互不包含。自定义版在 6 秒内寻找靠后的安静位置切分，未给定原文边界。GenAI 一组调用一次。按整组是否含对应词计分，无法衡量每个词在句中的位置，也不惩罚多出来的词。复用了已有材料，不增加独立样本数。

|配置|目标词 /80|技术词 /52|混说术语 /24|总处理秒数|总 CPU 秒数|
|---|---:|---:|---:|---:|---:|
|[原版](multi-qwen-demand.json)|72|47|21|17.50|5.76|
|[直接加载 8 位](multi-qwen-w8.json)|72|47|21|13.75|5.45|
|[直接加载 8 位，无提示](multi-plain.json)|65|41|21|13.33|5.27|
|[GenAI 0.6B INT8](multi-genai-06.json)|72|48|22|14.32|16.99|
|[GenAI 1.7B INT8](multi-genai-17.json)|63|45|21|28.12|27.73|

压缩前后只有一组的 Silver Spoon 大小写不同。两版第一组都额外复述了 7 条连续热词，GenAI 0.6B 在这个例子里表现更好。[复述检查实验](multi-check.json)只在转写包含提示表中连续 4 条或更多词时，对该段无提示重听。仅触发一次，备选消除了这串词，但仍遗漏正确术语。诊断保留原文，不自动覆盖或学习，连续朗读术语也可能触发。不在输入法中添加特定错词映射。

## 模型来源与复算

自定义版使用[原 ONNX 导出](../QWEN-NPU.md)。GenAI 使用 [OpenVINO 官方 ASRPipeline](https://openvinotoolkit.github.io/openvino.genai/docs/use-cases/speech-recognition/) 和社区转换的 [0.6B](https://huggingface.co/paloik/Qwen3-ASR-0.6B-int8-ov/tree/b183948c2ec1d74c3db94f41f3aad6cf664532ad) 与 [1.7B](https://huggingface.co/paloik/Qwen3-ASR-1.7B-int8-ov/tree/37493127c9191a7b7340e695e97045465c0a55cb) INT8 版本。导出方式和权重来源也有差异，不能把准确率差异完全归于运行库。用 [context 参数](https://github.com/openvinotoolkit/openvino.genai/blob/bda821b6f4f/src/cpp/src/automatic_speech_recognition/models/qwen3-asr/pipeline_base.cpp#L110-L120)传入同样的热词，不设强制语言。指定 NPU，MAX_PROMPT_LEN 为 256，MIN_RESPONSE_LEN 为 128，本次只验证短输入和约 10 秒的拼接组。GenAI 两个版本启动时编译器输出动态维度缺少边界的诊断，推理成功且 NPU 计数增长，未验证每个算子的设备分配。

在 desktop-voice 目录，按[按需加载实验](../ondemand/README.md)准备环境和原始模型，按[固定版本和文件指纹](genai-models.json)放好 GenAI 模型。下列脚本仅使用本地音频，不打开麦克风。共享 IR 准备命令只在新目录执行一次。

```sh
py="$base/venv/bin/python"
out="$(mktemp -d)"
nice -n 16 "$py" -sB tests/qwen_compact.py "$d"
nice -n 16 "$py" -sB tests/qwen_compact.py "$d" --shared
for size in 0.6 1.7
do
  "$py" -sB tests/qwen_genai.py "$d" "$size"
done
nice -n 16 "$d/ttsenv/bin/python" -sB tests/synthesize_terms.py "$out/validation" --models "$d/tts" --validation
for name in qwen-demand qwen-w8 qwen-bank qwen-window qwen-lazy genai-06 genai-17
do
  nice -n 16 "$py" -sB tests/compare_asr.py "$d" "$name" --hints --prepare
  nice -n 16 "$py" -sB tests/compare_asr.py "$d" "$name" --hints --output "$out/$name.json"
  nice -n 16 "$py" -sB tests/compare_asr.py "$d" "$name" --hints --validation "$out/validation" --output "$out/validation/$name.json"
done
nice -n 16 "$py" -sB tests/measure_pauses.py "$d" "$out/qwen-w8.json" "$out/gate.json"
nice -n 16 "$py" -sB tests/measure_pauses.py "$d" "$out/qwen-w8.json" "$out/trim.json" --trim
for name in qwen-demand qwen-w8 genai-06 genai-17
do
  nice -n 16 "$py" -sB tests/qwen_multi.py "$d" "$name" "$out/multi-$name.json"
done
nice -n 16 "$py" -sB tests/qwen_multi.py "$d" qwen-w8 "$out/multi-plain.json" --no-hints
nice -n 16 "$py" -sB tests/qwen_multi.py "$d" qwen-w8 "$out/multi.json" --check-echo
nice -n 16 "$py" -sB tests/qwen_startup.py "$d" "$out/startup.json" qwen-demand qwen-w8 qwen-bank qwen-window genai-06
nice -n 16 "$py" -sB tests/qwen_startup.py "$d" "$out/lazy-start.json" qwen-lazy
nice -n 16 "$py" -sB tests/qwen_startup.py "$d" "$out/large-start.json" genai-17
"$d/ttsenv/bin/python" -B tests/score_asr.py tests/asr80/compact/qwen*.json tests/asr80/compact/genai-??.json tests/asr80/compact/validation/*.json
```
