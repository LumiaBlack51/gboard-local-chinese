package local.gboard.enhanced;

import android.content.Context;
import android.inputmethodservice.InputMethodService;
import android.os.*;
import android.text.Spannable;
import android.view.inputmethod.*;
import java.io.File;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;
import java.util.function.Consumer;

/** A short-lived watch for one confirmed dictation. No polling or general typing history. */
public final class VoiceLearning {
    static final Handler main=new Handler(Looper.getMainLooper());
    private static final ExecutorService io=Executors.newSingleThreadExecutor(r->new Thread(r,"VoiceEdits"));
    private static Watch current;
    private static final int MARGIN=16;
    private static final Runnable expire=VoiceLearning::clear;

    static VoiceEdits store(Context app){return new VoiceEdits(new File(app.getNoBackupFilesDir(),"voice-edits"));}
    static boolean enabled(Context c){return LocalSettings.prefs(c).getBoolean("voice_learning",true);}
    static void clear(){
        if(current!=null)main.removeCallbacks(current);
        main.removeCallbacks(expire);
        current=null;
    }

    static void review(InputMethodService service,String text,Consumer<VoiceEdits.Choice> callback){
        if(!enabled(service)){callback.accept(null);return;}
        Context app=service.getApplicationContext();
        io.execute(()->{
            VoiceEdits.Choice value=null;
            try{value=store(app).review(text);}catch(Exception ignored){}
            final VoiceEdits.Choice choice=value;
            main.post(()->callback.accept(enabled(app)?choice:null));
        });
    }

    private static void learn(Context app,String before,String after){
        io.execute(()->{
            if(!enabled(app))return;
            try{store(app).learn(before,after);}
            catch(Exception failure){android.util.Log.w("VoiceLearning","Could not save correction");}
        });
    }

    static void committed(InputMethodService ime,InputConnection c,String original,String text,VoiceEdits.Choice choice){
        clear();
        if(!enabled(ime)||!VoiceEdits.allowed(text)||!VoiceHook.allowsVoice(ime.getCurrentInputEditorInfo())){
            VoiceUndo.offer(ime,c,original,text);
            return;
        }
        Watch w=new Watch(ime,c,text);
        if(w.confirm()){
            current=w;
            main.postDelayed(expire,60000);
        }
        if(choice!=null){
            boolean auto=choice.automatic;
            String target=auto?original:choice.text;
            String title=auto?"恢复识别原文":"改为「"+choice.to+"」";
            VoiceUndo.offer(ime,c,target,text,title,()->{
                clear();
                learn(ime.getApplicationContext(),text,target);
            });
        }else VoiceUndo.offer(ime,c,original,text);
    }

    // Called by the IME's onUpdateSelection. Do not query the editor on every key.
    public static void selection(Object owner,int oldStart,int oldEnd,int start,int end,int composingStart,int composingEnd){
        Watch w=current;
        if(w==null||w.ime!=owner)return;
        main.removeCallbacks(w);
        if(!w.safe()||start<w.start||end>w.start+w.text.length()+32){clear();return;}
        if(start==end&&composingStart<0&&composingEnd<0)main.postDelayed(w,1200);
    }

    private static final class Watch implements Runnable {
        final InputMethodService ime;
        final InputConnection c;
        final String text;
        final EditorInfo editor;
        int start;
        String left,right;

        Watch(InputMethodService ime,InputConnection c,String text){
            this.ime=ime;this.c=c;this.text=text;editor=ime.getCurrentInputEditorInfo();
        }

        boolean safe(){
            return enabled(ime)&&ime.getCurrentInputConnection()==c&&ime.getCurrentInputEditorInfo()==editor
                    &&VoiceHook.allowsVoice(editor);
        }

        boolean confirm(){
            if(!safe())return false;
            SurroundingText s=c.getSurroundingText(text.length()+MARGIN,MARGIN,0);
            if(s==null||s.getOffset()<0||s.getSelectionStart()!=s.getSelectionEnd())return false;
            int pos=s.getSelectionStart(),a=pos-text.length();
            String value=s.getText().toString();
            if(a<0||!value.startsWith(text,a))return false;
            start=s.getOffset()+a;
            left=value.substring(Math.max(0,a-MARGIN),a);
            right=value.substring(pos,Math.min(pos+MARGIN,value.length()));
            return true;
        }

        public void run(){
            if(current!=this)return;
            if(!safe()){clear();return;}
            if(EnhancedHook.composing())return;
            try {
                int limit=text.length()+32+MARGIN;
                SurroundingText s=c.getSurroundingText(limit,limit,InputConnection.GET_TEXT_WITH_STYLES);
                if(s==null||s.getOffset()<0){clear();return;}
                if(s.getSelectionStart()!=s.getSelectionEnd())return;
                CharSequence chars=s.getText();
                if(chars instanceof Spannable && BaseInputConnection.getComposingSpanStart((Spannable)chars)>=0)return;
                String value=chars.toString();
                int a=start-s.getOffset(),cursor=s.getSelectionEnd();
                if(a<left.length()||!value.startsWith(left,a-left.length())||cursor<a){clear();return;}
                int end=right.isEmpty()?value.length():value.indexOf(right,cursor);
                if(end<cursor||end-a>text.length()+28||
                        (!right.isEmpty()&&value.indexOf(right,end+1)>=0)){clear();return;}
                String after=value.substring(a,end);
                if(text.equals(after))return;
                if(after.isEmpty()||after.startsWith(text)||after.endsWith(text)){clear();return;}
                // Let the user finish a backspace-then-retype correction.
                if(after.length()<text.length() && text.startsWith(after.substring(0,cursor-a))
                        && text.endsWith(after.substring(cursor-a)))return;
                clear();
                learn(ime.getApplicationContext(),text,after);
            }catch(RuntimeException unavailable){clear();}
        }
    }
}
