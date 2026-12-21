"""Private first-start check with the installed module and Rime Ice resources.

Never copy user databases, custom phrases, or learning files. Only the distributed
schema, public dictionaries, input method code and registered patch are used.
"""
from pathlib import Path
import shutil
import sys
import yaml

from check_addon import private_fcitx, wait, wait_for

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from worker.vocabulary import rime_dir, update


def prepare(data):
    src = rime_dir()
    rime = data / 'rime'
    for name in ('default.yaml', 'rime_ice.schema.yaml', 'rime_ice.dict.yaml',
                 'rime_ice.custom.yaml', 'melt_eng.dict.yaml', 'melt_eng.schema.yaml',
                 'radical_pinyin.dict.yaml', 'radical_pinyin.schema.yaml', 'symbols_v.yaml'):
        shutil.copy2(src / name, rime / name)
    for folder in ('cn_dicts', 'en_dicts', 'opencc', 'lua'):
        shutil.copytree(src / folder, rime / folder)
    # Never point a staging directory at a live build tree.
    (rime / 'build').mkdir()
    for schema in ('rime_ice', 'melt_eng', 'radical_pinyin'):
        for ext in ('prism.bin', 'reverse.bin', 'table.bin', 'schema.yaml'):
            name = schema + '.' + ext
            shutil.copy2(src / 'build' / name, rime / 'build' / name)
    (rime / 'selection-learning').mkdir()
    (rime / 'voice-local').mkdir()
    (rime / 'cloud-phrases.tsv').write_text('# fixture\n')
    (rime / 'default.custom.yaml').write_text('patch:\n  schema_list:\n    - schema: rime_ice\n')
    (rime / 'custom_phrase.txt').touch()
    update(rime, [('星桥SDK', 'xingqiaosdk', '星桥 SDK', 2)])


if __name__ == '__main__':
    conf = rime_dir().parent / 'addon/localvoice.conf'
    with private_fcitx(conf, prepare=prepare) as s:
        rime = s.voice_home.parent / 'data/fcitx5/rime'
        def deployed():
            schema = yaml.safe_load((rime / 'build/rime_ice.schema.yaml').read_text())
            return 'lua_translator@*voice_terms' in schema['engine']['translators']
        wait_for(deployed, 10)
        s.speak()
        wait_for(lambda: s.commits == ['新句子'])
        for target, code in [('星桥SDK', 'xingqiaosdk'), ('NebulaRime', 'nebularime'), ('澜鹭星桥', 'lanluxingqiao')]:
            update(rime, [(target, code, target, 2)])
            s.panels.clear()
            for key in code:
                assert s.key(ord(key), 0)
                s.key(ord(key), 0, True)
            wait(.12)
            choices = [str(value) for label, value in s.panels[-1][4]]
            assert target in choices, (target, choices)
            s.ic.SelectCandidate(choices.index(target))
            wait_for(lambda: s.commits[-1] == target)
        print('PASS  Automatic discovery at startup, Rime Ice deployment and 3 hot-reloaded keyboard candidates')
