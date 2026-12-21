"""Offline short-clip experiment for the fixed sherpa-onnx Qwen3-ASR 0.6B export."""
import sys
import time
from pathlib import Path
import numpy as np
import openvino as ov
from openvino import opset13 as op

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from worker.qwen_npu import BLOCK, LAYERS, LENGTH, LIMIT, decoder, restore_direct

VERSION = 'decoder-v1'


def constants(root):
    model = ov.Core().read_model(root / 'decoder.int8.onnx')
    ops = model.get_ordered_ops()
    tensors = {o.friendly_name: o for o in ops if o.get_type_name() == 'Constant'}
    matrices = {}
    for o in ops:
        if o.friendly_name.endswith('/MatMul_quant_output_scale_mul'):
            product = o.input_value(0).get_node().input_value(0).get_node()
            w = product.input_value(1).get_node()
            q, zp = [v.get_node().input_value(0).get_node() for v in w.input_values()]
            scale = o.input_value(1).get_node().input_value(1).get_node()
            matrices[o.friendly_name.split('/')[1]] = q, zp, scale
    if len(matrices) != LAYERS * 7 + 1:
        raise ValueError('Unsupported decoder weights')
    return tensors, matrices


def linear(x, weights, start=0, end=None):
    q, zp, scale = weights
    # Materialize one transposed projection at a time. No activation quantization.
    w = q.data[:, start:end].T.astype(np.float32)
    w -= zp.data[start:end, None]
    w *= scale.data[start:end, None]
    return op.matmul(x, op.constant(w.astype(np.float16)), False, True)


def rms(x, weight):
    # Match the export's epsilon in the original units.
    square = op.multiply(x, x)
    denom = op.add(op.reduce_mean(square, op.constant([-1]), True), op.constant(np.float16(1e-6)))
    return op.multiply(op.divide(x, op.sqrt(denom)), op.constant(weight.data.astype(np.float16)))


def shape(x, dims):
    return op.reshape(x, op.constant(dims), False)


def graph(tensors, matrices, offset, size, *, projection=linear):
    # One batched query per KV head with two adjacent groups of query rows.
    step = size == 1
    args = []

    def parameter(dims, name):
        node = op.parameter(dims, np.float16, name=name)
        args.append(node)
        return node

    x = parameter([size, 1024], 'embeddings')
    cosine = parameter([1, size, 128], 'cos')
    sine = parameter([1, size, 128], 'sin')
    total = LIMIT if step else size
    mask = parameter([1, 2*size, total], 'mask')
    outputs = []
    for i in range(offset, offset+BLOCK):
        prefix = f'thinker.model.layers.{i}.'
        suffix = f'_{i}' if i else ''

        def project(inp, name):
            return projection(inp, matrices[name + '_proj' + suffix])

        def heads(inp, count):
            return op.transpose(shape(inp, [size, count, 128]), op.constant([1, 0, 2]))

        def rope(inp, kind):
            norm = rms(inp, tensors[prefix + 'self_attn.' + kind + '_norm.weight'])
            parts = op.split(norm, op.constant(2), 2)
            rot = op.concat([op.negative(parts.output(1)), parts.output(0)], 2)
            return op.add(op.multiply(norm, cosine), op.multiply(rot, sine))

        z = rms(x, tensors[prefix + 'input_layernorm.weight'])
        query = shape(rope(heads(project(z, 'q'), 16), 'q'), [8, 2*size, 128])
        key = rope(heads(project(z, 'k'), 8), 'k')
        value = heads(project(z, 'v'), 8)
        outputs.extend([key, value])
        if step:
            key = op.concat([parameter([8, LIMIT-1, 128], f'k{i}'), key], 1)
            value = op.concat([parameter([8, LIMIT-1, 128], f'v{i}'), value], 1)
        scores = op.matmul(op.multiply(query, op.constant(np.float16(128**-.5))), key, False, True)
        probs = op.softmax(op.add(scores, mask), 2)
        mix = shape(op.matmul(probs, value, False, False), [16, size, 128])
        mix = shape(op.transpose(mix, op.constant([1, 0, 2])), [size, 2048])
        x = op.add(x, project(mix, 'o'))
        z = rms(x, tensors[prefix + 'post_attention_layernorm.weight'])
        gate = project(z, 'gate')
        hidden = op.multiply(op.multiply(gate, op.sigmoid(gate)), project(z, 'up'))
        x = op.add(x, project(hidden, 'down'))
    return ov.Model([x, *outputs], args, f'decoder_{offset}_{size}')


def head_graph(tensors, matrices, *, projection=linear):
    x = op.parameter([1, 1024], np.float16, name='last')
    z = rms(x, tensors['thinker.model.norm.weight'])
    vocab = matrices['lm_head']
    outputs = [projection(z, vocab, i, i+8192) for i in range(0, 151936, 8192)]
    return ov.Model(outputs, [x], 'vocabulary')


def compile_all(directory, first_only=False, *, version=VERSION, projection=linear):
    root = directory / 'models/qwen'
    cache = directory / 'text-npu' / version
    cache.mkdir(parents=True, exist_ok=True)
    core = ov.Core()
    tensors, matrices = constants(root)
    for size in [1, LENGTH]:
        for i in range(0, LAYERS, BLOCK):
            name = f'block{i}-{size}'
            file = cache / (name + '.blob')
            if file.exists():
                continue
            start = time.monotonic()
            m = graph(tensors, matrices, i, size, projection=projection)
            compiled = core.compile_model(m, 'NPU')
            print(name, compiled.get_property('EXECUTION_DEVICES'), round(time.monotonic()-start, 1), flush=True)
            tmp = file.with_suffix('.tmp')
            tmp.write_bytes(compiled.export_model().getvalue())
            tmp.replace(file)
            del compiled, m
            if first_only:
                return
    file = cache / 'head.blob'
    if not file.exists():
        head = core.compile_model(head_graph(tensors, matrices, projection=projection), 'NPU')
        tmp = file.with_suffix('.tmp')
        tmp.write_bytes(head.export_model().getvalue())
        tmp.replace(file)
        print('head', head.get_property('EXECUTION_DEVICES'), flush=True)
    save_tables(cache, tensors)


def save_tables(cache, tensors):
    for key, name in [('thinker.model.embed_tokens.weight_quantized', 'embedding'),
                      ('thinker.model.embed_tokens.weight_zero_point', 'zero'),
                      ('thinker.model.embed_tokens.weight_scale', 'scale'),
                      ('/rope_fallback/Constant', 'freq')]:
        np.save(cache / name, tensors[key].data, allow_pickle=False)


if __name__ == '__main__':
    directory = Path(sys.argv[1])
    if '--export-audio' in sys.argv:
        from qwen_hybrid import acoustic
        acoustic(directory / 'models/qwen', directory / 'qprobe/cache', True,
                 export=directory / 'text-npu' / VERSION / 'audio')
    else:
        compile_all(directory, '--first' in sys.argv)


def load(directory, hints, *, direct=False, version=VERSION):
    from qwen_hybrid import acoustic, prompt
    root = directory / 'models/qwen'
    cache = directory / 'text-npu' / version
    tok, prefix, suffix, pad, eos = prompt(root, hints)
    core = ov.Core()
    direct_nets = restore_direct(core, cache) if direct else None
    audio_models = (direct_nets['conv'], direct_nets['encoder']) if direct else None
    encode = acoustic(root, directory / 'qprobe/cache', True, models=audio_models)

    def restore(name):
        if direct_nets is not None:
            return direct_nets[name]
        model = core.import_model((cache / (name + '.blob')).read_bytes(), 'NPU')
        devices = model.get_property('EXECUTION_DEVICES')
        if not devices or not all(d.split('.')[0] == 'NPU' for d in devices):
            raise RuntimeError(f'Unexpected devices {devices}')
        return model

    models = {size: [restore(f'block{i}-{size}') for i in range(0, LAYERS, BLOCK)]
              for size in (LENGTH, 1)}
    head = restore('head')
    return decoder(cache, (tok, prefix, suffix, pad, eos), encode, models, head, LENGTH)
