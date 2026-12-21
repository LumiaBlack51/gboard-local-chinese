"""Bench-only weight compression and shared OpenVINO IR for Qwen3-ASR 0.6B."""
from pathlib import Path
import hashlib
import tempfile
from xml.etree import ElementTree as ET

import numpy as np
import openvino as ov
from openvino import opset13 as op

import qwen_decoder_npu as q
from qwen_hybrid import acoustic, prompt, restore_linear_layers

FAST = 'decoder-w8'
SHARED = 'decoder-shared'
SHORT = 112


def compact(x, weights, start=0, end=None):
    # Preserve the export's exact per-channel unsigned codes and zero points.
    # Activations remain floating point. The NPU compiler chooses the layouts.
    a, b, c = weights
    w = op.convert(op.constant(a.data[:, start:end].T.copy()), 'f16')
    z = op.convert(op.constant(b.data[start:end, None]), 'f16')
    scale = op.constant(c.data[start:end, None].astype(np.float16))
    return op.matmul(x, op.multiply(op.subtract(w, z), scale), False, True)


def save_shared(cache, name, models):
    """Serialize several static shapes with a single deduplicated .bin."""
    bank = cache / (name + '.bin')
    offsets = {}
    with tempfile.TemporaryDirectory(dir=cache) as tmp, bank.open('xb') as output:
        xml = Path(tmp) / 'model.xml'
        for label, model in models:
            ov.serialize(model, xml)
            tree = ET.parse(xml)
            with xml.with_suffix('.bin').open('rb') as source:
                for item in tree.findall('./layers/layer[@type="Const"]/data'):
                    size = int(item.get('size'))
                    source.seek(int(item.get('offset')))
                    data = source.read(size)
                    if len(data) != size:
                        raise ValueError('Truncated constant')
                    key = hashlib.sha256(data).digest()
                    if key not in offsets:
                        offsets[key] = output.tell()
                        output.write(data)
                    item.set('offset', str(offsets[key]))
            tree.write(cache / (label + '.xml'), encoding='utf-8', xml_declaration=True)
            (cache / (label + '.bin')).symlink_to(bank.name)


def restore(core, cache, name):
    net = core.compile_model(str(cache / (name + '.xml')), 'NPU',
                             {'CACHE_DIR': str(cache / 'compiled'), 'CACHE_MODE': 'OPTIMIZE_SIZE'})
    devices = net.get_property('EXECUTION_DEVICES')
    if not devices or any(d.split('.')[0] != 'NPU' for d in devices):
        raise RuntimeError(f'Expected NPU for {name}, got {devices}')
    return net


def prepare(directory, shared):
    base = directory / 'text-npu'
    if not shared:
        q.compile_all(directory, version=FAST, projection=compact)
        audio = base / FAST / 'audio'
        if not audio.is_symlink() and not audio.exists():
            audio.symlink_to('../' + q.VERSION + '/audio', target_is_directory=True)
        return
    root = directory / 'models/qwen'
    cache = base / SHARED
    cache.mkdir(exist_ok=False)
    tensors, matrices = q.constants(root)
    q.save_tables(cache, tensors)
    for i in range(0, q.LAYERS, q.BLOCK):
        save_shared(cache, f'weights{i}', (
            (f'block{i}-{size}', q.graph(tensors, matrices, i, size, projection=compact))
            for size in (1, SHORT, q.LENGTH)))
    save_shared(cache, 'vocabulary', [('head', q.head_graph(tensors, matrices, projection=compact))])
    del tensors, matrices
    core = ov.Core()

    def encoders():
        for seconds in (3, 6):
            model = core.read_model(root / 'encoder.int8.onnx')
            restore_linear_layers(model)
            model.reshape({0: [1, seconds * 13, 896], 1: [1, seconds * 13]})
            yield f'encoder{seconds}', model

    save_shared(cache, 'audio', encoders())
    conv = core.read_model(root / 'conv_frontend.onnx')
    conv.reshape({0: [1, 100, 128]})
    save_shared(cache, 'front', [('conv', conv)])
    model = core.read_model(root / 'encoder.int8.onnx')
    restore_linear_layers(model)
    model.reshape({0: [1, 39, 896], 1: [1, 39]})
    short = core.compile_model(model, 'NPU')
    (cache / 'encoder-short.blob').write_bytes(short.export_model().getbuffer())
    del short, model
    for xml in sorted(cache.glob('*.xml')):
        net = restore(core, cache, xml.stem)
        print(xml.stem, net.get_property('EXECUTION_DEVICES'), flush=True)
        del net


def load(directory, hints, adaptive, *, original_audio=False, lazy=False):
    root = directory / 'models/qwen'
    cache = directory / 'text-npu' / SHARED
    tokens = prompt(root, hints)
    core = ov.Core()

    def blocks(size):
        return [restore(core, cache, f'block{i}-{size}') for i in range(0, q.LAYERS, q.BLOCK)]

    def audio(name):
        if not original_audio:
            return restore(core, cache, name)
        base = cache.parent / q.VERSION / 'audio'
        paths = {'conv': base / 'conv.blob', 'encoder6': base / 'encoder.blob',
                 'encoder3': cache / 'encoder-short.blob'}
        net = core.import_model(paths[name].read_bytes(), 'NPU')
        devices = net.get_property('EXECUTION_DEVICES')
        if not devices or any(d.split('.')[0] != 'NPU' for d in devices):
            raise RuntimeError('Unexpected audio device')
        return net

    single = blocks(1)
    head = restore(core, cache, 'head')
    conv = audio('conv')
    windows = {}

    def window(seconds):
        if seconds not in windows:
            length = SHORT if seconds == 3 else q.LENGTH
            enc = audio(f'encoder{seconds}')
            encode = acoustic(root, None, True, models=(conv, enc), seconds=seconds)
            nets = {1: single, length: blocks(length)}
            windows[seconds] = q.decoder(cache, tokens, encode, nets, head, length)[0]
        return windows[seconds]

    short = adaptive and len(tokens[1]) + len(tokens[2]) + 39 <= SHORT
    if not lazy:
        window(3 if short else 6)

    def decode(pcm):
        run = window(3 if short and len(pcm) <= 3 * 32000 else 6)
        result = run(pcm)
        decode.audio_ms = run.audio_ms
        return result
    return decode, None


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--shared', action='store_true')
    args = parser.parse_args()
    prepare(args.directory.resolve(), args.shared)
