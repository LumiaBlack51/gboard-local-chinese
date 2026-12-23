# 手机与 Linux 语音改词

这份说明适用于本地增强键盘 1.3.12、更新器 16 和现有的 Qwen 离线语音服务。语音推理和普通键盘选词学习各自保留原有实现。

## 安装与配对

[1.3.12 语音预览版](https://github.com/LumiaBlack51/gboard-local-chinese/releases/tag/v1.3.12-voice.1)提供键盘四个分包、语音组件 7 和更新器 16。请使用预览版附件的 SHA256SUMS.txt 校验。仓库根目录的发布清单、安装脚本和自动更新仍指向稳定版。可选校对组件沿用 [v1.3.11](https://github.com/LumiaBlack51/gboard-local-chinese/releases/tag/v1.3.11) 的 proofread.apk。

本机改词无需联网或配对。跨端共享需要以下准备。

1. 两端先配置[词库共享](DICTIONARY-SYNC.md)。服务端更新 `sync/server.py`，Linux 的同步脚本目录同时更新 `desktop.py` 和 `voice_sync.py`，并为运行定时任务的 Python 安装 `cryptography`。桌面识别和候选功能见 [Fcitx5 语音插件](../desktop-voice/README.md)。
2. 首次配对时，在 Linux 的 Rime 目录下创建仅本人可读写的 `voice-local/sync.key`，内容为 32 字节随机二进制数据。已配对的设备请保留原文件。普通词库的设备令牌和语音密钥分别管理。
3. USB 配对需要与主键盘同签名的临时 [VoiceLearningCheck](../tests/voice-learning/) 测试包。安装临时包后，在项目根目录执行 `python3 tests/voice-learning/pair.py --serial "$SERIAL"`。脚本默认读取 `~/.local/share/fcitx5/rime/voice-local/sync.key`，自定义目录可用 `--key` 指定密钥文件路径。确认 `paired=true` 后执行 `adb -s "$SERIAL" uninstall local.gboard.voicelearningcheck` 移除临时包。发布附件不含签名私钥、配对密钥或测试包。仅安装公开 APK 可在本机学习，首次跨端配对还需要签名方提供配套测试包，或在自签名环境中构建整套组件。

自行构建时，按[构建说明](BUILD.md)准备键盘与更新器。在单独的预览版工作副本中，将 `release_version.py` 中的 `VERSION`、`VOICE_CODE`、`UPDATER_CODE` 分别设为 `'1.3.12'`、`7`、`16`，并把 `enhanced/updater/AndroidManifest.xml` 中的 versionName 和 versionCode 设为 `1.3.12` 和 `16`。语音组件按 [Qwen 构建说明](../enhanced/qwen/README.md) 单独打包。

## 使用

1. 在普通输入框听写，文字填入后 60 秒内直接替换短词。选词结束后让修改稳定约 1.2 秒，再离开输入框。每段最多学一处修改。
2. 下次在相近语境听到同一错词时，手机提示「改为…」。点它或再手动修改一次即可确认。电脑端也可以从语音候选中选词。
3. 相近语境中累计两次确认、没有冲突且匹配足够强时才自动改词。两端各一次也可以。手机点「恢复识别原文」或把自动改过的词改回去，电脑端在预览时选原文，都可以停用相应纠正。
4. 手机增强设置中可以关闭「学习语音上屏后 60 秒内的短词修改」。该开关同时暂停读取和交换手机语音改词，不清除已保存的记录。更新器「词库共享设置」可查看最近一次交换的其他设备记录数。桌面端在 Rime 目录创建 `voice-local/sync.off` 可停用共享及读取对端结果。

只有编辑器支持周边文本且可确认刚填入的范围时，才能跟踪改词。密码、禁止个性化学习、切换输入框、隐藏键盘、选区未完成、附加文字、单纯删除、数字、网址、邮箱和明显的代码片段会跳过。语境依据邻近词匹配，可能误判。整句重写或没有上下文的孤立单词不适合这样学习。改词发生在识别和常规校对之后，不改变 NPU 模型权重。

## 范围和同步

手机沿用 Android JobScheduler 每小时调度，Linux 沿用插电时每小时同步的用户定时器。两台设备的交换独立完成，刚改过的词可能要等各自下一次同步才能在对端生效。旧版 Windows 客户端只参与原词库和选词计数同步。

手机键盘仍没有联网权限。更新器通过签名保护的 provider 传递加密记录，复用原有 HTTPS 与设备验证。每台设备提交自己的完整快照，服务端只替换这台设备的那份，返回其他已配对客户端的快照。新客户端只在收到 X-Voice-Edits 响应头后处理语音数据。客户端验证所有返回记录后再原子替换缓存，不将下载的数据作为本机新确认上传。

通过 USB 首次配对的专用密钥由手机键盘与 Linux 持有。语音快照采用 AES-256-GCM，每次使用随机 12 字节 nonce。内容包含短词替换、0 至 3 的状态分值、每台设备的上下文标签盐和截短的 HMAC-SHA256 标签。VPS 存储密文，仍能观察设备、交换时间及长度。原有中文词库协议保持不变。语音快照不包含音频、完整听写、周边原文、应用名、逐键记录或键盘编码。客户端在本机私有目录处理明文。早期桌面 16 字节盐的旧语境记录仍只在本机使用。关闭学习不主动撤销已有快照，卸载或清数据会丢失本地配对。

## 检验

使用 `python3 -B -m unittest discover -s tests -p 'test_voice*.py'` 检查键盘回调及跨语言加密往返。Linux 同步任务使用系统 Python 的 cryptography 包。桌面上下文回归位于 `desktop-voice/tests/test_context.py`。

`tests/voice-learning` 是临时同签名 instrumentation，不随正式应用安装。配对模式只接收一次来自 USB 调试 shell 的 32 字节密钥，拒绝覆盖不同的已有密钥。`pair.py --serial SERIAL` 读取权限受限的本地密钥文件，不将密钥放入命令行或 APK。合成编辑检查使用独立的 InputConnection，并在验证后移除测试记录及检查包。不要将配对密钥、同步缓存或签名文件放入源码库。
