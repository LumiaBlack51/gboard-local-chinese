# 可选的 Intel NPU 语音候选

Zipformer 负责实时字幕、停顿检测和默认上屏结果，可使用 [NPU 编码器](../zipformer/README.md) 或原始 CPU 引擎。另行启用 Whisper 备选后，语音输入会同时启动一个短时进程加载多语 Whisper tiny。它只提供第二候选，由用户选择。中文与英文混说时，Whisper 可能误写或漏掉英文。没有可选结果时仍可使用原有流程。

结束录音后，额外等待预算为 300 毫秒，包含管道传输、推理和完整响应校验。缺少权限、模型或运行库时跳过 Whisper。加载、推理或通信失败、超时、空结果都保留 Zipformer 结果。整次录音超过 30 秒时释放 Whisper 和它的音频缓冲区，Zipformer 继续识别，仍可使用 NPU。每次调用只处理一句 16 kHz 单声道 PCM16，音频经匿名管道传递，不保存录音或识别结果。磁盘缓存只用于编译后的模型。安装和显式检查之外没有常驻服务、后台下载或定时任务。

响应管道关闭后即可使用有效结果。短时线程在返回结果后回收原生运行库和子进程，正常退出最多等待 500 毫秒，超时发出强制终止信号后再等最多 250 毫秒。取消或识别超时会立即发出终止信号。启动线程退出也会触发 Linux 父进程退出信号。内核处于不可中断睡眠时须等系统调用恢复后才能执行终止操作。

## 已安装时检查

在桌面端源码目录 `desktop-voice` 或部署后的应用根目录执行以下命令。各命令均不访问麦克风。

```sh
base="${GBOARD_VOICE_HOME:-$HOME/.local/share/gboard-local-voice}"
py="$base/venv/bin/python"
"$py" -m npu
"$py" -m npu --prepare
"$py" -m npu --test
```

- 默认检查设备节点、驱动名、当前会话的实际读写权限、Python 模块和模型文件。退出码 1 表示尚未就绪。`ready_to_probe` 仅表示可以继续探测。
- `--prepare` 枚举设备并请求 OpenVINO 在指定的 `NPU` 设备上编译模型，缓存位于 `$base/cache/whisper-npu`。第一次编译可能比每句等待预算长，建议先执行一次。
- `--test` 包含预编译，并在 NPU 上转写随 Sherpa 模型提供的公开 `models/mixed.wav`。它先核验该样本的 SHA-256，报告加载及解码耗时和样例文本。测试不设 300 毫秒截止时间，单次样例无法代表实际识别率和上屏延迟。

若 `/dev/accel/accel0` 的 `read_write` 为 `false`，请由管理员确认账户应有设备使用权。设备上的用户 ACL 或所属组均可授予读写权限。用 `getfacl /dev/accel/accel0` 检查设备 ACL，直接设置在当前节点上的 ACL 可能在重启后失效。若按 [Intel 的 Linux 安装说明](https://github.com/intel/linux-npu-driver/releases/tag/v1.39.1) 加入 `render` 组，需要注销并重新登录，让桌面和 Fcitx5 继承新的组权限。安装脚本不会更改组、文件权限策略、内核或固件。

## 初次部署

先按桌面端说明安装 CPU 语音组件。以下步骤针对 Ubuntu 24.04 系列 x86-64、CPython 3.11 至 3.13。可复用已安装的 Intel NPU 用户态驱动和 Level Zero，缺少时可选用下方的私有库。安装依赖、模型与驱动需要联网，后续识别使用本地文件。

```sh
base="${GBOARD_VOICE_HOME:-$HOME/.local/share/gboard-local-voice}"
py="$base/venv/bin/python"
"$py" -m pip install --require-hashes --only-binary=:all: -r npu/requirements.txt
"$py" -m npu.fetch_model --download
# 需要私有库时执行。依赖系统 dpkg-deb 和 libtbb.so.12。
"$py" -m npu.fetch_driver --download
"$py" -m npu --test
```

省略两个下载命令的 `--download` 可离线验证现有文件。安装拒绝覆盖校验失败的目录。已包含私有驱动时，这套可选组件约占 433 MiB 磁盘，含约 76 MiB 模型、147 MiB 私有驱动和 210 MiB Python 运行库。另需编译缓存，Core Ultra 7 258V 本次约 211 MiB。不同驱动和 Python 版本占用会有差异。

- [多语 Whisper tiny FP16](https://huggingface.co/OpenVINO/whisper-tiny-fp16-ov/tree/44662d68573bd732e50fc295d1c1ec47e77f67df) 使用 Intel 发布的 OpenVINO IR。安装器固定了版本、各文件长度与 SHA-256。无需 PyTorch 或本地转换。自备模型须是 [OpenVINO GenAI 支持的多语 Whisper 导出格式](https://docs.openvino.ai/2026/openvino-workflow-generative/inference-with-genai/inference-with-genai-on-npu.html)，默认放入 `$base/models/whisper-npu`。可用 `--model 目录` 指定检查路径。
- [Intel 1.39.1 发布包及其指定的 Level Zero 1.34.0 快照](https://github.com/intel/linux-npu-driver/releases/tag/v1.39.1) 分别按 GitHub 发布资产和 Ubuntu PPA 软件包索引中的 SHA-256 核验。安装器用 `dpkg-deb --extract` 只保留四个运行库和所需符号链接，放在 `$base/intel-npu-1.39.1`。仅 NPU 子进程和手动准备命令调整动态链接路径，并设置 `OPENVINO_TELEMETRY_OPTOUT=1`。不会调用其他应用的私有库或运行 Debian 安装脚本。

## 切换

在上面的 `base` 所指目录，`backend` 的单行内容决定下次语音会话尝试的后端。写入 `npu` 启用可选候选，写入 `cpu` 或不提供该文件时仅使用 CPU。启动器还接受优先级更高的环境变量 `GBOARD_VOICE_BACKEND`。

```sh
printf '%s\n' npu > "$base/backend"
# 如需关闭
# printf '%s\n' cpu > "$base/backend"
```

## 接入与验证

启动时可以传入 `try_open(on_status=callback)`。回调只收到下列固定字符串，适合在界面显示最近一次尝试的状态。回调应立即返回，不访问网络、日志或词库。

| 状态 | 含义 |
| --- | --- |
| `unavailable` | 启动前条件不满足，继续使用 Zipformer |
| `long_audio` | 录音超过 30 秒，关闭 Whisper，主编码器状态单独记录在 `encoder` |
| `started` | 已启动独立进程，模型正在加载 |
| `ok` | 在期限内收到有效转写，仍由上层判断是否加入候选 |
| `timeout` | 在期限内未收到完整结果 |
| `failed` | 加载、识别或响应校验失败 |
| `cancelled` | 在结束前关闭会话 |

在源码目录运行 `python3 -B -m unittest npu.test_npu` 可使用模拟运行库测试权限回退、一次性进程、取消、超时、退出阻塞和下载校验，全程不连接网络。

本机实测使用 Core Ultra 7 258V、OpenVINO 2026.5.1 和公开 `mixed.wav`。每次启动独立进程，先留出 850 毫秒模拟录音与模型加载重叠，再交付约 5.1 秒的完整音频。7 次均在 300 毫秒内返回，额外等待 99 至 161 毫秒，中位数 137 毫秒。在未给模型留出加载时间时也验证过超时回退。计时不含语音采集、主识别器、纠错框或上屏。该样本的英文仍有错词。另一次跟踪进程网络调用只观察到本地名称服务套接字访问。
