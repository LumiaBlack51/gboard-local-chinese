"""Assemble Android arm64 Qwen voice service or an isolated, permissionless test."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from build_config import JAVA, ANDROID, BT, SIGN_ARGS

WORK = ROOT / 'artifacts/qwen'
ORT = WORK / 'ort-qnn'
QNN = WORK / 'qnn-runtime'
BASE = ROOT / 'enhanced/voice-helper'
TEST = ROOT / 'tests/qwen'
probe = '--test' in sys.argv
out = WORK / ('test' if probe else 'release')
classes = out / 'classes'
dex = out / 'dex'
for folder in (classes, dex):
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)


def run(tool, *args):
    if os.name == 'nt':
        tool = tool.with_suffix('.bat' if tool.name in ('d8', 'apksigner') else '.exe')
    subprocess.run([str(tool), *map(str, args)], check=True)


sources = list(HERE.glob('*.java'))
if probe:
    sources += [TEST/'AsrTest.java']+[BASE/'VoicePass.java']
else:
    sources += list(BASE.glob('*.java'))
    sources += [ROOT/'enhanced/src/local/gboard/enhanced'/name for name in ('VoiceBridge.java','VoicePunctuation.java')]
jar = ORT / 'classes.jar'
run(JAVA/'javac', '-encoding', 'UTF-8', '--release', '8', '-cp', os.pathsep.join(map(str, (ANDROID,jar))),
    '-d', classes, *sources)
run(JAVA/'jar','cf',out/'app.jar','-C',classes,'.')
run(BT/'d8','--min-api','32','--lib',ANDROID,'--output',dex,out/'app.jar',jar)
manifest = out/'AndroidManifest.xml'
xml = ((TEST if probe else BASE)/'AndroidManifest.xml').read_text()
if not probe:
    xml = xml.replace('android:debuggable="true"', 'android:debuggable="false" android:extractNativeLibs="true"')
    xml = xml.replace('<package android:name="local.gboard.voicecheck" />','')
    xml = xml.replace('<activity ', '<uses-native-library android:name="libcdsprpc.so" android:required="false" /><activity ',1)
    xml = xml.replace('versionCode="6"', 'versionCode="7"').replace('versionName="1.3.1"', 'versionName="1.3.12-qwen"')
manifest.write_text(xml)
run(BT/'aapt','package','-f','-M',manifest,'-S',BASE/'res','-I',ANDROID,'-F',out/'unsigned.apk')
with zipfile.ZipFile(out/'unsigned.apk','a',compression=zipfile.ZIP_DEFLATED,compresslevel=1) as z:
    z.write(dex/'classes.dex','classes.dex')
    for lib in ('onnxruntime','onnxruntime4j_jni','QnnHtp','QnnHtpPrepare','QnnHtpV79Stub','QnnHtpV79Skel','QnnSystem'):
        path = 'arm64-v8a/lib'+lib+'.so'
        z.write((QNN if lib.startswith('Qnn') else ORT)/'jni'/path,'lib/'+path)
    # Sherpa is linked to ORT 1.28.2. Give that runtime its own SONAME;
    # QNN's ORT 1.29.0 has a different versioned OrtGetApiBase symbol.
    old = WORK/'previous.apk'
    with old.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest() != 'da00c1bc21fe04c1dd882328779d054b12b3a11ada61b8572576ed68f5225796':
            raise ValueError('Expected original voice-helper.apk version 6')
    with zipfile.ZipFile(old) as prev:
        for name in prev.namelist():
            if (not probe and name.startswith('assets/')) or name == 'lib/arm64-v8a/libgboard_local_voice.so':
                z.writestr(name,prev.read(name))
        for lib, dest in [('libonnxruntime.so', 'libzipformer_ort.so'), ('libsherpa-onnx-c-api.so', 'libsherpa-onnx-c-api.so')]:
            f = out/dest
            f.write_bytes(prev.read('lib/arm64-v8a/'+lib))
            args = ['--set-soname',dest] if lib != dest else ['--replace-needed','libonnxruntime.so','libzipformer_ort.so']
            subprocess.run(['patchelf',*args,f],check=True)
            z.write(f,'lib/arm64-v8a/'+dest)
    if not probe:
        data = [WORK/'models'/f for f in ('spectrum.onnx','vocab.bin','embedding.bin')]
        for name in ('conv','encoder','block0','block1','block2','block3','head'):
            for suffix in ('-htp.onnx','-htp_qnn.bin'):
                data.append(WORK/'context'/(name+suffix))
        for f in data:
            z.write(f,'assets/qwen/'+f.name,compress_type=zipfile.ZIP_STORED)
        z.write(ROOT/'enhanced/SHERPA-LICENSE','assets/licenses/QWEN-APACHE-2.0')
        z.write(HERE/'README.md','assets/licenses/QWEN-SOURCES.md')
        for f in (QNN/'LICENSE.pdf',QNN/'NOTICE.txt',*ROOT.glob('enhanced/proofread-licenses/ONNXRUNTIME*')):
            z.write(f,'assets/licenses/'+f.name)
run(BT/'zipalign','-P','16','-f','4',out/'unsigned.apk',out/'aligned.apk')
if probe or '--unsigned' not in sys.argv:
    sign = ['--ks',Path.home()/'.android/debug.keystore','--ks-pass','pass:android'] if probe else SIGN_ARGS
    run(BT/'apksigner','sign',*sign,'--out',out/'voice.apk',out/'aligned.apk')
    run(BT/'apksigner','verify',out/'voice.apk')
