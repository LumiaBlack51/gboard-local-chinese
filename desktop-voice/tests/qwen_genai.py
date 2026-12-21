"""Compare split INT8 exports with the installed OpenVINO GenAI NPU pipeline."""
import numpy as np
import openvino_genai as genai


def load(directory, hints, size):
    root = directory / 'text-npu/trials' / ('ov' + size)
    cache = root.parent / ('compiled-' + size)
    # Use the same system context as the other Qwen runs. Let ASR identify language.
    context = ' '.join(word.strip() for word in hints.split(',') if word.strip())
    pipeline = genai.ASRPipeline(root, 'NPU', CACHE_DIR=str(cache),
                                 MAX_PROMPT_LEN=256, MIN_RESPONSE_LEN=128)

    def decode(pcm):
        samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768
        result = pipeline.generate(samples, context=context, max_new_tokens=128)
        return result.texts[0], None
    return decode, None


def verify(root, size):
    import hashlib
    import json
    from pathlib import Path

    manifest = Path(__file__).parent / 'asr80/compact/genai-models.json'
    spec = json.loads(manifest.read_text())[size]
    for name, info in spec['files'].items():
        path = root / name
        valid = path.stat().st_size == info['size']
        with path.open('rb') as source:
            if 'sha256' in info:
                valid &= hashlib.file_digest(source, 'sha256').hexdigest() == info['sha256']
            else:
                git_header = b"blob %d\x00" % info['size']
                valid &= hashlib.sha1(git_header + source.read()).hexdigest() == info['git_blob']
        if not valid:
            raise ValueError(f'Unexpected artifact {path}')
    print(spec['repo'], spec['revision'], len(spec['files']), 'artifacts verified')


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description='Verify pinned model files before benchmarking')
    parser.add_argument('directory', type=Path)
    parser.add_argument('size', choices=['0.6', '1.7'])
    args = parser.parse_args()
    verify(args.directory / 'text-npu/trials' / ('ov' + args.size), args.size)
