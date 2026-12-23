"""Download only public, digest-pinned model and runtime dependencies."""
import hashlib
import json
import subprocess
import zipfile

from prepare import HASH, ROOT, WORK

MODEL = ('https://huggingface.co/csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/'
         'resolve/68818b2313fe77bd06f6a7c5068ff3ef59d02b8a/')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def fetch(url, name, expected):
    path = WORK/name
    if path.exists() and digest(path) == expected:
        return path
    tmp = path.with_suffix(path.suffix+'.part')
    subprocess.run(['curl','--fail','--location','--retry','4','--continue-at','-',
                    '--output',str(tmp),url],check=True)
    if digest(tmp) != expected:
        tmp.unlink()
        raise ValueError('Digest mismatch for '+name)
    tmp.replace(path)
    return path


if __name__ == '__main__':
    for entry in json.loads((ROOT/'enhanced/proofread-inputs.json').read_text()):
        if entry['file'] in ('onnxruntime-qnn.aar','qnn-runtime.aar'):
            url = entry['url'].replace('repo1.maven.org','repo.maven.apache.org')
            with zipfile.ZipFile(fetch(url,entry['file'],entry['sha256'])) as archive:
                archive.extractall(WORK/entry['extract'])
    for filename, sha in HASH.items():
        fetch(MODEL+filename, filename, sha)
