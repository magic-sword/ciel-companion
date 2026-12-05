"""Build token ban lists for Japanese speech from a GGUF vocabulary (standard library only).

`script`: normal tokens holding characters Japanese does not use (Hangul and jamo, Han characters
outside CP932, Cyrillic, Thai, Arabic, Hebrew, Devanagari, Bopomofo, a few Chinese-only particles),
plus byte pieces that can only start such characters (UTF-8 lead bytes 0xEA-0xED). Safe for any request.
`latin`: normal tokens holding an ASCII letter. Only for plain speech, never for tool calls or JSON.
Control and user-defined tokens (end of turn, tool markers) are never listed.

python -B -m server.benchmark.token_ban <first.gguf> <out.json>
"""
import hashlib
import json
import re
import struct
import sys
from pathlib import Path

FOREIGN = re.compile('[가-힯ᄀ-ᇿ㄰-㆏Ѐ-ӿ฀-๿'
                     '؀-ۿ֐-׿ऀ-ॿ㄀-ㄯ]|[呢嗯吗们]')
LATIN = re.compile('[A-Za-z]')
NORMAL = 1


def byte_decoder():
    """Inverse of the GPT-2 byte-to-unicode table used by byte-level BPE vocabularies."""
    bs = list(range(ord('!'), ord('~') + 1)) + list(range(ord('¡'), ord('¬') + 1)) + list(range(ord('®'), ord('ÿ') + 1))
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return {chr(c): b for b, c in zip(bs, cs)}


def read_vocab(path):
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    formats = {0: 'B', 1: 'b', 2: 'H', 3: 'h', 4: 'I', 5: 'i', 6: 'f', 7: '?', 10: 'Q', 11: 'q', 12: 'd'}
    with open(path, 'rb') as f:
        if f.read(4) != b'GGUF':
            raise ValueError('Not a GGUF file')
        _, _, count = struct.unpack('<IQQ', f.read(20))

        def text():
            n, = struct.unpack('<Q', f.read(8))
            return f.read(n).decode('utf-8', 'replace')

        def value(kind):
            if kind == 8:
                return text()
            if kind == 9:
                item, n = struct.unpack('<IQ', f.read(12))
                if item == 8:
                    return [text() for _ in range(n)]
                return list(struct.unpack('<' + formats[item] * n, f.read(sizes[item] * n)))
            return struct.unpack('<' + formats[kind], f.read(sizes[kind]))[0]

        found = {}
        for _ in range(count):
            key = text()
            kind, = struct.unpack('<I', f.read(4))
            v = value(kind)
            if key in ('tokenizer.ggml.model', 'tokenizer.ggml.tokens', 'tokenizer.ggml.token_type', 'general.name'):
                found[key] = v
    if found.get('tokenizer.ggml.model') != 'gpt2':
        raise ValueError('Only byte-level BPE (gpt2) vocabularies are supported')
    return found


def build(path):
    found = read_vocab(path)
    decode = byte_decoder()
    script, latin = [], []
    for i, (token, kind) in enumerate(zip(found['tokenizer.ggml.tokens'], found['tokenizer.ggml.token_type'])):
        if kind != NORMAL:
            continue
        try:
            raw = bytes(decode[c] for c in token)
        except KeyError:
            continue
        piece = raw.decode('utf-8', 'ignore')
        han = any('一' <= c <= '鿿' and not c.encode('cp932', 'ignore') for c in piece)
        if FOREIGN.search(piece) or han or any(0xEA <= b <= 0xED for b in raw):
            script.append(i)
        elif LATIN.search(piece):
            latin.append(i)
    return {'model': found.get('general.name'), 'source': Path(path).name,
            'vocab': len(found['tokenizer.ggml.tokens']), 'script': script, 'latin': latin}


def main():
    source, out = sys.argv[1], Path(sys.argv[2])
    result = build(source)
    out.write_text(json.dumps(result))
    print(json.dumps({'model': result['model'], 'vocab': result['vocab'], 'script': len(result['script']),
                      'latin': len(result['latin']), 'sha256': hashlib.sha256(out.read_bytes()).hexdigest()}))


if __name__ == '__main__':
    main()
