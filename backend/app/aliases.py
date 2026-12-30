"""Nicknames and initials people say, and the name the map uses. Matched as whole words, ignoring case."""
import re
from difflib import SequenceMatcher

_NAMES = {
    # "Mac D", "MCD", "McDee", and a corrected "MC Mac D"
    "McDonald's": r"(?:mc?\s+)?(?:mac|mc|mack|mak)[\s-]*(?:dee|de|d|donald'?s?)(?:'?s)?|maccas",
    'KFC': r'k\s*f\s*c|kentucky(?: fried chicken)?',
    "Domino's": r"domino'?s?(?=$|\s)",
    'Burger King': r'b\s?k(?=$)|burgerking',
    'Pizza Hut': r'pizzahut',
    'Starbucks': r'star\s+bucks|sbux|starbuck',
    'Cafe Coffee Day': r'c\s*c\s*d|coffee day',
    'Dunkin': r"dunkin'?\s*(?:donuts?|doughnuts?)",
    'Baskin Robbins': r'baskin(?:\s*robb?ins?)?',
    'DMart': r'd[\s-]+mart|dee mart',
    'State Bank of India': r's\s*b\s*i|state bank(?! of)',
    'Punjab National Bank': r'p\s*n\s*b',
    'Bank of Baroda': r'b\s*o\s*b',
    'Decathlon': r'decath?a?lon',
}
_RX = [(name, re.compile(rf"(?<![\w'])(?:{rx})(?![\w'])", re.I)) for name, rx in _NAMES.items()]


def expand(text):
    """Replace a nickname with the full name: "mac d" becomes "McDonald's"."""
    for name, rx in _RX:
        if name.lower() not in text.lower():
            text = rx.sub(name, text)
    return text


def only_brand(text, is_generic):
    """"a McDonald's restaurant" is just "McDonald's" to a map search."""
    for name in _NAMES:
        at = text.lower().find(name.lower())
        if at >= 0 and is_generic(text[:at] + ' ' + text[at + len(name):]):
            return name
    return text


# ---------- names that sound alike: speech typing hears "Mac D" as "Mugdi" or "Megdi" ----------
_POPULAR = {n: [n] for n in '''Subway|Taco Bell|Haldiram's|Barbeque Nation|Wow Momo|Chaayos|Chai Point|Third Wave Coffee|Blue Tokai|
Burger Singh|Behrouz Biryani|Paradise Biryani|Saravana Bhavan|Adyar Ananda Bhavan|Bikanervala|Theobroma|Social|Big Bazaar|
Reliance Fresh|Reliance Digital|Reliance Smart|Spencer's|Croma|Vijay Sales|Nature's Basket|Ratnadeep|Westside|Pantaloons|Lifestyle|
Shoppers Stop|Max Fashion|Zudio|Zara|H&M|Bata|Lenskart|Titan|Tanishq|Apollo Pharmacy|MedPlus|HDFC Bank|ICICI Bank|Axis Bank|
Kotak Mahindra Bank|Canara Bank|Yes Bank|IndusInd Bank|PVR|INOX|Indian Oil|Bharat Petroleum|Hindustan Petroleum'''.replace('\n', '').split('|')}
_POPULAR |= {n: [n] for n in _NAMES}
_POPULAR["McDonald's"] += ['macd', 'macdonald']
_POPULAR['KFC'] += ['kefsi', 'kayefsi']
_POPULAR['Cafe Coffee Day'] += ['sisidi', 'coffee day']
_POPULAR['DMart'] += ['dimart']
_POPULAR['State Bank of India'] += ['esbiai', 'state bank']
_SOUND = str.maketrans(dict(zip('cqgzjdbvw', 'kkksstpff')) | dict.fromkeys('aeiouhy'))
_REPEAT, _OTHER = re.compile(r'(.)\1+'), re.compile(r'[^a-z]')


def _letters(s):
    return _OTHER.sub('', s.lower())


def _skeleton(s):
    """Consonants only, with similar sounds merged: Mac D, Mugdi and Megdi all become "mkt"."""
    s = _letters(s).replace('ph', 'f').replace('x', 'ks').replace('ce', 'se').replace('ci', 'si').replace('cy', 'sy')
    return _REPEAT.sub(r'\1', s.translate(_SOUND))


def sound(a, b):
    """How alike two names sound, 0 to 1."""
    x, y = _letters(a), _letters(b)
    if min(len(x), len(y)) < 3:
        return 0.0
    k, m = _skeleton(a), _skeleton(b)
    spelled = SequenceMatcher(None, x, y).ratio()
    if len(k) >= 3 and k == m:
        return 0.85 + 0.15 * spelled
    heard = SequenceMatcher(None, k, m).ratio() if min(len(k), len(m)) >= 4 else 0.0
    return 0.5 * spelled + 0.5 * heard if heard else spelled * 0.9


def sounds_like(text, names=(), least=0.72, most=3):
    """Well-known names, and any others given, that sound like the text. Best first."""
    pool = {**{n: [n] for n in names if n}, **_POPULAR}
    scored = sorted(((max(sound(text, f) for f in forms), n) for n, forms in pool.items()), reverse=True)
    return [n for s, n in scored if s >= least][:most]


def form_starting(text):
    """While someone is still typing: "mac" may become "Mac D"."""
    x = _letters(text)
    return [n for n, forms in _POPULAR.items() if len(x) >= 3 and any(_letters(f).startswith(x) for f in forms)][:3]
