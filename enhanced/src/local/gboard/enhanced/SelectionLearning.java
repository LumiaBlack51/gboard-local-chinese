package local.gboard.enhanced;

import android.content.Context;
import java.util.*;

/** Local choices are independent of immutable/max-merged import frequencies. */
public final class SelectionLearning {
  static LearningStore.View lookup(Context context,String raw){
    try{
      LearningStore.View view=LearningStore.lookup(context,raw);
      view.rows.sort((a,b)->{
        boolean ap=a.word.equals(view.preferred),bp=b.word.equals(view.preferred);
        if(ap!=bp)return ap?-1:1;
        if(a.count!=b.count)return Integer.compare(b.count,a.count);
        return a.word.compareTo(b.word);
      });
      return view;
    }catch(java.io.IOException error){return LearningStore.View.EMPTY;}
  }
  public static String preferred(Context context,String raw){
    try{return LearningStore.preferred(context,raw);}catch(java.io.IOException error){return "";}
  }
  public static List<LearningFile.Entry> match(Context context,String raw){return lookup(context,raw).rows;}
  public static void record(Context context,String raw,String word){
    try{LearningStore.record(context,raw,word);}catch(java.io.IOException error){android.util.Log.e("LocalChinese","Selection aggregate unavailable",error);}
  }
}
