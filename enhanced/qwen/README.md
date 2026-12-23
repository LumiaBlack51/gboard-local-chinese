# 骁龙 8 Elite 离线语音

仅适配本机 SM8750 的 Hexagon v79。模型来自 [Qwen3-ASR 0.6B](https://huggingface.co/Qwen/Qwen3-ASR-0.6B)（Apache-2.0），使用桌面端相同的 [Sherpa-ONNX int8 导出](https://huggingface.co/csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/tree/68818b2313fe77bd06f6a7c5068ff3ef59d02b8a)。转换后的固定形状 FP16 图使用 ONNX Runtime Android QNN 1.29.0、QNN Runtime 2.42.0，随包附上许可证。技术词使用桌面公开索引开头 32 条，未加入私人词库。

## 手机行为

使用增强键盘原有的麦克风按钮，正常停顿自动结束，点结束录音也能提交。键盘继续负责麦克风、上屏和本地校对。语音服务只从键盘传来的 16 kHz 单声道 PCM 管道启动 Qwen。旧客户端直接录音的兼容路径仍使用原识别器。

- Zipformer 在 CPU 上提供实时预览和语音端点。遇到可能的中英切换，端点还要通过最近 700 毫秒的音量检查。自动结束仍受录音环境影响。
- 首个有信号的音频包触发 Qwen。声学卷积、18 层音频编码器、28 层文字解码器和词表投影使用 QNN HTP。每张图均禁用 ONNX Runtime 的 CPU 回退。CPU 负责声谱、输入嵌入、缓存、分词、打分及分段。声音不落盘。30 秒没有新推理时关闭 Qwen 会话。
- 每段最多 6 秒，优先在低能量处切段。段间根据两边静音合并句号，保留问号和感叹号。提示复述时缩短或清空提示重试。如果数字不一致、复述未解决、无结果、推理故障或结束后等待超过 15 秒，使用同次录音的 Zipformer 结果和原标点模型。正式包只记录耗时及后端，不写入音频和转写内容。
- 语音组件负责识别。配套的 1.3.12 键盘另行提供[上屏后改词学习](../../docs/VOICE-LEARNING.md)。手机保留已有的输入面板、录音时限和校对流程。旧键盘仍可能调整全大写词的大小写。
- [语音预览版](https://github.com/LumiaBlack51/gboard-local-chinese/releases/tag/v1.3.12-voice.1)提供版本号 7，需手动安装。管理应用遇到旧公开清单中的语音版本 6 会拒绝降级。保留原包备份，不能直接用版本 6 覆盖版本 7。以后修复请用同签名且版本号不低于 7 的构建。

## 构建

在项目根目录使用 Linux、JDK 17、Android SDK 36、Python 3.12、curl 和 patchelf。设置 ANDROID_BUILD_TOOLS_VERSION=36.0.0。先准备好桌面模型的 tokenizer、embedding、zero、scale、freq 和公共技术词索引。脚本只读取这些文件。从 [v1.3.11](https://github.com/LumiaBlack51/gboard-local-chinese/releases/tag/v1.3.11) 下载已签名的 voice-helper.apk（版本 6），放在 artifacts/qwen/previous.apk，打包时校验原包 SHA-256。原 Sherpa 依赖的 ORT 1.28.2 使用单独的 SONAME，与 QNN Java 运行时共存。

```sh
python3 -m venv artifacts/qwen/venv
. artifacts/qwen/venv/bin/activate
pip install onnx==1.19.1 numpy==2.2.6 tokenizers==0.22.2 patchelf
export ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}"
export ANDROID_BUILD_TOOLS_VERSION=36.0.0
python enhanced/qwen/fetch.py
python enhanced/qwen/prepare.py
python enhanced/qwen/build.py --test
adb -s "$SERIAL" install -r artifacts/qwen/test/voice.apk
python enhanced/qwen/compile_phone.py --serial "$SERIAL"
adb -s "$SERIAL" uninstall local.gboard.asrtest
python enhanced/qwen/build.py --unsigned
```

调试包在自己的 UID 内编译固定形状的图，每次编译执行一次合成张量并核验导出的上下文文件。正式包只含已编译的设备图，另含本地词表、嵌入和声谱变换。编译器和驱动变化后应重新生成并验证。Android 端模型使用 16 个位置的统一计算块，单步解码时只有首行进入缓存。归一化先按行缩放再求平方，避免 FP16 溢出。

按 [构建说明](../../docs/BUILD.md) 在持有原签名的环境用 apksigner 签署 artifacts/qwen/release/aligned.apk，或配置好该环境后省略 --unsigned。先核验与原 APK 的签名一致，再通过 adb install -r 覆盖安装。不要卸载主键盘。此包约 1.97 GB，首次使用还会把约 1.74 GB 的模型放入语音服务私有目录。

[40 段合成录音的真机结果](../../tests/results/phone-qwen-sm8750.json)使用桌面同一批独立验证样本和目标词匹配规则。计时从内存中的单段 PCM 开始，包含特征处理、推理和词元拼接，不包括加载、等待停顿、校对和上屏。词语命中不能代表整句准确率。

## 复核合成语音

先按[桌面测试步骤](../../desktop-voice/tests/asr80/compact/README.md)用 --validation 合成 40 条样本。完成 compile_phone.py 后，在卸载测试包前运行以下命令。--clips 指向包含 audio 子目录的验证集目录。测试脚本逐段校验音频哈希，只把合成样本、词表、嵌入与声谱模型送进测试包。第二条命令可离线重算同一组结果。

~~~sh
python3 -B tests/qwen/validate.py --serial "$SERIAL" --clips "$HOME/.cache/gboard-voice-bench/tech80/validation"
python3 -B tests/qwen/validate.py --log artifacts/qwen/validation.log
~~~

正式服务管道另用 [PipeCheck](../../tests/qwen/pipe/) 检查。测试包需与目标语音服务同签名，assets 中包含两个合成片段 first.pcm 和 second.pcm。安装测试包后运行 `SERIAL="$SERIAL" bash tests/qwen/pipe/verify-service.sh`，依次检查短句、自动结束、长句、静音、取消和再次开始。
