"""Resolve explicit cast identities before shorter overlapping names."""
import re
from collections import defaultdict


def names_in_scene(text, registry):
    candidates = []
    aliases = defaultdict(set)
    for code, card in registry.items():
        if card.get('правила') or card.get('rules'):
            continue
        name = str(card.get('имя') or card.get('name') or '').split(',')[0].strip().casefold()
        words = re.findall(r'[а-яёa-z]+', name)
        if not words:
            continue
        pattern = r'(?<!\w)' + r'\s+'.join(re.escape(w) + r'[а-яё]{0,3}' for w in words) + r'(?!\w)'
        for match in re.finditer(pattern, text.casefold()):
            candidates.append((match.start(), match.end(), code))
        for word in words:
            if len(word) >= 4:
                aliases[word].add(code)
    # Match the complete qualified identity before the embedded forename.
    chosen = []
    for start,end,code in sorted(candidates,key=lambda x: (-(x[1]-x[0]),x[0])):
        if not any(start < b and end > a for a,b,_ in chosen):
            chosen.append((start,end,code))
    for word,codes in aliases.items():
        if len(codes)!=1:
            continue
        code=next(iter(codes))
        for match in re.finditer(r'(?<!\w)'+re.escape(word)+r'[а-яё]{0,3}(?!\w)',text.casefold()):
            start,end=match.span()
            if not any(start < b and end > a for a,b,_ in chosen):
                chosen.append((start,end,code))
    return list(dict.fromkeys(code for _,_,code in sorted(chosen)))
