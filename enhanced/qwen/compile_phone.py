"""Compile static graphs with the isolated test APK and export only HTP contexts."""
import argparse
import hashlib
from pathlib import Path
import subprocess

from prepare import WORK, OUT

PACKAGE = 'local.gboard.asrtest'
args = argparse.ArgumentParser()
args.add_argument('--serial', required=True)
args.add_argument('--graphs', nargs='+', choices=['conv','encoder','block0','block1','block2','block3','head'],
                  default=['conv','encoder','block0','block1','block2','block3','head'])


def compile_graphs(options):
    def adb(*cmd, **kwargs):
        return subprocess.run(['adb','-s',options.serial,*cmd], check=True, **kwargs)

    def read(*cmd):
        return adb('shell',*cmd, stdout=subprocess.PIPE).stdout.decode().strip()

    if read('getprop','ro.soc.model') != 'SM8750':
        raise SystemExit('Expected SM8750')
    destination = WORK/'context'
    destination.mkdir(exist_ok=True)
    client = ('run-as', PACKAGE)
    adb('shell',*client,'mkdir','-p','files')
    for graph in options.graphs:
        outputs = [graph+'-htp.onnx', graph+'-htp_qnn.bin']
        adb('shell',*client,'rm','-f',*['files/'+f for f in outputs])
        with (OUT/(graph+'.onnx')).open('rb') as src:
            adb('shell','-T',*client, "sh -c 'cat > files/"+graph+".onnx'",stdin=src)
        result = read('am','instrument','-w','-e','graph',graph,PACKAGE+'/local.gboard.voice.AsrTest')
        print(graph,result,flush=True)
        if 'INSTRUMENTATION_CODE: -1' not in result or 'values=' not in result:
            raise RuntimeError('Failed to compile '+graph)
        for name in outputs:
            tmp = destination/(name+'.part')
            with tmp.open('wb') as f:
                adb('exec-out',*client,'cat','files/'+name,stdout=f)
            digest = read(*client,'sha256sum','files/'+name).split()[0]
            with tmp.open('rb') as f:
                if hashlib.file_digest(f,'sha256').hexdigest() != digest:
                    raise RuntimeError('Incomplete context '+name)
            tmp.replace(destination/name)


if __name__ == '__main__':
    compile_graphs(args.parse_args())
