# 语音输入验证记录

## 多模型中英混合短句测试

当前桌面入口为 **Win+V**。隔离快捷键测试覆盖新按键、旧组合键放行、先松开 Win、按键连发及再次按键结束。参见[模块测试](addon/README.md)和[当前 Qwen 识别与长句测试](tests/asr80/live/README.md)。

早期对比包含 [Qwen 文字解码器 NPU 实测与续航估算](tests/asr80/decoder/README.md)，附同轮对照、逐条结果与功耗原始采样。

查看[九种配置的本机对比与逐条记录](tests/asr80/README.md)。复用下方同一批 80 条合成测试音频，单列 24 条技术词混说短句、结束等待和 CPU 开销。

## 通用技术词表和英文热词

同一台 Intel NPU 依次运行旧版和新版本，使用同一批 80 条离线生成的 16 kHz 音频、公开汉字读音表、空个人词库。样本由两种英语音色、不同语速和一种普通话音色生成。部分中英短句由不同音色拼接，和真人在同一句中切换语言有明显区别。这些开发用样本也用于检查和调整权重，不能用于估计真人准确率。

| 组别 | 旧版首选 | 新版解码原文 | 新版首选 | 新版首选或候选 |
|---|---:|---:|---:|---:|
| 技术词 | 18/52 | 25/52 | 30/52 | 31/52 |
| 普通词 | 8/12 | 8/12 | 8/12 | 8/12 |
| 近音干扰句的原词保留 | 13/16 | 14/16 | 14/16 | 14/16 |

按指定目标的完整拼写及英文词边界计数，忽略大小写。未计入另一条可选 Whisper 输出。这项指标只衡量目标词命中，无法衡量整句是否正确。技术组中 semantic analyzer 从 2/4 到 3/4，SPI 为 1/4，I2C 从 0/6 到 1/6，另有一条可选。读作「I 方 C」的两条都漏掉字母。只有保留了字母的文字才有足够线索做缩写还原。全部短句的文本复核耗时中位数约 0.193 和 0.335 毫秒，模型和索引加载时间另计。查看[逐条结果及波形校验值](tests/technical-results.json)。

使用[合成脚本](tests/synthesize_terms.py)说明中的独立 Piper 环境准备音频。在加入扩展前保留旧版源码目录，设为 `OLD`，安装扩展后可执行以下离线对比。两组各 80 条由独立解码状态处理，复用权重。无需麦克风或桌面输入框。

```sh
base="$HOME/.local/share/gboard-local-voice"
table="$HOME/.local/share/fcitx5/rime/cn_dicts/8105.dict.yaml"
"$base/venv/bin/python" -B tests/benchmark_terms.py "$D/manifest.jsonl" --readings "$table" --source "$OLD" --output "$D/old.jsonl"
"$base/venv/bin/python" -B tests/benchmark_terms.py "$D/manifest.jsonl" --readings "$table" --index "$base/technical/index.json" --output "$D/technical.jsonl"
```

## 手动结束、长停顿与中英纠错

轻按后，录音和暂停选词都没有倒计时。下文较早版本的静音结束时间仅作历史记录。

- 独立 Fcitx5、D-Bus 和 PipeWire 虚拟麦克风中，先等待 7.6 秒，再播放两遍公开双语样本，中间静音 125 秒。期间录音一直有效，提交数为零。Enter 后约 629 毫秒只提交一次，两段中英文都保留。安装后用 32 秒停顿复测，Enter 后约 627 毫秒提交。两次主编码器均为 NPU，超过 30 秒时 Whisper 状态为 `long_audio`。
- 长按和反相双声道测试中，松键后一次填入。静音时再按快捷键结束没有产生虚构文本。已说话后按 Esc，录音流消失且没有提交。还验证了小键盘 Enter、按键重复、切换焦点、Tab 暂停、选择候选和 Rime 词库热更新。
- 早期按听写样例添加的纠错已移除。对比此前的桌面基础词表，文件逐字节一致。使用本机词典和临时学习目录做三轮验证，初始不改、改过一次后出候选、二次确认后在相似上下文中自动纠正。改回原词或按 0 后停用，冲突只出候选。
- 独立 D-Bus 和真实 Fcitx5 插件中模拟输入框回执，覆盖选中修改、退格重输、中文和英文、回车提前交接、密码和敏感标志、外部范围变化、失焦、关闭开关和进程退出。独立 Rime 验证二次确认前后键盘候选的出现和消失。测试未操作真实应用的输入框。
- 50 项识别与词库单元测试通过。Zipformer 和 Whisper 的 24 项测试中通过 23 项，跳过需要原始浮点模型路径的一项。本机部署的 NPU 缓存已通过上面的完整听写测试。

在本目录执行以下命令可复测，不会访问桌面麦克风。

```sh
base="$HOME/.local/share/gboard-local-voice"
"$base/venv/bin/python" -B -m unittest discover -s tests
"$base/venv/bin/python" -B -m unittest zipformer.test_encoder zipformer.test_stream zipformer.test_prepare npu.test_npu
/usr/bin/python3 -B tests/check_addon.py --addon "$HOME/.local/share/fcitx5/addon/localvoice.conf"
/usr/bin/python3 -B tests/check_edit_learning.py --addon "$HOME/.local/share/fcitx5/addon/localvoice.conf"
/usr/bin/python3 -B tests/check_rime.py
/usr/bin/python3 -B tests/check_live_path.py --npu --long 125
```

## 历史记录 · Zipformer 编码器迁移到 Intel NPU

在 Core Ultra 7 258V 上保留原版 CPU INT8 编码器用于回退。NPU 使用同一 Sherpa-ONNX 中英移动模型包中的原始浮点编码器，首次编译约 16 秒，产物约 149 MiB。直接编译动态 INT8 图会使部分注意力状态为零，故不部署该图。录音时只导入已校验的缓存。两路均使用相同的双语分词表、解码器、联合网络和 1.5 秒停顿阈值。

### 耗时

对同一个官方 5.1 秒 mixed.wav，以每 50 毫秒一块的实时速度送入模拟采集管道。三种配置轮换，每种启动 4 个独立进程，均保留 Whisper 备选。每次从按键启动到进程退出，涵盖词库、模型加载、识别、标点、纠错和子进程。旧版每次重读词库，新版可在同一登录会话复用索引。下表均为中位数。原始记录见 [benchmark-results.json](tests/benchmark-results.json)。

| 版本 | 累计 CPU 秒 | 开始至首段文字 | 松键信号至校对稿 |
|---|---:|---:|---:|
| 原版 CPU 编码器 | 16.115 | 1507 ms | 334 ms |
| 优化线程和词库后的 CPU 编码器 | 3.122 | 1238 ms | 320 ms |
| 同样优化后的 NPU 编码器 | 2.610 | 1185 ms | 334 ms |

累计 CPU 时间为各线程及被回收子进程的用户态和内核态之和，可能超过录音时长。整体约减少 84%，其中主要收益来自限制线程和词库复用，单独换编码器相对优化后 CPU 路径约减少 16%。预览生成速度与原版接近。松键信号计时不含 Fcitx5 防抖、预览停留或屏幕绘制。未测功耗，不能换算为续航增益。

完整安装版另在隔离的 Fcitx5 和 PipeWire 中实测。轻按后再播放，结束播放约 2.36 秒后提交，含 1.5 秒停顿检测。长按时从松键到提交约 0.96 秒，另一次模拟采集测试为 0.87 秒。两种模式均有 Zipformer 编码器与 Whisper 的 NPU 成功状态，退出后没有语音子进程。

### 识别一致性

- 公开音频为同包 4 段中英混说和[另两段单语样本](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07/test_wavs)。使用同一组热词和四路径解码，6 段最终文本全部一致。本机词库再测 6 段也全部一致。关闭热词后，4 段中英混说有 3 段一致，一段开头为「是不是」或「这个是」，英文部分保留。另有一条纯英文样本输出不同。
- 20 段本机 Piper 合成短句中，启用热词后 19 条与 CPU 的最终文本完全相同，剩余一条有英文片段差异。独立合成的短词 in 在两条路径上均有空输出。额外用低保真 eSpeak 做压力测试，原版和新版均有多条漏词或空输出，启用热词时两者 16/20 条文本相同。相同包括两者都错的情况，不能看作正确率。测试不涵盖真人口音或实际麦克风噪声。
- 独立验证了 roos、哎嗯的语境替换、标点、大小写、姓名和代码保护、个人教学及按 0 撤销偏好。模拟 NPU 缓存丢失以及第 8 块推理失败，两次 CPU 恢复均返回完整语句。
- 37 项语音、学习与回退测试和 24 项设备、安装、解码及模型测试通过。真实 NPU 及多段波形用例依赖本地模型包，可见 [流式测试](zipformer/test_stream.py) 的环境变量说明。

```sh
base="$HOME/.local/share/gboard-local-voice"
"$base/venv/bin/python" -B -m unittest discover -s tests
"$base/venv/bin/python" -B -m unittest zipformer.test_encoder zipformer.test_prepare zipformer.test_stream npu.test_npu
/usr/bin/python3 -B tests/check_live_path.py --npu
/usr/bin/python3 -B tests/benchmark_session.py --rounds 4
```

上述耗时测试使用本机词库进行正常只读查询，在临时会话目录构建私有索引。重现旧版对照时向最后一条命令追加 `--old 旧版启动器路径`。有 16 kHz 单声道公开 WAV 样本目录时，可运行 `"$base/venv/bin/python" -B tests/compare_zipformer.py 样本目录 --cache "$base/cache/zipformer" --hotwords`，只应提供非私密测试样本。

## 麦克风和 NPU 修复版

- 27 项识别、词库、音频采集和故障处理测试及 11 项 NPU 测试通过。补充了短按、无声、音量过小、单边有效、左右反相、需要确认的备选以及未标记的按键重复测试。
- 同一台电脑的 NPU 已获得当前账号的设备访问权限。公开样本 7 次缓存预载后的解码返回耗时 99～161 毫秒，中位数 137 毫秒。前端等待的是完整推理响应，进程回收另行完成。NPU 不单独决定自动填入的内容。
- 仅检查实际麦克风的输入电平，确认有 PCM 样本，未转写或保存这段声音。无法据此判定最初失败时的按键序列、说话内容或音量。
- 最终安装版在独立的 Fcitx5、D-Bus、PipeWire 和 WirePlumber 环境里跑通从快捷键到上屏的完整流程，使用真实 pw-record、CPU 双语识别和本机 NPU。给虚拟麦克风播放公开双语样本，持续模拟长按时的多次松键与按下，普通双声道和反相双声道各只提交一次，NPU 均返回成功。最终版本中，轻按后再说话从音频播放完成并额外等待 100 毫秒到提交用时约 1.54 秒，长按松键到提交约 749 毫秒，均包含约 450 毫秒的预览。录音设备和窗口均为隔离测试环境，不代表用户真人语音效果。
- 复测完整流程可在本目录运行 `python3 -B tests/check_live_path.py --npu`。省略 `--npu` 则只校验 CPU。独立音频测试用 `python3 -B tests/check_pipewire.py --invert-right` 检查反相。需要 WirePlumber 0.4 的 policy.conf，测试拒绝使用带有真实 ALSA 设备的图。

## 历史记录 · 轻按后再说话

原版本在第一次松键时停止采集，直接松开后再说话时无法收到讲话内容。现已增加轻按模式和独立的再次按键停止逻辑。先按 100 毫秒，松键 550 毫秒后向隔离 PipeWire 虚拟源送入官方 mixed.wav，全程不再按键。通过真实 Fcitx5 模块、pw-record 和本机 NPU 得到了中英识别结果，停顿后只提交一次。另测了长按、按键重复、点击后手动停止、开始后丢失焦点、无声 7 秒自动结束和 Esc 取消。测试不模拟向真实应用发送消息。

## 第一版历史记录

本机为 Intel Core Ultra 7 258V、Zorin OS 18.2、Fcitx5 5.1.7、librime 1.10.0。验证使用临时用户目录、私有 D-Bus、独立 Fcitx5 及公开双语测试音频。前台输入法没有重启，未使用麦克风或向实际应用输入内容。

### 结果

- 21 项语音识别、标点、大小写、同音词、显式别名优先级、拒绝替换、词表故障和学习边界测试通过。8 项 NPU 模拟与包校验测试通过。
- 已安装模块在独立会话启动时自动发现。实测预览、差异高亮、Tab 暂停、数字和点击选择、原文恢复、自动提交、密码和敏感标志、焦点和光标变化、未完成拼音、异常退出和进程组清理。
- 安装、重复安装和停用在临时目录通过。完整雾凇方案验证了中文、英文与中英混合个人词热更新，实际候选选择、隐私过滤及英文键盘选词的回读也已验证。GTK 编辑器通过私有 Broadway 显示服务测试。
- 公开 mixed.wav 通过真实识别引擎和 Fcitx5 提交。测试选中一个英文词后验证键盘候选，增加错听别名后重新识别并核对键盘提交。单个样本不代表整体准确率。
- 本机可选 NPU 私有运行库、Whisper tiny 和驱动文件均已校验。当前账号不能读写设备节点，未完成真实 NPU 编译或推理。Whisper tiny 的 CPU 对照样例未准确识别部分英文，因此产品只把可选 NPU 结果交给用户选择。

### 实时模拟延迟

安装后的程序在独立 Fcitx5 中响应按键，模拟录音进程按 50 毫秒一块送入 5.1 秒的公开 16 kHz 单声道音频。三个独立会话均使用真实 Zipformer 和 CT-Transformer，未使用真实个人词库，NPU 不可用。结果以私有输入上下文发出的面板和提交信号为准，包含事件轮询误差，未计入真实声卡启动、桌面绘制或应用渲染。

| 轮次 | 按键到模拟采集开始 | 松键到预览 | 松键到自动填入 |
|---|---:|---:|---:|
| 1 | 86 ms | 125 ms | 574 ms |
| 2 | 85 ms | 135 ms | 582 ms |
| 3 | 83 ms | 104 ms | 556 ms |

该样本包含可选择记忆的英文词，自动填入用时包含约 450 毫秒的预览。每轮结束后独立 Fcitx5 的子进程均已退出。

### 复现

在已安装的测试机器上，从源码 `desktop-voice` 目录运行。依赖系统 Python 的 PyYAML、dbus、PyGObject、GTK 3、broadwayd、Rime 公共词典和 librime-bin。注册检查需要已经安装本地语音插件的雾凇方案。测试不会把当前桌面会话的 D-Bus 地址传入测试输入法。

```sh
base="$HOME/.local/share/gboard-local-voice"
py="$base/venv/bin/python"
"$py" -B -m unittest discover -s tests
"$py" -B -m unittest npu.test_npu
/usr/bin/python3 -B tests/check_deploy.py
/usr/bin/python3 -B tests/check_editor.py
/usr/bin/python3 -B tests/check_registration.py
/usr/bin/python3 -B tests/check_rime.py
/usr/bin/python3 -B tests/check_addon.py --addon "$HOME/.local/share/fcitx5/addon/localvoice.conf"
/usr/bin/python3 -B tests/check_pipeline.py --launcher "$base/bin/voice-worker"
/usr/bin/python3 -B tests/check_realtime.py
```

真实麦克风、长时间真人口述、实际应用快捷键兼容性以及 NPU 性能仍需在相应环境中验证。
