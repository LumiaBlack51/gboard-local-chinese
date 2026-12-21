"""Run the stock Rime engine in a disposable home. Use public dictionaries only."""
from pathlib import Path
import shutil
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOURCE), str(SOURCE.parent / 'tests')]
from rime_host import RimeHost
from worker.vocabulary import update, rime_dir
from worker.correct import Lexicon
from worker import adaptive


def data(root):
    stock = rime_dir()
    (root / 'lua').mkdir(parents=True)
    (root / 'build').mkdir()
    (root / 'selection-learning').mkdir()
    (root / 'cloud-phrases.tsv').write_text('# fixture\n')
    for name in ('cloud_phrase', 'cloud_native_filter', 'phrase_lookup', 'selection_learning'):
        shutil.copyfile(SOURCE.parent / ('sync/' + name + '.lua'), root / ('lua/' + name + '.lua'))
    shutil.copyfile(SOURCE / 'rime/voice_terms.lua', root / 'lua/voice_terms.lua')
    for name in ('rime_ice', 'melt_eng'):
        for suffix in ('table.bin', 'prism.bin', 'reverse.bin'):
            filename = name + '.' + suffix
            (root / 'build' / filename).symlink_to(stock / 'build' / filename)
    (root / 'build/default.yaml').write_text('schema_list:\n  - schema: rime_ice\n')
    (root / 'build/rime_ice.schema.yaml').write_text("""
schema: {schema_id: rime_ice, name: Test, version: '1.0'}
engine:
  processors: [speller, selector, navigator, express_editor]
  segmentors: [ascii_segmentor, abc_segmentor, fallback_segmentor]
  translators: [ 'lua_translator@*cloud_phrase', script_translator, table_translator@melt_eng, 'lua_translator@*voice_terms' ]
  filters: [ 'lua_filter@*cloud_native_filter', uniquifier ]
speller: {alphabet: abcdefghijklmnopqrstuvwxyz}
translator: {dictionary: rime_ice}
melt_eng: {dictionary: melt_eng, enable_user_dict: false, initial_quality: 1.1}
menu: {page_size: 5}
""")


def check():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        data(root)
        with RimeHost(root, learning=True) as e:
            (e.user / 'voice-local').mkdir(mode=0o700)
            before = '请用 sky kidd 模型。'
            after = '请用 SkyKitt 模型。'
            for count in range(3):
                if count:
                    adaptive.learn(e.user, before, after)
                assert ('SkyKitt' in dict(e.candidates('skykitt'))) == (count == 2)
            adaptive.learn(e.user, after, before)
            assert 'SkyKitt' not in dict(e.candidates('skykitt'))
            adaptive.clear(e.user)
            for code, word in [('openvino', 'OpenVINO'), ('xingqiaosdk', '星桥SDK'),
                               ('lanluxingqiao', '澜鹭星桥')]:
                assert word not in dict(e.candidates(code))
                update(e.user, [(word, code, word, 2)])
                words = [w for w, _ in e.candidates(code, 20)]
                assert word in words[:5] and words.count(word) == 1, (code, words[:6])
                assert e.select(words.index(word)) == word
            e.r.RimeSetOption(e.session, b'incognito', True)
            assert 'OpenVINO' not in dict(e.candidates('openvino'))
            e.r.RimeSetOption(e.session, b'incognito', False)
            assert 'OpenVINO' in dict(e.candidates('openvino'))
            update(e.user, forget='OpenVINO')
            assert 'OpenVINO' not in dict(e.candidates('openvino'))
            for code in ('github', 'google', 'python', 'linux', 'apple', 'hello'):
                for i, (word, kind) in enumerate(e.candidates(code, 20)):
                    if word.lower() == code and kind == 'table':
                        assert e.select(i) == word
                        assert word in Lexicon(e.user).hotwords()
                        print('English key selection confirmed:', word)
                        return
            raise RuntimeError('No English fixture in the stock table')


if __name__ == '__main__':
    check()
    print('Isolated Rime language, hot reload, commit, forget and privacy checks passed')
