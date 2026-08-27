#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
UMD / JAR 电子书转换器
======================
将老式手机电子书（UMD、JAR 格式）转换为 EPUB 或 TXT。
转换时自动整理排版：智能段落合并、章节结构重建、图片嵌入、封面保留。

图形界面:
    python3 ebook_converter.py

命令行:
    python3 ebook_converter.py 书.umd 书.jar [-o 输出目录] [-f epub|txt|both]

仅依赖 Python 3.8+ 标准库，无需安装任何第三方包。
"""

from __future__ import annotations

import argparse
import html as html_mod
import os
import re
import struct
import subprocess
import sys
import uuid
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from xml.sax.saxutils import escape

APP_NAME = 'UMD / JAR 电子书转换器'
APP_VERSION = '1.0.0'

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
UMD_MAGIC = b'\x89\x9b\x9a\xde'

IMAGE_MEDIA_TYPES = {
    'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
    'png': 'image/png',
    'gif': 'image/gif',
    'bmp': 'image/bmp',
}

# 常用汉字表（给解码结果打分，判断编码是否正确）
COMMON_CJK = set(
    '的一是不了在人有我他这个上们来到时大地为子中你说生国年着就那和要她出也得里'
    '后自以会家可下而过天去能对小多然于心学么之都好看起发当没成只如事把还用第样'
    '道想作种开美总从无情己面最女但现前些所同日手又行意动方期它头经长儿回位分'
    '爱老因很给名法间斯知世什两次使身者被高已亲其进此话常与活正感见明问力理尔'
    '点文几定本公特做外孩相西果走将月十实向声车全信重三机工物气每并别真打太新'
    '比才便夫再书部水像眼等体却加电主界门利海受听表德少克代员许先口由死安写性'
    '马光白或住难望教命花结乐色更拉东神记处让母父应直字场平报友关放至张认接告'
    '入笑内英军候岁往何度山觉路带万男边风解叫任金快原吃妈变通师立象数四失满'
    '战远格士音轻目条呢病始达深完今提求清王化空业思切怎非找片罗钱语元喜曾离飞'
    '科言干流欢约各即指合反题必该论交终林请医晚制球绝传画保读运及则房早院量苦'
    '火布品近坐产答星精视五连司管未朋且台夜青北队久乎越观落尽形影红百令周吧识'
    '步希亚术留市半热送兴造谈容极随演收首根讲整式取照办强石古华拿计您装似足双'
)

CHAPTER_TITLE_RE = re.compile(
    r'^\s*(?:第[0-9一二三四五六七八九十百千万零两〇]{1,14}[章节篇卷部回]'
    r'|(?:精彩)?(?:序章|序言|楔子|引子|尾声|后记|终章|番外))'
    r'[\s\u3000:：、.\-—]*(?:\S.{0,40})?$'
)

# 句末标点：上一行以这些字符结尾时，下一行不并入该段
LINE_TERMINALS = (
    '。', '！', '？', '…', '；', '”', '』', '」', '）', '】', '》',
    '!', '?', ';', '"', ')', ']', '}', '.',
)
# 行首特殊字符：以这些开头时不并入上一段
LINE_OPENERS = (
    '「', '『', '“', '（', '【', '《', '(', '[', '{',
    '●', '·', '•', '■', '◆', '★', '※', '▪', '➤',
)


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------
@dataclass
class Image:
    data: bytes
    fmt: str                       # jpg / png / gif / bmp

    @property
    def media_type(self) -> str:
        return IMAGE_MEDIA_TYPES.get(self.fmt, 'application/octet-stream')


@dataclass
class Chapter:
    title: str = ''
    blocks: list = field(default_factory=list)   # ('p', str) 或 ('img', Image)

    @property
    def image_count(self) -> int:
        return sum(1 for kind, _ in self.blocks if kind == 'img')


@dataclass
class Book:
    title: str = '未命名'
    author: str = ''
    cover: Image | None = None
    chapters: list = field(default_factory=list)
    kind: str = 'text'             # text / cartoon
    source_fmt: str = ''            # umd / jar

    @property
    def total_images(self) -> int:
        return sum(c.image_count for c in self.chapters) + (1 if self.cover else 0)

    @property
    def total_chars(self) -> int:
        return sum(len(t) for c in self.chapters for k, t in c.blocks if k == 'p')


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def u16le(b: bytes, off: int) -> int:
    return struct.unpack_from('<H', b, off)[0]


def u32le(b: bytes, off: int) -> int:
    return struct.unpack_from('<I', b, off)[0]


def sniff_image_fmt(data: bytes) -> str | None:
    if data[:3] == b'\xff\xd8\xff':
        return 'jpg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if data[:4] in (b'GIF8',):
        return 'gif'
    if data[:2] == b'BM' and len(data) > 54:
        return 'bmp'
    return None


def text_score(s: str) -> float:
    """解码质量评分：常用字符加分，乱码字符减分，用于比较候选编码。"""
    if not s:
        return -1.0
    good = bad = 0
    cjk = 0
    for ch in s:
        o = ord(ch)
        if ch in COMMON_CJK:
            good += 1.2
            cjk += 1
        elif '\u4e00' <= ch <= '\u9fff':
            good += 0.4
            cjk += 1
        elif ch in '，。！？；：、""''（）《》—…·\n\r\t \'"!?;:,.()-_':
            good += 1
        elif 0x20 <= o <= 0x7e:
            good += 1
        elif o in (0xfffd, 0xfffe, 0xffff) or (o < 0x20 and ch not in '\t\n\r') \
                or 0xe000 <= o <= 0xf8ff:
            bad += 2
        else:
            bad += 1
    # 中文文本中零散夹杂的一两个拉丁字母（如"wS"“Km”）是 UTF-16 被误
    # 解码为 GBK 的典型特征：真实外文单词一般更长。据此惩罚乱码候选。
    if cjk:
        short_latin = sum(len(r) for r in re.findall(r'[A-Za-z]{1,2}', s))
        if short_latin:
            bad += short_latin
    return (good - bad) / len(s)


def decode_text_bytes(data: bytes) -> str:
    """自动识别编码（UTF-16LE/BE、UTF-8、GB 系）并解码。"""
    if not data:
        return ''
    if data[:2] == b'\xff\xfe':
        return data[2:].decode('utf-16-le', errors='replace')
    if data[:2] == b'\xfe\xff':
        return data[2:].decode('utf-16-be', errors='replace')
    if data[:3] == b'\xef\xbb\xbf':
        return data[3:].decode('utf-8', errors='replace')

    candidates = []
    if len(data) >= 8 and len(data) % 2 == 0:
        n = len(data) // 2
        odd = sum(1 for i in range(1, len(data), 2) if data[i] == 0) / n
        even = sum(1 for i in range(0, len(data), 2) if data[i] == 0) / n
        if odd > 0.15 and even < 0.05:
            candidates.append(data.decode('utf-16-le', errors='replace'))
        elif even > 0.15 and odd < 0.05:
            candidates.append(data.decode('utf-16-be', errors='replace'))
    try:
        candidates.append(data.decode('utf-8'))
    except UnicodeDecodeError:
        pass
    try:
        candidates.append(data.decode('gb18030'))
    except UnicodeDecodeError:
        pass
    if not candidates:
        return data.decode('gb18030', errors='replace')
    return max(candidates, key=text_score)


def decode_umd_text(data: bytes) -> str:
    """UMD 文本规范为 UTF-16LE，容错尝试 GBK，取高分者。"""
    if not data:
        return ''
    candidates = []
    if len(data) % 2 == 0:
        candidates.append(data.decode('utf-16-le', errors='replace'))
    try:
        candidates.append(data.decode('gb18030'))
    except UnicodeDecodeError:
        pass
    if not candidates:
        return data.decode('utf-16-le', errors='replace')
    return max(candidates, key=text_score)


def normalize_newlines(text: str) -> str:
    return (text.replace('\u2029', '\n')
                .replace('\u2028', '\n')
                .replace('\r\n', '\n')
                .replace('\r', '\n'))


def clean_paragraph(text: str) -> str:
    text = text.replace('\xa0', ' ')
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\u200b\u200e\u200f]', '', text)
    text = re.sub(r'[ \t]{2,}', ' ', text)
    return text.strip()


def is_junk_paragraph(p: str) -> bool:
    """纯分隔线/装饰段落。"""
    return bool(p) and len(p) <= 60 and bool(
        re.fullmatch(r'[-—=～~_\s*·。.・◆■=]+', p))


# ---------------------------------------------------------------------------
# 智能排版：断行合并与段落重建
# ---------------------------------------------------------------------------
def _looks_hard_wrapped(lines: list[str]) -> bool:
    """判断一组行是否为固定宽度硬换行（需要合并）。"""
    ne = [l for l in lines if l.strip()]
    if len(ne) < 3:
        return False
    avg = sum(len(l) for l in ne) / len(ne)
    mid_ratio = sum(1 for l in ne if len(l) <= 55) / len(ne)
    no_term = sum(1 for l in ne if l and l[-1] not in LINE_TERMINALS) / len(ne)
    return avg < 50 and mid_ratio >= 0.7 and no_term >= 0.25


def merge_lines(lines: list[str], enabled: bool) -> list[str]:
    """
    把（可能被硬换行截断的）行列表整理为段落列表。

    enabled=True 时：上一行未以句末标点结尾、且当前行不以特殊字符开头、
    上一行足够长时，当前行并入上一段；空行、缩进行、标题行强制分段。
    enabled=False 时：每个非空行独立成段（保留原始行结构）。
    """
    paras: list[str] = []
    cur = ''

    def flush():
        nonlocal cur
        if cur:
            t = clean_paragraph(cur)
            if t and not is_junk_paragraph(t):
                paras.append(t)
        cur = ''

    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            flush()
            continue
        if CHAPTER_TITLE_RE.match(stripped) and len(stripped) <= 40:
            flush()
            t = clean_paragraph(stripped)
            if t:
                paras.append(t)
            continue
        if not cur:
            cur = stripped
            continue
        if not enabled:
            flush()
            cur = stripped
            continue
        mergeable = (
            len(cur) >= 10
            and cur[-1] not in LINE_TERMINALS
            and stripped[0] not in LINE_OPENERS
            and raw[:1] not in (' ', '\u3000', '\t')
        )
        if mergeable:
            cur += stripped
        else:
            flush()
            cur = stripped
    flush()
    return paras


def text_to_paragraphs(text: str, reflow: bool = True) -> list[str]:
    lines = normalize_newlines(text).split('\n')
    if not reflow:
        return merge_lines(lines, False)
    return merge_lines(lines, _looks_hard_wrapped(lines))


def sanitize_filename(name: str, maxlen: int = 80) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', '', name).strip()
    name = re.sub(r'\s{2,}', ' ', name)
    return (name or '未命名')[:maxlen]


def unique_path(path: str) -> str:
    """目标已存在时追加编号，避免覆盖用户文件。"""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    for i in range(1, 1000):
        cand = f'{base} ({i}){ext}'
        if not os.path.exists(cand):
            return cand
    return path


# ---------------------------------------------------------------------------
# 图片工具：BMP 转 PNG（EPUB 核心媒体类型不含 BMP）与拼接图片切分
# ---------------------------------------------------------------------------
def bmp_to_png(data: bytes) -> bytes | None:
    """转换 24/32 位未压缩 BMP 为 PNG，失败返回 None。"""
    try:
        if data[:2] != b'BM' or len(data) < 54:
            return None
        offset = u32le(data, 10)
        if u32le(data, 14) < 40:
            return None
        w = struct.unpack_from('<i', data, 18)[0]
        h = struct.unpack_from('<i', data, 22)[0]
        bpp = u16le(data, 28)
        if u32le(data, 30) != 0 or bpp not in (24, 32) or w <= 0 or h == 0:
            return None
        flip = h > 0
        height = abs(h)
        bpp //= 8
        row_size = ((w * bpp + 3) // 4) * 4
        alpha = bpp == 4
        raw = bytearray()
        for row in range(height):
            y = (height - 1 - row) if flip else row
            base = offset + y * row_size
            for x in range(w):
                i = base + x * bpp
                b_, g_, r_ = data[i], data[i + 1], data[i + 2]
                raw += bytes((r_, g_, b_, data[i + 3] if alpha else 255))

        def chunk(ctype: bytes, payload: bytes) -> bytes:
            return (struct.pack('>I', len(payload)) + ctype + payload
                    + struct.pack('>I', zlib.crc32(ctype + payload) & 0xffffffff))

        ihdr = struct.pack('>IIBBBBB', w, height, 8, 6 if alpha else 2, 0, 0, 0)
        return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr)
                + chunk(b'IDAT', zlib.compress(bytes(raw), 6))
                + chunk(b'IEND', b''))
    except Exception:
        return None


def split_concatenated_images(buf: bytes) -> list[tuple[str, bytes]]:
    """切分连续存放的多张图片（JPEG/PNG/GIF/BMP）。"""
    out: list[tuple[str, bytes]] = []
    i, n = 0, len(buf)

    def jpeg_end(start: int) -> int:
        pos = start
        while pos + 1 < n:
            if buf[pos] == 0xFF and buf[pos + 1] == 0xD9:
                return pos + 2
            pos += 1
        return n

    def png_end(start: int) -> int:
        pos = start + 8
        while pos + 8 <= n:
            (length,) = struct.unpack_from('>I', buf, pos)
            ctype = buf[pos + 4:pos + 8]
            pos += 8 + length + 4
            if ctype == b'IEND':
                return pos
        return n

    def gif_end(start: int) -> int:
        pos = buf.find(b'\x00\x3b', start)
        return pos + 2 if pos >= 0 else n

    while i < n:
        fmt = None
        for j in range(i, min(i + 4, n)):
            fmt = sniff_image_fmt(buf[j:])
            if fmt:
                i = j
                break
        if not fmt:
            break
        if fmt == 'jpg':
            end = jpeg_end(i + 3)
        elif fmt == 'png':
            end = png_end(i)
        elif fmt == 'gif':
            end = gif_end(i)
        else:
            size = u32le(buf, i + 2) if i + 6 <= n else 0
            end = min(i + size, n) if size > 0 else n
        out.append((fmt, buf[i:end]))
        i = max(end, i + 1)
    if not out and buf and sniff_image_fmt(buf):
        out.append((sniff_image_fmt(buf), buf))
    return out


# ---------------------------------------------------------------------------
# UMD 解析器
# ---------------------------------------------------------------------------
def parse_umd(data: bytes, reflow: bool = True) -> Book:
    """
    解析 UMD 电子书（文本 / 漫画写真 / 连环画）。

    块结构:
      功能块: '#'(0x23) + 类型(2字节大端) + 未知(1) + 总长(1) + 内容
      数据块: '$'(0x24) + RandVal(4,LE) + 总长(4,LE) + 内容
    正文数据块为 zlib 压缩，文本编码 UTF-16LE（容错 GBK）。
    """
    if len(data) < 16 or data[:4] != UMD_MAGIC:
        raise ValueError('不是有效的 UMD 文件（文件头不符）')

    book = Book(source_fmt='umd')
    book_type = 1
    linked: dict[int, str] = {}          # RandVal -> 用途
    content_parts: list[bytes] = []       # 解压后的正文（按文件顺序）
    raw_images: list[bytes] = []         # 图片数据（按文件顺序）
    cover_linked: list[bytes] = []       # 0x82 链接的封面数据
    chap_offsets: list[int] | None = None
    chap_titles: list[str] | None = None
    pending_img = bytearray()            # 跨数据块的大图片缓冲

    def flush_image():
        nonlocal pending_img
        if pending_img:
            raw_images.append(bytes(pending_img))
            pending_img = bytearray()

    pos, n = 4, len(data)
    while pos < n:
        tag = data[pos]
        if tag == 0x23 and pos + 5 <= n:                      # 功能块
            ctype = (data[pos + 1] << 8) | data[pos + 2]
            total = data[pos + 4]
            if total < 5 or pos + total > n:
                pos += 1
                continue
            content = data[pos + 5:pos + total]
            pos += total
            flush_image()
            if ctype == 0x01 and len(content) >= 1:
                book_type = content[0]
            elif ctype == 0x02:
                book.title = decode_umd_text(content).strip() or book.title
            elif ctype == 0x03:
                book.author = decode_umd_text(content).strip()
            elif ctype in (0x82, 0x83, 0x84) and len(content) >= 4:
                linked[u32le(content, 0)] = {
                    0x82: 'cover', 0x83: 'offsets', 0x84: 'titles'}[ctype]
        elif tag == 0x24 and pos + 9 <= n:                     # 数据块
            total = u32le(data, pos + 5)
            if total < 9 or pos + total > n:
                pos += 1
                continue
            randval = u32le(data, pos + 1)
            content = data[pos + 9:pos + total]
            pos += total
            purpose = linked.get(randval)
            if purpose == 'offsets':
                flush_image()
                chap_offsets = _umd_parse_offsets(content)
            elif purpose == 'titles':
                flush_image()
                chap_titles = _umd_parse_titles(content)
            elif purpose == 'cover':
                flush_image()
                cover_linked.append(content)
            else:
                fmt = sniff_image_fmt(content)
                if fmt:
                    pending_img += content
                elif content[:1] == b'\x78':
                    try:
                        raw = zlib.decompress(content)
                    except zlib.error:
                        continue
                    flush_image()
                    if sniff_image_fmt(raw):
                        raw_images.append(raw)
                    else:
                        content_parts.append(raw)
                else:
                    # 明文正文容错（个别制作工具不压缩）
                    t = decode_umd_text(content)
                    if len(content) >= 16 and text_score(t) > 0.55:
                        flush_image()
                        content_parts.append(content)
                    elif pending_img:
                        pending_img += content     # 大图片的后续分块
        else:
            pos += 1
    flush_image()

    # ---- 组装封面 ----
    if cover_linked:
        for fmt, img in split_concatenated_images(b''.join(cover_linked)):
            book.cover = Image(img, fmt)
            break

    body = b''.join(content_parts)

    # ---- 漫画 / 写真集（无正文，纯图片） ----
    if not body and (raw_images or cover_linked):
        book.kind = 'cartoon'
        stream = b''.join(raw_images)
        pages = split_concatenated_images(stream)
        if not pages:
            raise ValueError('未在 UMD 中找到有效的图片数据')
        for idx, (fmt, img) in enumerate(pages):
            book.chapters.append(
                Chapter(f'第 {idx + 1} 页', [('img', Image(img, fmt))]))
        return book

    # ---- 文本正文 ----
    if not body:
        raise ValueError('未在 UMD 中找到正文内容')

    if chap_titles and chap_offsets and \
            len(chap_titles) == len(chap_offsets) + 1 and \
            chap_titles[0].strip() == book.title:
        chap_titles = chap_titles[1:]

    if chap_offsets:
        offs = sorted({o for o in chap_offsets if 0 <= o <= len(body)})
        if not offs or offs[0] != 0:
            offs.insert(0, 0)
        bounds = offs + [len(body)]
        bounds = [b for i, b in enumerate(bounds) if i == 0 or b > bounds[i - 1]]
        for i in range(len(bounds) - 1):
            seg = body[bounds[i]:bounds[i + 1]]
            title = chap_titles[i] if chap_titles and i < len(chap_titles) else ''
            paras = text_to_paragraphs(decode_umd_text(seg), reflow)
            if paras:
                book.chapters.append(Chapter(title, [('p', p) for p in paras]))
    else:
        pieces = _split_by_heading(decode_umd_text(body))
        if pieces is None:
            paras = text_to_paragraphs(decode_umd_text(body), reflow)
            book.chapters.append(Chapter('', [('p', p) for p in paras]))
        else:
            for title, chunk in pieces:
                paras = text_to_paragraphs(chunk, reflow)
                if paras:
                    book.chapters.append(Chapter(title, [('p', p) for p in paras]))

    # 章节缺标题时用首段（形似标题的短行）
    _fix_chapter_titles(book)

    # ---- 连环画：附加插图 ----
    if raw_images:
        imgs = split_concatenated_images(b''.join(raw_images))
        if imgs:
            blocks = [('img', Image(d, f)) for f, d in imgs]
            book.chapters.append(Chapter('插图', blocks))

    if not book.chapters:
        raise ValueError('UMD 正文为空')
    return book


def _fix_chapter_titles(book: Book) -> None:
    """章节缺标题时：首段形似章节标题则提升为标题，否则用“第 N 节”。"""
    for i, ch in enumerate(book.chapters):
        if ch.title:
            continue
        found = None
        for item in ch.blocks:
            if item[0] == 'p' and len(item[1]) <= 40 \
                    and CHAPTER_TITLE_RE.match(item[1]):
                found = item
                break
        if found is not None:
            ch.title = found[1]
            ch.blocks.remove(found)
        else:
            ch.title = f'第 {i + 1} 节'


def _umd_parse_offsets(content: bytes) -> list[int]:
    c = content
    # 兼容两种布局：内容为纯偏移数组 / 首四字节为偏移区长度
    if len(c) >= 8 and u32le(c, 0) == len(c) - 4:
        c = c[4:]
    if len(c) % 4:
        c = c[:len(c) // 4 * 4]
    return [u32le(c, i) for i in range(0, len(c), 4)]


def _umd_parse_titles(content: bytes) -> list[str]:
    titles: list[str] = []
    i, n = 0, len(content)
    while i < n:
        ln = content[i]
        i += 1
        titles.append(decode_umd_text(content[i:i + ln]).strip())
        i += ln
    return titles


def _split_by_heading(text: str) -> list[tuple[str, str]] | None:
    """无章节信息时，按“第X章”等标题行切分正文。"""
    lines = normalize_newlines(text).split('\n')
    pieces: list[tuple[str, list[str]]] = []
    cur_title, cur_lines = '', []
    for line in lines:
        s = line.strip()
        if s and len(s) <= 40 and CHAPTER_TITLE_RE.match(s):
            if cur_lines or cur_title:
                pieces.append((cur_title, cur_lines))
            cur_title, cur_lines = s, []
        else:
            cur_lines.append(line)
    if cur_lines or cur_title:
        pieces.append((cur_title, cur_lines))
    if len(pieces) <= 1:
        return None
    return [(t, '\n'.join(ls)) for t, ls in pieces if ls]


# ---------------------------------------------------------------------------
# JAR 解析器
# ---------------------------------------------------------------------------
TAG_RE = re.compile(r'<[^>]*>')
IMG_TAG_RE = re.compile(
    r'<img\b[^>]*?src\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s">]+))', re.I)
TITLE_TAG_RE = re.compile(r'<title[^>]*>(.*?)</title>', re.I | re.S)
LINK_RE = re.compile(
    r'<a\b[^>]*?href\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s">]+))[^>]*>(.*?)</a>',
    re.I | re.S)
BODY_RE = re.compile(r'<body\b[^>]*>(.*?)</body>', re.I | re.S)

TEXT_EXTS = ('html', 'htm', 'xhtml', 'xml', 'txt', 'text', 'dat', 'res', '')
BIN_EXTS = ('mid', 'midi', 'mp3', 'wav', 'amr', 'mp4', '3gp', 'jar', 'class')


def parse_jar(path: str, reflow: bool = True) -> Book:
    """解析 JAR（Java 手机）电子书：ZIP 容器 + 数字命名的 HTML/TXT 章节。"""
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ValueError('不是有效的 JAR/ZIP 文件')

    with zf:
        manifest: dict = {}
        images: dict[str, bytes] = {}          # 路径小写 -> 数据
        text_entries: list[tuple[tuple, str, bytes]] = []

        for zi in zf.infolist():
            if zi.is_dir():
                continue
            name = zi.filename
            low = name.lower().replace('\\', '/')
            if low.startswith('meta-inf/'):
                if low.endswith('manifest.mf'):
                    try:
                        manifest = _parse_manifest(
                            decode_text_bytes(zf.read(name)))
                    except Exception:
                        manifest = manifest or {}
                continue
            base = name.replace('\\', '/').rsplit('/', 1)[-1]
            ext = base.rsplit('.', 1)[-1].lower() if '.' in base else ''
            if ext in ('class', 'jad', 'mf', 'rsa', 'sf') or ext in BIN_EXTS:
                continue
            try:
                data = zf.read(name)
            except Exception:
                continue
            if not data:
                continue
            fmt = sniff_image_fmt(data)
            if fmt or ext in ('jpg', 'jpeg', 'png', 'gif', 'bmp'):
                images[low] = data
                continue
            if ext in TEXT_EXTS or ext == '':
                # 剔除二进制杂项
                nul = data.count(b'\x00') / len(data)
                text = decode_text_bytes(data)
                if nul > 0.02 or text_score(text) < 0.5:
                    continue
                text_entries.append((_natural_key(base), low, data))

        if not text_entries and not images:
            raise ValueError('JAR 中未找到电子书内容（可能是 Java 程序而非电子书）')

        text_entries.sort(key=lambda t: t[0])
        title_map = _build_title_map(text_entries)

        book = Book(source_fmt='jar')
        book.title = (manifest.get('midlet-name') or
                      _midlet1_name(manifest) or '').strip()
        book.author = (manifest.get('midlet-vendor') or '').strip()

        first_title = ''
        for _, low, raw in text_entries:
            text = decode_text_bytes(raw)
            if _looks_like_toc(text):
                continue
            title, blocks = parse_j2me_html(text, reflow)
            if not first_title and title:
                first_title = title
            base = low.rsplit('/', 1)[-1]
            chap_title = title_map.get(base) or title or ''
            resolved = []
            for kind, val in blocks:
                if kind == 'img':
                    img = _resolve_image(val, low, images)
                    if img is not None:
                        resolved.append(('img', img))
                else:
                    resolved.append(('p', val))
            if not resolved:
                continue
            book.chapters.append(Chapter(chap_title, resolved))

        # 正文章节首段常与标题重复，去重
        for ch in book.chapters:
            if ch.title and ch.blocks and ch.blocks[0][0] == 'p':
                norm = lambda s: s.replace('　', '').replace(' ', '')
                if norm(ch.blocks[0][1]) == norm(ch.title):
                    ch.blocks.pop(0)

        # 只有图片：漫画书
        if not book.chapters:
            if images:
                book.kind = 'cartoon'
                ordered = sorted(images.items(),
                                 key=lambda kv: _natural_key(
                                     kv[0].rsplit('/', 1)[-1]))
                for idx, (_, data) in enumerate(ordered):
                    fmt = sniff_image_fmt(data) or 'jpg'
                    book.chapters.append(
                        Chapter(f'第 {idx + 1} 页', [('img', Image(data, fmt))]))
            else:
                raise ValueError('JAR 中未找到可读的章节文本')
        else:
            _fix_chapter_titles(book)

        if not book.title:
            book.title = first_title or os.path.splitext(
                os.path.basename(path))[0]

        # 封面：名字带 cover/封面 的图片
        for low, data in images.items():
            if 'cover' in low.rsplit('/', 1)[-1] or '封面' in low:
                book.cover = Image(data, sniff_image_fmt(data) or 'jpg')
                break
    return book


def _natural_key(base: str):
    m = re.match(r'^(\d+)', base)
    return (int(m.group(1)) if m else 10 ** 9, base.lower())


def _parse_manifest(text: str) -> dict:
    props: dict = {}
    for m in re.finditer(r'^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$', text, re.M):
        props[m.group(1).lower()] = m.group(2).strip()
    return props


def _midlet1_name(manifest: dict) -> str:
    m1 = manifest.get('midlet-1', '')
    return m1.split(',')[0].strip() if m1 else ''


def _build_title_map(entries) -> dict:
    """扫描疑似目录页，建立 文件名 -> 章节标题 映射。"""
    mapping: dict = {}
    for _, _, raw in entries:
        try:
            text = decode_text_bytes(raw)
        except Exception:
            continue
        if not _looks_like_toc(text):
            continue
        for m in LINK_RE.finditer(text):
            href = (m.group(1) or m.group(2) or m.group(3) or '').strip()
            label = TAG_RE.sub('', m.group(4) or '')
            label = html_mod.unescape(label).strip()
            base = href.rsplit('/', 1)[-1].lower()
            if base and label:
                mapping.setdefault(base, label)
        if mapping:
            break
    return mapping


def _looks_like_toc(text: str) -> bool:
    """目录页：链接多、正文文字少。"""
    links = len(LINK_RE.findall(text))
    plain = len(TAG_RE.sub('', text).strip())
    if links >= 3 and plain < 40 * links and plain < 2000:
        return True
    m = TITLE_TAG_RE.search(text)
    return bool(m and m.group(1).strip() in
                ('目录', '目 录', 'CONTENTS', 'Contents', 'contents'))


def parse_j2me_html(text: str, reflow: bool = True):
    """解析 J2ME 简化 HTML，返回 (标题, 块列表)。"""
    m = TITLE_TAG_RE.search(text)
    title = re.sub(r'\s+', ' ', html_mod.unescape(m.group(1))).strip() if m else ''

    mb = BODY_RE.search(text)
    body = mb.group(1) if mb else text
    body = re.sub(r'<(head|script|style)\b[^>]*>.*?</\1\s*>', '', body,
                  flags=re.I | re.S)

    blocks: list = []
    buf = ''

    def flush():
        nonlocal buf
        p = clean_paragraph(html_mod.unescape(buf))
        if p:
            for piece in merge_lines(normalize_newlines(p).split('\n'),
                                     reflow and _looks_hard_wrapped(
                                         normalize_newlines(p).split('\n'))):
                if piece and not is_junk_paragraph(piece):
                    blocks.append(('p', piece))
        buf = ''

    pos = 0
    for m in TAG_RE.finditer(body):
        buf += body[pos:m.start()]
        pos = m.end()
        tag = m.group(0)
        low = tag.lower()
        if low.startswith('<img'):
            mi = IMG_TAG_RE.search(tag)
            if mi:
                flush()
                src = mi.group(1) or mi.group(2) or mi.group(3) or ''
                if src:
                    blocks.append(('img', src))
        elif re.match(r'</?(?:p|div|br|h[1-6]|li|tr|td|blockquote|center)\b',
                      low):
            flush()
    buf += body[pos:]
    flush()
    return title, blocks


def _resolve_image(src: str, html_low: str, images: dict) -> Image | None:
    """在 ZIP 条目中定位 HTML 引用的图片。"""

    def norm(p: str) -> str:
        p = p.replace('\\', '/').lstrip('./')
        return re.sub(r'^(\.\./)+', '', p).lower()

    cands = [norm(src), norm(src.rsplit('/', 1)[-1])]
    if '/' in html_low:
        cands.append(norm(html_low.rsplit('/', 1)[0] + '/' + src))
    stem = norm(src.rsplit('/', 1)[-1]).rsplit('.', 1)[0]
    cands.append(stem + '.jpg')
    cands.append(stem + '.png')
    for c in cands:
        if c in images:
            data = images[c]
            return Image(data, sniff_image_fmt(data) or 'jpg')
    src_low = norm(src)
    for key, data in images.items():
        if key.endswith('/' + src_low) or key == src_low:
            return Image(data, sniff_image_fmt(data) or 'jpg')
    return None


# ---------------------------------------------------------------------------
# EPUB 生成
# ---------------------------------------------------------------------------
EPUB_CSS = '''/* 由 UMD/JAR 转换器生成的阅读样式 */
html, body { margin: 0; padding: 0; }
body {
  font-family: Georgia, "Times New Roman", "Songti SC", STSong,
               "Noto Serif CJK SC", "Source Han Serif SC", SimSun, serif;
  line-height: 1.9;
  text-align: justify;
  margin: 0 4%;
}
h1.chapter-title {
  font-size: 1.3em;
  font-weight: bold;
  text-align: center;
  letter-spacing: 0.06em;
  margin: 1.8em 0 1.4em;
  text-indent: 0;
}
p {
  margin: 0;
  text-indent: 2em;
  line-height: 1.9;
}
.title-page {
  text-align: center;
  margin-top: 22%;
  text-indent: 0;
}
.title-page .book-title {
  font-size: 1.9em;
  font-weight: bold;
  letter-spacing: 0.1em;
  margin: 0 0 1.2em;
  text-indent: 0;
}
.title-page .book-author {
  font-size: 1.1em;
  margin: 0;
  text-indent: 0;
}
.illust {
  text-align: center;
  margin: 1.2em 0;
  page-break-inside: avoid;
  text-indent: 0;
}
.illust img { max-width: 100%; height: auto; }
.cover-page {
  margin: 0;
  padding: 0;
  text-align: center;
}
.cover-page img { max-width: 100%; height: auto; }
.imgpage {
  margin: 0;
  padding: 0;
  text-align: center;
}
.imgpage img {
  max-width: 100%;
  max-height: 100%;
  height: auto;
}
'''

CONTAINER_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf"
              media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
'''


def xml_safe(s: str) -> str:
    s = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]', '', s)
    return escape(s)


def _xhtml(body: str, title: str, lang: str) -> str:
    return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops" '
            f'xml:lang="{lang}" lang="{lang}">\n<head>\n'
            f'  <title>{xml_safe(title)}</title>\n'
            '  <link rel="stylesheet" type="text/css" href="style.css"/>\n'
            '</head>\n<body>\n' + body + '\n</body>\n</html>\n')


def detect_language(book: Book) -> str:
    sample = ''
    for ch in book.chapters[:5]:
        for kind, val in ch.blocks:
            if kind == 'p':
                sample += val
            if len(sample) > 2000:
                break
    cjk = sum(1 for c in sample if '\u4e00' <= c <= '\u9fff')
    return 'zh' if cjk > len(sample) * 0.1 else 'en'


class _ImgStore:
    """为书内图片分配 EPUB 内部路径，并把 BMP 转为 PNG。"""

    def __init__(self):
        self.items: list[tuple[str, Image]] = []
        self.map: dict[int, str] = {}

    def register(self, img: Image) -> str:
        key = id(img)
        if key in self.map:
            return self.map[key]
        stored = img
        if img.fmt == 'bmp':
            png = bmp_to_png(img.data)
            if png:
                stored = Image(png, 'png')
        href = f'images/img{len(self.items) + 1:04d}.{stored.fmt}'
        self.items.append((href, stored))
        self.map[key] = href
        return href


def write_epub(book: Book, out_path: str) -> None:
    lang = detect_language(book)
    book_id = f'urn:uuid:{uuid.uuid4()}'
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    store = _ImgStore()

    manifest: list[str] = []      # <item ...>
    spine: list[str] = []         # <itemref ...>
    nav_points: list[tuple[str, str]] = []   # (href, 标题)
    files: dict[str, bytes] = {}  # OEBPS 内相对路径 -> 内容

    files['style.css'] = EPUB_CSS.encode('utf-8')
    manifest.append('<item id="css" href="style.css" media-type="text/css"/>')
    manifest.append('<item id="nav" href="nav.xhtml" '
                    'media-type="application/xhtml+xml" properties="nav"/>')
    manifest.append('<item id="ncx" href="toc.ncx" '
                    'media-type="application/x-dtbncx+xml"/>')

    # ---------- 封面 ----------
    if book.cover is not None:
        cover_href = store.register(book.cover)
        cover_img = store.map and book.cover
        stored = next((i for h, i in store.items if h == cover_href), book.cover)
        manifest.append(f'<item id="cover-image" href="{cover_href}" '
                        f'media-type="{stored.media_type}" '
                        'properties="cover-image"/>')
        body = f'<div class="cover-page"><img src="{cover_href}" alt="封面"/></div>'
        files['cover.xhtml'] = _xhtml(body, book.title, lang).encode('utf-8')
        manifest.append('<item id="cover-page" href="cover.xhtml" '
                        'media-type="application/xhtml+xml"/>')
        spine.append('<itemref idref="cover-page"/>')

    # ---------- 扉页 ----------
    tp = ['<section class="title-page" epub:type="titlepage">']
    tp.append(f'  <h1 class="book-title">{xml_safe(book.title)}</h1>')
    if book.author:
        tp.append(f'  <p class="book-author">{xml_safe(book.author)}</p>')
    tp.append('</section>')
    files['title.xhtml'] = _xhtml('\n'.join(tp), book.title, lang).encode('utf-8')
    manifest.append('<item id="titlepage" href="title.xhtml" '
                    'media-type="application/xhtml+xml"/>')
    spine.append('<itemref idref="titlepage"/>')

    # ---------- 章节 ----------
    img_cls = 'imgpage' if book.kind == 'cartoon' else 'illust'
    img_seq = 0
    for idx, ch in enumerate(book.chapters, 1):
        fname = f'chapter{idx:04d}.xhtml'
        parts = ['<section class="chapter" epub:type="chapter">']
        if ch.title:
            parts.append(f'  <h1 class="chapter-title">{xml_safe(ch.title)}</h1>')
        for kind, val in ch.blocks:
            if kind == 'p':
                parts.append(f'  <p>{xml_safe(val)}</p>')
            else:
                img_seq += 1
                href = store.register(val)
                parts.append(f'  <div class="{img_cls}">'
                             f'<img src="{href}" alt="插图 {img_seq}"/></div>')
        parts.append('</section>')
        files[fname] = _xhtml('\n'.join(parts),
                              ch.title or f'第 {idx} 节', lang).encode('utf-8')
        manifest.append(f'<item id="ch{idx:04d}" href="{fname}" '
                        'media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="ch{idx:04d}"/>')
        nav_points.append((fname, ch.title or f'第 {idx} 节'))

    # ---------- 图片资源 ----------
    for href, img in store.items:
        files[href] = img.data

    # ---------- nav.xhtml ----------
    nav = ['<nav epub:type="toc" id="toc">',
           '  <h1>目录</h1>',
           '  <ol>']
    for href, title in nav_points:
        nav.append(f'    <li><a href="{href}">{xml_safe(title)}</a></li>')
    nav += ['  </ol>', '</nav>',
            '<nav epub:type="landmarks" hidden="hidden">', '  <ol>']
    if book.cover is not None:
        nav.append('    <li><a epub:type="cover" href="cover.xhtml">封面</a></li>')
    if nav_points:
        nav.append(f'    <li><a epub:type="bodymatter" '
                   f'href="{nav_points[0][0]}">正文</a></li>')
    nav += ['  </ol>', '</nav>']
    files['nav.xhtml'] = _xhtml('\n'.join(nav), '目录', lang).encode('utf-8')

    # ---------- toc.ncx ----------
    ncx = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" '
           '"http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">',
           '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">',
           '  <head>',
           f'    <meta name="dtb:uid" content="{book_id}"/>',
           '    <meta name="dtb:depth" content="1"/>',
           '  </head>',
           f'  <docTitle><text>{xml_safe(book.title)}</text></docTitle>',
           '  <navMap>']
    for i, (href, title) in enumerate(nav_points, 1):
        ncx += [f'    <navPoint id="np{i}" playOrder="{i}">',
                f'      <navLabel><text>{xml_safe(title)}</text></navLabel>',
                f'      <content src="{href}"/>',
                '    </navPoint>']
    ncx += ['  </navMap>', '</ncx>']
    files['toc.ncx'] = '\n'.join(ncx).encode('utf-8')

    # ---------- content.opf ----------
    opf = ['<?xml version="1.0" encoding="utf-8"?>',
           f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
           f'unique-identifier="bookid" xml:lang="{lang}">',
           '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">',
           f'    <dc:identifier id="bookid">{book_id}</dc:identifier>',
           f'    <dc:title>{xml_safe(book.title)}</dc:title>']
    if book.author:
        opf.append(f'    <dc:creator>{xml_safe(book.author)}</dc:creator>')
    opf += [f'    <dc:language>{lang}</dc:language>',
            f'    <meta property="dcterms:modified">{now}</meta>']
    if book.cover is not None:
        opf.append('    <meta name="cover" content="cover-image"/>')
    opf += ['  </metadata>',
            '  <manifest>'] + [f'    {m}' for m in manifest] + \
           ['  </manifest>',
            '  <spine toc="ncx">'] + [f'    {s}' for s in spine] + \
           ['  </spine>',
            '  <guide>']
    if book.cover is not None:
        opf.append('    <reference type="cover" title="封面" href="cover.xhtml"/>')
    if nav_points:
        opf.append(f'    <reference type="text" title="正文" '
                   f'href="{nav_points[0][0]}"/>')
    opf += ['  </guide>', '</package>']
    files['content.opf'] = '\n'.join(opf).encode('utf-8')

    # ---------- 打包 ----------
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zi = zipfile.ZipInfo('mimetype')
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, b'application/epub+zip')
        zf.writestr('META-INF/container.xml', CONTAINER_XML)
        for name, content in files.items():
            zf.writestr('OEBPS/' + name, content)


# ---------------------------------------------------------------------------
# TXT 生成
# ---------------------------------------------------------------------------
def write_txt(book: Book, out_path: str) -> list[str]:
    """导出 TXT（UTF-8 带 BOM）。图片导出到同名 _images 目录。"""
    outputs: list[str] = []
    img_dir = None
    img_idx = 0

    def save_image(img: Image) -> str:
        nonlocal img_idx
        img_idx += 1
        fname = f'{img_idx:03d}.{img.fmt}'
        with open(os.path.join(img_dir, fname), 'wb') as f:
            f.write(img.data)
        return fname

    need_images = book.total_images > 0 or book.kind == 'cartoon'
    if need_images:
        img_dir = os.path.splitext(out_path)[0] + '_images'
        os.makedirs(img_dir, exist_ok=True)

    lines: list[str] = [book.title]
    if book.author:
        lines.append(f'作者：{book.author}')
    if book.kind == 'cartoon':
        lines += ['', '（本书为图片书，全部页面已按顺序导出到 '
                 f'{os.path.basename(img_dir)} 文件夹）']
    lines += ['', '=' * 38, '']

    if book.cover is not None and img_dir:
        save_image(book.cover)

    for ch in book.chapters:
        if book.kind != 'cartoon' and ch.title:
            lines += ['', '', ch.title, '']
        for kind, val in ch.blocks:
            if kind == 'p':
                lines.append('　　' + val)
            else:
                if img_dir:
                    fname = save_image(val)
                    if book.kind == 'cartoon':
                        lines.append(f'　　[图] {fname}')
                    else:
                        lines += ['', f'　　[插图 {fname}]', '']

    with open(out_path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write('\r\n'.join(lines).rstrip() + '\r\n')

    outputs.append(out_path)
    if img_dir and os.listdir(img_dir):
        outputs.append(img_dir)
    return outputs


# ---------------------------------------------------------------------------
# 转换入口
# ---------------------------------------------------------------------------
def detect_format(path: str, head: bytes | None = None) -> str:
    if head is None:
        with open(path, 'rb') as f:
            head = f.read(16)
    if head[:4] == UMD_MAGIC:
        return 'umd'
    if head[:4] in (b'PK\x03\x04', b'PK\x05\x06'):
        return 'jar'
    ext = os.path.splitext(path)[1].lower()
    if ext == '.umd':
        return 'umd'
    if ext in ('.jar', '.zip'):
        return 'jar'
    raise ValueError('无法识别的文件格式（仅支持 UMD / JAR 电子书）')


def convert_file(src: str, out_dir: str, fmt: str = 'epub',
                 reflow: bool = True) -> tuple[Book, list[str]]:
    """转换单个文件，返回 (Book, 输出路径列表)。"""
    with open(src, 'rb') as f:
        data = f.read()
    kind = detect_format(src, data[:16])
    if kind == 'umd':
        book = parse_umd(data, reflow)
    else:
        book = parse_jar(src, reflow)

    os.makedirs(out_dir, exist_ok=True)
    base = sanitize_filename(os.path.splitext(os.path.basename(src))[0])
    outputs: list[str] = []
    if fmt in ('epub', 'both'):
        p = unique_path(os.path.join(out_dir, base + '.epub'))
        write_epub(book, p)
        outputs.append(p)
    if fmt in ('txt', 'both'):
        p = unique_path(os.path.join(out_dir, base + '.txt'))
        outputs += write_txt(book, p)
    return book, outputs


def open_path_in_explorer(path: str) -> None:
    try:
        if sys.platform.startswith('win'):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', path])
        else:
            subprocess.Popen(['xdg-open', path])
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 命令行界面
# ---------------------------------------------------------------------------
def run_cli(args) -> int:
    ok = fail = 0
    for src in args.files:
        src = os.path.abspath(os.path.expanduser(src))
        out_dir = args.outdir or os.path.dirname(src)
        print(f'转换: {os.path.basename(src)}')
        try:
            book, outputs = convert_file(src, out_dir, args.format,
                                         not args.no_reflow)
            ok += 1
            stats = f'{len(book.chapters)} 章'
            if book.kind == 'cartoon':
                stats = f'{len(book.chapters)} 页图片'
            else:
                stats += f' / {book.total_chars} 字'
            if book.total_images:
                stats += f' / {book.total_images} 图'
            print(f'  [完成] 《{book.title}》 {stats}')
            for p in outputs:
                print(f'  -> {p}')
        except Exception as e:
            fail += 1
            print(f'  [失败] {e}')
    print(f'\n完成：成功 {ok} 个，失败 {fail} 个。')
    return 0 if fail == 0 else 1


# ---------------------------------------------------------------------------
# 图形界面（tkinter）
# ---------------------------------------------------------------------------
def launch_gui() -> None:
    import queue
    import threading
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    ACCENT = '#2f6fdb'
    BG = '#f4f6fa'

    class App:
        def __init__(self, root: tk.Tk):
            self.root = root
            root.title(APP_NAME)
            root.geometry('820x600')
            root.minsize(700, 520)
            root.configure(bg=BG)

            self.files: list[dict] = []      # {path, fmt, status}
            self.converting = False

            style = ttk.Style(root)
            try:
                style.theme_use('clam')
            except tk.TclError:
                pass
            style.configure('Treeview', rowheight=30, background='white',
                            fieldbackground='white')
            style.configure('Treeview.Heading', font=('', 10, 'bold'),
                            padding=(0, 6))
            style.configure('TButton', padding=(12, 5))
            style.configure('Accent.TButton', padding=(22, 8),
                            font=('', 11, 'bold'), foreground='#ffffff',
                            background=ACCENT)
            style.map('Accent.TButton',
                       background=[('disabled', '#a9c1ea'),
                                   ('active', '#285fc0')])
            style.configure('TRadiobutton', background=BG)
            style.configure('TCheckbutton', background=BG)
            style.configure('TFrame', background=BG)
            style.configure('TLabelframe', background=BG)
            style.configure('TLabelframe.Label', background=BG,
                            font=('', 10, 'bold'))

            self._build_ui()

        # ---------- 界面 ----------
        def _build_ui(self):
            # 标题栏
            head = ttk.Frame(self.root)
            head.pack(fill='x', padx=16, pady=(14, 6))
            ttk.Label(head, text=APP_NAME, font=('', 15, 'bold'),
                      background=BG).pack(anchor='w')
            ttk.Label(head, text='支持 UMD / JAR 转 EPUB / TXT · 自动整理排版与图片',
                      background=BG, foreground='#666666').pack(anchor='w')

            # 工具条
            bar = ttk.Frame(self.root)
            bar.pack(fill='x', padx=16, pady=6)
            ttk.Button(bar, text='添加文件', command=self.add_files).pack(
                side='left')
            ttk.Button(bar, text='移除选中', command=self.remove_selected).pack(
                side='left', padx=(8, 0))
            ttk.Button(bar, text='清空列表', command=self.clear_files).pack(
                side='left', padx=(8, 0))

            # 文件列表
            cols = ('file', 'type', 'status')
            self.tree = ttk.Treeview(self.root, columns=cols, show='headings',
                                     selectmode='extended')
            self.tree.heading('file', text='文件')
            self.tree.heading('type', text='格式')
            self.tree.heading('status', text='状态')
            self.tree.column('file', width=420, anchor='w')
            self.tree.column('type', width=80, anchor='center')
            self.tree.column('status', width=200, anchor='w')
            self.tree.tag_configure('ok', foreground='#1a7f37')
            self.tree.tag_configure('fail', foreground='#c62828')
            self.tree.tag_configure('run', foreground=ACCENT)
            self.tree.pack(fill='both', expand=True, padx=16, pady=(2, 8))

            # 选项区
            opt = ttk.LabelFrame(self.root, text=' 转换选项 ')
            opt.pack(fill='x', padx=16, pady=(0, 10))

            row1 = ttk.Frame(opt)
            row1.pack(fill='x', padx=12, pady=(8, 2))
            ttk.Label(row1, text='输出格式：', background=BG).pack(
                side='left')
            self.fmt_var = tk.StringVar(value='epub')
            for text, val in (('EPUB（推荐）', 'epub'), ('TXT', 'txt'),
                              ('EPUB + TXT', 'both')):
                ttk.Radiobutton(row1, text=text, value=val,
                                variable=self.fmt_var).pack(
                    side='left', padx=(10, 0))

            row2 = ttk.Frame(opt)
            row2.pack(fill='x', padx=12, pady=6)
            ttk.Label(row2, text='输出目录：', background=BG).pack(
                side='left')
            self.out_var = tk.StringVar()
            ttk.Entry(row2, textvariable=self.out_var).pack(
                side='left', fill='x', expand=True, padx=(8, 0))
            ttk.Button(row2, text='浏览…',
                       command=self.choose_dir).pack(side='left', padx=(8, 0))

            row3 = ttk.Frame(opt)
            row3.pack(fill='x', padx=12, pady=(0, 8))
            self.reflow_var = tk.BooleanVar(value=True)
            ttk.Checkbutton(row3, text='智能合并断行，优化排版',
                            variable=self.reflow_var).pack(side='left')
            self.open_var = tk.BooleanVar(value=True)
            ttk.Checkbutton(row3, text='转换完成后打开输出目录',
                            variable=self.open_var).pack(side='left',
                                                         padx=(24, 0))

            # 底部
            bottom = ttk.Frame(self.root)
            bottom.pack(fill='x', padx=16, pady=(0, 6))
            self.progress = ttk.Progressbar(bottom, mode='determinate')
            self.progress.pack(side='left', fill='x', expand=True)
            self.btn_convert = ttk.Button(bottom, text='开始转换',
                                          style='Accent.TButton',
                                          command=self.start_convert)
            self.btn_convert.pack(side='left', padx=(12, 0))

            self.status = ttk.Label(self.root, text='请添加要转换的 UMD / JAR 文件',
                                    background=BG, foreground='#555555')
            self.status.pack(anchor='w', padx=18, pady=(0, 10))

        # ---------- 事件 ----------
        def add_files(self):
            paths = filedialog.askopenfilenames(
                title='选择电子书文件',
                filetypes=[('电子书 (UMD/JAR/ZIP)', '*.umd *.jar *.zip'),
                           ('所有文件', '*.*')])
            for p in paths:
                try:
                    fmt = detect_format(p)
                    status = '待转换'
                except Exception:
                    continue
                if any(f['path'] == p for f in self.files):
                    continue
                self.files.append({'path': p, 'fmt': fmt, 'status': status})
            self.refresh_tree()

        def remove_selected(self):
            for iid in self.tree.selection():
                idx = self.tree.index(iid)
                if 0 <= idx < len(self.files):
                    self.files.pop(idx)
            self.refresh_tree()

        def clear_files(self):
            self.files.clear()
            self.refresh_tree()

        def choose_dir(self):
            d = filedialog.askdirectory(title='选择输出目录')
            if d:
                self.out_var.set(d)

        def refresh_tree(self, statuses: dict[int, str] | None = None):
            self.tree.delete(*self.tree.get_children())
            for i, f in enumerate(self.files):
                status = (statuses or {}).get(i, f['status'])
                tag = ('ok' if '完成' in status
                       else 'fail' if '失败' in status
                       else 'run' if '转换中' in status else '')
                self.tree.insert('', 'end', values=(
                    f['path'], f['fmt'], status), tags=(tag,) if tag else ())
            self.progress.configure(maximum=max(len(self.files), 1),
                                    value=0)

        # ---------- 转换 ----------
        def start_convert(self):
            if self.converting:
                return
            if not self.files:
                messagebox.showwarning(APP_NAME, '请先添加要转换的文件。')
                return
            out_dir = self.out_var.get().strip()
            if not out_dir:
                out_dir = os.path.dirname(self.files[0]['path'])
                self.out_var.set(out_dir)
            if not os.path.isdir(out_dir):
                if messagebox.askyesno(APP_NAME,
                                       f'输出目录不存在：\n{out_dir}\n是否创建？'):
                    os.makedirs(out_dir, exist_ok=True)
                else:
                    return
            self.converting = True
            self.btn_convert.configure(state='disabled')
            self.progress.configure(maximum=len(self.files), value=0)
            self.status.configure(text='正在转换……')

            q: queue.Queue = queue.Queue()
            cfg = {'fmt': self.fmt_var.get(),
                   'reflow': self.reflow_var.get(),
                   'open': self.open_var.get()}

            def worker():
                results = []
                for i, f in enumerate(self.files):
                    q.put(('start', i))
                    try:
                        book, outputs = convert_file(
                            f['path'], out_dir, cfg['fmt'], cfg['reflow'])
                        desc = f"完成 《{book.title}》"
                        if book.kind == 'cartoon':
                            desc += f' · {len(book.chapters)} 页'
                        else:
                            desc += f' · {len(book.chapters)} 章'
                        q.put(('ok', i, desc))
                        results.append((True, f['path'], outputs))
                    except Exception as e:
                        q.put(('err', i, f'失败：{e}'))
                        results.append((False, f['path'], None))
                q.put(('done', results))

            threading.Thread(target=worker, daemon=True).start()
            self.root.after(120, lambda: self.poll(q, cfg))

        def poll(self, q: queue.Queue, cfg: dict):
            try:
                while True:
                    msg = q.get_nowait()
                    if msg[0] == 'start':
                        i = msg[1]
                        self.files[i]['status'] = '转换中…'
                    elif msg[0] in ('ok', 'err'):
                        i, desc = msg[1], msg[2]
                        self.files[i]['status'] = desc
                        self.progress.configure(value=self.progress['value'] + 1)
                    elif msg[0] == 'done':
                        self.finish(msg[1], cfg)
                        return
            except queue.Empty:
                pass
            statuses = {i: f['status'] for i, f in enumerate(self.files)}
            self.refresh_tree(statuses)
            self.root.after(120, lambda: self.poll(q, cfg))

        def finish(self, results, cfg: dict):
            self.converting = False
            self.btn_convert.configure(state='normal')
            ok = sum(1 for r, _, _ in results if r)
            fail = len(results) - ok
            if fail:
                self.status.configure(
                    text=f'转换结束：成功 {ok} 个，失败 {fail} 个（详见列表）')
                messagebox.showwarning(
                    APP_NAME, f'转换完成：成功 {ok} 个，失败 {fail} 个。\n'
                              '失败原因见列表"状态"列。')
            else:
                self.status.configure(text=f'转换完成：{ok} 个文件全部成功')
                messagebox.showinfo(APP_NAME, f'全部转换成功（{ok} 个文件）。')
            if cfg['open'] and ok:
                out_dir = self.out_var.get().strip()
                if out_dir and os.path.isdir(out_dir):
                    open_path_in_explorer(out_dir)

    root = tk.Tk()
    App(root)
    root.mainloop()


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        try:
            launch_gui()
        except ImportError:
            print('未找到 tkinter，无法启动图形界面。\n'
                  '可使用命令行模式：python3 ebook_converter.py 文件.umd -f txt')
            return 1
        return 0

    parser = argparse.ArgumentParser(
        prog='ebook_converter', description='UMD / JAR 电子书转 EPUB / TXT')
    parser.add_argument('files', nargs='+', help='待转换的 .umd / .jar 文件')
    parser.add_argument('-o', '--outdir', help='输出目录（默认与源文件相同）')
    parser.add_argument('-f', '--format', choices=('epub', 'txt', 'both'),
                        default='epub', help='输出格式（默认 epub）')
    parser.add_argument('--no-reflow', action='store_true',
                        help='不合并硬换行（保留原始行结构）')
    parser.add_argument('-V', '--version', action='version',
                        version=f'{APP_NAME} {APP_VERSION}')
    args = parser.parse_args(argv)
    return run_cli(args)


if __name__ == '__main__':
    sys.exit(main())
