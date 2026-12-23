package local.gboard.voice;

import java.util.*;

public class WindowsTest {
    public static void main(String[] args) {
        Random random = new Random(8271);
        for (int size : new int[]{0,1,320,95999,96000,96001,400011,1920000}) {
            short[] pcm = new short[size];
            for (int i = 0; i < size; i++) pcm[i]=(short)random.nextInt();
            if (size>96000) Arrays.fill(pcm,64000,72000,(short)0);
            Windows windows = new Windows();
            List<short[]> frames = new ArrayList<>();
            for (int i=0; i<size;) {
                int n=Math.min(size-i,random.nextInt(1600)+1);
                windows.add(Arrays.copyOfRange(pcm,i,i+n),n,frames::add);
                i+=n;
            }
            windows.finish(frames::add);
            int pos=0;
            for(short[] f:frames){
                if(f.length>96000||f.length==0)throw new AssertionError();
                for(short sample:f)if(sample!=pcm[pos++])throw new AssertionError();
            }
            if(pos!=size)throw new AssertionError();
            if(size>96000&&frames.get(0).length!=68000)throw new AssertionError();
        }
        equal("开会时间",Windows.join("开会。","时间",120));
        equal("开会，时间",Windows.join("开会。","时间",370));
        equal("开会。时间",Windows.join("开会。","时间",500));
        equal("好吗？时间",Windows.join("好吗？","时间",0));
        equal("version 2. 5",Windows.join("version 2.","5",0));
        equal("Use the API",Windows.join("Use the.","API",0));
        if(!Windows.silent(new short[]{0,1,-3},3)||Windows.silent(new short[]{-4},1))throw new AssertionError();
        System.out.println("PCM boundaries, silence and punctuation passed");
    }

    static void equal(String a,String b) { if(!a.equals(b))throw new AssertionError(b); }
}
