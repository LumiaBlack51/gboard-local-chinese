package local.gboard.voice;

import java.io.*;
import java.nio.*;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.text.Normalizer;
import java.util.*;
import java.util.regex.Pattern;

/** Public prompt only. No editor contents, personal terms or recognition history. */
final class QwenTokens {
    final int eos, marker, english, chinese;
    final int[][] prompts = new int[3][];
    final int[] suffix;
    final byte[][] bytes;
    final String[] hints;
    final int[][] spellings;
    private final ByteBuffer embedding;
    private final int zero;
    private final float scale;
    final float[] frequencies = new float[64];

    QwenTokens(File dir) throws IOException {
        try (DataInputStream in = new DataInputStream(new BufferedInputStream(
                new FileInputStream(new File(dir, "vocab.bin"))))) {
            int[] special = readIds(in);
            eos = special[0]; marker = special[1]; english = special[2]; chinese = special[3];
            for (int i = 0; i < prompts.length; i++) prompts[i] = readIds(in);
            suffix = readIds(in);
            hints = new String[in.readInt()];
            spellings = new int[2*hints.length][];
            for (int i = 0; i < hints.length; i++) {
                hints[i] = in.readUTF();
                spellings[2*i] = readIds(in);
                spellings[2*i+1] = readIds(in);
            }
            bytes = new byte[in.readInt()][];
            for (int i = 0; i < bytes.length; i++) {
                bytes[i] = new byte[in.readUnsignedShort()];
                in.readFully(bytes[i]);
            }
        }
        try (FileInputStream stream = new FileInputStream(new File(dir, "embedding.bin"))) {
            DataInputStream in = new DataInputStream(stream);
            zero = in.readInt();
            scale = in.readFloat();
            for (int j = 0; j < 64; j++) frequencies[j] = in.readFloat();
            embedding = stream.getChannel().map(FileChannel.MapMode.READ_ONLY, 264, 151936L*1024);
        }
    }

    private static int[] readIds(DataInputStream in) throws IOException {
        int[] ids = new int[in.readInt()];
        for (int i = 0; i < ids.length; i++) ids[i] = in.readInt();
        return ids;
    }

    void embed(float[] out, int row, int id) {
        for (int i = 0; i < 1024; i++)
            out[row*1024+i] = ((embedding.get(id*1024+i)&255)-zero)*scale;
    }

    String text(List<Integer> result) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        int start = result.indexOf(marker);
        if (start == -1 && !result.isEmpty()) throw new IOException("Missing ASR marker");
        for (int i = start+1; i < result.size(); i++) {
            int id = result.get(i);
            if (id >= bytes.length) throw new IOException("Unexpected ASR token");
            out.write(bytes[id]);
        }
        return new String(out.toByteArray(), StandardCharsets.UTF_8).trim();
    }

    private static final Pattern BOUNDARY = Pattern.compile("(?<=\\p{IsHan})(?=[a-zA-Z])|(?<=[a-zA-Z])(?=\\p{IsHan})");

    boolean echo(String text) {
        String separated = BOUNDARY.matcher(Normalizer.normalize(text, Normalizer.Form.NFKC)).replaceAll(" ");
        String s = " "+separated.toLowerCase(Locale.ROOT).replaceAll("[^\\p{L}\\p{N}]+"," ")+" ";
        for (int i = 3; i < hints.length; i++) {
            String group = " "+hints[i-3]+" "+hints[i-2]+" "+hints[i-1]+" "+hints[i]+" ";
            if (s.contains(group.toLowerCase(Locale.ROOT))) return true;
        }
        return false;
    }

    // Same small margins as the desktop worker. Score each completion at most once.
    int select(FloatBuffer scores, List<Integer> result, boolean bias) throws IOException {
        int top = 0;
        float best = Float.NEGATIVE_INFINITY;
        for (int i = 0; i < scores.limit(); i++) {
            float s = scores.get(i);
            if (!Float.isFinite(s)) throw new IOException("Invalid token score");
            if (s > best) { top = i; best = s; }
        }
        if (!bias) return top;
        if (result.size() == 1 && top == english && scores.get(chinese)+2.25f > best) return chinese;
        if (!result.contains(marker) || top >= bytes.length) return top;
        String heard = new String(bytes[top], StandardCharsets.UTF_8).trim();
        if (heard.isEmpty() || !heard.matches("[\\p{L}\\p{N}]+")) return top;
        boolean han = heard.matches("\\p{IsHan}+"), acronym = heard.matches("[A-Z]{2,6}");
        for (int i = 0; i < spellings.length; i++) {
            int[] seq = spellings[i];
            String word = hints[i/2];
            if (seq.length == 0 || seq.length > 10) continue;
            for (int n = 0; n < seq.length && n <= result.size(); n++) {
                float boost = 1;
                if (n == 0) {
                    if (acronym && seq.length == 1 && word.matches("[A-Z]{3,6}") &&
                            word.charAt(0) == heard.charAt(0) && Math.abs(word.length()-heard.length()) <= 1)
                        boost = 2.25f;
                    else if (han && word.indexOf(' ') >= 4 && new String(bytes[seq[0]], StandardCharsets.UTF_8)
                            .trim().equals(word.substring(0,word.indexOf(' ')))) boost = .75f;
                    else continue;
                }
                int j = 0;
                while (j < n && seq[j] == result.get(result.size()-n+j)) j++;
                if (j == n && scores.get(seq[n])+boost > best) {
                    top = seq[n]; best = scores.get(top)+boost;
                }
            }
        }
        return top;
    }
}
