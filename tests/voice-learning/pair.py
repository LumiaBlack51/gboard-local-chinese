"""Pair the current installation once over USB, with no key in arguments or APKs."""
import argparse
from pathlib import Path
import re
import socket
import subprocess

p = argparse.ArgumentParser()
p.add_argument('--serial', required=True)
p.add_argument('--key', type=Path, default=Path.home()/'.local/share/fcitx5/rime/voice-local/sync.key')
args = p.parse_args()
if args.key.is_symlink() or args.key.stat().st_mode & 0o077 or args.key.stat().st_size != 32:
    raise SystemExit('Expected a private 32-byte sync key')
adb = ['adb','-s',args.serial]
target = 'local.gboard.voicelearningcheck/local.gboard.enhanced.VoiceLearningCheck'
paired = False
finished = False
with subprocess.Popen(adb+['shell','am','instrument','-w','-e','mode','pair',target],
                      stdout=subprocess.PIPE,text=True) as proc:
    for line in proc.stdout:
        match = re.fullmatch(r'INSTRUMENTATION_STATUS: socket=(voice-pair-[a-f0-9-]+)',line.strip())
        if not match:
            paired |= line.strip() == "INSTRUMENTATION_RESULT: paired=true"
            finished |= line.strip() == "INSTRUMENTATION_CODE: -1"
            print(line,end='')
            continue
        port = subprocess.check_output(adb+['forward','tcp:0','localabstract:'+match[1]],text=True).strip()
        try:
            with socket.create_connection(('127.0.0.1',int(port)),timeout=5) as client:
                client.sendall(args.key.read_bytes())
                client.recv(1)  # Wait for the device to finish the atomic write before removing the forward.
        finally:
            subprocess.run(adb+['forward','--remove','tcp:'+port],check=True)

if not paired or not finished or proc.returncode:
    raise SystemExit("Voice pairing was not confirmed")
