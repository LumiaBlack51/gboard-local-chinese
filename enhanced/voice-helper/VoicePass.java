package local.gboard.voice;

import android.content.Context;
import java.util.function.BooleanSupplier;

/** Optional second pass, absent from the portable Zipformer-only build. */
interface VoicePass {
    void accept(short[] pcm, int length);
    String finish() throws InterruptedException;
    boolean canFinish();
    void cancel();

    static VoicePass open(Context context, BooleanSupplier cancelled) {
        try {
            return Class.forName("local.gboard.voice.QwenPass").asSubclass(VoicePass.class)
                    .getDeclaredConstructor(Context.class, BooleanSupplier.class).newInstance(context,cancelled);
        } catch (ClassNotFoundException portableBuild) {
            return null;
        } catch (ReflectiveOperationException | LinkageError failure) {
            android.util.Log.w("OfflineSpeech","Qwen unavailable, using Zipformer");
            return null;
        }
    }
}
