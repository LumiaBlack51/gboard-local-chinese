package local.gboard.enhanced;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.*;
import java.util.*;
import java.util.regex.*;
import javax.crypto.*;
import javax.crypto.spec.*;

/** Only compact corrections and keyed context tags are persisted. No editor or audio access. */
final class VoiceEdits {
    private static final String HAN = "[\\u3400-\\u9fff]";
    private static final Pattern TOKEN = Pattern.compile(HAN+"|[A-Za-z]+(?:['’][A-Za-z]+)*");
    private static final Pattern PART = Pattern.compile("[A-Za-z]+(?:['’][A-Za-z]+)*|\\s+|.");
    private static final Pattern TERM = Pattern.compile("[A-Za-z\\u3400-\\u9fff]+(?: [A-Za-z\\u3400-\\u9fff]+){0,3}");
    private static final Pattern TAG = Pattern.compile("-|[0-9a-f]{16}(?:,[0-9a-f]{16}){0,8}");
    private static final Pattern PROTECT = Pattern.compile(
        "(?i)[\\x60][^\\x60]*[\\x60]|(?:https?://|www\\.)\\S+|[\\w.+-]+@[\\w.-]+|[a-z0-9_.-]*\\d[a-z0-9_.:/+-]*"
        +"|[a-z]+(?:[._/+-][a-z]+)+|[a-z]+[+#]+|[一二三四五六七八九十百千万亿〇零不未没无别否]"
        +"|\\b(?:no|not|never|none|nothing|without|zero|one|two|three|four|five|six|seven|eight|nine|ten)\\b");
    private static final int MAX = 1<<20;
    private static final String PREFIX = "# voice\t";
    private static final byte[] AAD = bytes("gboard-voice-edits-v1");
    final File dir;
    private final File own, peers, key;
    private static final SecureRandom random = new SecureRandom();

    VoiceEdits(File dir) {
        this.dir = dir;
        own = new File(dir,"own.tsv");
        peers = new File(dir,"peers.tsv");
        key = new File(dir,"sync.key");
    }

    static boolean allowed(String s) {
        return !s.isEmpty() && s.length()<=4096 && !Pattern.compile("[\\p{C}\\p{Zl}\\p{Zp}]").matcher(s).find();
    }

    private static boolean term(String s) {
        if (s.length()>28 || !TERM.matcher(s).matches() || PROTECT.matcher(s).find()) return false;
        int han=0;
        for (int i=0;i<s.length();i++) if (s.charAt(i)>127) han++;
        return han<=6;
    }

    private static boolean protectedAt(String s,int a,int b) {
        if ((a>0 && "/_@#$=\\-".indexOf(s.charAt(a-1))>=0)
                || (b<s.length() && "/_@#=\\-(".indexOf(s.charAt(b))>=0)) return true;
        Matcher m=PROTECT.matcher(s);
        while(m.find()) if(m.start()<b && a<m.end()) return true;
        return false;
    }

    private static byte[] bytes(String s) { return s.getBytes(StandardCharsets.UTF_8); }
    private static String hex(byte[] data,int length) {
        String digits="0123456789abcdef";
        StringBuilder result=new StringBuilder();
        for(int i=0;i<length;i++) result.append(digits.charAt((data[i]&255)>>4)).append(digits.charAt(data[i]&15));
        return result.toString();
    }

    private static String tag(Mac mac,String value) { return hex(mac.doFinal(bytes(value)),8); }
    private static String side(Mac mac,String s,boolean left) {
        String[] spans=s.split("[^\\u3400-\\u9fffA-Za-z ]",-1);
        Matcher m=TOKEN.matcher(spans[left?spans.length-1:0].toLowerCase(Locale.ROOT));
        List<String> tokens=new ArrayList<>();
        while(m.find()) tokens.add(m.group());
        if(tokens.isEmpty()) return "-";
        if(left) Collections.reverse(tokens);
        int n=Math.min(tokens.size(),tokens.get(0).charAt(0)<128?1:(left?2:3));
        StringBuilder b=new StringBuilder(tag(mac,"edge "+String.join(" ",tokens.subList(0,n))));
        for(int i=1;i<Math.min(9,tokens.size());i++) b.append(',').append(tag(mac,tokens.get(i-1)+" "+tokens.get(i)));
        return b.toString();
    }

    private static String[] context(String salt,String text,int start,int end) throws GeneralSecurityException {
        byte[] raw=new byte[32];
        for(int i=0;i<32;i++) raw[i]=(byte)Integer.parseInt(salt.substring(2*i,2*i+2),16);
        Mac mac=Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(raw,"HmacSHA256"));
        return new String[]{side(mac,text.substring(Math.max(0,start-90),start),true),
                            side(mac,text.substring(end,Math.min(text.length(),end+90)),false)};
    }

    private static int quality(String[] x,String[] y) {
        if ((x[0]+x[1]).equals("--") || (y[0]+y[1]).equals("--")) return 0;
        int distance=0;
        for(int i=0;i<2;i++) {
            if (x[i].equals(y[i])) continue;
            if (x[i].equals("-")||y[i].equals("-")) return 0;
            List<String> a=Arrays.asList(x[i].split(",")),b=Arrays.asList(y[i].split(","));
            if (a.get(0).equals(b.get(0))) distance++;
            else {
                Set<String> common=new HashSet<>(a.subList(1,a.size()));
                common.retainAll(b.subList(1,b.size()));
                if(common.size()<2)return 0;
                distance+=3;
            }
        }
        return distance<=3?5-distance:0;
    }

    private static final class Row {
        String salt,word,heard;
        int score;
        String[] tags;
        Row(String salt,String word,int score,String heard,String[] tags) {
            this.salt=salt;this.word=word;this.score=score;this.heard=heard;this.tags=tags;
        }
        String line(){return String.join("\t",salt,word,Integer.toString(score),heard,tags[0],tags[1]);}
    }

    private static List<Row> parse(byte[] data,int max) throws IOException {
        String value=new String(data,StandardCharsets.UTF_8);
        if(!value.startsWith("V1\n") || !value.endsWith("\n"))throw new IOException("voice format");
        List<Row> result=new ArrayList<>();
        for(String line:value.substring(3).split("\n")) {
            if(line.isEmpty())continue;
            String[] f=line.split("\t",-1);
            if(result.size()>=max || f.length!=6 || !f[0].matches("[0-9a-f]{64}") || !term(f[1]) ||
                !term(f[3]) || f[1].equals(f[3]) || !f[2].matches("[0-3]") || !TAG.matcher(f[4]).matches()
                || !TAG.matcher(f[5]).matches() || (f[4]+f[5]).equals("--")) throw new IOException("voice record");
            result.add(new Row(f[0],f[1],Integer.parseInt(f[2]),f[3],new String[]{f[4],f[5]}));
        }
        return result;
    }

    private static byte[] encode(List<Row> rows) {
        StringBuilder text=new StringBuilder("V1\n");
        for(Row r:rows) text.append(r.line()).append('\n');
        return bytes(text.toString());
    }

    private static List<Row> read(File path,int max) throws IOException {
        if(!path.exists())return new ArrayList<>();
        if(path.length()>max*512L)throw new IOException("voice size");
        return parse(Files.readAllBytes(path.toPath()),max);
    }

    static void atomic(File path,byte[] data) throws IOException {
        File dir=path.getParentFile();
        if(!dir.isDirectory() && !dir.mkdirs())throw new IOException("voice directory");
        File tmp=File.createTempFile("voice-", ".tmp",dir);
        try {
            try(FileOutputStream out=new FileOutputStream(tmp)){out.write(data);out.getFD().sync();}
            Files.move(tmp.toPath(),path.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
        } finally { tmp.delete(); }
    }

    private static List<String> parts(String s) {
        List<String> result=new ArrayList<>();
        Matcher m=PART.matcher(s);
        while(m.find())result.add(m.group());
        return result;
    }

    // One compact, stable replacement per utterance. No insertions, deletions or entire sentences.
    boolean learn(String before,String after) throws Exception {
        if(!allowed(before)||!allowed(after)||before.equals(after))return false;
        List<String> a=parts(before),b=parts(after);
        int lo=0,hi=0;
        while(lo<Math.min(a.size(),b.size())&&a.get(lo).equals(b.get(lo)))lo++;
        while(hi<Math.min(a.size(),b.size())-lo&&a.get(a.size()-1-hi).equals(b.get(b.size()-1-hi)))hi++;
        if(lo+hi==Math.min(a.size(),b.size()))return false;
        String from=String.join("",a.subList(lo,a.size()-hi)).trim();
        String to=String.join("",b.subList(lo,b.size()-hi)).trim();
        if(!term(from)||!term(to)||from.equals(to))return false;
        int offset=String.join("",a.subList(0,lo)).length();
        int start=before.indexOf(from,offset),newStart=after.indexOf(to,offset);
        if(protectedAt(before,start,start+from.length())||protectedAt(after,newStart,newStart+to.length()))return false;
        List<Row> local=read(own,2048), all=new ArrayList<>(local);
        if(key.exists())all.addAll(read(peers,8192));
        byte[] nonce=new byte[32];random.nextBytes(nonce);
        String salt=local.isEmpty()?hex(nonce,32):local.get(0).salt;
        String[] tags=context(salt,before,start,start+from.length());
        if((tags[0]+tags[1]).equals("--"))return false;
        Row existing=null, rejected=null;
        boolean reverse=false;
        for(Row r:all){
            boolean same=r.heard.equalsIgnoreCase(from)&&r.word.equals(to);
            boolean undo=r.word.equals(from)&&r.heard.equalsIgnoreCase(to);
            if(!(same||undo)||quality(context(r.salt,before,start,start+from.length()),r.tags)<3)continue;
            if(undo&&r.score>0)reverse=true;
            if(r.salt.equals(salt)) {
                if(same)existing=r;
                if(undo){r.score=0;rejected=r;}
            }
        }
        if(reverse){
            if(rejected==null)rejected=new Row(salt,from,0,to,tags);
            else local.remove(rejected);
            local.add(0,rejected);
        }else if(existing!=null){
            local.remove(existing);existing.score=Math.min(3,existing.score+1);local.add(0,existing);
        }else local.add(0,new Row(salt,to,1,from,tags));
        atomic(own,encode(local.subList(0,Math.min(local.size(),2048))));
        return true;
    }

    static final class Choice {
        final String text,from,to;
        final boolean automatic;
        Choice(String text,String from,String to,boolean automatic){
            this.text=text;this.from=from;this.to=to;this.automatic=automatic;
        }
    }

    Choice review(String text) throws Exception {
        if(!allowed(text))return null;
        List<Row> all=read(own,2048);
        if(key.exists())all.addAll(read(peers,8192));
        if(all.isEmpty())return null;
        Map<String,List<Row>> index=new HashMap<>();
        for(Row r:all)index.computeIfAbsent(r.heard.toLowerCase(Locale.ROOT),k->new ArrayList<>()).add(r);
        Matcher m=TOKEN.matcher(text);
        List<Integer> ends=new ArrayList<>(),starts=new ArrayList<>();
        while(m.find()){starts.add(m.start());ends.add(m.end());}
        Choice suggestion=null;
        for(int i=0;i<starts.size();i++){
            int a=starts.get(i);
            for(int j=Math.min(i+9,ends.size()-1);j>=i;j--){
                int b=ends.get(j);
                if(b-a>28)continue;
                String heard=text.substring(a,b);
                List<Row> rows=index.get(heard.toLowerCase(Locale.ROOT));
                if(rows==null||protectedAt(text,a,b))continue;
                Map<String,Map<String,Integer>> candidates=new LinkedHashMap<>();
                Map<String,String[]> tags=new HashMap<>();
                Set<String> blocked=new HashSet<>();
                for(Row r:rows){
                    if(r.word.equals(heard))continue;
                    if(!tags.containsKey(r.salt))tags.put(r.salt,context(r.salt,text,a,b));
                    int q=quality(r.tags,tags.get(r.salt));
                    if(q==0)continue;
                    if(r.score==0){if(q>=3)blocked.add(r.word);continue;}
                    candidates.computeIfAbsent(r.word,k->new HashMap<>()).merge(r.salt,q>=3?r.score:0,Math::max);
                }
                candidates.keySet().removeAll(blocked);
                if(candidates.isEmpty())continue;
                String word=candidates.keySet().iterator().next();
                int count=0;
                for(int n:candidates.get(word).values())count+=n;
                Choice c=new Choice(text.substring(0,a)+word+text.substring(b),heard,word,candidates.size()==1&&count>=2);
                if(c.automatic)return c;
                if(suggestion==null)suggestion=c;
                break;
            }
        }
        return suggestion;
    }

    boolean paired(){return key.isFile()&&key.length()==32;}

    byte[] export() throws Exception {
        if(!paired())return new byte[0];
        byte[] plain=encode(read(own,2048)), nonce=new byte[12];
        random.nextBytes(nonce);
        Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE,new SecretKeySpec(Files.readAllBytes(key.toPath()),"AES"),new GCMParameterSpec(128,nonce));
        cipher.updateAAD(AAD);
        ByteArrayOutputStream out=new ByteArrayOutputStream();
        out.write(nonce);out.write(cipher.doFinal(plain));
        return bytes(PREFIX+Base64.getEncoder().encodeToString(out.toByteArray())+"\n");
    }

    int receive(InputStream in) throws Exception {
        byte[] secret=Files.readAllBytes(key.toPath());
        List<Row> result=new ArrayList<>();
        BufferedReader reader=new BufferedReader(new InputStreamReader(in,StandardCharsets.US_ASCII));
        String line;int total=0;
        while((line=reader.readLine())!=null){
            if(!line.startsWith(PREFIX)||line.length()>1500008||(total+=line.length())>5*MAX)throw new IOException("voice envelope");
            byte[] data=Base64.getDecoder().decode(line.substring(PREFIX.length()));
            if(data.length<31||data.length>MAX+28)throw new IOException("voice size");
            Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE,new SecretKeySpec(secret,"AES"),new GCMParameterSpec(128,data,0,12));
            cipher.updateAAD(AAD);
            result.addAll(parse(cipher.doFinal(data,12,data.length-12),2048));
            if(result.size()>8192)throw new IOException("too many corrections");
        }
        atomic(peers,encode(result));
        return result.size();
    }
}
