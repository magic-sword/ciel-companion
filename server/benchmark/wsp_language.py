"""Japanese-speech direction for Qwen4 by weight-space programming (WSP).

tsv        contrast JSON -> capture input for wsp_capture.cpp (group, prefix, reply)
direction  capture sums/rows -> per-layer direction d, input mean, protected basis and a report
edit       write a candidate GGUF part: W' = W + alpha d k^T / (mu^T k) on one attention output (stored F32)

The capture runs the same llama.cpp release as the serving image on CPU. Candidates are built from the
unedited base every time; the control is the same tensor dequantized to F32 with no delta.
"""
import argparse
import hashlib
import json
from pathlib import Path

PREFIX = '<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{user}<|im_end|>\n<|im_start|>assistant\n<think></think>'


def escape(s):
    return s.replace('\\', '\\\\').replace('\n', '\\n').replace('\t', ' ')


def tsv(args):
    data = json.loads(Path(args.contrast).read_text(encoding='utf-8'))
    lines = []
    for item in data['pairs']:
        prefix = PREFIX.format(system=data['system'], user=item['user'])
        for group in ('ja', 'en', 'zh'):
            lines.append('\t'.join((group, escape(prefix), escape(item[group] + '<|im_end|>'))))
    for item in data['protected']:
        prefix = PREFIX.format(system=data['system'], user=item['user'])
        lines.append('\t'.join(('prot', escape(prefix), escape(item['reply'] + '<|im_end|>'))))
    Path(args.out).write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps({'lines': len(lines), 'sha256': hashlib.sha256(Path(args.out).read_bytes()).hexdigest()}))


def load_capture(folder):
    import numpy as np
    folder = Path(folder)
    summary = json.loads((folder / 'summary.json').read_text())

    def mean(name, groups):
        info = summary['tensors'][name]
        total = sum(np.fromfile(folder / f'{name}.{g}.sum.f32', dtype=np.float32).astype(np.float64) for g in groups)
        return total / sum(info['tokens'][g] for g in groups)

    def rows(name):
        width = summary['tensors'][name]['width']
        data = np.fromfile(folder / f'{name}.rows.f32', dtype=np.float32).reshape(-1, width)
        groups = [line.split('\t')[0] for line in (folder / f'{name}.rows.tsv').read_text().splitlines()]
        return data, np.array(groups)
    return summary, mean, rows


def stream_mean(v, hc=4):
    return v.reshape(hc, -1).mean(0)


def direction(args):
    """Per-layer Japanese-minus-foreign direction on the stream-mean residual, and the edit key for one layer."""
    import numpy as np
    summary, mean, rows = load_capture(args.capture)
    layers = []
    for name in sorted((n for n in summary['tensors'] if n.startswith('l_last-')), key=lambda n: int(n.split('-')[1])):
        ja, en, zh = (stream_mean(mean(name, [g])) for g in ('ja', 'en', 'zh'))
        d_en, d_zh = ja - en, ja - zh
        d = ja - (en + zh) / 2
        layers.append({'layer': int(name.split('-')[1]), 'norm_d': float(np.linalg.norm(d)),
                       'norm_ja_mean': float(np.linalg.norm(ja)),
                       'cos_en_zh': float(d_en @ d_zh / np.linalg.norm(d_en) / np.linalg.norm(d_zh))})
    report = {'capture': summary, 'layers': layers}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for layer in args.layer or []:
        name = f'l_last-{layer}'
        ja = stream_mean(mean(name, ['ja']))
        d = ja - (stream_mean(mean(name, ['en'])) + stream_mean(mean(name, ['zh']))) / 2
        x, groups = rows(f'attn_gated-{layer}')
        speech = np.isin(groups, ['ja', 'en', 'zh'])
        mu = x[speech].mean(0).astype(np.float64)
        prot = x[groups == 'prot'].astype(np.float64)
        # Protected basis: leading right singular vectors of the protected inputs (uncentred).
        _, s, vt = np.linalg.svd(prot, full_matrices=False)
        energy = np.cumsum(s ** 2) / np.sum(s ** 2)
        r = int(np.searchsorted(energy, args.protect_energy) + 1)
        q = vt[:r].T
        k = mu - q @ (q.T @ mu)
        denom = float(mu @ k)
        if not np.isfinite(denom) or denom <= 1e-6 * float(mu @ mu):
            raise SystemExit(f'layer {layer}: denominator {denom} too small')
        act = (x.astype(np.float64) @ k) / denom
        report[f'layer_{layer}'] = {
            'norm_d': float(np.linalg.norm(d)), 'protect_rank': r, 'mu_t_k_over_mu_t_mu': denom / float(mu @ mu),
            'activation': {g: {'mean': float(act[groups == g].mean()), 'p10': float(np.percentile(act[groups == g], 10)),
                               'p90': float(np.percentile(act[groups == g], 90))} for g in ('ja', 'en', 'zh', 'prot')}}
        np.save(out / f'd-{layer}.npy', d)
        np.save(out / f'k-{layer}.npy', k / denom)  # so that delta = alpha * d (k / mu^T k)^T
    (out / 'direction.json').write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k != 'capture'}, indent=1))


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(8 << 20), b''):
            h.update(block)
    return h.hexdigest()


def edit(args):
    """Copy one GGUF part and rewrite blk.<layer>.attn_output.weight (Q8_0) as Q8_0(W + alpha d k^T)."""
    import numpy as np
    from gguf import GGUFReader, GGMLQuantizationType
    from gguf.quants import dequantize, quantize
    src, dst = Path(args.part), Path(args.out)
    if dst.exists():
        raise SystemExit('Output exists; candidates are always built from the base')
    reader = GGUFReader(src)
    name = f'blk.{args.layer}.attn_output.weight'
    tensor = next(t for t in reader.tensors if t.name == name)
    if tensor.tensor_type != GGMLQuantizationType.Q8_0:
        raise SystemExit(f'{name} is {tensor.tensor_type.name}, expected Q8_0')
    raw = np.array(tensor.data)  # [2048 rows (output), 4096/32 blocks * 34 bytes]
    w = dequantize(raw, GGMLQuantizationType.Q8_0).astype(np.float64)  # [out=2048, in=4096]
    if not np.array_equal(quantize(w.astype(np.float32), GGMLQuantizationType.Q8_0), raw):
        raise SystemExit('Q8_0 round trip of the unedited tensor is not byte-identical')
    d = np.load(Path(args.direction) / f'd-{args.layer}.npy')
    k = np.load(Path(args.direction) / f'k-{args.layer}.npy')
    if w.shape != (d.size, k.size):
        raise SystemExit(f'shape {w.shape} does not match d {d.size} x k {k.size}')
    delta = args.alpha * np.outer(d, k)
    new = quantize((w + delta).astype(np.float32), GGMLQuantizationType.Q8_0)
    if new.shape != raw.shape:
        raise SystemExit('Quantized size changed')
    applied = dequantize(new, GGMLQuantizationType.Q8_0).astype(np.float64) - w
    if not np.all(np.isfinite(applied)):
        raise SystemExit('Non-finite values')
    offset = tensor.data_offset
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(src, 'rb') as f, open(dst, 'wb') as g:
        for block in iter(lambda: f.read(8 << 20), b''):
            g.write(block)
    with open(dst, 'r+b') as g:
        g.seek(offset)
        g.write(new.tobytes())
    # Every byte outside the tensor must match the base.
    size = raw.nbytes
    with open(src, 'rb') as f, open(dst, 'rb') as g:
        pos = 0
        for a in iter(lambda: f.read(8 << 20), b''):
            b = g.read(len(a))
            n = len(a)
            lo, hi = max(pos, offset), min(pos + n, offset + size)
            if lo < hi:
                a, b = a[:lo - pos] + a[hi - pos:], b[:lo - pos] + b[hi - pos:]
            if a != b:
                raise SystemExit('Bytes outside the edited tensor differ')
            pos += n
        if g.read(1):
            raise SystemExit('Candidate is longer than the base')
    mu_dir = k / np.linalg.norm(k)
    manifest = {'base_part': src.name, 'base_sha256': sha256(src), 'candidate_sha256': sha256(dst), 'tensor': name,
                'type': 'Q8_0', 'shape': list(w.shape), 'layer': args.layer, 'alpha': args.alpha,
                'direction_dir': str(args.direction),
                'direction_sha256': {f: sha256(Path(args.direction) / f) for f in (f'd-{args.layer}.npy', f'k-{args.layer}.npy')},
                'norm_w': float(np.linalg.norm(w)), 'norm_delta_requested': float(np.linalg.norm(delta)),
                'norm_delta_applied': float(np.linalg.norm(applied)),
                'rounding_error': float(np.linalg.norm(applied - delta)),
                'applied_along_key': float(np.linalg.norm(applied @ mu_dir)),
                'requested_along_key': float(np.linalg.norm(delta @ mu_dir)),
                'changed_blocks': int(np.sum(np.any(new.reshape(-1, 34) != raw.reshape(-1, 34), axis=1))),
                'bytes_outside_tensor_identical': True}
    Path(str(dst) + '.json').write_text(json.dumps(manifest, indent=2))
    print(json.dumps(manifest, indent=1))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='cmd', required=True)
    t = sub.add_parser('tsv')
    t.add_argument('contrast')
    t.add_argument('out')
    d = sub.add_parser('direction')
    d.add_argument('capture')
    d.add_argument('out')
    d.add_argument('--layer', type=int, action='append')
    d.add_argument('--protect-energy', type=float, default=0.9)
    e = sub.add_parser('edit')
    e.add_argument('part')
    e.add_argument('out')
    e.add_argument('--direction', required=True)
    e.add_argument('--layer', type=int, required=True)
    e.add_argument('--alpha', type=float, required=True)
    args = p.parse_args()
    {'tsv': tsv, 'direction': direction, 'edit': edit}[args.cmd](args)


if __name__ == '__main__':
    main()
