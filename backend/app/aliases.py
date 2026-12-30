"""Nicknames and initials people say, and the name the map uses. Matched as whole words, ignoring case."""
import re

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
