"""Deploy twice then disable. Only synthetic resources and an isolated home."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import yaml

src = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(src))
from deploy import deploy, VALUE

with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    rime = root / 'fcitx5/rime'
    rime.mkdir(parents=True)
    home = root / 'voice'
    (home / 'share/fcitx5/addon').mkdir(parents=True)
    (home / 'share/fcitx5/addon/localvoice.conf').write_text(f'Library={home}/lib/liblocalvoice\n')
    for name in ('lib/liblocalvoice.so', 'venv/bin/python', 'models/encoder.int8.onnx'):
        (home / name).parent.mkdir(parents=True)
        (home / name).touch()
    schema = rime / 'rime_ice.custom.yaml'
    initial = 'patch:\n  engine/translators/@before 0: lua_translator@*cloud_phrase\n  pin_cand_filter: []\n'
    schema.write_text(initial)
    (rime / 'default.custom.yaml').write_text('patch:\n  schema_list:\n    - schema: rime_ice\n')
    (rime / 'rime_ice.schema.yaml').write_text('''schema: {schema_id: rime_ice, name: Test, version: '1'}
engine:
  translators: [script_translator]
translator: {dictionary: luna_pinyin}
''')
    deploy(home, root)
    deploy(home, root)
    assert schema.read_text().count(VALUE) == 1
    result = subprocess.run(['rime_deployer', '--build', str(rime), '/usr/share/rime-data', str(rime / 'build')],
                            cwd=root, capture_output=True, env={'PATH': os.defpath, 'HOME': str(root), 'LANG':'C.UTF-8'}, timeout=40)
    assert result.returncode == 0, result.stderr[-500:]
    compiled = yaml.safe_load((rime / 'build/rime_ice.schema.yaml').read_text())
    assert compiled['engine']['translators'] == ['lua_translator@*cloud_phrase', 'script_translator', VALUE], compiled
    deploy(home, root, disable=True)
    assert schema.read_text() == initial
    assert not (root / 'fcitx5/addon/localvoice.conf').exists()
    print('Registration, Rime deployment, idempotence and deactivation OK')
