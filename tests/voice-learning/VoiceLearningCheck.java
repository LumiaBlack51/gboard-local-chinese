package local.gboard.enhanced;

import android.app.Instrumentation;
import android.content.Context;
import android.os.Bundle;
import android.os.SystemClock;
import android.inputmethodservice.InputMethodService;
import android.net.*;
import android.view.View;
import android.view.inputmethod.*;
import java.io.*;
import java.nio.file.Files;
import java.util.*;

/** Temporary same-signature pairing and synthetic checks. No microphone or actual editor. */
public final class VoiceLearningCheck extends Instrumentation {
    private static final String RAW="测试用词 Qvexona 放在这里。", FIXED=RAW.replace("Qvexona","Qvexoni");
    private String mode;
    private final Bundle status=new Bundle();
    private VoiceEdits store;

    public void onCreate(Bundle args){mode=args.getString("mode","status");start();}
    private void check(boolean ok,String message){if(!ok)throw new AssertionError(message);}

    private void pair()throws Exception{
        String name="voice-pair-"+UUID.randomUUID();
        try(LocalServerSocket server=new LocalServerSocket(name)){
            Bundle ready=new Bundle();ready.putString("socket",name);sendStatus(1,ready);
            try(LocalSocket socket=server.accept()){
                check(socket.getPeerCredentials().getUid()==2000,"expected USB debugging shell");
                socket.setSoTimeout(5000);
                byte[] key=new byte[32];
                new DataInputStream(socket.getInputStream()).readFully(key);
                File file=new File(store.dir,"sync.key");
                if(file.isFile())check(Arrays.equals(Files.readAllBytes(file.toPath()),key),"already paired differently");
                else VoiceEdits.atomic(file,key);
                Arrays.fill(key,(byte)0);
            }
        }
        check(store.paired(),"pairing");
    }

    private static final class Editor extends InputMethodService {
        final EditorInfo info=new EditorInfo();
        String text=RAW;
        final BaseInputConnection input;
        Editor(Context ctx){
            attachBaseContext(ctx);info.inputType=1;info.packageName="local.gboard.voicelearningcheck";
            input=new BaseInputConnection(new View(ctx),true){
                public SurroundingText getSurroundingText(int l,int r,int flags){
                    return new SurroundingText(text,text.length(),text.length(),0);
                }
            };
        }
        public InputConnection getCurrentInputConnection(){return input;}
        public EditorInfo getCurrentInputEditorInfo(){return info;}
    }

    private void edit(boolean privacy){
        runOnMainSync(()->{
            Editor ime=new Editor(getTargetContext());
            if(privacy)ime.info.imeOptions=EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING;
            VoiceLearning.committed(ime,ime.input,RAW,RAW,null);
            ime.text=FIXED;
            VoiceLearning.selection(ime,0,0,FIXED.length(),FIXED.length(),-1,-1);
        });
        SystemClock.sleep(1900);
        runOnMainSync(VoiceLearning::clear);
    }
    private void removeTest() throws Exception {
        File file=new File(store.dir,"own.tsv");
        if(!file.exists())return;
        StringBuilder out=new StringBuilder();
        for(String line:Files.readAllLines(file.toPath())){
            if(!line.contains("\tQvexoni\t")&&!line.contains("\tQvexona\t"))out.append(line).append('\n');
        }
        VoiceEdits.atomic(file,out.toString().getBytes("UTF-8"));
    }

    public void onStart(){
        try{
            store=VoiceLearning.store(getTargetContext());
            if(mode.equals("pair"))pair();
            if(mode.equals("edit")){
                check(store.review(RAW)==null,"test already present");
                edit(true);
                check(store.review(RAW)==null,"private editor learned");
                edit(false);
                VoiceEdits.Choice c=store.review(RAW);
                check(c!=null&&!c.automatic&&FIXED.equals(c.text),"expected first suggestion");
                status.putBoolean("privacy",true);
            }
            if(mode.equals("remove"))removeTest();
            VoiceEdits.Choice c=store.review(RAW);
            status.putBoolean("paired",store.paired());
            status.putString("synthetic",c==null?"none":c.automatic?"automatic":"suggestion");
            check(store.review("另一种场合 Qvexona 不同。")==null,"irrelevant context");
            finish(-1,status);
        }catch(Throwable error){
            status.putString("error",android.util.Log.getStackTraceString(error));
            finish(0,status);
        }
    }
}
