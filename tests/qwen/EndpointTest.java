package local.gboard.voice;

import java.nio.*;
import java.nio.file.*;
import java.util.Arrays;

public class EndpointTest {
    public static void main(String[] args) throws Exception {
        EndpointGuard guard=new EndpointGuard();
        short[] samples=new short[1600];
        for(int i=0;i<30;i++){
            Arrays.fill(samples,i%3==0 ? (short)100 : (short)2000);
            guard.observe(samples,samples.length);
        }
        if(guard.quiet())throw new AssertionError("Stopped during speech");
        Arrays.fill(samples,(short)0);
        for(int i=0;i<7;i++)guard.observe(samples,samples.length);
        if(!guard.quiet())throw new AssertionError("Failed to stop after silence");

        if(args.length>0){
            byte[] data=Files.readAllBytes(Paths.get(args[0]));
            short[] pcm=new short[data.length/2];
            ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(pcm);
            guard=new EndpointGuard();
            for(int pos=0;pos<pcm.length;pos+=1600){
                int n=Math.min(1600,pcm.length-pos);
                guard.observe(Arrays.copyOfRange(pcm,pos,pos+n),n);
                if(pos>=16000 && guard.quiet())throw new AssertionError("Cut at "+pos);
            }
            for(int i=0;i<7;i++)guard.observe(samples,samples.length);
            if(!guard.quiet())throw new AssertionError("Missed mixed language endpoint");
        }
        System.out.println("Endpoint checks passed");
    }
}
