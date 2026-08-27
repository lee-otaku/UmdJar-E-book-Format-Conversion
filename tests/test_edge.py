#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""边界场景测试：硬换行、无章节信息、GBK 容错、纯文本 JAR。"""
import os
import struct
import sys
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ebook_converter import (
    parse_umd, parse_jar, text_to_paragraphs, decode_umd_text,
    _looks_hard_wrapped, convert_file,
)

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'samples')

from make_samples import umd_func, umd_data


def build_umd_hardwrap():
    """无章节信息 + 硬换行文本：应按'第X章'标题切分并合并断行。"""
    text = '''第一章 断行的世界
　　这是一段被手机屏幕宽度强制断行的文字，每一行都
不太长，而且大多不以句号结尾。转换器应当把这些
断行智能地合并回完整的段落，恢复作者原本的意图。
　　这是第二段。虽然第二行的长度比第一行短了很多，
但仍然属于同一个段落的延续部分，不能贸然分开。
第二章 段落的边界
　　当上一行以句末标点结尾时，下一行就应当开启新
的段落。这是新段落的第一行，它以句号结束。
　　新段落开始。'''
    rand_content = 0x11112222
    parts = [
        b'\x89\x9b\x9a\xde', b'\x0d\x0a\x1a\x0a',
        umd_func(0x01, bytes([0x01])),
        umd_func(0x02, '断行测试书'.encode('utf-16-le')),
        umd_func(0x03, '断行作者'.encode('utf-16-le')),
        umd_data(rand_content, zlib.compress(text.encode('utf-16-le'))),
        b'\x0d\x0a\x1a\x0a',
    ]
    path = os.path.join(OUT, '断行测试书.umd')
    with open(path, 'wb') as f:
        f.write(b''.join(parts))
    return path


def build_umd_gbk():
    """非标准 GBK 编码 UMD：解码容错测试。"""
    text = ('第一章 编码异常的书\n'
            '　　这本书的制作工具没有遵守规范，正文使用 GBK 编码。\n'
            '　　转换器应当通过评分机制识别出正确的编码。\n')
    rand_content = 0x33334444
    parts = [
        b'\x89\x9b\x9a\xde', b'\x0d\x0a\x1a\x0a',
        umd_func(0x01, bytes([0x01])),
        umd_func(0x02, 'GBK编码书'.encode('gb18030')),
        umd_func(0x03, 'GBK作者'.encode('gb18030')),
        umd_data(rand_content, zlib.compress(text.encode('gb18030'))),
        b'\x0d\x0a\x1a\x0a',
    ]
    path = os.path.join(OUT, 'GBK编码书.umd')
    with open(path, 'wb') as f:
        f.write(b''.join(parts))
    return path


def build_jar_txt():
    """纯 TXT 章节 JAR（无 HTML）。"""
    path = os.path.join(OUT, '纯文本JAR测试.jar')
    manifest = ('Manifest-Version: 1.0\n'
                'MIDlet-Name: 纯文本JAR测试\n'
                'MIDlet-Vendor: 文本坊\n')
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('META-INF/MANIFEST.MF', manifest)
        zf.writestr('1.txt', '第一章 纯文本\n　　这是纯文本章节。\n'
                   '这一章没有 HTML 标签。\n')
        zf.writestr('2.txt', '第二章 继续阅读\n　　内容第二段。\n')
    return path


def main():
    failures = []

    # ---- 硬换行合并 ----
    p = build_umd_hardwrap()
    book = parse_umd(open(p, 'rb').read())
    ch = book.chapters
    print(f'[硬换行] {len(ch)} 章:', [c.title for c in ch])
    if len(ch) != 2:
        failures.append('硬换行：章节数错误')
    paras = [b for k, b in ch[0].blocks if k == 'p']
    print('  段落数:', len(paras))
    for para in paras:
        print('   ·', para[:50] + ('…' if len(para) > 50 else ''))
    if len(paras) != 2:
        failures.append(f'硬换行：段落数应为 2，实际 {len(paras)}')
    if not paras[0].endswith('恢复作者原本的意图。'):
        failures.append('硬换行：第一段未正确合并')
    if not paras[1].endswith('不能贸然分开。'):
        failures.append('硬换行：第二段未正确合并')
    paras2 = [b for k, b in ch[1].blocks if k == 'p']
    if len(paras2) != 2 or not paras2[0].endswith('它以句号结束。'):
        failures.append('硬换行：句末分段失败')

    # ---- GBK 容错 ----
    p = build_umd_gbk()
    book = parse_umd(open(p, 'rb').read())
    print(f'[GBK] 标题: {book.title!r}, 作者: {book.author!r}, '
          f'{len(book.chapters)} 章')
    if book.title != 'GBK编码书' or book.author != 'GBK作者':
        failures.append(f'GBK：元数据解码错误 {book.title!r}')
    all_paras = [b for k, b in book.chapters[0].blocks if k == 'p']
    if not any('评分机制' in x for x in all_paras):
        failures.append(f'GBK：正文解码错误 {all_paras!r}')

    # ---- 纯文本 JAR ----
    p = build_jar_txt()
    book = parse_jar(p)
    print(f'[TXT-JAR] {book.title!r} {len(book.chapters)} 章:',
          [c.title for c in book.chapters])
    if len(book.chapters) != 2:
        failures.append(f'TXT-JAR：章节数错误 {len(book.chapters)}')
    if book.chapters[0].title != '第一章 纯文本':
        failures.append(f'TXT-JAR：首段标题提升失败 {book.chapters[0].title!r}')
    t = [b for k, b in book.chapters[0].blocks if k == 'p']
    print('  段落:', t)
    if not any('HTML 标签' in x for x in t):
        failures.append('TXT-JAR：正文缺失')
    if any('第一章' in x for x in t):
        failures.append('TXT-JAR：标题段落未从正文移除')

    # ---- 无效文件 ----
    for desc, fn in [
        ('垃圾字节', lambda: parse_umd(b'\x00' * 100)),
        ('坏魔数', lambda: parse_umd(b'\x89\x9b\x9a\xdf' + b'\x00' * 100)),
    ]:
        try:
            fn()
            failures.append(f'无效文件（{desc}）未报错')
        except ValueError as e:
            print(f'[无效文件] {desc}: 正确报错 -> {e}')

    # ---- 转换端到端 ----
    for src in ['断行测试书.umd', 'GBK编码书.umd', '纯文本JAR测试.jar']:
        sp = os.path.join(OUT, src)
        outdir = os.path.join(os.path.dirname(OUT), 'out')
        book, outputs = convert_file(sp, outdir, 'both')
        print(f'[端到端] {src}: {len(book.chapters)} 章 -> '
              f'{[os.path.basename(o) for o in outputs]}')

    print()
    if failures:
        print('!!! 测试失败:')
        for f in failures:
            print('  -', f)
        sys.exit(1)
    print('=== 全部边界测试通过 ===')


if __name__ == '__main__':
    main()
