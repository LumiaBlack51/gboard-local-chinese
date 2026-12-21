"""Convert short Latin phrases to IPA, with no audio synthesis or playback."""
import ctypes as c
from functools import lru_cache
import re
import threading

_lock = threading.Lock()


@lru_cache(maxsize=1)
def _native():
    lib = c.CDLL('libespeak-ng.so.1')
    lib.espeak_Initialize.argtypes = [c.c_int, c.c_int, c.c_char_p, c.c_int]
    lib.espeak_SetVoiceByName.argtypes = [c.c_char_p]
    lib.espeak_TextToPhonemes.argtypes = [c.POINTER(c.c_char_p), c.c_int, c.c_int]
    lib.espeak_TextToPhonemes.restype = c.c_char_p
    # Synchronous, do not exit the host if language data is missing.
    if lib.espeak_Initialize(2, 0, None, 0x8000) <= 0 or lib.espeak_SetVoiceByName(b'en-us'):
        raise OSError('eSpeak NG English data unavailable')
    return lib


@lru_cache(maxsize=512)
def ipa(text):
    """One ASCII phrase, no embedded speech commands, SSML or punctuation."""
    if not re.fullmatch('[a-zA-Z ]{1,64}', text):
        return ''
    with _lock:
        lib = _native()
        source = c.c_char_p(text.encode('ascii'))
        value = lib.espeak_TextToPhonemes(c.byref(source), 1, 2)  # UTF8, IPA
        if not value:
            return ''
        return re.sub(r'[\sˈˌː͡]', '', value.decode()).replace('ɚ', 'əɹ').replace('ɝ','ɜɹ')


# Coarse articulatory groups tolerate accents and stop voicing. Ranking also
# uses unmodified IPA and spelling to disambiguate these deliberately lossy keys.
_GROUP = str.maketrans({ch: group for group, letters in {
    'a':'aɛəɜɐɑᵻæeɪiuʊoʌɔɒ', 'p':'pb', 't':'tdɾ', 'k':'kɡg', 'f':'fv',
    's':'szθð', 'x':'ʃʒ', 'n':'ŋn', 'r':'ɹɻr',
}.items() for ch in letters})


def loose(phone):
    return re.sub('a+', 'a', phone.translate(_GROUP))
