#!/usr/bin/python3
"""Stage per-user additions for the next Fcitx start. Does not contact Fcitx."""
import argparse
import os
from pathlib import Path
import tempfile

import yaml

SRC = Path(__file__).resolve().parent
LINE = '  engine/translators/@next: lua_translator@*voice_terms\n'
KEY, VALUE = LINE.strip().split(': ')


def atomic(path, data, mode=0o600):
    if path.is_symlink():
        raise ValueError('拒绝替换符号链接 ' + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as fp:
            os.fchmod(fp.fileno(), mode)
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def patch(text, disable):
    original = yaml.safe_load(text) or {}
    if not original.get('patch') and not disable:
        if not original or list(original) == ['patch']:
            text = 'patch:\n'
        original['patch'] = {}
    mapping = original.get('patch') or {}
    if not mapping:
        original['patch'] = mapping
    if disable:
        if mapping.get(KEY) != VALUE:
            return text
        result = ''.join(line for line in text.splitlines(keepends=True) if line != LINE)
        del mapping[KEY]
        if not mapping and result.strip() == 'patch:':
            result = 'patch: {}\n'
    else:
        if VALUE in mapping.values():
            return text
        if KEY in mapping:
            raise ValueError('已有其他 @next 翻译器，未覆盖现有配置')
        result = ((text.rstrip('\n') if text.strip() else 'patch:') + '\n' + LINE)
        mapping[KEY] = VALUE
    if yaml.safe_load(result) != original:
        raise ValueError('无法保留自定义配置，请手动合并 voice_terms')
    return result


def deploy(home, data, disable=False):
    addon = data / 'fcitx5/addon/localvoice.conf'
    rime = data / 'fcitx5/rime'
    schema = rime / 'rime_ice.custom.yaml'
    lua = rime / 'lua/voice_terms.lua'
    launcher = data / 'applications/gboard-local-voice-words.desktop'
    desc = home / 'share/fcitx5/addon/localvoice.conf'
    if not (rime / 'rime_ice.schema.yaml').is_file():
        raise ValueError('此安装程序需要现有 Fcitx5 雾凇拼音方案')
    previous = schema.read_text() if schema.exists() else ''
    changed = patch(previous, disable)
    for path, marker in ((addon, f'Library={home}/lib/liblocalvoice\n'),
                         (lua, '-- A bounded, local-only keyboard bridge.'),
                         (launcher, f'{home}/bin/voice-words')):
        if path.is_symlink() or (path.exists() and marker not in path.read_text()):
            raise ValueError(f'已有不同来源的文件，已保留 {path}')
    if schema.is_symlink():
        raise ValueError(f'请手动合并符号链接 {schema}')
    if disable:
        if previous != changed:
            atomic(schema, changed.encode())
        addon.unlink(missing_ok=True)
        launcher.unlink(missing_ok=True)
        print('已停用注册，保留语音词库、Lua 文件及模型。下次启动 Fcitx5 生效。')
        return
    if not desc.exists() or not (home / 'lib/liblocalvoice.so').is_file():
        raise ValueError('请先构建及安装 localvoice')
    for group in ('bin', 'worker', 'npu', 'zipformer'):
        for source in (SRC / group).iterdir():
            if not source.is_file() or source.name.startswith('test_'):
                continue
            if group != 'bin' and source.suffix not in ('.py', '.tsv', '.txt', '.sh'):
                continue
            if source.name in ('install_models.py', 'install.sh'):
                continue
            dest = home / group / source.name
            atomic(dest, source.read_bytes(), 0o700 if group == 'bin' or source.suffix == '.sh' else 0o600)
    if not (home / 'venv/bin/python').exists() or not (home / 'models/encoder.int8.onnx').is_file():
        raise ValueError('缺少运行环境或模型')
    (rime / 'voice-local').mkdir(mode=0o700, exist_ok=True)
    atomic(lua, (SRC / 'rime/voice_terms.lua').read_bytes())
    if previous != changed:
        backup = schema.with_suffix('.yaml.before-localvoice')
        if previous and not backup.exists():
            atomic(backup, previous.encode())
        atomic(schema, changed.encode())
    atomic(launcher, f"""[Desktop Entry]
Type=Application
Name=本地语音词库 · Local Voice
Name[zh_CN]=本地语音词库
Name[zh]=本地语音词库
Comment=Manage bilingual terms for voice and Rime
Comment[zh_CN]=管理语音输入和雾凇拼音共用的中英文词语
Icon=accessories-dictionary
Exec="{home}/bin/voice-words"
Terminal=false
Categories=Utility;
Keywords=voice;rime;语音;词库;
""".encode())
    if (home / 'models/whisper-npu').is_dir() and not (home / 'backend').exists():
        atomic(home / 'backend', b'npu\n')
    atomic(addon, desc.read_bytes())
    print('用户级语音插件已注册，在下次 Fcitx5 启动时加载。没有发送任何输入事件。')


if __name__ == '__main__':
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--disable', action='store_true')
    args = p.parse_args()
    deploy(Path(os.getenv('GBOARD_VOICE_HOME') or Path.home() / '.local/share/gboard-local-voice').resolve(),
           Path(os.getenv('XDG_DATA_HOME') or Path.home() / '.local/share'), args.disable)
