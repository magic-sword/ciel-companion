"""Token bans for Japanese speech (token_ban.py) and how the evaluator applies them."""
import json
import struct
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

from server.benchmark import token_ban as tb
from server.benchmark import weight_space as w


def gguf(tokens, types):
    """Smallest GGUF header holding a byte-level BPE vocabulary."""
    def text(s):
        b = s.encode('utf-8')
        return struct.pack('<Q', len(b)) + b
    encode = {b: c for c, b in tb.byte_decoder().items()}
    pieces = [''.join(encode[b] for b in t.encode('utf-8')) if isinstance(t, str) else ''.join(encode[b] for b in t)
              for t in tokens]
    kv = [text('tokenizer.ggml.model') + struct.pack('<I', 8) + text('gpt2'),
          text('tokenizer.ggml.tokens') + struct.pack('<IIQ', 9, 8, len(pieces)) + b''.join(text(p) for p in pieces),
          text('tokenizer.ggml.token_type') + struct.pack('<IIQ', 9, 5, len(types)) + struct.pack('<' + 'i' * len(types), *types)]
    return b'GGUF' + struct.pack('<IQQ', 3, 0, len(kv)) + b''.join(kv)


class TokenBanTests(unittest.TestCase):
    def test_foreign_scripts_and_latin_are_split_and_control_tokens_kept(self):
        tokens = ['こんにちは', '없습니다', '惊', '呢', '原木', ' knows', 'Collecting', '<|im_end|>', '123',
                  b'\xea', ' резко', 'シエル', '気持ち']
        types = [1, 1, 1, 1, 1, 1, 1, 3, 1, 1, 1, 1, 1]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'm.gguf'
            path.write_bytes(gguf(tokens, types))
            out = tb.build(path)
        self.assertEqual(sorted(tokens[i] for i in out['script'] if isinstance(tokens[i], str)),
                         sorted(['없습니다', '惊', '呢', ' резко']))
        self.assertIn(9, out['script'])          # a lone Hangul lead byte
        self.assertEqual([tokens[i] for i in out['latin']], [' knows', 'Collecting'])
        self.assertNotIn(7, out['script'] + out['latin'])

    def test_latin_is_banned_only_for_plain_speech(self):
        args = SimpleNamespace(bans={'script': [1, 2], 'latin': [3]})
        self.assertEqual(w.banned_tokens(args, {'category': 'persona'}, []), [1, 2, 3])
        self.assertEqual(w.banned_tokens(args, {'category': 'persona'}, [{'type': 'function'}]), [1, 2])
        self.assertEqual(w.banned_tokens(args, {'category': 'instruction'}, []), [1, 2])
        self.assertEqual(w.banned_tokens(SimpleNamespace(), {'category': 'persona'}, []), [])

    def test_the_payload_carries_the_ban(self):
        seen = []

        def chat(url, payload, remaining):
            seen.append(payload)
            return {'role': 'assistant', 'content': 'はい'}, {'finish_reason': 'stop', 'total_ms': 1}
        case = {'id': 'x', 'category': 'persona', 'messages': [{'role': 'user', 'content': 'やあ'}], 'checks': []}
        args = SimpleNamespace(model='local', temperature=1.0, max_tokens=8, thinking=False, timeout=10,
                               base_url='http://127.0.0.1:8098/v1', bans={'script': [5], 'latin': [6]})
        w.run_case(case, 'system', args, 1, chat)
        self.assertEqual(seen[0]['logit_bias'], [[5, False], [6, False]])
        self.assertNotIn('logit_bias', json.dumps({k: v for k, v in seen[0].items() if k != 'logit_bias'}))


if __name__ == '__main__':
    unittest.main()
