package android.util;

import java.io.*;
import java.nio.file.*;

/** Single-process test double with controllable write completion. */
public final class AtomicFile {
  public static volatile int reads,localReads,writes,failures,dropped;
  public static volatile Runnable onWrite;
  private final File file,tmp;
  public AtomicFile(File file){this.file=file;tmp=new File(file+".new");}
  public File getBaseFile(){return file;}
  public FileInputStream openRead()throws IOException {
    if(file.getName().equals("shared-learning.tsv"))reads++;else localReads++;
    return new FileInputStream(file);
  }
  public FileOutputStream startWrite()throws IOException {
    if(failures>0){failures--;throw new IOException("injected write failure");}
    return new FileOutputStream(tmp);
  }
  public void finishWrite(FileOutputStream out)throws IOException {
    writes++;Runnable hook=onWrite;if(hook!=null)hook.run();
    out.close();
    if(dropped>0){dropped--;tmp.delete();return;}
    Files.move(tmp.toPath(),file.toPath(),StandardCopyOption.REPLACE_EXISTING);
  }
  public void failWrite(FileOutputStream out)throws IOException {out.close();tmp.delete();}
}
