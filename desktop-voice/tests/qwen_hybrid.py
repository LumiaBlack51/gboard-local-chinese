"""Short-clip Qwen3-ASR 0.6B experiment. No live input or model downloads.

The two acoustic networks use explicit OpenVINO NPU compilation. The text
decoder is ONNX Runtime CPU. The reference path uses the same Python driver
and decoder but leaves both dynamic acoustic networks on CPU for comparison.
"""
import sys
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from worker.qwen_npu import acoustic_encoder, tokenizer, features, prompt_tokens


def session(path):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = opts.inter_op_num_threads = 1
    opts.add_session_config_entry('session.intra_op.allow_spinning', '0')
    return ort.InferenceSession(str(path), sess_options=opts, providers=['CPUExecutionProvider'])


def restore_linear_layers(model):
    """Use floating activations and rescaled INT8 weights on the Intel NPU.

    OpenVINO imports this ONNX export's 110 dynamic quantized linear layers as
    integer matmuls with a scale after accumulation. Match only this graph.
    """
    from openvino import opset13 as ops

    def child(node, kind, index=0):
        value = node.input_value(index).get_node()
        if value.get_type_name() != kind:
            raise ValueError(f'Expected {kind}, found {value}')
        return value

    targets = [n for n in model.get_ordered_ops()
               if n.friendly_name.endswith('/MatMul_quant_output_scale_mul')]
    if len(targets) != 110:
        raise ValueError('Unexpected Qwen3-ASR encoder')
    for out in targets:
        product = child(child(out, 'Convert'), 'MatMul')
        quant = product
        for kind in ('Subtract', 'Convert', 'Convert', 'Clamp', 'Add', 'Round', 'Divide', 'Multiply'):
            quant = child(quant, kind)
        x = quant.input_value(0)
        weights = child(product, 'Subtract', 1)
        scale = child(child(out, 'Multiply', 1), 'Constant', 1)
        w = ops.multiply(ops.convert(weights, 'f32'), scale)
        layer = ops.matmul(x, w, False, False)
        out.output(0).replace(layer.output(0))
    model.validate_nodes_and_infer_types()


def acoustic(root, cache, npu, *, export=None, models=None, seconds=6):
    front, enc = root / 'conv_frontend.onnx', root / 'encoder.int8.onnx'
    if models is not None:
        conv, encoder = models
    elif npu:
        import openvino as ov
        core = ov.Core()
        cache.mkdir(parents=True, exist_ok=True)

        def compile_net(path, shapes):
            model = core.read_model(str(path))
            if path == enc:
                restore_linear_layers(model)
            model.reshape(dict(enumerate(shapes)))
            compiled = core.compile_model(model, 'NPU', {'CACHE_DIR': str(cache.resolve())})
            devices = compiled.get_property('EXECUTION_DEVICES')
            if not devices or not all(d.split('.')[0] == 'NPU' for d in devices):
                raise RuntimeError(f'Unexpected devices {devices}')
            return compiled

        conv = compile_net(front, [[1, 100, 128]])
        encoder = compile_net(enc, [[1, seconds * 13, 896], [1, seconds * 13]])
        if export is not None:
            export.mkdir(parents=True, exist_ok=True)
            for name, model in [('conv', conv), ('encoder', encoder)]:
                tmp = export / (name + '.tmp')
                tmp.write_bytes(model.export_model().getbuffer())
                tmp.replace(export / (name + '.blob'))
    else:
        conv, encoder = session(front), session(enc)

    return acoustic_encoder(conv, encoder, npu, seconds)


def prompt(root, hints):
    return prompt_tokens(tokenizer(root / 'tokenizer'), hints)


def load(directory, hints, npu=True):
    root = directory / 'models/qwen'
    tok, prefix, suffix, pad, eos = prompt(root, hints)
    encode = acoustic(root, directory / 'qprobe/cache', npu)
    decoder = session(root / 'decoder.int8.onnx')
    keys = [i.name for i in decoder.get_inputs()[4:]]

    def decode(pcm):
        start = time.perf_counter()
        audio = encode(features(pcm))
        decode.audio_ms = (time.perf_counter() - start) * 1000
        ids = prefix + [pad] * audio.shape[1] + suffix
        if len(ids) + 128 > 512:
            raise ValueError('Prompt too long')
        cache = {key: np.zeros((1, 512, 8, 128), dtype=np.float32) for key in keys}
        pos, result = 0, []
        for _ in range(128):
            end = pos + len(ids)
            logits, *delta = decoder.run(None, dict(input_ids=np.array([ids], np.int64),
                audio_features=audio, attention_mask=np.ones((1, len(ids)), np.int64),
                cache_position=np.arange(pos, end, dtype=np.int64), **cache))
            token = int(logits[0, -1].argmax())
            if token == eos:
                break
            for key, update in zip(keys, delta, strict=True):
                cache[key][:, pos:end] = update
            pos, ids = end, [token]
            result.append(token)
        else:
            raise RuntimeError('Generation limit reached')
        text = tok.decode(result, skip_special_tokens=False)
        if text.startswith('language ') and '<asr_text>' in text:
            text = text.split('<asr_text>', 1)[1]
        return text, None
    return decode, None
