"""Offline evaluation of SenseVoice with fixed-size inputs, batch 1."""
from itertools import groupby
import numpy as np
import kaldi_native_fbank as knf
import onnxruntime as ort


def prepare(root):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    session = ort.InferenceSession(str(root / 'model.int8.onnx'), sess_options=options,
                                   providers=['CPUExecutionProvider'])
    meta = session.get_modelmeta().custom_metadata_map
    tokens = {int(i): t for t, i in (line.rsplit(' ', 1) for line in (root / 'tokens.txt').read_text().splitlines())}
    neg = np.fromstring(meta['neg_mean'], dtype=np.float32, sep=',')
    inv = np.fromstring(meta['inv_stddev'], dtype=np.float32, sep=',')
    opts = knf.FbankOptions()
    opts.frame_opts.dither = 0
    opts.frame_opts.window_type = 'hamming'
    opts.frame_opts.snip_edges = True
    opts.mel_opts.num_bins = 80
    opts.mel_opts.high_freq = 0

    def features(pcm, fixed):
        fbank = knf.OnlineFbank(opts)
        fbank.accept_waveform(16000, np.frombuffer(pcm, dtype='<i2').astype(np.float32))
        fbank.input_finished()
        n = fbank.num_frames_ready
        frames = np.array([fbank.get_frame(i) for i in range(n)])
        indices = np.arange(0, n, 6)[:, None] + np.arange(-3, 4)
        x = frames[indices.clip(0, n-1)].reshape(-1, 560)
        size = len(x)
        x = (x + neg) * inv
        if size > fixed:
            raise ValueError("Audio too long for short-clip SenseVoice evaluation")
        x = np.pad(x, ((0, fixed - size), (0, 0)))
        return dict(x=x[None, :, :], x_length=np.array([size], np.int32),
                    language=np.array([0], np.int32), text_norm=np.array([14], np.int32))

    def result(logits, size):
        ids = np.argmax(logits[0, :size + 4], axis=1)
        seq = [i for i, _ in groupby(ids) if i]
        return ''.join(tokens[i] for i in seq[4:]).replace('▁', ' ').strip()
    return features, result


def load(directory):
    import openvino as ov
    root = directory / 'models/sense'
    core = ov.Core()
    model = core.read_model(str(root / 'model.int8.onnx'))
    # The demo is 5.1 seconds, all scored phrases are under 3 s. Keep the true
    # speech length as a tensor. Only the attention mask's axis is fixed.
    length = 96
    model.reshape({'x': [1, length, 560], 'x_length': [1], 'language': [1], 'text_norm': [1]})
    ranges = [n for n in model.get_ops() if n.get_type_name() == 'Range'
              and n.output(0).partial_shape.is_dynamic]
    if len(ranges) != 1 or ranges[0].friendly_name != '/encoder/Range':
        raise ValueError('Unexpected SenseVoice graph')
    axis = ranges[0]
    dtype = axis.input_value(1).element_type.to_dtype()
    axis.input(1).replace_source_output(ov.opset13.constant(length + 4, dtype).output(0))
    model.validate_nodes_and_infer_types()
    compiled = core.compile_model(model, 'NPU', {'CACHE_DIR': str(directory / 'compiled/sense')})
    if not any(d.startswith('NPU') for d in compiled.get_property('EXECUTION_DEVICES')):
        raise RuntimeError('Unexpected NPU fallback')
    features, result = prepare(root)

    def decode(pcm):
        x = features(pcm, length)
        logits = compiled(x)[0]
        if not np.isfinite(logits).all():
            raise RuntimeError('Non-finite SenseVoice output')
        return result(logits, int(x['x_length'][0])), None
    return decode, None
