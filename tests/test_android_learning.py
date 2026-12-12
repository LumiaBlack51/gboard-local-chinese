"""Exercise the real adapter and learning store with synthetic JNI and file I/O."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SDK = Path(os.getenv('ANDROID_SDK_ROOT') or os.getenv('ANDROID_HOME') or Path.home()/'Android/Sdk')
ANDROID = SDK/'platforms/android-36/android.jar'
# android.jar supplies the UI signatures, but throws on actual Android calls.
STUBS = {
    'android.os.Looper': 'public class Looper {public static Looper myLooper(){return null;} public static Looper getMainLooper(){return null;}}',
    'android.os.SystemClock': 'public class SystemClock {public static long elapsedRealtime(){return 1;}}',
    'android.view.inputmethod.EditorInfo': '''public class EditorInfo {
        public static final int IME_FLAG_NO_PERSONALIZED_LEARNING=0x1000000;
        public int inputType=1,imeOptions;
    }''',
    'android.util.Log': 'public class Log {public static int e(String tag,String msg,Throwable cause){return 0;}}',
    'android.content.Context': '''import java.io.*; import java.util.*;
    public class Context {
        public static final int MODE_PRIVATE=0;
        public final File root;
        public Context(File root){this.root=root;}
        public android.content.res.Resources.Theme getTheme(){return null;}
        public int getColor(int id){return 0;}
        public File getNoBackupFilesDir(){return root;}
        public Context getSharedPreferences(String name,int mode){return this;}
        public Map<String,?> getAll(){return Collections.emptyMap();}
        public String getString(String name,String fallback){return fallback;}
    }''',
    'oqd': '''public class oqd {
        public Object a,m; public int k,l;
        public Object a(){return this;}
    }''',
    'otf': 'public class otf {public static Object a(Object list,Object first,boolean more,Object processor){return list;}}',
}


@unittest.skipUnless(ANDROID.is_file() and shutil.which('javac'), 'Requires JDK and Android SDK 36')
class AndroidLearningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix='ime-learning-')
        cls.addClassCleanup(directory.cleanup)
        cls.work = Path(directory.name)
        for name, body in STUBS.items():
            package, _, short = name.rpartition('.')
            header = f'package {package};\n' if package else ''
            (cls.work/(short+'.java')).write_text(header+body, encoding='utf-8')
        production = ROOT/'enhanced/src/local/gboard/enhanced'
        names = ('EnhancedHook', 'LearningStore', 'LearningFile', 'SelectionLearning',
                 'SharedRanking', 'DictionaryFile', 'WordIndex', 'EmojiSuggestions')
        subprocess.run(['javac', '-encoding', 'UTF-8', '-cp', ANDROID, '-d', cls.work,
                        *cls.work.glob('*.java'), *(ROOT/'tests/host/learning').glob('*.java'),
                        *(production/(name+'.java') for name in names)], check=True)

    def run_case(self, case):
        subprocess.run(['java', '-Xmx192m', '-XX:+UseSerialGC', '-XX:ActiveProcessorCount=1',
                        '-cp', os.pathsep.join(map(str, (self.work, ANDROID))),
                        'local.gboard.enhanced.AdapterLearningTest', case, self.work/case],
                       check=True, timeout=45)

    def test_session_cleanup(self):
        self.run_case('sessions')

    def test_private_candidates(self):
        self.run_case('privacy')

    def test_corrupt_shared_file(self):
        self.run_case('shared')

    def test_corrupt_local_file(self):
        self.run_case('local')

    def test_history_limit(self):
        self.run_case('history')

    def test_slow_local_write(self):
        self.run_case('writer')


if __name__ == '__main__':
    unittest.main()
