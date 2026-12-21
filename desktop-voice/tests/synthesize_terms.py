"""Generate a fixed synthetic term benchmark, entirely offline.

Use piper-tts 1.3.0, ffmpeg, and a --models directory containing the
rhasspy/piper-voices en_US-lessac-medium, en_US-ryan-medium and
zh_CN-huayan-medium .onnx and .onnx.json pairs. Never plays or records audio.
The bar separates language segments. A mixed example splices two synthetic
voices, which can differ substantially from a bilingual speaker. Prepare the
public model pairs in an environment with piper-tts==1.3.0 before synthesis.

python -m piper.download_voices --download-dir models en_US-lessac-medium en_US-ryan-medium zh_CN-huayan-medium
python tests/synthesize_terms.py /tmp/terms --models models
Use --isolated with a different output directory for the companion set of
code-switched terms without the Mandarin carrier sentences.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import wave

# Freeze prompts before decoding. Each pair is (expected written term, speech).
TECH = [
    ('I2C', '请检查|I 方 C|总线'),
    ('I2C', 'Enable the I two C bus'),
    ('I2C', 'Connect the I squared C device'),
    ('SPI', '这个模块使用|S P I|接口'),
    ('SPI', 'Set the S P I clock speed'),
    ('semantic analyzer', 'Build a semantic analyzer'),
    ('semantic analyzer', '下一步实现|semantic analyzer'),
    ('syntax tree', 'Please print the syntax tree'),
    ('abstract syntax tree', '这里生成|abstract syntax tree'),
    ('semantic analysis', 'This is semantic analysis'),
    ('parse tree', '看看这棵|parse tree'),
    ('lexical analysis', 'Start with lexical analysis'),
    ('UART', '配置|U A R T|串口'),
    ('GPIO', 'Check the G P I O pins'),
    ('PWM', '改变|P W M|占空比'),
    ('USB', 'Connect the U S B cable'),
    ('CPU', '检测一下|C P U|温度'),
    ('GPU', 'The G P U is busy'),
    ('NPU', '本地|N P U|加速'),
    ('API', 'Call the A P I again'),
    ('MQTT', '使用|M Q T T|协议'),
    ('LLVM', 'Try the L L V M compiler'),
    ('symbol table', '从这里读取|symbol table'),
    ('pointer arithmetic', 'Remember pointer arithmetic'),
    ('cache hit', 'This is a cache hit'),
    ('binary search', '试一下|binary search'),
]
CONTROL = [
    ('mountain lake', 'We walked around the mountain lake'),
    ('green tea', 'Order some green tea'),
    ('weather forecast', 'Please check the weather forecast'),
    ('silver spoon', '这个词是|silver spoon'),
    ('火车站', '明天早上在火车站见面'),
    ('图书馆', '我们下午去图书馆看书'),
]
# None of these prompts requests a protocol, compiler or device term.
NEGATIVE = [
    ('spy', 'A spy was watching the door'),
    ('I see', 'I see a bird'),
    ('to see', 'I want to see the movie'),
    ('ice tea', 'Some ice tea would be nice'),
    ('a pie', 'She made a pie'),
    ('苹果树', '院子里有一棵苹果树'),
    ('一方', '这是一方水土的故事'),
    ('感谢', '我想真心感谢大家的帮助'),
]
VOICES = [('lessac', 1.04), ('ryan', .93)]
RATE = 16000


def cases(isolated=False):
    for voice, speed in VOICES:
        for group, items in [('tech', TECH), ('control', CONTROL), ('negative', NEGATIVE)]:
            for n, (target, prompt) in enumerate(items, 1):
                clip = f'{voice}-{group}-{n:02}'
                if isolated:
                    if '|' not in prompt:
                        continue
                    prompt, = [part for part in prompt.split('|') if re.search('[a-zA-Z]', part)]
                    clip = 'isolated-' + clip
                yield dict(id=clip, wav=f'audio/{clip}.wav', target=target, spoken=prompt.replace('|', ' '),
                           group=group, voice=voice, length_scale=speed, prompt=prompt)


def load(path):
    import onnxruntime as ort
    from piper.voice import PiperVoice, PiperConfig
    cfg = PiperConfig.from_dict(json.loads(Path(str(path)+'.json').read_text()))
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry('session.intra_op.allow_spinning', '0')
    session = ort.InferenceSession(str(path), sess_options=options, providers=['CPUExecutionProvider'])
    return PiperVoice(session=session, config=cfg)


def synthesize(voices, row, dest):
    import numpy as np
    from piper.config import SynthesisConfig
    config = SynthesisConfig(length_scale=row['length_scale'], noise_scale=0., noise_w_scale=0.)
    # Synthesize the two letter names in English and the bridging syllable in Mandarin.
    pieces = row['prompt'].replace('I 方 C', 'I|方|C').split('|')
    pcm = [np.zeros(1764, dtype='<i2')]
    for piece in pieces:
        model = voices['huayan' if re.search('[\u3400-\u9fff]', piece) else row['voice']]
        assert model.config.sample_rate == 22050
        audio = np.concatenate([ch.audio_int16_array for ch in model.synthesize(piece, config)])
        active = np.flatnonzero(np.abs(audio) > 240)
        assert active.size > 10, f'Empty synthetic signal for {piece!r}'
        pcm.extend((audio[max(0, active[0]-440):active[-1]+440], np.zeros(660, dtype='<i2')))
    pcm.append(np.zeros(3528, dtype='<i2'))
    data = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-threads', '1', '-f', 's16le',
                           '-ar', '22050', '-ac', '1', '-i', 'pipe:0', '-ar', str(RATE),
                           '-ac', '1', '-f', 's16le', 'pipe:1'],
                          input=np.concatenate(pcm).astype('<i2').tobytes(),
                          stdout=subprocess.PIPE, check=True).stdout
    path = dest / row['wav']
    with wave.open(str(path), 'wb') as out:
        out.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
        out.writeframes(data)
    row['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    row['duration'] = round(len(data) / (2 * RATE), 3)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('output', type=Path)
    p.add_argument('--models', required=True, type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--isolated', action='store_true')
    mode.add_argument('--validation', action='store_true')
    args = p.parse_args()
    dest = args.output
    (dest / 'audio').mkdir(parents=True, exist_ok=True)
    if (dest / 'manifest.jsonl').exists():
        p.error('Choose a fresh destination to preserve existing test clips')
    voices = {'huayan': load(args.models / 'zh_CN-huayan-medium.onnx')}
    with (dest / 'manifest.jsonl').open('w') as log:
        if args.validation:
            from qwen_validation import cases as validation
            prompts = validation()
        else:
            prompts = cases(args.isolated)
        for row in prompts:
            name = row['voice']
            if name not in voices:
                voices[name] = load(args.models / f'en_US-{name}-medium.onnx')
            synthesize(voices, row, dest)
            print(json.dumps(row, ensure_ascii=False), file=log, flush=True)
            print(row['id'], row['duration'], flush=True)


if __name__ == '__main__':
    main()
