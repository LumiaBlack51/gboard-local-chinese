package local.gboard.enhanced;

import android.content.Context;
import android.util.AtomicFile;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;

/** Small per-input aggregates; downloaded totals never become local counters. */
public final class LearningStore {
  private static final Map<String,State> states=new HashMap<>();
  // Serialize shared-file commits without making candidate reads wait for fsync.
  private static final Object sharedUpdates=new Object();
  private static final long RETRY_NANOS=TimeUnit.MINUTES.toNanos(1);
  private static final int MAX_PENDING_CODES=512;
  // One drain task per store, never one task per selection. Retire the thread when idle.
  private static final ThreadPoolExecutor writer=new ThreadPoolExecutor(0,1,10,TimeUnit.SECONDS,
      new LinkedBlockingQueue<>(),job->{Thread t=new Thread(job,"LocalChinese-Learning");t.setDaemon(true);return t;});
  private static final class State {
    final File base,directory;final AtomicFile sharedFile;
    final Map<String,List<LearningFile.Entry>> local=new HashMap<>();
    final Set<String> unreadable=new HashSet<>();
    final Map<String,String> legacy=new HashMap<>();
    Map<String,List<LearningFile.Entry>> shared=new HashMap<>();
    Map<String,LearningFile.Entry> history=Collections.emptyMap();
    IOException sharedError,historyError;
    long retryAfter;
    boolean recovering,writing;
    final Set<String> pending=new LinkedHashSet<>();
    State(File root){base=root;directory=new File(root,"selection-learning");sharedFile=new AtomicFile(new File(root,"shared-learning.tsv"));}
  }
  private static Map<String,List<LearningFile.Entry>> group(List<LearningFile.Entry> rows){
    Map<String,List<LearningFile.Entry>> result=new HashMap<>();
    for(LearningFile.Entry e:rows){List<LearningFile.Entry> g=result.get(e.code);if(g==null){g=new ArrayList<>();result.put(e.code,g);}g.add(e);}
    return result;
  }
  private static List<LearningFile.Entry> read(AtomicFile file)throws IOException {
    try(InputStream in=file.openRead()){return LearningFile.read(in,false);}catch(FileNotFoundException error){
      if(file.getBaseFile().exists())throw error;
      return Collections.emptyList();
    }
  }
  // Publish the two sources independently. Only the initial load runs under the
  // cache monitor. Subsequent refreshes run under sharedUpdates, off the input path.
  private static void loadShared(State s){
    try{
      Map<String,List<LearningFile.Entry>> rows=group(read(s.sharedFile));
      synchronized(LearningStore.class){s.shared=rows;s.sharedError=null;}
    }catch(IOException error){synchronized(LearningStore.class){s.sharedError=error;}}
  }
  private static void loadHistory(State s){
    try{
      Map<String,LearningFile.Entry> rows=readHistory(s);
      for(LearningFile.Entry before:s.history.values()){
        LearningFile.Entry next=rows.get(before.key());
        if(next==null||next.count<before.count)rows.put(before.key(),before);
      }
      synchronized(LearningStore.class){s.history=rows;s.historyError=null;}
    }catch(IOException error){synchronized(LearningStore.class){s.historyError=error;}}
  }
  private static State state(Context context)throws IOException {
    File base=context.getNoBackupFilesDir();String key=base.getCanonicalPath();State s=states.get(key);
    if(s==null){
      s=new State(base);loadShared(s);loadHistory(s);
      for(Map.Entry<String,?> e:context.getSharedPreferences("shared-word-choices",0).getAll().entrySet())
        if(e.getKey().matches("[a-z]{1,128}")&&e.getValue() instanceof String&&LearningFile.validWord((String)e.getValue()))s.legacy.put(e.getKey(),(String)e.getValue());
      s.retryAfter=System.nanoTime()+RETRY_NANOS;
      states.put(key,s);
    }
    return s;
  }
  private static void recover(State s,boolean refreshHistory){
    if(s.sharedError!=null)loadShared(s);
    if(refreshHistory||s.historyError!=null)loadHistory(s);
    List<String> retry;
    synchronized(LearningStore.class){retry=new ArrayList<>(s.unreadable);}
    for(String code:retry){
      try{
        List<LearningFile.Entry> rows=readLocal(s,code);
        synchronized(LearningStore.class){s.local.put(code,rows);s.unreadable.remove(code);}
      }catch(IOException stillUnreadable){/* Keep the original file and retry later. */}
    }
    synchronized(LearningStore.class){s.retryAfter=System.nanoTime()+RETRY_NANOS;}
  }
  // No file probes or periodic wakeups. A later lookup can request at most
  // one background retry per minute if the regular preload/export did not heal it.
  private static void retryIfDue(State s){
    if((s.sharedError==null&&s.historyError==null&&s.unreadable.isEmpty())||s.recovering||System.nanoTime()-s.retryAfter<0)return;
    s.recovering=true;
    new Thread(()->{
      try{
        synchronized(sharedUpdates){
          synchronized(LearningStore.class){if(!states.containsValue(s))return;}
          recover(s,false);
        }
      }finally{synchronized(LearningStore.class){s.recovering=false;}}
    },"LocalChinese-LearningRetry").start();
  }
  private static void historyFiles(Map<String,LearningFile.Entry> history,File folder,int depth)throws IOException {
    if(depth>2)return;File[] files=folder.listFiles();if(files==null)return;
    for(File file:files){if(file.isDirectory()){historyFiles(history,file,depth+1);continue;}
      if(!file.getName().equals("rime_ice.userdb.txt"))continue;
      if(file.length()>DictionaryFile.MAX_BYTES)throw new IOException("Rime snapshot too large");
      for(LearningFile.Entry e:LearningFile.rimeSnapshot(new FileInputStream(file))){LearningFile.Entry before=history.get(e.key());if(before==null||before.count<e.count)history.put(e.key(),e);}
    }
  }
  private static Map<String,LearningFile.Entry> readHistory(State s)throws IOException {
    Map<String,LearningFile.Entry> history=new HashMap<>();
    File user=new File(s.base,"local-rime/user"),installation=new File(user,"installation.yaml");
    if(!installation.isFile()||installation.length()>65536)return history;
    java.util.regex.Pattern id=java.util.regex.Pattern.compile("^installation_id:\\s*[\"']?([a-zA-Z0-9][a-zA-Z0-9_.-]{0,127})[\"']?\\s*$");
    try(BufferedReader reader=new BufferedReader(new InputStreamReader(new FileInputStream(installation),java.nio.charset.StandardCharsets.UTF_8))){String line;
      while((line=reader.readLine())!=null){java.util.regex.Matcher match=id.matcher(line);if(match.matches()){historyFiles(history,new File(user,"sync/"+match.group(1)),0);break;}}
    }return history;
  }
  private static List<LearningFile.Entry> readLocal(State s,String code)throws IOException {
    List<LearningFile.Entry> rows=read(new AtomicFile(new File(s.directory,code+".tsv")));
    for(LearningFile.Entry e:rows)if(!e.code.equals(code))throw new IOException("learning filename mismatch");
    String legacy=s.legacy.get(code);
    if(legacy!=null){
      for(LearningFile.Entry e:rows)if(e.word.equals(legacy))return rows;
      rows=LearningFile.merge(rows,Collections.singletonList(new LearningFile.Entry(legacy,code,1,0)));
    }
    return rows;
  }
  private static List<LearningFile.Entry> local(State s,String code)throws IOException {
    if(s.unreadable.contains(code))throw new IOException("local learning unavailable");
    List<LearningFile.Entry> rows=s.local.get(code);
    if(rows==null){
      try{rows=readLocal(s,code);}
      catch(IOException error){s.unreadable.add(code);s.retryAfter=System.nanoTime()+RETRY_NANOS;throw error;}
      s.local.put(code,rows);
    }
    return rows;
  }
  private static void write(AtomicFile target,List<LearningFile.Entry> rows,boolean verifyLocal)throws IOException {
    File parent=target.getBaseFile().getParentFile();if(!parent.isDirectory()&&!parent.mkdirs())throw new IOException("learning directory unavailable");
    byte[] bytes=LearningFile.encode(rows,false);
    FileOutputStream stream=target.startWrite();
    try{stream.write(bytes);stream.getFD().sync();target.finishWrite(stream);}
    catch(IOException|RuntimeException error){target.failWrite(stream);throw error;}
    // Android AtomicFile logs some commit failures instead of throwing.
    File file=target.getBaseFile();
    if(file.length()!=bytes.length||new File(file+".new").exists()||
        (verifyLocal&&!Arrays.equals(bytes,java.nio.file.Files.readAllBytes(file.toPath()))))
      throw new IOException("learning file not committed");
  }
  private static void scheduleWrite(State s){
    if(s.writing||s.pending.isEmpty())return;
    s.writing=true;
    writer.execute(()->drain(s));
  }
  private static void drain(State s){
    // Each immutable list is a version. A newer list for the same code stays
    // pending even if an earlier write finishes after the user selects again.
    Set<String> retried=new HashSet<>(),failed=new HashSet<>();
    while(true){
      String code=null;List<LearningFile.Entry> version;
      synchronized(LearningStore.class){
        for(String key:s.pending)if(!failed.contains(key)){code=key;break;}
        if(code==null){s.writing=false;LearningStore.class.notifyAll();return;}
        version=s.local.get(code);
      }
      try{
        write(new AtomicFile(new File(s.directory,code+".tsv")),version,true);
        synchronized(LearningStore.class){
          s.pending.remove(code);
          if(s.local.get(code)!=version)s.pending.add(code);
        }
      }catch(IOException|RuntimeException error){
        // Retry a transient failure once. A newer version gets its own attempt.
        synchronized(LearningStore.class){
          if(s.local.get(code)!=version)retried.remove(code);
          else if(!retried.add(code))failed.add(code);
          s.pending.remove(code);s.pending.add(code);
        }
        if(failed.contains(code))android.util.Log.e("LocalChinese","Local learning write deferred",error);
      }
    }
  }
  /** A persistence barrier for background callers only. Never wait in dispatch. */
  public static synchronized void flush(Context context)throws IOException {
    State s=states.get(context.getNoBackupFilesDir().getCanonicalPath());
    if(s==null)return;
    for(int attempt=0;attempt<2&&!s.pending.isEmpty();attempt++){
      scheduleWrite(s);
      while(s.writing)try{LearningStore.class.wait();}
      catch(InterruptedException e){Thread.currentThread().interrupt();throw new InterruptedIOException("learning flush interrupted");}
    }
    if(!s.pending.isEmpty())throw new IOException("local learning still pending");
  }
  public static synchronized void record(Context context,String raw,String word)throws IOException {
    String code=DictionaryFile.normalize(raw);if(!code.matches("[a-z]{1,128}")||!LearningFile.validWord(word))return;
    State s=state(context);retryIfDue(s);
    // Never start a new counter at one when the native baseline is unknown.
    if(s.historyError!=null)throw s.historyError;
    if(s.pending.size()>=MAX_PENDING_CODES&&!s.pending.contains(code)){
      scheduleWrite(s);throw new IOException("local learning backlog full");
    }
    List<LearningFile.Entry> rows=local(s,code);int count=0;long latest=0;
    for(LearningFile.Entry e:rows){latest=Math.max(latest,e.last);if(e.word.equals(word))count=e.count;}
    List<LearningFile.Entry> remote=s.shared.get(code);if(remote!=null)for(LearningFile.Entry e:remote)latest=Math.max(latest,e.last);
    LearningFile.Entry baseline=s.history.get(word+"\t"+code);if(baseline!=null)count=Math.max(count,baseline.count);
    long now=System.currentTimeMillis();LearningFile.Entry e=new LearningFile.Entry(word,code,Math.min(1000000,count+1),Math.max(now,Math.min(now+300000,latest+1)));
    List<LearningFile.Entry> changed=LearningFile.merge(rows,Collections.singletonList(e));
    s.local.put(code,changed);s.pending.add(code);scheduleWrite(s);
  }
  static final class View {
    final List<LearningFile.Entry> rows;final String preferred;
    View(List<LearningFile.Entry> rows,String preferred){this.rows=rows;this.preferred=preferred;}
    static final View EMPTY=new View(Collections.emptyList(),"");
  }
  static synchronized View lookup(Context context,String raw)throws IOException {
    String code=DictionaryFile.normalize(raw);if(!code.matches("[a-z]{1,128}"))return View.EMPTY;
    State s=state(context);retryIfDue(s);
    List<LearningFile.Entry> own,remote=s.shared.get(code);
    if(s.unreadable.contains(code))own=Collections.emptyList();
    else try{own=local(s,code);}catch(IOException unavailable){own=Collections.emptyList();}
    if(remote==null)remote=Collections.emptyList();
    long newestShared=0,newestOwn=0;String selected="";
    for(LearningFile.Entry e:remote)newestShared=Math.max(newestShared,e.last);
    for(LearningFile.Entry e:own)if(e.last>newestOwn){newestOwn=e.last;selected=e.word;}
    if(newestOwn==0&&newestShared==0)selected=s.legacy.getOrDefault(code,"");
    return new View(LearningFile.merge(remote,own),newestOwn>=newestShared?selected:"");
  }
  public static List<LearningFile.Entry> match(Context context,String raw)throws IOException {
    return lookup(context,raw).rows;
  }
  public static String preferred(Context context,String raw)throws IOException {
    return lookup(context,raw).preferred;
  }
  private static boolean covered(Map<String,List<LearningFile.Entry>> shared,List<LearningFile.Entry> rows){
    for(LearningFile.Entry row:rows){boolean found=false;List<LearningFile.Entry> existing=shared.get(row.code);
      if(existing!=null)for(LearningFile.Entry e:existing)if(e.word.equals(row.word)&&e.count>=row.count&&e.last>=row.last){found=true;break;}
      if(!found)return false;
    }return true;
  }
  public static void mergeShared(Context context,List<LearningFile.Entry> rows)throws IOException {
    synchronized(sharedUpdates){
      State s;Map<String,List<LearningFile.Entry>> shared;
      synchronized(LearningStore.class){s=state(context);}
      if(s.sharedError!=null)loadShared(s);
      if(s.sharedError!=null)throw s.sharedError;
      shared=s.shared;
      if(covered(shared,rows))return;
      List<LearningFile.Entry> before=new ArrayList<>();for(List<LearningFile.Entry> g:shared.values())before.addAll(g);
      List<LearningFile.Entry> changed=LearningFile.merge(before,rows);Map<String,List<LearningFile.Entry>> next=group(changed);
      write(s.sharedFile,changed,false);
      synchronized(LearningStore.class){s.shared=next;}
    }
  }
  public static List<LearningFile.Entry> snapshotOwn(Context context)throws IOException {
    State s;
    // Snapshot parsing and the final merge can take seconds on a cold device.
    // Keep them outside the monitor used by preferred()/match()/record().
    synchronized(sharedUpdates){
      synchronized(LearningStore.class){s=state(context);}
      recover(s,true);
      if(s.historyError!=null)throw s.historyError;
    }
    Set<String> codes=new HashSet<>(s.legacy.keySet());
    File[] files=s.directory.listFiles();if(files!=null)for(File f:files){if(!f.getName().matches("[a-z]{1,128}\\.tsv(?:\\.bak|\\.new)?"))continue;codes.add(f.getName().replaceFirst("\\.tsv(?:\\.bak|\\.new)?$",""));}
    for(String code:codes)synchronized(LearningStore.class){local(s,code);}
    List<LearningFile.Entry> result;
    synchronized(LearningStore.class){
      // Include records queued or still being written, even with no file yet.
      scheduleWrite(s);
      result=new ArrayList<>(s.history.values());for(List<LearningFile.Entry> rows:s.local.values())result.addAll(rows);
    }
    // s.shared is deliberately excluded, preventing count feedback on retries.
    // Flatten first: repeatedly sorting the growing full history for every
    // pinyin file made this quadratic in the number of local learning files.
    return LearningFile.merge(result,Collections.emptyList());
  }
  /** The provider's worker must not advertise a count that a restart could reuse. */
  public static List<LearningFile.Entry> exportOwn(Context context)throws IOException {
    List<LearningFile.Entry> snapshot=snapshotOwn(context);
    flush(context);
    return snapshot;
  }
  public static void reload(Context context)throws IOException {
    synchronized(sharedUpdates){
      synchronized(LearningStore.class){
        flush(context);
        states.remove(context.getNoBackupFilesDir().getCanonicalPath());
      }
    }
  }
  /** Reuse a healthy preload. An explicit retry only reopens failed sources. */
  public static void preload(Context context)throws IOException {
    synchronized(sharedUpdates){
      State s;boolean cached;
      synchronized(LearningStore.class){
        cached=states.containsKey(context.getNoBackupFilesDir().getCanonicalPath());
        s=state(context);
      }
      if(cached)recover(s,false);
      if(s.sharedError!=null)throw s.sharedError;
      if(s.historyError!=null)throw s.historyError;
    }
  }
}
