package local.gboard.enhanced;

import android.content.Context;
import android.util.AtomicFile;
import android.view.inputmethod.EditorInfo;
import java.io.*;
import java.lang.reflect.Field;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;

public final class AdapterLearningTest {
  static void check(boolean ok,String what){if(!ok)throw new AssertionError(what);}
  static Object field(Object object,String name)throws Exception {
    Field f=(object==null?EnhancedHook.class:object.getClass()).getDeclaredField(name);
    f.setAccessible(true);return f.get(object);
  }
  static class HmmPinyinQwertyDecodeProcessor {
    Context u;boolean n,fail;Object A=this;int commits;
    HmmPinyinQwertyDecodeProcessor(Context c){u=c;}
    void at(boolean value){} void aJ(boolean value){} void au(String raw){} void a(Object event){}
    void aK(String word,int offset){if(fail)throw new IllegalStateException("injected finish failure");commits++;}
  }
  static class Event {
    int B,c=29;EditorInfo b=new EditorInfo();String e="x";Object i=this,j;boolean k=true;
    Event(int type){B=type;}
    Object g(){return this;}
  }
  static HmmPinyinQwertyDecodeProcessor start(Context c,int mode)throws Exception {
    HmmPinyinQwertyDecodeProcessor p=new HmmPinyinQwertyDecodeProcessor(c);
    Event start=new Event(2);
    if(mode==1)start.b.imeOptions=EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING;
    if(mode==2)start.b.inputType=0x81;
    EnhancedHook.dispatch(p,start);return p;
  }
  static void choose(HmmPinyinQwertyDecodeProcessor p,int expected)throws Exception {
    check(EnhancedHook.dispatch(p,new Event(4)),"key not handled");
    List<?> shown=(List<?>)field(field(null,"active"),"candidates");
    check(shown.size()==expected,"unexpected personal candidate visibility");
    Event choose=new Event(10);choose.j=shown.get(0);
    check(EnhancedHook.dispatch(p,choose)&&p.commits==1,"selection failed");
  }
  static void sessions(Context c)throws Exception {
    Map<?,?> sessions=(Map<?,?>)field(null,"sessions");
    for(int i=0;i<128;i++){
      HmmPinyinQwertyDecodeProcessor p=start(c,0);
      EnhancedHook.dispatch(p,new Event(25+i%2));
      for(int late:new int[]{4,8,10,20,31})check(!EnhancedHook.dispatch(p,new Event(late)),"late event handled");
    }
    check(sessions.isEmpty()&&field(null,"active")==null,"closed sessions retained: "+sessions.size());
    check(RimeBridge.created==0&&RimeBridge.destroyed==0,"close allocated a handle");
    RimeBridge.ready=false;
    HmmPinyinQwertyDecodeProcessor p=start(c,0);
    EnhancedHook.dispatch(p,new Event(25));
    check(sessions.isEmpty()&&!EnhancedHook.chineseActive(),"close before ready");
    RimeBridge.ready=true;
    for(int type:new int[]{25,26}){
      EnhancedHook.dispatch(p,new Event(2));p.fail=type==25;
      check(EnhancedHook.dispatch(p,new Event(4)),"processor reuse");
      EnhancedHook.dispatch(p,new Event(type));EnhancedHook.dispatch(p,new Event(type));
      check(sessions.isEmpty()&&!EnhancedHook.chineseActive(),"cleanup after finish");
      check(RimeBridge.created==RimeBridge.destroyed,"leaked or duplicated handle");
    }
    check(RimeBridge.created==2&&p.commits==1,"duplicate close or finish");
    LearningStore.reload(c);
  }
  static void privacy(Context c)throws Exception {
    for(int mode:new int[]{1,2,0}){
      HmmPinyinQwertyDecodeProcessor p=start(c,mode);
      choose(p,mode==0?2:1);EnhancedHook.dispatch(p,new Event(26));
      LearningStore.reload(c);
      check(AtomicFile.writes==(mode==0?1:0)&&LocalWords.calls==(mode==0?1:0),"private lookup/write");
    }
  }
  static void expectFailure(Context c)throws Exception {
    try{LearningStore.preload(c);throw new AssertionError("bad input accepted");}
    catch(IOException expected){}
    int before=AtomicFile.reads;
    for(int i=0;i<20;i++){SelectionLearning.preferred(c,"x");SelectionLearning.match(c,"x");}
    check(AtomicFile.reads==before,"whole-table retries on 20 keys: "+(AtomicFile.reads-before));
  }
  static void shared(Context c)throws Exception {
    Path file=c.root.toPath().resolve("shared-learning.tsv");
    Files.writeString(file,"词\tx\t5\t100\n坏\tx\t");
    Path local=c.root.toPath().resolve("selection-learning/x.tsv");
    Files.createDirectories(local.getParent());Files.writeString(local,"字\tx\t3\t120\n");
    expectFailure(c);
    check(SelectionLearning.match(c,"x").get(0).count==3,"local choices lost");
    try{LearningStore.mergeShared(c,List.of(new LearningFile.Entry("新","x",3,18)));throw new AssertionError("overwrote damaged shared file");}
    catch(IOException expected){}
    check(Files.readString(file).endsWith("坏\tx\t"),"damaged file changed");
    Files.writeString(file,"词\tx\t5\t100\n");
    LearningStore.preload(c);
    check(SelectionLearning.match(c,"x").size()==2,"repaired shared file not reloaded");
    check(LearningStore.snapshotOwn(c).size()==1,"shared counts exported");
  }
  static void local(Context c)throws Exception {
    Files.writeString(c.root.toPath().resolve("shared-learning.tsv"),"词\tx\t5\t100\n");
    Path file=c.root.toPath().resolve("selection-learning/x.tsv");
    Files.createDirectories(file.getParent());Files.writeString(file,"字\tx\t");
    LearningStore.preload(c);
    for(int i=0;i<20;i++)check(SelectionLearning.match(c,"x").get(0).count==5,"shared source lost");
    check(AtomicFile.localReads==1,"damaged local file reopened on every key");
    SelectionLearning.record(c,"x","字");LearningStore.flush(c);
    check(AtomicFile.writes==0&&Files.readString(file).equals("字\tx\t"),"overwrote bad local file");
    Files.writeString(file,"字\tx\t7\t110\n");
    // Advance the retry deadline without making the test sleep for a minute.
    Field stores=LearningStore.class.getDeclaredField("states");stores.setAccessible(true);
    Object state=((Map<?,?>)stores.get(null)).get(c.root.getCanonicalPath());
    Field retry=state.getClass().getDeclaredField("retryAfter");retry.setAccessible(true);
    retry.setLong(state,System.nanoTime()-1);
    long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(3);
    while(SelectionLearning.match(c,"x").size()<2){
      check(System.nanoTime()<deadline,"background retry did not recover");Thread.sleep(5);
    }
    check(AtomicFile.localReads==2,"duplicate retry");
    LearningStore.record(c,"x","字");
    check(LearningStore.exportOwn(c).get(0).count==8,"recovery lost count");
  }
  static void history(Context c)throws Exception {
    Path user=c.root.toPath().resolve("local-rime/user");
    Path file=user.resolve("sync/fixture/rime_ice.userdb.txt");
    Files.createDirectories(file.getParent());Files.writeString(user.resolve("installation.yaml"),"installation_id: fixture\n");
    Files.writeString(c.root.toPath().resolve("shared-learning.tsv"),"词\tx\t3\t100\n");
    try(BufferedWriter out=Files.newBufferedWriter(file)){
      out.write("x \t字\tc=7\n");
      for(int i=0;i<49999;i++)out.write("h"+(char)(97+i%26)+(char)(97+i/26%26)+(char)(97+i/676%26)+(char)(97+i/17576)+" \t词\tc=2\n");
    }
    long size=Files.size(file);
    LearningStore.preload(c);LearningStore.reload(c);
    Files.writeString(file,"bad \t多\tc=1\n",StandardOpenOption.APPEND);
    expectFailure(c);
    check(SelectionLearning.match(c,"x").get(0).count==3,"valid shared source discarded");
    SelectionLearning.record(c,"x","字");
    LearningStore.flush(c);
    check(SelectionLearning.match(c,"x").size()==1,"recorded without a valid baseline");
    check(!Files.exists(c.root.toPath().resolve("selection-learning/x.tsv")),"unsafe reset of baseline");
    try(RandomAccessFile repair=new RandomAccessFile(file.toFile(),"rw")){repair.setLength(size);}
    LearningStore.preload(c);
    LearningStore.record(c,"x","字");LearningStore.reload(c);
    check(SelectionLearning.match(c,"x").get(0).count==8,"history was reset on recovery");
  }
  static void writer(Context c)throws Exception {
    LearningStore.preload(c);LearningStore.match(c,"ni");
    HmmPinyinQwertyDecodeProcessor p=start(c,0);
    CountDownLatch entered=new CountDownLatch(1),release=new CountDownLatch(1);
    boolean[] locks=new boolean[2];
    AtomicFile.onWrite=()->{
      locks[0]=Thread.holdsLock(EnhancedHook.class);locks[1]=Thread.holdsLock(LearningStore.class);
      entered.countDown();
      try{check(release.await(6,TimeUnit.SECONDS),"write timeout");}catch(InterruptedException e){throw new AssertionError(e);}
    };
    ExecutorService pool=Executors.newFixedThreadPool(3);
    try{
      Future<?> select=pool.submit(()->{choose(p,2);return null;});
      check(entered.await(4,TimeUnit.SECONDS),"no local write");
      check(!locks[0]&&!locks[1],"write holds adapter/store monitors: "+Arrays.toString(locks));
      select.get(2,TimeUnit.SECONDS);
      pool.submit(EnhancedHook::raw).get(2,TimeUnit.SECONDS);
      pool.submit(()->LearningStore.match(c,"ni")).get(2,TimeUnit.SECONDS);
      for(int i=0;i<100;i++)LearningStore.record(c,"x","字");
      check("字".equals(SelectionLearning.preferred(c,"x")),"delayed preference");
      check(LearningStore.snapshotOwn(c).get(0).count==101,"export missed pending choices");
    }finally{release.countDown();pool.shutdownNow();}
    LearningStore.reload(c);
    check(AtomicFile.writes==2&&LearningStore.match(c,"x").get(0).count==101,"stale local write or unbounded queue");
    AtomicFile.onWrite=null;AtomicFile.failures=1;
    LearningStore.record(c,"x","字");LearningStore.reload(c);
    check(LearningStore.match(c,"x").get(0).count==102,"failed write not retried");
    AtomicFile.dropped=1;
    LearningStore.record(c,"x","字");LearningStore.reload(c);
    check(LearningStore.match(c,"x").get(0).count==103,"silent commit failure ignored");
    AtomicFile.failures=100;
    LearningStore.record(c,"x","字");
    try{LearningStore.exportOwn(c);throw new AssertionError("exported uncommitted count");}
    catch(IOException expected){}
    try{LearningStore.reload(c);throw new AssertionError("discarded pending version");}
    catch(IOException expected){}
    check(LearningStore.match(c,"x").get(0).count==104,"lost pending version");
    AtomicFile.failures=0;LearningStore.reload(c);
    check(LearningStore.match(c,"x").get(0).count==104,"deferred write not durable");
  }
  public static void main(String[] args)throws Exception {
    Context c=new Context(Files.createDirectories(Path.of(args[1])).toFile());
    switch(args[0]){
      case "sessions":sessions(c);break;
      case "privacy":privacy(c);break;
      case "shared":shared(c);break;
      case "local":local(c);break;
      case "history":history(c);break;
      case "writer":writer(c);break;
      default:throw new AssertionError(args[0]);
    }
  }
}

// Minimal host callbacks. The adapter itself and its selection path are unmodified.
class RimeBridge {
  static boolean ready=true,selected;static int created,destroyed;
  static final int CANDIDATE_BATCH=100;
  static void prepare(Context c){} static long create(boolean privacy){return ++created;}
  static void destroy(long id){if(id==0)throw new AssertionError();destroyed++;}
  static void key(long id,int code){selected=false;}
  static boolean select(long id,int index){return selected=true;}
  static String[] state(long id){return selected?new String[]{"","0","字",""}:new String[]{"x","1","","x","字"};}
  static void clear(long id){} static void forget(long id,int index){} static void caret(long id,int p){}
  static String[] candidatePage(long id,int off,int n){return new String[0];}
}
class LocalWords {
  static int calls;
  static List<WordIndex.Entry> match(String raw){calls++;return List.of(new WordIndex.Entry("x","私词",1));}
}
class SplitPhraseLearning {
  void reset(){} void committed(Context c,String code,String text,long time){}
  static List<String> match(Context c,String raw){return List.of();}
}
class KeyboardGestures {static void reset(){} static void undo(){} static void clearInk(){}}
class HandwritingBridge {static void prepare(Context c){}}
class LocalSettings {
  static final int CANDIDATE_REPLACE=0,CANDIDATE_EXPAND=2;
  static int candidateControls(Context c){return 0;} static boolean ticks(Context c){return false;}
}
class ComposingLens {static void refresh(){} static void hide(){} static void show(android.widget.TextView text){}}
