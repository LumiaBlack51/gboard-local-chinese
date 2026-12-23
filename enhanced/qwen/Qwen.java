package local.gboard.voice;

import ai.onnxruntime.*;
import android.content.Context;
import java.io.*;
import java.nio.*;
import java.util.*;
import java.util.function.BooleanSupplier;

/** Qwen3-ASR 0.6B. Only spectrum, KV bookkeeping and greedy selection use the CPU. */
final class Qwen implements AutoCloseable {
    static final int WINDOW = 96000;
    private static final int WIDTH = 16, LIMIT = 256;
    private final Hexagon h;
    private final QwenTokens tokens;
    private final List<OrtSession> sessions = new ArrayList<>();
    private final OrtSession spectrum, conv, encoder, head;
    private final OrtSession[] blocks = new OrtSession[4];

    Qwen(Context app, File directory) throws Exception {
        h = new Hexagon(app, directory);
        tokens = new QwenTokens(directory);
        try (OrtSession.SessionOptions options = new OrtSession.SessionOptions()) {
            options.setIntraOpNumThreads(2);
            options.addConfigEntry("session.intra_op.allow_spinning","0");
            spectrum = h.env.createSession(new File(directory,"spectrum.onnx").getPath(), options);
            sessions.add(spectrum);
            conv = load("conv");
            encoder = load("encoder");
            for (int b = 0; b < blocks.length; b++) blocks[b] = load("block"+b);
            head = load("head");
        } catch (Exception e) {
            close();
            throw e;
        }
    }

    private OrtSession load(String name) throws OrtException {
        OrtSession s = h.load(name);
        sessions.add(s);
        return s;
    }

    public void close() {
        for (OrtSession s : sessions) try { s.close(); } catch (OrtException ignored) {}
        sessions.clear();
    }

    private OnnxTensor tensor(float[] values, long... dims) throws OrtException {
        return OnnxTensor.createTensor(h.env, FloatBuffer.wrap(values), dims);
    }

    private static FloatBuffer output(OrtSession.Result r, int index) {
        return ((OnnxTensor)r.get(index)).getFloatBuffer();
    }

    private static void check(BooleanSupplier cancelled) throws InterruptedException {
        if (cancelled.getAsBoolean()) throw new InterruptedException();
    }

    private float[] features(short[] pcm) throws Exception {
        int frames = pcm.length/160;
        float[] wave = new float[frames*400];
        // Kaldi non-snip framing after the desktop worker's 80-sample left reflection.
        for (int i = 0; i < frames; i++) {
            for (int j = 0; j < 400; j++) {
                int p = i*160+j-120;
                if (p < 0) p = -p-1;
                p = Math.abs(p-80);
                if (p >= pcm.length) p = 2*pcm.length-p-1;
                wave[i*400+j] = pcm[p]/32768f;
            }
        }
        float[] mel = new float[frames*128];
        try (OnnxTensor input = tensor(wave, frames, 400);
             OrtSession.Result r = spectrum.run(Collections.singletonMap("wave",input))) {
            output(r,0).get(mel);
        }
        float max = -10;
        for (int i = 0; i < mel.length; i++) {
            mel[i] = (float)Math.log10(Math.max(1e-10f,mel[i]));
            max = Math.max(max,mel[i]);
        }
        for (int i = 0; i < mel.length; i++) mel[i] = (Math.max(mel[i],max-8)+4)*.25f;
        return mel;
    }

    private float[] encode(short[] pcm, BooleanSupplier cancelled) throws Exception {
        int frames = pcm.length/160, valid = frames/100*13+(frames%100+7)/8;
        float[] mel = features(pcm), x = new float[78*896], mask = new float[78];
        for (int f = 0; f < frames; f += 100) {
            check(cancelled);
            float[] chunk = new float[12800];
            for (int i = 0; i < Math.min(100,frames-f); i++)
                for (int j = 0; j < 128; j++) chunk[j*100+i] = mel[(f+i)*128+j];
            try (OnnxTensor input = tensor(chunk,1,1,128,100);
                 OrtSession.Result r = conv.run(Collections.singletonMap("mel",input))) {
                output(r,0).get(x,f/100*13*896,13*896);
            }
        }
        Arrays.fill(mask,valid,78,-10000f);
        try (OnnxTensor in = tensor(x,1,78,896); OnnxTensor m = tensor(mask,1,1,78)) {
            Map<String,OnnxTensor> inputs = new HashMap<>();
            inputs.put("features",in); inputs.put("mask",m);
            try (OrtSession.Result r = encoder.run(inputs)) {
                float[] y = new float[valid*1024];
                output(r,0).get(y);
                for (float v : y) if (!Float.isFinite(v)) throw new IOException("Invalid acoustic features");
                return y;
            }
        }
    }

    private final class Cache implements AutoCloseable {
        final FloatBuffer[] data = new FloatBuffer[56];
        final OnnxTensor[] kv = new OnnxTensor[56];
        Cache() throws OrtException {
            try {
                for (int i = 0; i < kv.length; i++) {
                    data[i] = ByteBuffer.allocateDirect(8*LIMIT*128*4).order(ByteOrder.nativeOrder()).asFloatBuffer();
                    kv[i] = OnnxTensor.createTensor(h.env,data[i],new long[]{8,LIMIT,128});
                }
            } catch (OrtException e) { close(); throw e; }
        }
        public void close() { for (OnnxTensor t : kv) if (t != null) t.close(); }

        void update(int index, FloatBuffer delta, int pos, int n) {
            FloatBuffer dest = data[index].duplicate();
            for (int i = 0; i < 8; i++) {
                delta.limit((i*WIDTH+n)*128).position(i*WIDTH*128);
                dest.position((i*LIMIT+pos)*128);
                dest.put(delta);
            }
        }
    }

    private void advance(Cache cache, int pos, int n, float[] hidden, BooleanSupplier cancelled) throws Exception {
        float[] cos = new float[WIDTH*128], sin = new float[WIDTH*128];
        float[] mask = new float[2*WIDTH*(LIMIT+WIDTH)];
        for (int i = 0; i < WIDTH; i++) {
            for (int j = 0; j < 128; j++) {
                double angle = (pos+i)*tokens.frequencies[j%64];
                cos[i*128+j] = (float)Math.cos(angle);
                sin[i*128+j] = (float)Math.sin(angle);
            }
            int start = i*(LIMIT+WIDTH);
            Arrays.fill(mask,start+pos,start+LIMIT,-10000);
            Arrays.fill(mask,start+LIMIT+i+1,start+LIMIT+WIDTH,-10000);
        }
        System.arraycopy(mask,0,mask,mask.length/2,mask.length/2);
        try (OnnxTensor c = tensor(cos,1,WIDTH,128); OnnxTensor s = tensor(sin,1,WIDTH,128);
             OnnxTensor m = tensor(mask,1,2*WIDTH,LIMIT+WIDTH)) {
            for (int b = 0; b < blocks.length; b++) {
                check(cancelled);
                Map<String,OnnxTensor> args = new LinkedHashMap<>();
                try (OnnxTensor x = tensor(hidden,WIDTH,1024)) {
                    args.put("hidden",x); args.put("cosine",c); args.put("sine",s); args.put("mask",m);
                    for (int i = 7*b; i < 7*b+7; i++) {
                        args.put("k"+i,cache.kv[2*i]);
                        args.put("v"+i,cache.kv[2*i+1]);
                    }
                    try (OrtSession.Result r = blocks[b].run(args)) {
                        output(r,0).get(hidden);
                        for(int i=0;i<n*1024;i++)if(!Float.isFinite(hidden[i]))
                            throw new IOException("Nonfinite state block="+b+" pos="+pos+" i="+i);
                        for (int j = 0; j < 14; j++) cache.update(14*b+j,output(r,1+j),pos,n);
                    }
                }
            }
        }
    }

    private String decode(float[] audio, int attempt, BooleanSupplier cancelled) throws Exception {
        int[] prefix = tokens.prompts[attempt];
        int suffixStart = prefix.length+audio.length/1024, length = suffixStart+tokens.suffix.length;
        float[] input = new float[length*1024];
        for (int i = 0; i < prefix.length; i++) tokens.embed(input,i,prefix[i]);
        System.arraycopy(audio,0,input,prefix.length*1024,audio.length);
        for (int i = 0; i < tokens.suffix.length; i++) tokens.embed(input,suffixStart+i,tokens.suffix[i]);
        float[] hidden = new float[WIDTH*1024];
        List<Integer> result = new ArrayList<>();
        try (Cache cache = new Cache()) {
            for (int pos = 0; pos < LIMIT && result.size() < 128;) {
                int n = Math.min(WIDTH,length-pos);
                Arrays.fill(hidden,0f);
                if (n > 0) System.arraycopy(input,pos*1024,hidden,0,n*1024);
                else { n = 1; tokens.embed(hidden,0,result.get(result.size()-1)); }
                for(int j=n;j<WIDTH;j++)System.arraycopy(hidden,0,hidden,j*1024,1024);
                advance(cache,pos,n,hidden,cancelled);
                pos += n;
                if (pos < length) continue;
                try (OnnxTensor last = tensor(Arrays.copyOfRange(hidden,(n-1)*1024,n*1024),1,1024);
                     OrtSession.Result r = head.run(Collections.singletonMap("last",last))) {
                    int token = tokens.select(output(r,0),result,attempt==0);
                    if (token == tokens.eos) return tokens.text(result);
                    result.add(token);
                }
            }
        }
        throw new IOException("Speech decoder limit");
    }

    String recognize(short[] pcm, BooleanSupplier cancelled) throws Exception {
        if (pcm.length < 320 || pcm.length > WINDOW) throw new IllegalArgumentException("Invalid window");
        float[] audio = encode(pcm,cancelled);
        String first = decode(audio,0,cancelled);
        if (!tokens.echo(first)) return first;
        for (int retry = 1; retry <= 2; retry++) {
            String s = decode(audio,retry,cancelled);
            if (!s.isEmpty() && !tokens.echo(s) && s.replaceAll("\\D+"," ").trim()
                    .equals(first.replaceAll("\\D+"," ").trim())) return s;
        }
        // No automatic insertion of a copied prompt or a changed number.
        throw new IOException("Uncertain prompt response");
    }
}
