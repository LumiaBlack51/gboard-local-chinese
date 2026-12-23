package local.gboard.enhanced;

import java.io.*;
import java.nio.file.Files;
import java.util.*;

public class VoiceEditsTest {
    static final String BEFORE="现在用测试语境里的星乔切换这个功能。", AFTER=BEFORE.replace("星乔","星桥");
    static void check(boolean ok){if(!ok)throw new AssertionError();}
    public static void main(String[] args)throws Exception{
        VoiceEdits e=new VoiceEdits(new File(args[0]));
        if(args.length>1){
            if(args[1].equals("import")){
                check(e.receive(System.in)==1);
                check(e.review(BEFORE).automatic);
                check(e.learn(AFTER,BEFORE));
                check(e.review(BEFORE)==null);
            }else{
                check(e.learn(BEFORE,AFTER));
            }
            System.out.write(e.export());System.out.flush();return;
        }
        check(e.review(BEFORE)==null);
        check(e.learn(BEFORE,AFTER));
        check(!e.review(BEFORE).automatic);
        check(e.review(BEFORE).text.equals(AFTER));
        check(e.learn(BEFORE,AFTER));
        check(e.review(BEFORE).automatic);
        check(e.review("星乔同学参加了会议。")==null);
        check(e.learn(AFTER,BEFORE));
        check(e.review(BEFORE)==null);
        check(e.learn(BEFORE,AFTER));
        check(!e.review(BEFORE).automatic);
        check(e.learn(BEFORE,AFTER));
        check(e.review(BEFORE).automatic);
        check(!e.learn("看看我","看看我吧"));
        check(!e.learn("看看我","看看"));
        check(!e.learn("请测试 foo_bar。","请测试 bar_bar。"));
        check(!e.learn("请访问 https://test.org","请访问 https://other.org"));
        check(!e.learn("邮箱 me@site.org","邮箱 you@site.org"));
        check(!e.learn("额度 3.1mg","额度 5.1mg"));
        check(!e.learn("我不去","我想去"));
        check(!e.learn("开始","结束"));
        check(!e.learn("这是\n测试","这是\n另测"));
        check(e.learn("这个 sky kid 好用。","这个 SkyKit 好用。"));
        check(e.review("这个 sky kid 好用。").text.equals("这个 SkyKit 好用。"));
        check(e.review("这个 sky kids 好用。")==null);
        check(!new String(Files.readAllBytes(new File(e.dir,"own.tsv").toPath()),"UTF-8").contains("测试语境"));
    }
}
