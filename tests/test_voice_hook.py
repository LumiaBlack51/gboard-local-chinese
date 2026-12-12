"""Exercise the production voice panel on a host JDK, with no Android device or microphone."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'enhanced/src/local/gboard/enhanced'

# Only the framework calls used by VoiceHook. Recognition and proofreading callbacks
# can be delivered even after cancellation to check the keyboard's own guards.
STUBS = {
    'android.Manifest': 'class Manifest { public static class permission {public static String RECORD_AUDIO;} }',
    'android.content.Context': 'class Context {}',
    'android.content.ComponentName': 'class ComponentName {public ComponentName(String a,String b){}}',
    'android.content.Intent': '''class Intent {
      public static int FLAG_ACTIVITY_NEW_TASK;
      public Intent(Object... args){} public Intent addFlags(int n){return this;}
      public Intent setComponent(ComponentName name){return this;}
      public Intent putExtra(String name,Object value){return this;}
    }''',
    'android.content.pm.PackageManager': '''class PackageManager {
      public static int PERMISSION_GRANTED,SIGNATURE_MATCH;
      public String versionName="test";
      public int checkSignatures(String a,String b){return 0;}
      public int checkPermission(String a,String b){return 0;}
      public PackageManager getPackageInfo(String name,int flags){return this;}
    }''',
    'android.inputmethodservice.InputMethodService': '''class InputMethodService extends android.content.Context {
      public android.view.inputmethod.EditorInfo editor;
      public android.view.inputmethod.InputConnection connection;
      public android.view.inputmethod.EditorInfo getCurrentInputEditorInfo(){return editor;}
      public android.view.inputmethod.InputConnection getCurrentInputConnection(){return connection;}
      public android.content.pm.PackageManager getPackageManager(){return new android.content.pm.PackageManager();}
      public int checkSelfPermission(String permission){return 0;}
      public String getPackageName(){return "keyboard";}
      public java.io.File getNoBackupFilesDir(){throw new AssertionError();}
      public void startActivity(android.content.Intent intent){throw new AssertionError();}
      public android.view.WindowManager getWindow(){return new android.view.WindowManager();}
    }''',
    'android.view.inputmethod.EditorInfo': '''class EditorInfo {
      public static final int IME_FLAG_NO_PERSONALIZED_LEARNING=0x1000000;
      public int inputType=1,imeOptions,fieldId; public String packageName="test";
    }''',
    'android.view.inputmethod.InputConnection': 'interface InputConnection {boolean commitText(String text,int cursor);}',
    'android.view.WindowManager': '''class WindowManager {
      public static class LayoutParams {public static int TYPE_APPLICATION_ATTACHED_DIALOG,FLAG_NOT_FOCUSABLE;}
      public Object token;
      public WindowManager getWindow(){return this;} public WindowManager getAttributes(){return this;}
      public WindowManager getDecorView(){return this;} public Object getWindowToken(){return this;}
      public void setType(int type){} public void addFlags(int flags){}
    }''',
    'android.widget.Button': '''class Button {
      public java.util.function.Consumer<Button> click;
      public void setOnClickListener(java.util.function.Consumer<Button> action){click=action;}
      public void setText(String s){} public void setEnabled(boolean b){}
    }''',
    'android.widget.TextView': '''class TextView extends Button {
      public TextView(Object c){} public void setTextSize(int n){} public void setPadding(int... n){}
    }''',
    'android.widget.Toast': '''class Toast {
      public static int LENGTH_SHORT,LENGTH_LONG; public static Toast makeText(Object... args){return new Toast();}
      public void show(){}
    }''',
    'android.app.AlertDialog': '''class AlertDialog {
      public static class Builder {
        public Builder(Object c){} public Builder setTitle(String t){return this;}
        public Builder setView(Object view){return this;} public Builder setPositiveButton(String s,Object l){return this;}
        public Builder setNegativeButton(String s,java.util.function.BiConsumer<Object,Integer> l){return this;}
        public AlertDialog create(){return new AlertDialog();}
      }
      public static int BUTTON_POSITIVE;
      public static AlertDialog shown; public boolean dismissed;
      public android.widget.Button button=new android.widget.Button();
      public android.widget.Button getButton(int i){return button;}
      public android.view.WindowManager getWindow(){return new android.view.WindowManager();}
      public void setCanceledOnTouchOutside(boolean b){} public void setOnCancelListener(java.util.function.Consumer<Object> l){}
      public void show(){shown=this;} public void dismiss(){dismissed=true;}
    }''',
    'android.os.Bundle': '''class Bundle {
      public java.util.ArrayList<String> getStringArrayList(String key){
        return new java.util.ArrayList<>(java.util.Collections.singletonList("The balance is -20 dollars."));
      }
    }''',
    'android.speech.SpeechRecognizer': '''class SpeechRecognizer {
      public static final String RESULTS_RECOGNITION="text"; public static RecognitionListener listener;
      public static SpeechRecognizer createSpeechRecognizer(Object... args){return new SpeechRecognizer();}
      public void setRecognitionListener(RecognitionListener l){listener=l;}
      public void startListening(Object intent){} public void stopListening(){} public void cancel(){} public void destroy(){}
    }''',
    'android.speech.RecognitionListener': 'interface RecognitionListener {void onResults(android.os.Bundle b); void onError(int error);}',
    'android.speech.RecognizerIntent': '''class RecognizerIntent {
      public static String ACTION_RECOGNIZE_SPEECH,EXTRA_LANGUAGE,EXTRA_LANGUAGE_MODEL,LANGUAGE_MODEL_FREE_FORM,
        EXTRA_PREFER_OFFLINE,EXTRA_PARTIAL_RESULTS,EXTRA_AUDIO_SOURCE,EXTRA_AUDIO_SOURCE_SAMPLING_RATE,
        EXTRA_AUDIO_SOURCE_CHANNEL_COUNT,EXTRA_AUDIO_SOURCE_ENCODING;
    }''',
    'android.media.AudioFormat': 'class AudioFormat {public static int ENCODING_PCM_16BIT;}',
    'android.util.Log': 'class Log {public static void e(String a,String b,Throwable error){throw new AssertionError(error);}}',
}


@unittest.skipUnless(shutil.which('javac') and shutil.which('java'), 'Requires a JDK')
class VoiceHookTest(unittest.TestCase):
    def test_voice_lifecycle_and_text_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            files = []
            for name, body in STUBS.items():
                package, _, simple = name.rpartition('.')
                source = Path(folder, simple + '.java')
                source.write_text(f'package {package}; public {body}', encoding='utf-8')
                files.append(source)
            subprocess.run(['javac', '-encoding', 'UTF-8', '-d', folder, *files,
                            APP / 'VoiceHook.java', APP / 'VoiceText.java',
                            ROOT / 'tests/host/voice/VoiceHookTest.java',
                            ROOT / 'tests/VoiceTextTest.java'], check=True, timeout=45)
            for case in ('local.gboard.enhanced.VoiceHookTest', 'VoiceTextTest'):
                with self.subTest(case=case):
                    subprocess.run(['java', '-ea', '-cp', folder, case], check=True, timeout=30)


if __name__ == '__main__':
    unittest.main()
