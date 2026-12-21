# 本机输入法接入与复核

Intel Core Ultra 7 258V，OpenVINO 2026.5.1，Qwen3-ASR 0.6B。与[上轮 8 位文字权重版](../compact/README.md)使用相同的本机编译图和 32 项公开热词。评测加载独立空词库，保留公共字音和术语索引。原 80 段用于调试，另 40 段用于复查。所有短句均为合成录音，运行前逐项校验 SHA-256。目标词命中要求完整拼写，忽略大小写和部分格式差异。整句还核对中文上下文。命中率不能代表真人听写准确率。

|样本|目标词|技术词|混说目标词|混说整句|中位数 / P95 毫秒|每分钟语音 CPU 秒|
|---|---:|---:|---:|---:|---:|---:|
|原 80 段，上轮|70/80|46/52|21/24|14/24|213 / 254|2.46|
|[原 80 段，接入版](short.json)|73/80|49/52|22/24|16/24|228 / 252|2.79|
|新增 40 段，上轮|37/40|29/32|21/24|15/24|261 / 306|2.38|
|[新增 40 段，接入版](validation.json)|37/40|29/32|21/24|15/24|264 / 308|2.32|

计时为预热之后的分段处理与校对，不含进程启动、首次加载或预览倒计时。两批短句无新增目标词漏识别，原 80 段的普通句保持 12/12，近音对照保持 12/16。这两组及新增的普通句没有误插测试术语。I2C 为 3/6，SPI 和 semantic analyzer 都是 4/4。单独说“I 方 C”的两个短样本仍然没听对。标点、中文同音字及非术语部分仍有误，例如“棵”变成“课”。原 Zipformer 演示音频里的 always 被识别成 OS。未重新采样能耗。

## 热词复述与连续输入

[20 组拼接语音](multi.json)复用原 80 段，每组 4 段。目标词从 72/80 提升到 74/80，技术词从 47/52 提升到 50/52，混说术语从 21/24 提升到 23/24。40 个分段中有一个触发缩短提示重听，去掉了额外的七项技术词，同时恢复 I2C 和 parse tree。评分按整组包含目标词计算，不惩罚多字。这里只观察到一次真实触发，不能推断所有复述都能检出。乱序和不足四项的复述可能漏检，按词表顺序朗读可能触发复核。

识别时先比较模型的中英文语言分数，在两者接近时稍偏向中文。中英切换处对完整英文词首、近分缩写及已匹配前缀的后续词元加分。个人及键盘词最多 64 项参与评分，语境相关的改字记录仍沿用原有的上下文复核。没有加入基于测试答案的错词映射。

已安装程序在私有 Fcitx、D-Bus 与 PipeWire 图上验证。测试用虚拟音源，未打开桌面麦克风。轻按后停顿 7.6 秒，再播放两段示例，中间停顿 32 秒。总录音约 50.56 秒，Enter 后约 696 毫秒一次提交。长按约 5.5 秒，松开后约 869 毫秒提交。两次首包分别约 13 和 9 毫秒。Esc 丢弃整段，手动结束纯静音无提交，进程均退出。采样次数有限。

## 长句与分段标点

对照[逐段输出与修复前后文本](joins.json)。原逻辑逐段保留 Qwen 返回的句号，再用空格连接。分段点通常在 3 到 6 秒之间，即使句子尚未结束，模型也可能把片段结尾当作句末。修复保持相同音频边界和解码过程，使用每侧 10 毫秒帧的能量估算停顿。两段之间不足 350 毫秒时续接，350 到不足 500 毫秒时改用逗号，达到 500 毫秒保留句号。只处理普通句号，跳过问号、感叹号和省略号等。语义上已经讲完但没有停顿时也可能发生误合并。另对段内中文紧接英文术语的情况，仅在匹配完整词典短语且段内没有 300 毫秒以上停顿时连接。

- 12 条合成单句均一次生成，时长约 8.5 至 10.6 秒。修复前每条在切分点都有句号，修复后这 12 处都已续接。4 组有意停顿的多句对照输出与修复前相同。
- 将这 12 条随机重排成 3 段约 37 至 42 秒的口述，后两段叠加合成底噪。原始分段文字拼接时，12 处句中切分和 9 处句间停顿都有句号。修复后前者全部续接，后者全部保留。使用已安装的语音程序和隔离词库回放，3 段最终结果与测试一致。测试没有打开麦克风。分段内部仍有误识别，例如句尾多出的“儿儿”或“不是”。
- 原 80 段、补充 40 段及原 20 组拼接的目标词命中数保持 73、37 和 74。短句中 3 条技术词前的句号改为空格。没有更改术语拼写或添加错词映射。以上为合成音频结果。

[合成与回放脚本](../../long_dictation.py)复用 [Piper 合成环境](../../synthesize_terms.py)。在该环境中用 `python tests/long_dictation.py "$out" --synthesize "$models/zh_CN-huayan-medium.onnx"` 生成音频。使用下节配置的本地语音环境运行 `"$py" -sB tests/long_dictation.py "$out"`，再加 `--paragraphs` 测试长段。语速和拼接顺序使用固定随机种子。测试音色模型 SHA-256 为 `9929917bf8cabb26fd528ea44d3a6699c11e87317a14765312420be230be0f3d`。

## 复测与回退

从 desktop-voice 目录运行。原始音频与校验清单保留在本机测试缓存，验证集位于其下的 validation。下列命令使用本机运行包，无需实验用的权重、编译缓存或合成环境。

```sh
base="$HOME/.local/share/gboard-local-voice"
d="$HOME/.cache/gboard-voice-bench/tech80"
py="$base/venv/bin/python"
out="$(mktemp -d)"
export LD_LIBRARY_PATH="$base/intel-npu-1.39.1${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export TOKENIZERS_PARALLELISM=false OPENVINO_TELEMETRY_OPTOUT=1
nice -n 16 "$py" -sB tests/compare_asr.py "$d" qwen-live --hints --output "$out/short.json"
nice -n 16 "$py" -sB tests/compare_asr.py "$d" qwen-live --hints --validation "$d/validation" --output "$out/validation.json"
nice -n 16 "$py" -sB tests/qwen_multi.py "$d" qwen-live "$out/multi.json"
nice -n 16 "$py" -sB tests/check_qwen_worker.py "$d"
nice -n 12 /usr/bin/python3 -B tests/check_live_path.py --qwen --long
```

模型位于 `~/.local/share/gboard-local-voice/models/qwen-w8`，含分词器和独立二进制图，占约 1.94 GiB。运行时不依赖实验目录。可以用 `/usr/bin/python3 -B install_qwen.py --zipformer` 切回旧方案，首次使用 Whisper 可能重新编译。Zipformer 的 NPU 编码图和 CPU 权重均保留。

在新环境上重新构建时，先按[原模型来源](../README.md)准备 models/qwen 的三个 ONNX 文件和 tokenizer 子目录，按[实验环境](../QWEN-NPU.md)准备 Python 依赖及 qprobe/deps 中的 tokenizers 0.22.2。使用新目录，避免覆盖运行包。准备好设备专用图后再启用。

```sh
nice -n 16 "$py" -sB tests/qwen_decoder_npu.py "$d" --export-audio
nice -n 16 "$py" -sB tests/qwen_compact.py "$d"
/usr/bin/python3 -B install_qwen.py --stage "$d"
/usr/bin/python3 -B install_qwen.py --enable
```
