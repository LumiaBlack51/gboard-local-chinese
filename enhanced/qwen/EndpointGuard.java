package local.gboard.voice;

import java.util.Arrays;

/** Zipformer can emit a blank run while the speaker is switching languages.
 * Require a quiet tail as well, without changing explicit stop or cancellation. */
final class EndpointGuard {
    private static final int FRAME = 160; // 10 ms
    private final long[] levels = new long[500];
    private int samples, next, size;
    private long power;

    void observe(short[] pcm, int length) {
        for (int i=0; i<length; i++) {
            power += pcm[i]*pcm[i];
            if (++samples == FRAME) {
                levels[next] = power / FRAME;
                next = (next+1) % levels.length;
                size = Math.min(size+1,levels.length);
                samples = 0;
                power = 0;
            }
        }
    }

    boolean quiet() {
        if (size < 70) return false;
        long[] sorted = Arrays.copyOf(levels,size);
        Arrays.sort(sorted);
        long voice = sorted[size*9/10], noise = sorted[size/10];
        // In steady background noise defer to the speech model.
        if (voice < 16 || voice <= 4*noise) return true;
        long floor = Math.max(16, Math.min(voice/8, Math.max(voice/400,noise*4)));
        int active = 0;
        for (int i=1; i<=70; i++) {
            if (levels[(next+levels.length-i)%levels.length] >= floor && ++active > 3) return false;
        }
        return true;
    }
}
