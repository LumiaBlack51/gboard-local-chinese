"""Offline long-form punctuation probes. No desktop, microphone or personal terms."""
import argparse
import json
from pathlib import Path
import random
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from worker import qwen, recognize

# Synthesize each sentence in a single pass without punctuation or artificial
# pauses. A reference with multiple sentences gets an explicit long break.
PROMPTS = [
    '如果明天下午天气还不错的话我们就可以沿着河边一直往前走到上次大家一起去过的那个小公园里坐一会儿',
    '我想把昨天晚上开会的时候大家提到的几个需要进一步确认的问题整理成一份比较简单的说明发给没有参加会议的同事',
    '虽然这台电脑在运行比较大的模型时偶尔会有一些发热的情况但是只要合理地安排任务就可以减少对其他程序的影响',
    '刚才我发现语音输入有时候会在一句话还没有说完的时候就突然加上一个句号然后等我说完再看就觉得有点奇怪',
    '请你帮我看看能不能在保留原来所有设置的情况下让这个程序只在我需要输入文字的时候才开始加载本地的模型',
    '这几天我一直在考虑应该怎么把手机上已经做好的那套输入法的纠错和学习功能完整地迁移到现在这台笔记本电脑上',
    '因为最近几次在办公室里面开会的时候大家都觉得投影仪的颜色有一点偏暗所以今天早上我专门去检查了一下连接线',
    '我本来打算周末去图书馆找几本关于程序设计的书后来发现学校的图书馆网站上已经有了可以直接在线阅读的电子版',
    '在我们开始写这个编译器的语法分析部分之前最好能够先把词法分析过程中可能遇到的一些边界情况都考虑清楚',
    '我刚刚把上个月收集到的那些测试数据按照不同的日期重新排了一遍才发现之前我们一直以为是网络造成的问题其实跟服务器的时间设置有关',
    '等这次程序运行结束之后麻烦你把最后得到的结果和之前两次实验的结果放在同一张表格里面方便大家明天讨论的时候对照着看',
    '我希望以后每次打开这个工具的时候都能直接回到上一次关闭之前正在编辑的文件所在的位置这样就不用每次都重新去找了',
]
CONTROLS = [
    '我们先去楼下吃饭|下午再来讨论接下来的工作安排',
    '我已经把会议记录发给大家了|明天上午我们在图书馆门口集合',
    '今天的工作已经全部完成了|我打算明天去看看附近的展览',
    '窗外的雨终于停了|我们可以出发去车站了|路上记得带好自己的行李',
]


def synthesize(folder, model):
    from synthesize_terms import load, synthesize as speak
    voice = load(model)
    rng = random.Random(20261220)
    (folder / 'audio').mkdir(parents=True, exist_ok=True)
    for i, prompt in enumerate(PROMPTS + CONTROLS):
        for j, part in enumerate(prompt.split('|')):
            row = dict(wav=f'audio/{i}-{j}.wav', prompt=part, length_scale=rng.uniform(.88, 1.18))
            speak({'huayan': voice}, row, folder)


def recordings(folder):
    for i, prompt in enumerate(PROMPTS + CONTROLS):
        pieces = [b''.join(recognize._wav(folder / f'audio/{i}-{j}.wav'))
                  for j, _ in enumerate(prompt.split('|'))]
        yield prompt, bytes(32000).join(pieces)


def paragraphs(folder):
    """Recombine the long sentences into seeded paragraphs with known breaks."""
    import numpy as np
    rng = random.Random(1219)
    noise = np.random.default_rng(1219)
    data = list(recordings(folder))[:len(PROMPTS)]
    rng.shuffle(data)
    for i in range(3):
        pieces = data[i*4:i*4+4]
        gap = rng.randrange(500, 1100)
        audio = bytes(gap * 32).join(pcm for _, pcm in pieces)
        samples = np.frombuffer(audio, dtype='<i2')
        if i:
            samples = np.clip(samples + noise.normal(0, i*60, samples.size),
                              -32768, 32767).astype('<i2')
        starts, t = [], 0
        for _, pcm in pieces[:-1]:
            t += len(pcm) / 32000
            starts.append([round(t, 3), round(t + gap/1000, 3)])
            t += gap/1000
        yield '|'.join(text for text, _ in pieces), samples.tobytes(), starts


def run(folder, root, grouped):
    from worker import qwen_npu
    from worker.correct import Lexicon
    from worker.technical import open_index
    from worker.review import review_text
    lex = Lexicon(root, technical=open_index())
    model = qwen_npu.open_model(recognize.MODELS / 'qwen-w8', lambda: lex, lambda: None)
    data = paragraphs(folder) if grouped else ((s, p, []) for s, p in recordings(folder))
    for prompt, pcm, breaks in data:
        parts = []
        def segment(data):
            reading = model(data)
            parts.append(dict(seconds=round(len(data)/32000, 3), text=reading.text))
            return reading
        def fail(_):
            raise RuntimeError('unexpected fallback')
        result = qwen.transcript((pcm[i:i+3200] for i in range(0, len(pcm), 3200)),
                                 lambda: segment, recognize.Control(), fail, lexicon=lambda: lex)
        print(json.dumps(dict(prompt=prompt, breaks=breaks, seconds=round(len(pcm)/32000, 3), parts=parts,
                              joined=result.text, default=review_text(lex, result.text).default),
                         ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--synthesize', type=Path, help='Path to zh_CN-huayan-medium.onnx')
    parser.add_argument('--paragraphs', action='store_true')
    args = parser.parse_args()
    if args.synthesize:
        synthesize(args.folder, args.synthesize)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            run(args.folder, Path(tmp), args.paragraphs)
