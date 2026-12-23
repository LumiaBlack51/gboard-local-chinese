package local.gboard.updater;

import android.app.job.*;
import android.content.*;
import android.net.Uri;
import android.os.*;
import java.io.*;
import java.net.*;
import java.security.*;
import java.security.cert.*;
import javax.net.ssl.*;
import local.gboard.enhanced.DictionaryFile;
import local.gboard.enhanced.LearningFile;
import org.json.*;

/** System scheduled hourly; optional charging restriction, no resident service. */
public final class PhraseSync extends JobService {
  public static final int JOB_ID=74135;
  private static final Uri PROVIDER=Uri.parse("content://com.localx.android.inputmethod.latin.dictionary_sync");
  static volatile boolean running;
  private volatile boolean stopped;
  private volatile HttpsURLConnection connection;
  private Thread worker;
  private volatile String stage="prepare";
  private volatile boolean timedOut;
  private final BroadcastReceiver unplugged=new BroadcastReceiver(){public void onReceive(Context c,Intent i){if(!allowBattery())cancel();}};
  static android.content.SharedPreferences prefs(Context c){return c.getSharedPreferences("phrase-sync",0);}
  public static void configure(Context c,String json)throws Exception {
    JSONObject v=new JSONObject(json);URL endpoint=new URL(v.getString("endpoint"));
    if(!endpoint.getProtocol().equals("https")||endpoint.getUserInfo()!=null||endpoint.getQuery()!=null||!endpoint.getPath().equals("/v1/sync"))throw new IOException("HTTPS /v1/sync endpoint required");
    if((!v.optBoolean("systemTrust",false)&&!v.optString("certificateSha256").matches("[a-f0-9]{64}"))||!v.getString("token").matches("[A-Za-z0-9_-]{32,128}"))throw new IOException("Invalid pairing data");
    prefs(c).edit().putString("config",v.toString()).putBoolean("enabled",true).commit();schedule(c);
  }
  static void schedule(Context c){JobScheduler jobs=c.getSystemService(JobScheduler.class);
    if(!prefs(c).getBoolean("enabled",false)||!prefs(c).contains("config")){jobs.cancel(JOB_ID);return;}
    JobInfo current=jobs.getPendingJob(JOB_ID);if(current!=null)return;
    int result=jobs.schedule(new JobInfo.Builder(JOB_ID,new ComponentName(c,PhraseSync.class)).setRequiresCharging(!prefs(c).getBoolean("allow_battery",true)).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPeriodic(3600000,300000).setPersisted(true).build());
    if(result!=JobScheduler.RESULT_SUCCESS)throw new IllegalStateException("System rejected phrase sync job");
  }
  private boolean allowBattery(){return prefs(this).getBoolean("allow_battery",true);}
  private boolean powered(){Intent b=registerReceiver(null,new IntentFilter(Intent.ACTION_BATTERY_CHANGED));return b!=null&&b.getIntExtra(BatteryManager.EXTRA_PLUGGED,0)!=0;}
  private void guard()throws IOException {if(stopped||Thread.currentThread().isInterrupted()||(!allowBattery()&&!powered()))throw new InterruptedIOException("unplugged or cancelled");}
  private void cancel(){stopped=true;HttpsURLConnection c=connection;if(c!=null)c.disconnect();if(worker!=null)worker.interrupt();}
  @Override public boolean onStartJob(JobParameters params){
    if((!allowBattery()&&!powered())||!prefs(this).getBoolean("enabled",false)){finishProcess();return false;}
    stopped=false;timedOut=false;running=true;stage="prepare";new Handler(getMainLooper()).postDelayed(()->{if(running){timedOut=true;cancel();saveResult("cancelled","deadline");jobFinished(params,false);running=false;stopSelf();finishProcess();}},60000);registerReceiver(unplugged,new IntentFilter(Intent.ACTION_POWER_DISCONNECTED),Context.RECEIVER_NOT_EXPORTED);
    worker=new Thread(()->{String outcome="failed",failure="";try{sync(params);guard();outcome="success";}catch(Exception error){outcome=stopped?"cancelled":"failed";failure=stopped?(timedOut?"deadline":"cancelled"):failureKind(error);}
      finally{if(connection!=null)connection.disconnect();saveResult(outcome,failure);
        new Handler(getMainLooper()).post(()->{try{unregisterReceiver(unplugged);}catch(IllegalArgumentException ignored){}if(!stopped)jobFinished(params,false);running=false;stopSelf();finishProcess();});}},"HourlyPhraseSync");worker.start();return true;
  }
  private static String failureKind(Throwable error){
    for(Throwable e=error;e!=null;e=e.getCause()){
      if(e instanceof SSLException)return "tls";
      if(e instanceof SocketTimeoutException)return "timeout";
      if(e instanceof UnknownHostException)return "dns";
      if(e instanceof ConnectException)return "connect";
      if(e instanceof SecurityException)return "permission";
    }return error instanceof IOException?"io":"unexpected";
  }
  private void saveResult(String outcome,String failure){
    long now=System.currentTimeMillis();android.content.SharedPreferences stored=prefs(this);android.content.SharedPreferences.Editor edit=stored.edit().putString("last_result",outcome).putLong("last_attempt",now).putString("last_stage",stage).putString("last_error",failure);
    if(!stored.contains("last_success")&&"success".equals(stored.getString("last_result","")))edit.putLong("last_success",stored.getLong("last_attempt",0));
    if("success".equals(outcome))edit.putLong("last_success",now);edit.commit();
  }
  private void sync(JobParameters params)throws Exception {
    stage="export";
    guard();Bundle status=getContentResolver().call(PROVIDER,"status",null,options());if(status==null||!status.getBoolean("ok"))throw new IOException("keyboard busy");
    byte[] upload;try(InputStream in=getContentResolver().openInputStream(Uri.withAppendedPath(PROVIDER,"export").buildUpon().appendQueryParameter("allow_battery",Boolean.toString(allowBattery())).appendQueryParameter("voice","1").build())){upload=read(in);}
    guard();stage="network";JSONObject config=new JSONObject(prefs(this).getString("config","{}"));
    final String pin=config.optString("certificateSha256","");
    TrustManager[] trust={new X509TrustManager(){public X509Certificate[] getAcceptedIssuers(){return new X509Certificate[0];}public void checkClientTrusted(X509Certificate[] c,String a)throws CertificateException{throw new CertificateException("client");}public void checkServerTrusted(X509Certificate[] chain,String auth)throws CertificateException{
      try{if(chain==null||chain.length!=1)throw new CertificateException("chain");chain[0].checkValidity();String actual=UpdateActivity.hex(MessageDigest.getInstance("SHA-256").digest(chain[0].getEncoded()));if(!MessageDigest.isEqual(actual.getBytes("UTF-8"),pin.getBytes("UTF-8")))throw new CertificateException("pin");}catch(CertificateException e){throw e;}catch(Exception e){throw new CertificateException(e);}}}};
    SSLContext tls=SSLContext.getInstance("TLS");tls.init(null,trust,new SecureRandom());
    URL endpoint=new URL(config.getString("endpoint"));
    connection=(HttpsURLConnection)(params==null||params.getNetwork()==null?endpoint.openConnection():params.getNetwork().openConnection(endpoint));
    connection.setSSLSocketFactory(config.optBoolean("systemTrust",false)?(SSLSocketFactory)SSLSocketFactory.getDefault():tls.getSocketFactory());connection.setInstanceFollowRedirects(false);connection.setConnectTimeout(15000);connection.setReadTimeout(15000);
    connection.setRequestMethod("POST");connection.setDoOutput(true);connection.setFixedLengthStreamingMode(upload.length);
    connection.setRequestProperty("Authorization","Bearer "+config.getString("token"));connection.setRequestProperty("X-Phrase-Protocol","1");connection.setRequestProperty("Content-Type","text/tab-separated-values; charset=utf-8");
    guard();try(OutputStream out=connection.getOutputStream()){for(int pos=0;pos<upload.length;pos+=8192){guard();out.write(upload,pos,Math.min(8192,upload.length-pos));}}
    guard();if(connection.getResponseCode()!=200)throw new IOException("exchange failed");byte[] download;try(InputStream in=connection.getInputStream()){download=read(in);}guard();
    stage="validate";java.util.List<DictionaryFile.Entry> words=DictionaryFile.readStored(new ByteArrayInputStream(download));
    boolean learningSupported="1".equals(connection.getHeaderField("X-Phrase-Learning"));
    java.util.List<LearningFile.Entry> learned=LearningFile.read(new ByteArrayInputStream(download),true);
    stage="merge_words";
    PhraseBatches.send(words,DictionaryFile::encode,bytes->mergeBatch("merge","words",bytes));
    stage="merge_learning";
    if(learningSupported)PhraseBatches.send(learned,rows->LearningFile.encode(rows,false),bytes->mergeBatch("merge_learning","learning",bytes));
    guard();
    int corrections=-1;
    if("1".equals(connection.getHeaderField("X-Voice-Edits"))&&hasVoice(upload)){
      guard();stage="merge_voice";
      try{corrections=mergeVoice(download);}catch(Exception unavailable){corrections=-2;}
    }
    guard();
    android.util.Log.i("PhraseSync","voice_peer_rows="+corrections);
    prefs(this).edit().putInt("voice_peer_rows",corrections).putBoolean("learning_synced",learningSupported).putInt("learned_words",learningSupported?learned.size():0).commit();
  }
  private static boolean hasVoice(byte[] data){
    for(int i=0;i+8<data.length;i++){
      if((i==0||data[i-1]=='\n')&&data[i]=='#'&&data[i+1]==' '&&data[i+2]=='v'&&data[i+3]=='o'
              &&data[i+4]=='i'&&data[i+5]=='c'&&data[i+6]=='e'&&data[i+7]=='\t')return true;
    }
    return false;
  }

  private int mergeVoice(byte[] download)throws IOException{
    // Only encrypted envelopes cross this boundary. A single read-only descriptor
    // allows the keyboard to authenticate all peers before replacing its snapshot.
    File tmp=File.createTempFile("voice-", ".tmp",getCacheDir());
    try {
      try(BufferedReader in=new BufferedReader(new InputStreamReader(new ByteArrayInputStream(download),"UTF-8"));
          FileOutputStream out=new FileOutputStream(tmp)){
        String line;
        while((line=in.readLine())!=null)if(line.startsWith("# voice\t"))out.write((line+"\n").getBytes("US-ASCII"));
      }
      guard();
      try(ParcelFileDescriptor fd=ParcelFileDescriptor.open(tmp,ParcelFileDescriptor.MODE_READ_ONLY)){
        Bundle b=options();b.putParcelable("voice",fd);
        Bundle result=getContentResolver().call(PROVIDER,"merge_voice",null,b);
        if(result==null||!result.getBoolean("ok"))throw new IOException("voice deferred");
        return result.getInt("corrections");
      }
    } finally {tmp.delete();}
  }

  private void mergeBatch(String method,String key,byte[] bytes)throws IOException {
    guard();
    Bundle batch=options();batch.putByteArray(key,bytes);
    Bundle result=getContentResolver().call(PROVIDER,method,null,batch);
    if(result==null||!result.getBoolean("ok"))throw new IOException(method+" deferred");
  }
  private Bundle options(){Bundle b=new Bundle();b.putBoolean("allow_battery",allowBattery());return b;}
  private byte[] read(InputStream in)throws IOException {if(in==null)throw new IOException("no phrase stream");ByteArrayOutputStream out=new ByteArrayOutputStream();byte[] buffer=new byte[8192];int n;while((n=in.read(buffer))!=-1){guard();if(out.size()+n>16*1024*1024)throw new IOException("too large");out.write(buffer,0,n);}return out.toByteArray();}
  @Override public boolean onStopJob(JobParameters p){running=false;cancel();saveResult("cancelled","cancelled");stopSelf();finishProcess();return false;}
  @Override public void onDestroy(){cancel();try{unregisterReceiver(unplugged);}catch(IllegalArgumentException ignored){}super.onDestroy();}
  private void finishProcess(){new Handler(getMainLooper()).postDelayed(()->android.os.Process.killProcess(android.os.Process.myPid()),500);}
}
