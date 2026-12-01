# -*- coding: utf-8 -*-
"""Build block_members.json from local concept and broad-index constituent CSVs."""
import argparse
import csv
import glob
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
DEFAULT_OUT = os.path.join(HERE, 'block_members.json')
CODE_RE = re.compile(r'^\d{6}$')


def stock_code(value):
    code = str(value or '').strip().split('.')[0]
    return code if CODE_RE.match(code) else None


def read_rows(path):
    with open(path, 'r', encoding='utf-8-sig', newline='') as fp:
        yield from csv.DictReader(fp)


def build(root):
    blocks = {}

    def add(name, code):
        code = stock_code(code)
        name = str(name or '').strip()
        if name and code:
            blocks.setdefault(name, set()).add(code)

    concept_dir = os.path.join(root, 'concept_data_new', 'constituents')
    concept_files = sorted(glob.glob(os.path.join(concept_dir, '*_constituents.csv')))
    if not concept_files:
        raise FileNotFoundError('未找到概念成分文件：%s' % concept_dir)
    for path in concept_files:
        filename = os.path.basename(path)
        name = filename[:-len('_constituents.csv')].rsplit('_', 1)[0]
        for row in read_rows(path):
            add(name, row.get('con_code'))

    index_dir = os.path.join(root, 'index_data', '_index_constituents')
    index_files = sorted(glob.glob(os.path.join(index_dir, '*_constituents.csv')))
    for path in index_files:
        for row in read_rows(path):
            add(row.get('指数名称'), row.get('成分券代码'))

    ordered = {name: sorted(blocks[name]) for name in sorted(blocks)}
    codes = {}
    for name, members in ordered.items():
        for code in members:
            codes.setdefault(code, []).append(name)
    codes = {code: codes[code] for code in sorted(codes)}
    return {'blocks': ordered, 'codes': codes}, len(concept_files), len(index_files)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', default=DEFAULT_ROOT)
    parser.add_argument('--out', default=DEFAULT_OUT)
    args = parser.parse_args()
    data, concept_count, index_count = build(args.root)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    temp = args.out + '.tmp'
    with open(temp, 'w', encoding='utf-8') as fp:
        json.dump(data, fp, ensure_ascii=False, separators=(',', ':'))
    os.replace(temp, args.out)
    edges = sum(len(v) for v in data['blocks'].values())
    print('block_members: %d blocks, %d stocks, %d edges' %
          (len(data['blocks']), len(data['codes']), edges))
    print('sources: %d concept files, %d broad-index files' % (concept_count, index_count))
    print('output: %s (%.1f MB)' % (args.out, os.path.getsize(args.out) / 1e6))


if __name__ == '__main__':
    main()
