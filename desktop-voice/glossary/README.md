# 离线技术术语表构建器

`build.py` 从公开技术文档、源码注释和词汇表中提取编程短语、硬件缩写及工具名。只需 Python 3.11 或更新版本的标准库。脚本只在显式运行时读取资料和生成文件，不启动输入法、不访问录音或个人词库。

## 构建和复现

在 `desktop-voice` 目录执行。第一次从固定的 13 个 HTTPS 地址下载共约 11.2 MiB 的资料。输出路径由调用者指定。示例用临时目录，方便先检查结果。

```sh
workdir=$(mktemp -d)
python3 -B glossary/build.py --cache "$workdir/cache" --output "$workdir/terms.tsv"
python3 -B glossary/build.py --cache "$workdir/cache" --output "$workdir/again.tsv" --offline
cmp "$workdir/terms.tsv" "$workdir/again.tsv"
sha256sum "$workdir/terms.tsv"
```

缓存可复制到另一台机器，文件名保持与 [sources.json](sources.json) 一致。`--offline` 禁用网络，缺文件或校验失败即停止。每次读取缓存也会复核 SHA-256。下载中断后可重新执行，已校验的文件会复用。遇到哈希不符时，请先核对来源，再单独移走损坏的缓存文件。如果上游重新打包，应先核对内容和授权后再更新清单。

默认输出为 1,108 个词条，包含 572 个短语、305 个缩写、231 个名称。排序前 512 项含 338 个短语、123 个缩写和 51 个名称。Python 3.12 上验证的默认 TSV 为 36,104 字节，SHA-256 为 `9d37d3dcc10611350eda4b68b52a2122d56b49bf86d115b3914be68f6d8d6b39`。这个数目表示提取后的词条数，输入法会另行筛选可编码的热词。

每行四列，UTF-8 编码，以制表符分隔，无表头。

| 列 | 含义 |
|---|---|
| 1 | 规范术语，最多 32 个 ASCII 字符 |
| 2 | `phrase` 为两至五个单词的短语，`acronym` 为大写缩写，`name` 为名称 |
| 3 | 正整数排序权重，越大越靠前 |
| 4 | 来源名。多个来源以 `+` 连接，`Local` 表示另有本地输入 |

## 自定义术语

用 `--extra` 导入一个或多个 UTF-8 文本文件。普通 TXT 每行写一个术语，默认权重 120。显式指定类别与权重时用三列 TSV，权重须在 1 至 9999 之间。允许空行和以 `#` 开头的注释。大小写不同的同一词合并，最后传入的本地词条决定拼写和权重。文件只包含规范写法，无须录入错听变体。

```sh
printf 'Blue Lake\tphrase\t135\nQ8V\tacronym\t125\nSkyKit\tname\t105\n' > "$workdir/local.tsv"
python3 -B glossary/build.py --cache "$workdir/cache" --offline \
    --extra "$workdir/local.tsv" --output "$workdir/custom.tsv"
```

生成结果最多 6,000 项。导入时遇到无效行会报告文件名和行号，并保留上次成功的输出。输出文件与输入文件须使用不同路径。

## 来源和授权

完整的版本、下载地址和每个文件的 SHA-256 位于 [sources.json](sources.json)。构建时只在内存读取经过校验的归档中的指定普通文件，不执行下载的代码。脚本会在 TSV 旁同时生成同名的 `.notices.txt`，包含来源、变更说明、版权及许可文本。分发生成结果时请一并保留该文件，并为自行添加的内容保留相应授权。仓库只保存脚本、清单和测试。

| 来源 | 取材范围 | 许可 |
|---|---|---|
| [Mypy 1.18.2](https://pypi.org/project/mypy/1.18.2/#files) | 包顶层 111 个 Python 文件中的注释、文档字符串和类名组成，不读取第三方类型存根或运行库 | [MIT](https://github.com/python/mypy/blob/v1.18.2/LICENSE) |
| [MicroPython 1.25.0](https://github.com/micropython/micropython/tree/v1.25.0/docs) | 132 个库、硬件和开发文档中的 API 目录及跨文档缩写 | [MIT](https://github.com/micropython/micropython/blob/v1.25.0/LICENSE) |
| [Rust 编译器开发指南](https://github.com/rust-lang/rustc-dev-guide/blob/37d5466cf8ee79c317b3d2427240626b87980d34/src/appendix/glossary.md) | 表格词头、强调的术语和多个条目共有的缩写 | [MIT](https://github.com/rust-lang/rustc-dev-guide/blob/37d5466cf8ee79c317b3d2427240626b87980d34/LICENSE-MIT) |
| [ProgramVocabulary](https://github.com/Sakura4036/program-vocabulary/blob/3f6b82e73f276c88c26c91933419136a835dc4f9/vocabulary/vocabulary.json) | 分类词条、英文缩写和英文全称 | [MIT](https://github.com/Sakura4036/program-vocabulary/blob/3f6b82e73f276c88c26c91933419136a835dc4f9/LICENSE) |
| [CSpell Software Terms](https://github.com/streetsidesoftware/cspell-dicts/tree/04b42068da706e029e7bb20539ccceace7d5216a/dictionaries/software-terms/src) | 软件工具和术语文件中的名称、缩写、规范大小写 | [MIT](https://github.com/streetsidesoftware/cspell-dicts/blob/04b42068da706e029e7bb20539ccceace7d5216a/dictionaries/software-terms/LICENSE) |
| [Zephyr 4.2.0](https://github.com/zephyrproject-rtos/zephyr/blob/v4.2.0/doc/connectivity/networking/overview.rst) | 网络特性列表、系统概览、术语表 | [Apache-2.0](https://github.com/zephyrproject-rtos/zephyr/blob/v4.2.0/LICENSE) |

## 排序与局限

编译器语料中的连续两词和三词片段需要在至少两个不同文件中合计出现三次，组成词还必须出现在术语表或类名中。只跨两个文件时还需要完整的类名、已收录词条或复合词尾佐证。标识符本身不会自动变成短语。英文停用词、语法片段和重复的单复数形式经筛选后再排序。

权重综合资料结构、跨文件出现次数、多个独立来源，以及对类名与复合术语的印证。相同权重按忽略大小写的拼写排序。权重不代表用户使用频率或语音置信度。不同语境中缩写可能与普通单词同形，社区词库也可能有拼写和释义偏差，不宜仅凭这张表执行无条件替换。

## 测试

```sh
python3 -B -m unittest discover -s glossary -p 'test_build.py'
VOICE_GLOSSARY_CACHE="$workdir/cache" python3 -B -m unittest discover -s glossary -p 'test_build.py'
```

第一条命令只运行合成数据测试。第二条同时从已缓存资料完整构建，核对排序产物的校验值、来源信息、去重和字段有效性。测试期间禁用下载。
