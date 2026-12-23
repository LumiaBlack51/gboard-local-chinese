package local.gboard.voice;

import android.content.Context;
import android.os.SystemClock;
import android.util.Log;
import java.io.*;
import java.util.Arrays;
import java.util.concurrent.*;
import java.util.function.BooleanSupplier;

/** All NPU state is confined to one executor. Audio never goes to disk. */
final class QwenPass implements VoicePass {
    private static final String TAG = "OfflineSpeech";
    private static final ScheduledThreadPoolExecutor worker = new ScheduledThreadPoolExecutor(1, r ->
            new Thread(r,"Qwen-Hexagon"));
    private static Qwen model;
    private static ScheduledFuture<?> release;
    static {
        worker.setRemoveOnCancelPolicy(true);
        worker.setKeepAliveTime(45,TimeUnit.SECONDS);
        worker.allowCoreThreadTimeOut(true);
    }
    private final Context app;
    private final EndpointGuard endpoint = new EndpointGuard();
    private final Windows windows = new Windows();
    private final BooleanSupplier cancelled;
    private volatile boolean closed, failed;
    private boolean started;
    private String text = "";
    private int gap;

    QwenPass(Context app, BooleanSupplier cancelled) {
        this.app = app;
        this.cancelled = cancelled;
    }

    private boolean stopped() { return closed || failed || cancelled.getAsBoolean(); }

    private File prepare() throws Exception {
        File root = new File(app.getNoBackupFilesDir(),"qwen-sm8750");
        String version = Long.toString(app.getPackageManager().getPackageInfo(app.getPackageName(),0).lastUpdateTime);
        File dir = new File(root,version);
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Cannot create model directory");
        // Only this worker reads the extracted graphs. Retire older builds on first use.
        File[] old = root.listFiles();
        if (old != null) for (File previous : old) {
            if (previous.equals(dir) || !previous.getName().matches("[0-9]+")) continue;
            File[] files = previous.listFiles();
            if (files != null) for (File file : files) file.delete();
            previous.delete();
        }
        byte[] buffer = new byte[256*1024];
        for (String name : app.getAssets().list("qwen")) {
            if (stopped()) throw new InterruptedException();
            File file = new File(dir,name);
            if (file.isFile()) continue;
            File tmp = new File(dir,name+".tmp");
            try (InputStream in = app.getAssets().open("qwen/"+name);
                 OutputStream out = new FileOutputStream(tmp)) {
                for (int n; (n = in.read(buffer)) != -1;) {
                    if (stopped()) throw new InterruptedException();
                    out.write(buffer,0,n);
                }
            }
            if (!tmp.renameTo(file)) throw new IOException("Cannot stage model");
        }
        return dir;
    }

    private void work(short[] pcm) {
        if (stopped() || (pcm != null && model == null && Windows.silent(pcm,pcm.length))) return;
        if (release != null) release.cancel(false);
        try {
            long start = SystemClock.elapsedRealtime();
            if (model == null) {
                model = new Qwen(app,prepare());
                Log.i(TAG,"qwen_htp_ready_ms="+(SystemClock.elapsedRealtime()-start));
            }
            if (pcm == null || stopped()) return;
            if (Windows.silent(pcm,pcm.length)) { gap += pcm.length/16; return; }
            start = SystemClock.elapsedRealtime();
            String value = model.recognize(pcm.length < 320 ? Arrays.copyOf(pcm,320) : pcm,this::stopped);
            if (stopped()) return;
            Log.i(TAG,"qwen_htp_inference_ms="+(SystemClock.elapsedRealtime()-start));
            if (value.isEmpty()) { gap += pcm.length/16; return; }
            int[] pause = Windows.pauses(pcm);
            text = Windows.join(text,value,gap+pause[0]);
            gap = pause[1];
        } catch (InterruptedException cancelledRun) {
            closed = true;
        } catch (Exception | LinkageError e) {
            failed = true;
            Log.w(TAG,"Qwen unavailable, using Zipformer: "+e.getClass().getSimpleName());
            if (model != null) { model.close(); model = null; }
        } finally {
            release = worker.schedule(() -> {
                if (model != null) { model.close(); model = null; }
            },30,TimeUnit.SECONDS);
        }
    }

    private void enqueue(short[] pcm) { worker.execute(() -> work(pcm)); }

    public void accept(short[] pcm, int length) {
        if (stopped()) return;
        endpoint.observe(pcm,length);
        if (!started && !Windows.silent(pcm,length)) {
            started = true;
            enqueue(null);
        }
        windows.add(pcm,length,this::enqueue);
    }

    public String finish() throws InterruptedException {
        if (!started || stopped()) return "";
        windows.finish(this::enqueue);
        Future<String> result = worker.submit(() -> stopped() ? "" : text);
        long deadline = SystemClock.elapsedRealtime()+15000;
        try {
            while (!stopped() && SystemClock.elapsedRealtime()<deadline) {
                try { return result.get(100,TimeUnit.MILLISECONDS); }
                catch (TimeoutException waiting) { /* observe cancellation while the NPU is busy */ }
            }
        } catch (ExecutionException error) {
            Log.w(TAG,"Qwen worker stopped");
        }
        closed = true;
        return "";
    }

    public boolean canFinish() { return stopped() || endpoint.quiet(); }

    public void cancel() { closed = true; }
}
