"""Android and Linux correction exchange with disposable, unpaired test data."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'sync'), str(ROOT/'desktop-voice')]
import server
import voice_sync as wire
from worker import adaptive
from common import parse, parse_learning

BEFORE = '现在用测试语境里的星乔切换这个功能。'
AFTER = BEFORE.replace('星乔','星桥')


class VoiceSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.phone = self.root/'phone'
        self.phone.mkdir()
        key = os.urandom(32)
        for path in (self.phone,self.root/'voice-local'):
            path.mkdir(exist_ok=True)
            (path/'sync.key').write_bytes(key)
        self.db = server.database(self.root/'test.db')
        self.addCleanup(self.db.close)
        with self.db:
            self.db.executemany('INSERT INTO devices VALUES(?,?)',[('a','a'),('b','b')])

    def transfer(self,who,payload):
        result = server.exchange(self.db,{}, {},who,voice=server.voice_snapshot(payload))
        self.assertEqual(parse(result),{})
        self.assertEqual(parse_learning(result),{})
        self.assertNotIn('测试语境'.encode(),result)
        self.assertNotIn('星桥'.encode(),result)
        return b''.join(r for r in result.splitlines(True) if r.startswith(wire.PREFIX))

    def test_clients(self):
        app = ROOT/'enhanced/src/local/gboard/enhanced'
        subprocess.run(['javac','--release','8','-d',self.root,app/'VoiceEdits.java',
                        ROOT/'tests/VoiceEditsTest.java'],check=True)
        cmd=['java','-cp',self.root,'local.gboard.enhanced.VoiceEditsTest']
        subprocess.run([*cmd,self.root/'unit'],check=True)
        phone = subprocess.check_output([*cmd,self.phone,'publish'])
        self.assertFalse(self.transfer('b',phone))
        for i in range(3):
            wire.receive(self.root,self.transfer('a',wire.upload(self.root)))
            self.assertEqual(list(adaptive.entries(self.root)),[])
            self.assertFalse(adaptive.Index(self.root).match('乔',BEFORE,BEFORE.index('乔'))[0][2])
        adaptive.learn(self.root,BEFORE,AFTER)
        self.assertTrue(adaptive.Index(self.root).match('乔',BEFORE,BEFORE.index('乔'))[0][2])
        self.transfer('a',wire.upload(self.root))
        answer = subprocess.check_output([*cmd,self.phone,'import'],input=self.transfer('b',phone))
        self.transfer('b',answer)
        wire.receive(self.root,self.transfer('a',wire.upload(self.root)))
        self.assertFalse(adaptive.Index(self.root).match('乔',BEFORE,BEFORE.index('乔')))
        self.assertNotIn('测试语境',(self.root/'voice-local/peers.tsv').read_text())

    def test_bad_data_and_legacy(self):
        with self.assertRaises(ValueError):
            server.voice_snapshot(b'# voice\tinvalid\n')
        adaptive.learn(self.root,BEFORE,AFTER)
        data = wire.upload(self.root)
        self.transfer('a',data)
        self.assertNotIn(wire.PREFIX,server.exchange(self.db,{}, {},'b'))
        (self.root/'voice-local/sync.key').write_bytes(os.urandom(32))
        with self.assertRaises(Exception):wire.receive(self.root,data)
        self.assertFalse((self.root/'voice-local/peers.tsv').exists())
        self.assertEqual(len(list(adaptive.entries(self.root))),1)
