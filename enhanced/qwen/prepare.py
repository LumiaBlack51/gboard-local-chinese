"""Prepare the desktop Qwen3-ASR weights for the Android Hexagon backend."""
import hashlib
import json
from pathlib import Path

import numpy as np
import onnx
from onnx import helper as h, numpy_helper as nh, TensorProto as T

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / 'artifacts/qwen'
OUT = WORK / 'models'
OUT.mkdir(parents=True, exist_ok=True)
HASH = {
    'conv_frontend.onnx': 'd22dc4423e0940e49884e903d2ea2f7e5567c14fc1aed97e4e26d6b8f208ef9e',
    'encoder.int8.onnx': '60748d3e6744a57c9c91e1b17424a6c2990567e8adceb0783940c03ed98fa9d9',
    'decoder.int8.onnx': '4f6885be5959ae26af3089d38ee7972c5fafbeeb1cf8d5e76eab6d8b61ca5771',
}


def original(name):
    path = WORK / name
    with path.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != HASH[name]:
            raise ValueError(f'Wrong weights for {name}')
    return onnx.load(path)


class Graph:
    def __init__(self):
        self.nodes = []
        self.constants = []

    def op(self, kind, *args, **attrs):
        inputs = []
        for a in args:
            if isinstance(a, str):
                inputs.append(a)
            else:
                key = f'c{len(self.constants)}'
                self.constants.append(nh.from_array(np.asarray(a), key))
                inputs.append(key)
        name = f'{kind}_{len(self.nodes)}'
        self.nodes.append(h.make_node(kind, inputs, [name], name=name, **attrs))
        return name

    def gelu(self, x):
        return self.op('Gelu', x)

    def save(self, name, inputs, output, shape, extra=()):
        def tensor(key, dims):
            return h.make_tensor_value_info(key, T.FLOAT, dims)
        graph = h.make_graph(self.nodes, name, [tensor(*item) for item in inputs.items()],
                             [tensor(output, shape), *(tensor(*item) for item in extra)], self.constants)
        model = h.make_model(graph, opset_imports=[h.make_opsetid('', 20)], ir_version=10)
        onnx.checker.check_model(model)
        onnx.save(model, OUT / (name + '.onnx'))


def conv():
    # Exactly one 100-frame chunk as in worker/qwen_npu.py. No dynamic Pad/Mod.
    w = {v.name: nh.to_array(v) for v in original('conv_frontend.onnx').graph.initializer}
    g = Graph()
    x = 'mel'
    for i in range(1, 4):
        key = f'audio_tower.conv2d{i}.'
        x = g.gelu(g.op('Conv', x, w[key+'weight'], w[key+'bias'],
                        pads=[1]*4, strides=[2, 2], kernel_shape=[3, 3]))
    x = g.op('Reshape', g.op('Transpose', x, perm=[0, 3, 1, 2]), [1, 13, 7680])
    g.save('conv', {'mel': [1, 1, 128, 100]}, g.op('MatMul', x, w['onnx::MatMul_457']), [1, 13, 896])


def encoder():
    # The original pads to 104 positions. All tokens after 78 are masked
    # for windows <= 6s. Drop those columns, and discard invalid rows on read.
    src = original('encoder.int8.onnx').graph
    w = {v.name: nh.to_array(v) for v in src.initializer}
    pos = next(nh.to_array(n.attribute[0].t) for n in src.node
               if n.output[0] == '/backend/Constant_6_output_0')
    weights = [n.input[1].removesuffix('_quantized') for n in src.node if n.op_type == 'MatMulInteger']
    if len(weights) != 110:
        raise ValueError('Unsupported Qwen encoder')
    g = Graph()

    def norm(x, key):
        return g.op('LayerNormalization', x, w[key+'.weight'], w[key+'.bias'], axis=-1, epsilon=1e-5)

    def linear(x, key):
        # Resolve via bias -> MatMul output to avoid depending on the order of Q, K and V.
        add = next(n for n in src.node if n.op_type == 'Add' and n.input[0] == key+'.bias')
        name = next(n.input[1].removesuffix('_quantized') for n in src.node
                    if n.op_type == 'MatMulInteger' and n.output[0] == add.input[1]+'_output_quantized')
        matrix = (w[name+'_quantized'].astype(np.float32)-w[name+'_zero_point'])*w[name+'_scale']
        return g.op('Add', g.op('MatMul', x, matrix), w[key+'.bias'])

    x = g.op('Add', 'features', pos[np.arange(78) % 13][None])
    for i in range(18):
        prefix = f'backend.audio_tower.layers.{i}.'
        z = norm(x, prefix+'self_attn_layer_norm')

        def heads(kind):
            y = linear(z, prefix+'self_attn.'+kind+'_proj')
            return g.op('Transpose', g.op('Reshape', y, [78, 14, 64]),
                        perm=[1, 2, 0] if kind == 'k' else [1, 0, 2])

        score = g.op('Mul', g.op('MatMul', heads('q'), heads('k')), np.float32(.125))
        probs = g.op('Softmax', g.op('Add', score, 'mask'), axis=-1)
        mix = g.op('Transpose', g.op('MatMul', probs, heads('v')), perm=[1, 0, 2])
        x = g.op('Add', x, linear(g.op('Reshape', mix, [1, 78, 896]), prefix+'self_attn.out_proj'))
        z = norm(x, prefix+'final_layer_norm')
        x = g.op('Add', x, linear(g.gelu(linear(z, prefix+'fc1')), prefix+'fc2'))
    x = norm(x, 'backend.audio_tower.ln_post')
    x = linear(g.gelu(linear(x, 'backend.audio_tower.proj1')), 'backend.audio_tower.proj2')
    g.save('encoder', {'features': [1, 78, 896], 'mask': [1, 1, 78]}, x, [1, 78, 1024])


def spectrum():
    # Windowed 400-point DFT plus Slaney mel filters. A small CPU graph.
    phase = np.outer(np.arange(400), np.arange(201))*2*np.pi/400
    hann = np.hanning(401)[:-1, None]
    m = np.linspace(0, 15 + np.log(8)*27/np.log(6.4), 130)
    p = np.where(m < 15, m*200/3, 1000*np.exp((m-15)*np.log(6.4)/27))
    dist = p[:, None] - np.arange(201)[None]*40
    mel = np.maximum(0, np.minimum(-dist[:-2]/np.diff(p)[:-1, None], dist[2:]/np.diff(p)[1:, None]))
    mel *= 2/(p[2:]-p[:-2])[:, None]
    g = Graph()
    re, im = [g.op('MatMul', 'wave', (fn(phase)*hann).astype(np.float32)) for fn in (np.cos, np.sin)]
    power = g.op('Add', g.op('Mul', re, re), g.op('Mul', im, im))
    g.save('spectrum', {'wave': ['frames', 400]}, g.op('MatMul', power, mel.T.astype(np.float32)), ['frames', 128])


def tokens():
    from tokenizers import Tokenizer, models, pre_tokenizers
    import struct
    base = Path.home()/'.local/share/gboard-local-voice'
    src = base/'models/qwen-w8'
    folder = src/'tokenizer'
    tok = Tokenizer(models.BPE.from_file(str(folder/'vocab.json'), str(folder/'merges.txt')))
    tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    config = json.loads((folder/'tokenizer_config.json').read_text())
    for i, entry in sorted(config['added_tokens_decoder'].items(), key=lambda it: int(it[0])):
        tok.add_special_tokens([entry['content']])
        assert tok.token_to_id(entry['content']) == int(i)
    # Reverse ByteLevel without decoding a fragment of a multibyte character.
    visible = [*range(33, 127), *range(161, 173), *range(174, 256)]
    chars = {chr(c): c for c in visible}
    chars.update({chr(256+i): x for i, x in enumerate(v for v in range(256) if v not in visible)})
    hints = json.loads((base/'technical/index.json').read_text())['hot'][:32]

    def ids(text):
        return tok.encode(text).ids

    def prefix(words):
        return ids('<|im_start|>system\n'+' '.join(words)+'<|im_end|>\n<|im_start|>user\n<|audio_start|>')

    suffix = ids('<|audio_end|><|im_end|>\n<|im_start|>assistant\n')
    while len(prefix(hints))+len(suffix)+78 > 160:
        hints.pop()
    print(hints, len(prefix(hints)), suffix)
    with (OUT/'vocab.bin').open('wb') as f:
        def write_ids(seq):
            f.write(struct.pack('>i'+'i'*len(seq), len(seq), *seq))
        write_ids([tok.token_to_id('<|im_end|>'), tok.token_to_id('<asr_text>'),
                   ids(' English')[0], ids(' Chinese')[0]])
        for words in (hints, hints[:len(hints)//2], []):
            write_ids(prefix(words))
        write_ids(suffix)
        f.write(struct.pack('>i', len(hints)))
        for hint in hints:
            f.write(struct.pack('>H', len(hint))+hint.encode('ascii'))
            write_ids(ids(hint))
            write_ids(ids(' '+hint))
        f.write(struct.pack('>i', 151643))
        for i in range(151643):
            data = bytes(chars[c] for c in tok.id_to_token(i))
            f.write(struct.pack('>H', len(data))+data)
    with (OUT/'embedding.bin').open('wb') as f:
        f.write(struct.pack('>if', int(np.load(src/'zero.npy')), float(np.load(src/'scale.npy'))))
        np.load(src/'freq.npy').astype('>f4').tofile(f)
        np.load(src/'embedding.npy').tofile(f)


def rms(g, x, weights):
    # Residual outliers exceed 5000. Square only after rescaling so the FP16
    # accumulator cannot overflow. Keep epsilon in the original units.
    peak = g.op('ReduceMax', g.op('Abs', x), [-1], keepdims=1)
    scale = g.op('Max', peak, np.float32(1))
    x = g.op('Div', x, scale)
    epsilon = g.op('Div', g.op('Div', np.float32(1e-6), scale), scale)
    mean = g.op('ReduceMean', g.op('Mul', x, x), [-1], keepdims=1)
    denom = g.op('Sqrt', g.op('Add', mean, epsilon))
    return g.op('Mul', g.op('Div', x, denom), weights)


def decoder(only=None):
    # Reuse one fixed graph for prompt and generation, with a shared KV cache.
    # Unused rows never become visible to later tokens.
    src = original('decoder.int8.onnx').graph
    w = {v.name: nh.to_array(v) for v in src.initializer}
    keys = {node.output[0].split('/')[1]: node.input[1].removesuffix('_quantized')
            for node in src.node if node.op_type == 'MatMulInteger'}
    if len(keys) != 197:
        raise ValueError('Unexpected projections', list(keys)[:12])

    def matrix(name, start=0, end=None):
        key = keys[name]
        return ((w[key+'_quantized'][:, start:end].astype(np.float32)-w[key+'_zero_point'][start:end])
                * w[key+'_scale'][start:end])

    size = 16
    for block in range(4):
        if only and only != f'block{block}':
            continue
        g = Graph()
        x = 'hidden'
        inputs = {x: [size, 1024], 'cosine': [1, size, 128], 'sine': [1, size, 128],
                  'mask': [1, 2*size, 256+size]}
        outputs = []
        for layer in range(7*block, 7*block+7):
            prefix = f'thinker.model.layers.{layer}.'
            suffix = f'_{layer}' if layer else ''

            def project(y, kind):
                return g.op('MatMul', y, matrix(kind+'_proj'+suffix))

            def heads(y, count):
                return g.op('Transpose', g.op('Reshape', y, [size, count, 128]), perm=[1, 0, 2])

            def rope(y, kind):
                norm = rms(g, y, w[prefix+'self_attn.'+kind+'_norm.weight'])
                a = g.op('Slice', norm, [0], [64], [2])
                b = g.op('Slice', norm, [64], [128], [2])
                rot = g.op('Concat', g.op('Mul', b, np.float32(-1)), a, axis=2)
                return g.op('Add', g.op('Mul', norm, 'cosine'), g.op('Mul', rot, 'sine'))

            def cache(y, kind):
                key = kind + str(layer)
                inputs[key] = [8, 256, 128]
                outputs.append((y, [8, size, 128]))
                return g.op('Concat', key, y, axis=1)

            z = rms(g, x, w[prefix+'input_layernorm.weight'])
            query = g.op('Reshape', rope(heads(project(z, 'q'), 16), 'q'), [8, 2*size, 128])
            key = cache(rope(heads(project(z, 'k'), 8), 'k'), 'k')
            value = cache(heads(project(z, 'v'), 8), 'v')
            score = g.op('MatMul', g.op('Mul', query, np.float32(128**-.5)),
                         g.op('Transpose', key, perm=[0, 2, 1]))
            probs = g.op('Softmax', g.op('Add', score, 'mask'), axis=2)
            mix = g.op('Reshape', g.op('MatMul', probs, value), [16, size, 128])
            mix = g.op('Reshape', g.op('Transpose', mix, perm=[1, 0, 2]), [size, 2048])
            x = g.op('Add', x, project(mix, 'o'))
            z = rms(g, x, w[prefix+'post_attention_layernorm.weight'])
            gate = project(z, 'gate')
            hidden = g.op('Mul', g.op('Mul', gate, g.op('Sigmoid', gate)), project(z, 'up'))
            x = g.op('Add', x, project(hidden, 'down'))
        g.save(f'block{block}', inputs, x, [size, 1024], outputs)
        print('built', block, flush=True)

    if not only or only == 'head':
        g = Graph()
        x = rms(g, 'last', w['thinker.model.norm.weight'])
        shards = [g.op('MatMul', x, matrix('lm_head', i, i+8192)) for i in range(0, 151936, 8192)]
        g.save('head', {'last': [1, 1024]}, g.op('Concat', *shards, axis=1), [1, 151936])


if __name__ == '__main__':
    spectrum()
    tokens()
    conv()
    encoder()
    decoder()
