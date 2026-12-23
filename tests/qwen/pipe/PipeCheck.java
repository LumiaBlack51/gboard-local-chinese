package local.gboard.qwencheck;

import android.app.Instrumentation;
import android.content.*;
import android.os.*;
import android.speech.*;
import java.io.*;
import java.util.*;

/** No microphone. Send only the packaged synthetic utterance through the real broker. */
public final class PipeCheck extends Instrumentation implements RecognitionListener {
    private final Bundle report = new Bundle();
    private SpeechRecognizer recognizer;
    private ParcelFileDescriptor reader;
    private boolean done;
    private String mode;

    @Override public void onCreate(Bundle options) {
        mode = options.getString("mode","short");
        start();
    }

    @Override public void onStart() {
        runOnMainSync(() -> {
            try {
                ParcelFileDescriptor[] pipe = ParcelFileDescriptor.createPipe();
                reader = pipe[0];
                recognizer = SpeechRecognizer.createSpeechRecognizer(getTargetContext(),
                    new ComponentName("local.gboard.voice","local.gboard.voice.OfflineRecognitionService"));
                recognizer.setRecognitionListener(this);
                Intent request = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                    .putExtra(RecognizerIntent.EXTRA_LANGUAGE,"zh-CN")
                    .putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE,reader)
                    .putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_SAMPLING_RATE,16000)
                    .putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_CHANNEL_COUNT,1)
                    .putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_ENCODING,2)
                    .putExtra("local_auto_finish",mode.equals("endpoint"));
                recognizer.startListening(request);
                new Thread(() -> {
                    try (OutputStream out = new ParcelFileDescriptor.AutoCloseOutputStream(pipe[1])) {
                        if (!mode.equals("silent")) copy(out,"first.pcm");
                        if (mode.equals("long")) { out.write(new byte[12800]); copy(out,"second.pcm"); }
                        if (mode.equals("endpoint") || mode.equals("silent")) out.write(new byte[64000]);
                    } catch (IOException ignored) { /* The endpoint can close early. */ }
                }).start();
                new Handler(Looper.getMainLooper()).postDelayed(() -> { if (!done) onError(-1); },60000);
            } catch (Exception e) { onError(-2); }
        });
    }
    private void copy(OutputStream out,String sample) throws IOException {
        try(InputStream in=getContext().getAssets().open(sample)){
            byte[] buf=new byte[997];
            for(int n; (n=in.read(buf))!=-1;) out.write(buf,0,n);
        }
    }
    public void onReadyForSpeech(Bundle b){
        report.putBoolean("ready",true);
        try { reader.close(); } catch (IOException ignored) {}
        if ("cancel".equals(mode)) { recognizer.cancel(); report.putBoolean("cancelled",true); end(-1); }
    }
    public void onBeginningOfSpeech(){}
    public void onEndOfSpeech(){report.putBoolean("end",true);}
    public void onError(int error){report.putInt("error",error);end(0);}
    public void onRmsChanged(float f){}
    public void onBufferReceived(byte[] buf){}
    public void onEvent(int event,Bundle b){}
    public void onPartialResults(Bundle b){ report.putBoolean("preview",true); }
    public void onResults(Bundle b){
        String text=b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION).get(0);
        report.putString("text",text);
        report.putBoolean("endpoint",b.getBoolean("local_endpoint_finished"));
        end(text.isEmpty()==mode.equals("silent")?-1:0);
    }
    private void end(int code){
        if(done)return;
        done=true;
        if(recognizer!=null)recognizer.destroy();
        finish(code,report);
    }
}
