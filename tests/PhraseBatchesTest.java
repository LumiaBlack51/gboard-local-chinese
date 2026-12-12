package local.gboard.updater;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import local.gboard.enhanced.DictionaryFile;
import local.gboard.enhanced.LearningFile;

/** Host JVM check using the updater's encoders and the provider's parsers. */
public final class PhraseBatchesTest {
  private static void check(boolean ok){if(!ok)throw new AssertionError();}
  private static ByteArrayInputStream packet(byte[] bytes){
    check(bytes.length>0&&bytes.length<=448*1024);
    return new ByteArrayInputStream(bytes);
  }
  private static void roundTrip(int size,boolean longRows,int expectedPackets)throws IOException {
    StringBuilder raw=new StringBuilder();
    String suffix=longRows?String.join("",Collections.nCopies(30,"𠀀")):"词";
    String prefix=longRows?String.join("",Collections.nCopies(124,"x")):"h";
    List<LearningFile.Entry> learned=new ArrayList<>();
    for(int i=0;i<size;i++){
      String code=prefix+(char)(97+i/17576%26)+(char)(97+i/676%26)+(char)(97+i/26%26)+(char)(97+i%26);
      String word=suffix+(char)(0x4e00+i%19800)+(char)(0x4e00+i/19800);
      raw.append(word).append('\t').append(code).append(longRows?"\t1000000\n":"\t100\n");
      learned.add(new LearningFile.Entry(word,code,longRows?1000000:2,longRows?9000000000000000L:100));
    }
    List<DictionaryFile.Entry> words=DictionaryFile.readStored(new ByteArrayInputStream(raw.toString().getBytes(StandardCharsets.UTF_8)));
    List<DictionaryFile.Entry> received=new ArrayList<>();
    int[] calls={0};
    PhraseBatches.send(words,DictionaryFile::encode,bytes->{
      calls[0]++;
      received.addAll(DictionaryFile.readStored(packet(bytes)));
    });
    check(Arrays.equals(DictionaryFile.encode(received),DictionaryFile.encode(words)));
    check(calls[0]==expectedPackets);

    List<LearningFile.Entry> sorted=LearningFile.merge(learned,Collections.emptyList());
    List<LearningFile.Entry> remote=new ArrayList<>();
    calls[0]=0;
    PhraseBatches.Sink merge=bytes->{
      calls[0]++;
      List<LearningFile.Entry> next=LearningFile.merge(remote,LearningFile.read(packet(bytes),false));
      remote.clear();remote.addAll(next);
    };
    if(longRows){
      // A partial transfer must stop at the failed call. Retrying the entire
      // snapshot should keep the first packet's totals unchanged.
      try{
        PhraseBatches.send(sorted,rows->LearningFile.encode(rows,false),bytes->{
          if(calls[0]==1)throw new InterruptedIOException();
          merge.merge(bytes);
        });
        throw new AssertionError("merge failure ignored");
      }catch(InterruptedIOException expected){check(calls[0]==1&&remote.size()<size);}
      calls[0]=0;
    }
    PhraseBatches.send(sorted,rows->LearningFile.encode(rows,false),merge);
    check(calls[0]==expectedPackets);
    check(Arrays.equals(LearningFile.encode(remote,false),LearningFile.encode(sorted,false)));
  }
  public static void main(String[] args)throws Exception {
    roundTrip(0,false,0);
    roundTrip(1,false,1);
    roundTrip(40000,false,2);
    roundTrip(3500,true,3);
    Thread.currentThread().interrupt();
    try{
      PhraseBatches.send(Collections.singletonList(new LearningFile.Entry("词","ci",2,100)),
          rows->LearningFile.encode(rows,false),bytes->{throw new AssertionError("sent after cancellation");});
      throw new AssertionError("cancellation ignored");
    }catch(InterruptedIOException expected){check(Thread.currentThread().isInterrupted());}
    finally{Thread.interrupted();}
    System.out.println("PhraseBatches: empty, single, 40k + 40k, long rows, retry and cancellation passed");
  }
}
