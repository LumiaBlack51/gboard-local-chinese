package local.gboard.updater;

import java.io.*;
import java.util.*;
import java.util.function.Function;

/** Pack validated TSV rows without buffering another full download. */
final class PhraseBatches {
  // Leave headroom below the provider's 512 KiB limit. Even 512 maximum
  // length rows (32 four-byte characters, 128 letters and counters) fit.
  private static final int MAX_BYTES=448*1024, BLOCK_ROWS=512;
  interface Sink {void merge(byte[] payload)throws IOException;}

  static <T> void send(List<T> rows,Function<List<T>,byte[]> encode,Sink sink)throws IOException {
    if(rows.isEmpty())return;
    // Both stored formats include a fixed header, even for an empty list.
    int header=encode.apply(Collections.emptyList()).length;
    ByteArrayOutputStream batch=new ByteArrayOutputStream();
    for(int from=0;from<rows.size();from+=BLOCK_ROWS){
      if(Thread.currentThread().isInterrupted())throw new InterruptedIOException("sync cancelled");
      byte[] block=encode.apply(rows.subList(from,Math.min(rows.size(),from+BLOCK_ROWS)));
      if(block.length>MAX_BYTES)throw new IOException("phrase block too large");
      if(batch.size()+block.length-header>MAX_BYTES){
        sink.merge(batch.toByteArray());
        batch.reset();
      }
      int skip=batch.size()==0?0:header;
      batch.write(block,skip,block.length-skip);
    }
    sink.merge(batch.toByteArray());
  }
}
