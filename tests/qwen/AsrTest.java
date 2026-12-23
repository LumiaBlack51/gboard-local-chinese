package local.gboard.voice;

import android.app.Instrumentation;
import android.os.Bundle;
import ai.onnxruntime.*;
import java.io.*;
import java.nio.*;
import java.util.*;

public class AsrTest extends Instrumentation {
    Bundle args;
    public void onCreate(Bundle b) { args=b; start(); }
    public void onStart() {
        Bundle b = new Bundle();
        try {
            File dir = getContext().getFilesDir();
            Hexagon h = new Hexagon(getContext(),dir);
            String name=args.getString("graph","conv");
            long t=System.nanoTime();
            if(name.equals("speech")){
                System.loadLibrary("sherpa-onnx-c-api");
                System.loadLibrary("gboard_local_voice");
                try(Qwen engine=new Qwen(getContext(),dir)){
                    b.putLong("loadMs",(System.nanoTime()-t)/1000000);
                    for(String id:args.getString("cases","sample").split(",")){
                        if(!id.matches("[a-zA-Z0-9-]+")) throw new IllegalArgumentException();
                        byte[] raw=java.nio.file.Files.readAllBytes(new File(dir,id+".pcm").toPath());
                        short[] pcm=new short[raw.length/2];
                        ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(pcm);
                        long start=System.nanoTime();
                        String text=engine.recognize(pcm,()->false);
                        Bundle report=new Bundle();
                        report.putString("case",id);
                        report.putString("text",text);
                        report.putLong("ms",(System.nanoTime()-start)/1000000);
                        sendStatus(1,report);
                    }
                }
                finish(-1,b);
                return;
            }
            try(OrtSession s=h.load(name)){
                b.putLong("loadMs",(System.nanoTime()-t)/1000000);
                Map<String,OnnxTensor> in=new HashMap<>();
                for(Map.Entry<String,NodeInfo> e:s.getInputInfo().entrySet()){
                    long[] dims=((TensorInfo)e.getValue().getInfo()).getShape();
                    int n=1;for(long d:dims)n*=d;
                    float[] v=new float[n];
                    if(!e.getKey().equals("mask")) for(int i=0;i<n;i++)v[i]=(float)Math.sin(i*.01);
                    in.put(e.getKey(),OnnxTensor.createTensor(h.env,FloatBuffer.wrap(v),dims));
                }
                t=System.nanoTime();
                try(OrtSession.Result r=s.run(in)){
                    b.putLong("runMs",(System.nanoTime()-t)/1000000);
                    FloatBuffer data=((OnnxTensor)r.get(0)).getFloatBuffer();
                    float[] y=new float[6]; data.get(y);
                    b.putString("values",Arrays.toString(y));
                }
                for(OnnxTensor a:in.values())a.close();
            }
            finish(-1,b);
        }catch(Throwable ex){b.putString("error",android.util.Log.getStackTraceString(ex));finish(0,b);}
    }
}
