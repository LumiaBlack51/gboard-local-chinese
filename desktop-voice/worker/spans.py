"""Token boundaries and protected spans shared by learning and correction."""
import re
from .vocabulary import HAN

TOKEN = re.compile(HAN + r"|[A-Za-z]+(?:['’][A-Za-z]+)*")
PROTECTED = re.compile(
    r"(?i)`[^`\n]+`|(?:https?://|www\.)[a-z0-9._~:/?#@!$&'()*+,;=%-]+|"
    r"[\w.+-]+@[A-Za-z0-9.-]+|[a-z0-9_.-]*\d[a-z0-9_.:/+-]*|"
    r"[a-z]+(?:[._/+-][a-z]+)+|[a-z]+[+#]+|[一二三四五六七八九十百千万亿〇零不未没无别否]"
    r"|\b(?:no|not|never|none|nothing|without|zero|one|two|three|four|five|six|seven|eight|nine|ten)\b")
