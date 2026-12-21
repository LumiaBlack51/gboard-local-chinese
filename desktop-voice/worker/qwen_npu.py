"""Qwen3-ASR 0.6B acoustic and text inference. Imported only on an active request."""
import json
import time

import kaldi_native_fbank as knf
import numpy as np
import openvino as ov

LAYERS = 28
BLOCK = 7
LENGTH = 160
LIMIT = 256


def tokenizer(root):
    from tokenizers import Tokenizer, models, pre_tokenizers, decoders
    config = json.loads((root / 'tokenizer_config.json').read_text())
    bpe = models.BPE.from_file(str(root / 'vocab.json'), str(root / 'merges.txt'))
    tok = Tokenizer(bpe)
    tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tok.decoder = decoders.ByteLevel()
    for idx, entry in sorted(config['added_tokens_decoder'].items(), key=lambda item: int(item[0])):
        tok.add_special_tokens([entry['content']])
        if tok.token_to_id(entry['content']) != int(idx):
            raise ValueError('Mismatched Qwen vocabulary')
    return tok


def features(pcm):
    wave = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768
    if not 320 <= len(wave) <= 96000:
        raise ValueError('Expected 20 ms to 6 s of mono 16 kHz PCM')
    opts = knf.WhisperFeatureOptions()
    opts.dim = 128
    fb = knf.OnlineWhisperFbank(opts)
    fb.accept_waveform(16000, np.pad(wave, (80, 0), mode='reflect'))
    fb.input_finished()
    frames = np.stack([fb.get_frame(i) for i in range(len(wave) // 160)])
    spec = np.log10(np.maximum(frames, 1e-10))
    return (np.maximum(spec, spec.max() - 8) + 4) / 4


def acoustic_encoder(conv, encoder, npu=True, seconds=6):
    def encode(x):
        chunks, rem = divmod(len(x), 100)
        valid = chunks * 13 + (rem + 7) // 8
        if npu:
            # The export chunks the mel sequence in groups of 100 frames.
            blocks = np.pad(x, ((0, -len(x) % 100), (0, 0))).reshape(-1, 100, 128)
            if len(blocks) > seconds:
                raise ValueError('Input exceeds the selected acoustic window')
            conv_out = np.zeros((1, seconds * 13, 896), np.float32)
            for i, block in enumerate(blocks):
                conv_out[:, i*13:(i+1)*13] = conv([block[None]])[0]
        else:
            conv_out = conv.run(None, {'input_features': x[None]})[0]
        inputs = {'input_features': conv_out,
                  'feature_attention_mask': np.arange(conv_out.shape[1])[None] < valid}
        outputs = encoder(inputs)[0] if npu else encoder.run(None, inputs)[0]
        y = outputs[:, :valid]
        if y.shape != (1, valid, 1024) or not np.isfinite(y).all():
            raise ValueError('Invalid acoustic features')
        return y
    return encode


def prompt_tokens(tok, hints):
    words = ' '.join(w.strip() for w in hints.split(',') if w.strip())
    prefix = tok.encode(f'<|im_start|>system\n{words}<|im_end|>\n<|im_start|>user\n<|audio_start|>').ids
    suffix = tok.encode('<|audio_end|><|im_end|>\n<|im_start|>assistant\n').ids
    pad = tok.token_to_id('<|audio_pad|>')
    eos = tok.token_to_id('<|im_end|>')
    return tok, prefix, suffix, pad, eos


def restore_direct(core, cache, check=lambda: None):
    """Import existing device binaries, reusing the input buffer across graphs."""
    import io
    files = {name: cache / 'audio' / (name + '.blob') for name in ('conv', 'encoder')}
    for name in ['head'] + [f'block{i}-{s}' for s in (LENGTH, 1) for i in range(0, LAYERS, BLOCK)]:
        files[name] = cache / (name + '.blob')
    nets = {}
    with io.BytesIO() as buf:
        # Largest first to avoid repeated large allocations and page faults.
        for name, path in sorted(files.items(), key=lambda pair: -pair[1].stat().st_size):
            check()
            size = path.stat().st_size
            if not size:
                raise ValueError(f'Empty compiled graph {name}')
            buf.seek(size - 1)
            buf.write(b'\0')
            buf.truncate()
            buf.seek(0)
            with path.open('rb') as source, buf.getbuffer() as view:
                if source.readinto(view) != size:
                    raise ValueError(f'Incomplete compiled graph {name}')
            model = core.import_model(buf, 'NPU')
            devices = model.get_property('EXECUTION_DEVICES')
            if not devices or not all(d.split('.')[0] == 'NPU' for d in devices):
                raise RuntimeError(f'Unexpected devices {devices}')
            nets[name] = model
    return nets


def decoder(cache, tokens, encode, models, head, length, *, check=lambda: None):
    tok, prefix, suffix, pad, eos = tokens
    table = np.load(cache / 'embedding.npy', mmap_mode='r')
    zero = np.load(cache / 'zero.npy')
    scale = np.load(cache / 'scale.npy')
    freq = np.load(cache / 'freq.npy')
    phase = np.arange(LIMIT, dtype=np.float32)[:, None] * np.tile(freq, 2)[None, :]
    cosine, sine = np.cos(phase).astype(np.float16), np.sin(phase).astype(np.float16)
    causal = np.triu(np.full((length, length), -10000, np.float16), 1)
    first_mask = np.tile(causal, (1, 2, 1))

    def embeddings(ids):
        return ((table[ids].astype(np.float32) - zero) * scale).astype(np.float16)

    def decode(pcm, *, without_context=False, context=None, bias=None):
        start = time.perf_counter()
        audio = encode(features(pcm))[0]
        decode.audio_ms = (time.perf_counter() - start) * 1000
        current = prefix if context is None else context
        if without_context:
            current = tok.encode('<|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|>').ids
        seq = current + [pad] * len(audio) + suffix
        n = len(seq)
        if n > length:
            raise ValueError('Hotwords and audio exceed the prefill shape')
        hidden = np.zeros((length, 1024), np.float16)
        hidden[:n] = embeddings(seq)
        hidden[len(current):len(current)+len(audio)] = audio
        kv = np.zeros((LAYERS * 2, 8, LIMIT-1, 128), np.float16)
        next_mask = np.full((1, 2, LIMIT), -10000, np.float16)
        next_mask[:, :, -1] = 0
        result = []
        for step in range(min(128, LIMIT - n)):
            check()
            pos = n + step - 1
            size = 1 if step else length
            begin = pos if step else 0
            end = begin + size
            next_mask[:, :, :pos] = 0
            for block, model in enumerate(models[size]):
                inputs = [hidden, cosine[None, begin:end], sine[None, begin:end],
                          next_mask if step else first_mask]
                layer = block * 2 * BLOCK
                if step:
                    inputs.extend(kv[layer:layer + 2*BLOCK])
                out = model(inputs, share_inputs=True, share_outputs=True)
                hidden = out[0]
                for j in range(2 * BLOCK):
                    kv[layer+j, :, begin:pos+1] = out[1+j][:, :pos+1-begin]
            last = hidden[0:1] if step else hidden[pos:pos+1]
            logits = head([last], share_inputs=True, share_outputs=True)
            # Host-side greedy selection over the 19 NPU vocabulary shards.
            values = np.concatenate([logits[j][0] for j in range(len(logits))])
            if not np.isfinite(values).all():
                raise ValueError('Non-finite decoder logits')
            scores = values.astype(np.float32)
            if bias and not without_context:
                bias(scores, result)
            token = int(np.argmax(scores))
            if token == eos:
                break
            result.append(token)
            hidden = embeddings([token])
        else:
            raise RuntimeError('Decoder generation limit')
        text = tok.decode(result, skip_special_tokens=False)
        if text.startswith('language ') and '<asr_text>' in text:
            text = text.split('<asr_text>', 1)[1]
        if '<|im_' in text or '<|audio_' in text or '<asr_text>' in text:
            raise ValueError('Unexpected special tokens')
        return text, None
    return decode, None


def open_model(directory, lexicon, check):
    from .qwen import Bias, checked, terms
    import sys

    check()
    sys.path.insert(0, str(directory / 'deps'))
    try:
        tok = tokenizer(directory / 'tokenizer')
    finally:
        sys.path.pop(0)
    nets = restore_direct(ov.Core(), directory, check)
    encode = acoustic_encoder(nets['conv'], nets['encoder'])
    models = {size: [nets[f'block{i}-{size}'] for i in range(0, LAYERS, BLOCK)]
              for size in (LENGTH, 1)}
    hints, local = terms(lexicon())
    tokens = prompt_tokens(tok, ','.join(hints))
    while len(tokens[1]) + len(tokens[2]) + 78 > LENGTH:
        hints = hints[:-1]
        tokens = prompt_tokens(tok, ','.join(hints))
    short = prompt_tokens(tok, ','.join(hints[:len(hints)//2]))[1]
    bias = Bias(tok, hints, local)
    model, _ = decoder(directory, tokens, encode, models, nets['head'], LENGTH, check=check)
    return lambda pcm: checked(model, pcm, hints, short, bias)
