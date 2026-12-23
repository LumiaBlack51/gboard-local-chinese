package local.gboard.enhanced;

import android.app.AlertDialog;
import android.inputmethodservice.InputMethodService;
import android.os.Bundle;
import android.speech.SpeechRecognizer;
import android.view.inputmethod.EditorInfo;
import java.util.ArrayList;

/** Run through test_voice_hook.py. The editor, microphone and services are synthetic. */
public final class VoiceHookTest {
  private static final InputMethodService ime = new InputMethodService();
  private static final ArrayList<String> commits = new ArrayList<>();
  private static final String original = "The balance is -20 dollars.";
  public int a(){return -10042;}

  private static void start(){
    commits.clear();
    ime.editor = new EditorInfo();
    ime.connection = (text,cursor) -> commits.add(text);
    assert VoiceHook.handle(ime,new VoiceHookTest());
    assert !AlertDialog.shown.dismissed;
  }
  private static EditorInfo privacy(){
    EditorInfo e = new EditorInfo();
    e.imeOptions = EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING;
    return e;
  }
  private static void switchTo(EditorInfo e,boolean restart){
    ime.editor = e;
    VoiceHook.inputStarted(ime,e,restart);
  }
  private static void result(){SpeechRecognizer.listener.onResults(new Bundle());}
  private static void click(){AlertDialog.shown.button.click.accept(AlertDialog.shown.button);}

  public static void main(String[] args){
    start();
    switchTo(privacy(),true);
    assert MicrophonePipe.last.cancelled && AlertDialog.shown.dismissed : "capture continued in private editor";
    result();
    assert commits.isEmpty() && ProofreadClient.last == null;
    assert VoiceHook.handle(ime,new VoiceHookTest()) && AlertDialog.shown.dismissed;

    start();
    result();
    switchTo(privacy(),true);
    assert ProofreadClient.last.cancelled && AlertDialog.shown.dismissed;
    ProofreadClient.last.callback.complete(original);
    click();
    assert commits.isEmpty();

    start();
    ime.editor = privacy(); // A final result can precede the restart notification.
    result();
    assert AlertDialog.shown.dismissed && commits.isEmpty();

    start();
    SpeechRecognizer.listener.onError(1);
    MicrophonePipe previous = MicrophonePipe.last;
    ime.editor = privacy();
    click();
    assert previous == MicrophonePipe.last && AlertDialog.shown.dismissed;

    start();
    result();
    ime.connection = (text,cursor) -> false;
    ProofreadClient.last.callback.complete(original);
    ime.connection = (text,cursor) -> commits.add(text);
    ime.editor = privacy();
    click();
    assert AlertDialog.shown.dismissed && commits.isEmpty();

    for(int inputType : new int[]{0x81,0x91,0xe1,0x12}){
      start();
      EditorInfo password = new EditorInfo();
      password.inputType = inputType;
      switchTo(password,true);
      assert MicrophonePipe.last.cancelled && AlertDialog.shown.dismissed;
    }

    start();
    EditorInfo other = new EditorInfo();
    other.fieldId = 1;
    switchTo(other,true);
    assert MicrophonePipe.last.cancelled && AlertDialog.shown.dismissed;

    start();
    switchTo(new EditorInfo(),false);
    assert MicrophonePipe.last.cancelled && AlertDialog.shown.dismissed;

    start();
    switchTo(new EditorInfo(),true);
    result();
    ProofreadClient.last.callback.complete("The balance is 20 dollars.");
    ProofreadClient.last.callback.complete(original);
    assert AlertDialog.shown.dismissed && commits.size() == 1 && commits.get(0).equals(original);

    start();
    result();
    switchTo(new EditorInfo(),true);
    String corrected = "The balance was -20 dollars.";
    ProofreadClient.last.callback.complete(corrected);
    assert commits.size() == 1 && commits.get(0).equals(corrected);
  }
}

class MicrophonePipe {
  static MicrophonePipe last;
  boolean cancelled;
  Object reader;
  MicrophonePipe(Object service,java.util.function.Consumer<String> failure){last=this;}
  void cancel(){cancelled=true;}
  void stop(){} void accepted(){}
}
class ProofreadClient {
  interface Callback {void progress(String message);void complete(String text);}
  static ProofreadClient last;
  final Callback callback;
  boolean cancelled;
  ProofreadClient(Object service,String text,Callback cb){last=this;callback=cb;}
  void start(){} void cancel(){cancelled=true;}
}
class Diagnostics {static void trace(Object service,String message){} static boolean isDebug(Object service){return false;}}
class EnhancedHook {static void finishActive(){} static void voiceCommitted(String text){}}
class VoicePermissionActivity {}
class VoiceUndo {static void clear(){} static void offer(Object... args){}}
class VoiceWarmup {static void shown(Object owner){} static void hide(Object owner){}}
class VoiceEdits {static class Choice {boolean automatic;String text;}}
class VoiceLearning {
  static void clear(){}
  static void review(Object service,String s,java.util.function.Consumer<VoiceEdits.Choice> callback){callback.accept(null);}
  static void committed(Object...args){}
}
