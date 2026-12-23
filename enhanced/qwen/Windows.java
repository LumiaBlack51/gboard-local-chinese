package local.gboard.voice;

import java.util.Arrays;

/** PCM16 mono, 16 kHz. Cuts and punctuation follow desktop-voice/worker/qwen.py. */
final class Windows {
    interface Sink { void accept(short[] samples); }
    private static final int FRAME = 320, LIMIT = 96000;
    private final short[] pending = new short[LIMIT];
    private int count;

    void add(short[] samples, int length, Sink sink) {
        int offset = 0;
        while (offset < length) {
            if (count == LIMIT) {
                int cut = cut();
                sink.accept(Arrays.copyOf(pending,cut));
                count -= cut;
                System.arraycopy(pending,cut,pending,0,count);
            }
            int size = Math.min(length-offset, LIMIT-count);
            System.arraycopy(samples,offset,pending,count,size);
            count += size;
            offset += size;
        }
    }

    void finish(Sink sink) {
        if (count > 0) sink.accept(Arrays.copyOf(pending,count));
        count = 0;
    }

    static boolean silent(short[] s, int length) {
        for (int j = 0; j < length; j++) if (Math.abs((int)s[j]) >= 4) return false;
        return true;
    }

    private static long energy(short[] s, int pos, int size) {
        long sum = 0;
        for (int j = pos; j < pos+size; j++) sum += s[j]*s[j];
        return sum;
    }

    private int cut() {
        if (silent(pending,LIMIT)) return LIMIT;
        int quiet = 0, last = 0, best = LIMIT;
        long total = 0, min = Long.MAX_VALUE;
        for (int pos = LIMIT/2; pos < LIMIT; pos += FRAME) {
            long power = energy(pending,pos,FRAME);
            total += power;
            boolean low = power < 16L*FRAME;
            for (int j = pos; low && j < pos+FRAME; j++) low = Math.abs((int)pending[j]) < 4;
            quiet = low ? quiet+FRAME : 0;
            if (quiet >= 10*FRAME) last = pos+FRAME-quiet/2;
            if (pos >= 64000 && pos+4*FRAME <= LIMIT) {
                long interval = energy(pending,pos,4*FRAME);
                if (interval <= min) { min = interval; best = pos+2*FRAME; }
            }
        }
        if (last > 0) return last;
        return min*150 < total ? best : LIMIT;
    }

    static int[] pauses(short[] pcm) {
        long[] levels = new long[pcm.length/160];
        if (levels.length == 0) return new int[2];
        for (int i = 0; i < levels.length; i++) levels[i] = energy(pcm,i*160,160);
        long[] sorted = levels.clone();
        Arrays.sort(sorted);
        long voice = sorted[levels.length*9/10], noise = sorted[levels.length/10];
        long floor = Math.max(16*160, Math.min(voice/10, Math.max(voice/400,noise*3)));
        int a = 0, b = 0;
        while (a < levels.length && levels[a] < floor) a++;
        while (b < levels.length && levels[levels.length-b-1] < floor) b++;
        return new int[]{a*10,b*10};
    }

    static String join(String left, String right, int gap) {
        if (left.isEmpty()) return right;
        if (right.isEmpty()) return left;
        int end = left.length()-1;
        char mark = left.charAt(end);
        if (gap < 500 && end > 0 && (mark == '。' || mark == '.') &&
                Character.isLetterOrDigit(left.charAt(end-1)) && Character.isLetterOrDigit(right.charAt(0))) {
            String body = left.substring(0,end);
            String last = body.substring(body.lastIndexOf(' ')+1);
            char a = body.charAt(end-1), b = right.charAt(0);
            boolean preserve = mark == '.' && (last.length() == 1 || last.matches(".*[./@].*") ||
                    (Character.isDigit(a) && Character.isDigit(b)));
            if (!preserve) {
                boolean han = isHan(a) || isHan(b);
                return body+(gap >= 350 ? (han ? "，" : ", ") : (isHan(a) && isHan(b) ? "" : " "))+right;
            }
        }
        char first = right.charAt(0);
        return left+(isHan(first) && (isHan(mark) || "。！？，“”".indexOf(mark) >= 0) ? "" : " ")+right;
    }

    private static boolean isHan(char c) {
        return Character.UnicodeScript.of(c) == Character.UnicodeScript.HAN;
    }
}
