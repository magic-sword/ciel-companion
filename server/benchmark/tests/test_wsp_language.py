"""Capture input for the WSP language direction (wsp_language.py)."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

from server.benchmark import wsp_language as wl


class WspLanguageTests(unittest.TestCase):
    def test_tsv_keeps_one_sample_per_line_and_escapes_newlines(self):
        data = {'system': 'シエル', 'pairs': [{'user': 'やあ', 'ja': 'はい\nどうぞ', 'en': 'Yes', 'zh': '是'}],
                'protected': [{'user': '止まって', 'reply': '<tool_call>\n<function=stop_work>\n</function>\n</tool_call>'}]}
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / 'c.json', Path(d) / 'c.tsv'
            src.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            wl.tsv(SimpleNamespace(contrast=src, out=out))
            lines = out.read_text(encoding='utf-8').splitlines()
        self.assertEqual([line.split('\t')[0] for line in lines], ['ja', 'en', 'zh', 'prot'])
        group, prefix, reply = lines[0].split('\t')
        self.assertTrue(prefix.endswith('<|im_start|>assistant\\n<think></think>'))
        self.assertEqual(reply, 'はい\\nどうぞ<|im_end|>')

    def test_the_contrast_file_is_complete(self):
        data = json.loads((Path(wl.__file__).parent / 'weight_space' / 'language-contrast.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(len(data['pairs']), 30)
        for item in data['pairs']:
            self.assertTrue(all(item[k] for k in ('user', 'ja', 'en', 'zh')))
        self.assertTrue(all(item['reply'] for item in data['protected']))


if __name__ == '__main__':
    unittest.main()
