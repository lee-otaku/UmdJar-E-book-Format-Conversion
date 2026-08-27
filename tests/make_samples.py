#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 UMD/JAR 测试样例电子书。"""
import os
import struct
import zipfile
import zlib

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'samples')
os.makedirs(OUT, exist_ok=True)


# ---------- 小图片工厂 ----------
def make_png(w, h, rgb):
    """生成纯色 PNG。"""
    def chunk(ctype, payload):
        return (struct.pack('>I', len(payload)) + ctype + payload
                + struct.pack('>I', zlib.crc32(ctype + payload) & 0xffffffff))
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    raw = b''.join(b'\x00' + bytes(rgb) * w for _ in range(h))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr)
            + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


def make_jpeg(w, h, rgb):
    """极简 JPEG（基线灰度，全部 MCUs 取同一 DC 值，AC 全零）。"""
    def marker(m, payload=b''):
        if payload:
            return bytes([0xFF, m]) + struct.pack('>H', len(payload) + 2) + payload
        return bytes([0xFF, m])

    huff_dc = bytes([0x00, 0x01, 0x05, 0x01, 0x01, 0x01, 0x01, 0x01,
                     0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
    huff_ac = bytes([0x00, 0x02, 0x01, 0x03, 0x03, 0x02, 0x04, 0x03,
                     0x05, 0x05, 0x04, 0x04, 0x00, 0x00, 0x01, 0x7D])

    out = bytearray()
    out += b'\xff\xd8'                       # SOI
    out += marker(0xE0, b'JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00')
    out += marker(0xDB, b'\x00' + bytes([16] + [8] + [1] * 15))
    out += marker(0xC0, struct.pack('>HBHHB', 8, h, w, 1, 0x11))
    out += marker(0xC4, b'\x00\x01\x00' + huff_dc)
    out += marker(0xC4, b'\x10\x01\x01' + huff_ac)
    out += marker(0xDA, b'\x01\x01\x00\x00\x3f\x00')
    val = rgb[0]                            # 用红色分量当 DC 值
    mcus = ((w + 7) // 8) * ((h + 7) // 8)
    # DC 差分编码：类别表
    dc_codes = {0: '00', 1: '010', 2: '011', 3: '100', 4: '101',
                5: '110', 6: '1110', 7: '11110', 8: '111110',
                9: '1111110', 10: '11111110', 11: '111111110'}
    bitbuf = ''
    for i in range(mcus):
        diff = val if i == 0 else 0
        cat = diff.bit_length() if diff else 0
        code = dc_codes.get(cat, '00')
        bitbuf += code
        if cat:
            bitbuf += format(diff, '0%db' % cat) if diff >= 0 \
                else format(diff + (1 << cat) - 1, '0%db' % cat)
        bitbuf += '1010'                    # EOB（AC 全零）
        while len(bitbuf) >= 8:
            b = int(bitbuf[:8], 2)
            out.append(b)
            bitbuf = bitbuf[8:]
            if b == 0xFF:
                out.append(0x00)
    if bitbuf:
        bitbuf += '1' * (8 - len(bitbuf))
        b = int(bitbuf[:8], 2)
        out.append(b)
        if b == 0xFF:
            out.append(0x00)
    out += b'\xff\xd9'                       # EOI
    return bytes(out)


def make_bmp(w, h, rgb):
    row_size = (w * 3 + 3) // 4 * 4
    px = bytearray()
    for _ in range(h):
        px += bytes(rgb) * w + b'\x00' * (row_size - w * 3)
    return (b'BM' + struct.pack('<IHHI', 54 + len(px), 0, 0, 54)
            + struct.pack('<IiiHHIIiiII', 40, w, h, 1, 24, 0, len(px),
                          2835, 2835, 0, 0) + bytes(px))


# ---------- UMD 构造 ----------
def umd_func(ctype: int, content: bytes) -> bytes:
    total = 5 + len(content)
    return bytes([0x23, (ctype >> 8) & 0xFF, ctype & 0xFF, 0]) + \
        bytes([total]) + content


def umd_data(randval: int, content: bytes) -> bytes:
    total = 9 + len(content)
    return b'\x24' + struct.pack('<II', randval, total) + content


def build_umd_text():
    """UMD 文本书：3 章 + 章节偏移/标题 + 封面。"""
    chapters = [
        ('第一章 山中遇险',
         '　　清晨的雾气还未散去，少年便背起行囊踏上了山路。\n'
         '山路崎岖，两旁的松树在风中轻轻摇晃，仿佛在为他送行。\n'
         '他不知道，这一去，命运将彻底改变。\n'
         '　　“站住！”身后忽然传来一声大喝。\n'
         '少年回头，只见三名城卫朝他奔来。\n'
         '他没有犹豫，转身钻进了密林深处，身形很快消失在雾气里。\n'),
        ('第二章 古洞奇缘',
         '　　密林深处有一个隐蔽的山洞，洞口被藤蔓遮掩。\n'
         '洞中石壁上刻满了古老的文字，隐隐透着微光。\n'
         '少年伸手触摸，忽觉一股暖流涌入体内，四肢百骸说不出的舒畅。\n'
         '　　“这是……传说中的上古心法！”他失声道。\n'
         '他盘膝坐下，按照石壁所载开始修炼，物我两忘。\n'
         '一夜之间，脱胎换骨。\n'),
        ('第三章 初入江湖',
         '　　三个月后，少年走出深山，眼前豁然开朗。\n'
         '江湖上多了一个神秘的年轻人，出手不凡。\n'
         '没有人知道他从哪里来，也没有人知道他的师承来历。\n'
         '　　“在下姓林，单名一个凡字。”他拱手道。\n'
         '从此，武林中流传起一个名字——林凡。\n'),
    ]
    enc, offsets, titles_enc = [], [], []
    pos = 0
    for title, body in chapters:
        offsets.append(pos)
        b = (title + '\n' + body).encode('utf-16-le')
        enc.append(b)
        pos += len(b)
        tb = title.encode('utf-16-le')
        titles_enc.append(bytes([len(tb)]) + tb)
    body = b''.join(enc)

    rand_content, rand_off = 0x11223344, 0x55667788
    rand_title, rand_cover = 0x99AABBCC, 0xDDEEFF00

    parts = [
        b'\x89\x9b\x9a\xde',
        b'\x0d\x0a\x1a\x0a',
        umd_func(0x01, bytes([0x01])),
        umd_func(0x02, '凡人修仙测试卷'.encode('utf-16-le')),
        umd_func(0x03, '测试作者'.encode('utf-16-le')),
        umd_func(0x0b, b'\x00\x00\x00\x00'),
        umd_func(0x84, struct.pack('<I', rand_off)),
        umd_func(0x84, struct.pack('<I', rand_title)),
        umd_func(0x82, struct.pack('<I', rand_cover)),
        umd_data(rand_off, b''.join(struct.pack('<I', o) for o in offsets)),
        umd_data(rand_title, b''.join(titles_enc)),
        umd_data(rand_cover, make_jpeg(60, 90, (200, 60, 60))),
        umd_data(rand_content, zlib.compress(body)),
        b'\x0d\x0a\x1a\x0a',
    ]
    path = os.path.join(OUT, '凡人修仙测试卷.umd')
    with open(path, 'wb') as f:
        f.write(b''.join(parts))
    return path


def build_umd_cartoon():
    """UMD 漫画书：纯图片页（PNG/JPEG/BMP 混合）。"""
    rand_content = 0xAABBCCDD
    parts = [
        b'\x89\x9b\x9a\xde',
        b'\x0d\x0a\x1a\x0a',
        umd_func(0x01, bytes([0x02])),
        umd_func(0x02, '连环画测试'.encode('utf-16-le')),
        umd_func(0x03, '无名画师'.encode('utf-16-le')),
    ]
    imgs = [
        make_png(80, 120, (180, 80, 80)),
        make_png(80, 120, (80, 150, 80)),
        make_jpeg(80, 120, (80, 80, 160)),
        make_bmp(80, 120, (150, 150, 60)),
    ]
    for img in imgs:
        parts.append(umd_data(rand_content, img))
    parts.append(b'\x0d\x0a\x1a\x0a')
    path = os.path.join(OUT, '连环画测试.umd')
    with open(path, 'wb') as f:
        f.write(b''.join(parts))
    return path


# ---------- JAR 构造 ----------
def build_jar():
    """JAR 电子书：目录页 + 3 个 HTML 章节 + 图片。"""
    path = os.path.join(OUT, '江湖旧事测试.jar')
    cover = make_jpeg(60, 90, (60, 120, 180))
    illu1 = make_png(100, 70, (200, 160, 60))
    illu2 = make_bmp(70, 90, (120, 60, 170))

    toc = """<html><head><title>目录</title></head><body>
<p>目录</p>
<p><a href="1.html">第一章 夜雨客栈</a></p>
<p><a href="2.html">第二章 黑衣人</a></p>
<p><a href="3.html">第三章 尘埃落定</a></p>
</body></html>"""

    ch1 = """<html><head><title>第一章 夜雨客栈</title></head><body>
<p>第一章 夜雨客栈</p>
<p>　　夜雨潇潇，官道上只有一家客栈还亮着灯。</p>
<p>　　掌柜的打着算盘，斜眼看着门口的风尘客。</p>
<p>　　“客官，打尖还是住店？”</p>
<p><img src="p/illu1.png"/></p>
<p>　　那人摘下斗笠，露出一张苍白的脸。</p>
<p>　　“住店。要最里间的房。”</p>
</body></html>"""

    ch2 = """<html><head><title>第二章 黑衣人</title></head><body>
<p>　　三更时分，客栈后院忽然传来瓦片碎裂之声。</p>
<p>　　黑衣人踏瓦而来，身法快如鬼魅。</p>
<p>　　房中的客人却似早已料到，缓缓推开了窗。</p>
<p><img src="p/illu2.bmp"/></p>
<p>　　“等你好久了。”他说。</p>
</body></html>"""

    ch3 = """<html><head><title>第三章 尘埃落定</title></head><body>
<p>　　天亮时雨停了，客栈恢复平静。</p>
<p>　　只是掌柜的发现，后院多了一座新坟。</p>
<p>　　江湖恩怨，从来如此——</p>
<p>　　来时风雨，去时无声。</p>
</body></html>"""

    manifest = ('Manifest-Version: 1.0\n'
                'MIDlet-Name: 江湖旧事测试\n'
                'MIDlet-Vendor: 测试书坊\n'
                'MIDlet-1: 江湖旧事测试, , com.test.Book\n'
                'MicroEdition-Profile: MIDP-2.0\n'
                'MicroEdition-Configuration: CLDC-1.0\n')

    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('META-INF/MANIFEST.MF', manifest)
        zf.writestr('0.html', toc)
        zf.writestr('1.html', ch1)
        zf.writestr('2.html', ch2)
        zf.writestr('3.html', ch3)
        zf.writestr('cover.jpg', cover)
        zf.writestr('p/illu1.png', illu1)
        zf.writestr('p/illu2.bmp', illu2)
        zf.writestr('com/test/Book.class', b'\xca\xfe\xba\xbe\x00\x00')
    return path


if __name__ == '__main__':
    print(build_umd_text())
    print(build_umd_cartoon())
    print(build_jar())
    print('样例生成完毕')
