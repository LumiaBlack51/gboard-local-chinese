"""Additional prompts fixed before comparing compression variants. Labels only."""
from synthesize_terms import VOICES

MIXED = [
    ('garbage collector', '后台运行的|garbage collector|需要定期检查'),
    ('virtual memory', '这个系统的|virtual memory|已经快用完了'),
    ('deadlock', '请检查一下线程之间有没有发生|deadlock'),
    ('exception handler', '我们需要在这里加一个|exception handler'),
    ('dependency injection', '这次重构可以试一下|dependency injection'),
    ('binary tree', '我打算把这些数据存到|binary tree|里面'),
    ('unit test', '先写一个|unit test|然后再修改代码'),
    ('memory leak', '怀疑是|memory leak|导致的'),
    ('DNS', '请修改|D N S|配置'),
    ('RAM', '这里的|RAM|够用吗'),
    ('HTML', '我们生成了|H T M L|页面'),
    ('SSD', '我打算升级|S S D|硬盘'),
]
ENGLISH = [
    ('pipeline', 'Please restart the pipeline before the meeting'),
    ('kernel', 'The latest kernel supports this device'),
    ('debugger', 'Open the debugger and check the variable'),
    ('command line', 'Run it from the command line'),
]
ORDINARY = [
    ('下午茶', '我们明天一起去喝下午茶吧'),
    ('天气', '今天的天气还挺不错的'),
    ('garden', 'The garden looks beautiful in the morning'),
    ('shopping list', 'Did you leave the shopping list at home'),
]


def cases():
    for voice, speed in VOICES:
        for n, (target, prompt) in enumerate(MIXED + ENGLISH + ORDINARY, 1):
            clip = f'validation-{voice}-{n:02}'
            yield dict(id=clip, wav=f'audio/{clip}.wav', target=target, spoken=prompt.replace('|', ' '),
                       group='tech' if n <= len(MIXED + ENGLISH) else 'control',
                       voice=voice, length_scale=speed, prompt=prompt)
