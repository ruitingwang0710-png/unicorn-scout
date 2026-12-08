"""docrender: turn a list of layout blocks into an editable .docx and a .pdf.

Stdlib only. The .docx is plain WordprocessingML that Word, WPS and LibreOffice
open and edit. For PDF, LibreOffice is used when installed (faithful to the
.docx); otherwise a small built-in writer produces a clean single-column PDF
with a standard non-embedded CJK font. Blocks:
  {"t": "name"|"contact"|"section"|"sub"|"bullet"|"para", "text": ...}
  {"t": "item", "left": ..., "right": ...}
"""
from __future__ import annotations

import itertools
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

# ---------------------------------------------------------------- docx
_CT = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
       '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
       '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
       '<Default Extension="xml" ContentType="application/xml"/>'
       '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
       'wordprocessingml.document.main+xml"/></Types>')
_RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
         '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
         'officeDocument" Target="word/document.xml"/></Relationships>')
_TEXT_WIDTH = 9638          # A4 width minus 2 cm margins, in twentieths of a point


def _run(text, size, bold=False, italic=False, color=None):
    rpr = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei" w:cs="Calibri"/>'
    rpr += ("<w:b/>" if bold else "") + ("<w:i/>" if italic else "")
    rpr += ('<w:color w:val="%s"/>' % color if color else "")
    rpr += '<w:sz w:val="%d"/><w:szCs w:val="%d"/>' % (size, size)
    return '<w:r><w:rPr>%s</w:rPr><w:t xml:space="preserve">%s</w:t></w:r>' % (rpr, escape(_XML_BAD.sub("", text)))


def _para(runs, ppr):
    return "<w:p><w:pPr>%s</w:pPr>%s</w:p>" % (ppr, runs)


def _docx_body(blocks):
    out = []
    for b in blocks:
        t = b["t"]
        if t == "name":
            out.append(_para(_run(b["text"], 36, bold=True), '<w:spacing w:before="0" w:after="40"/><w:jc w:val="center"/>'))
        elif t == "contact":
            out.append(_para(_run(b["text"], 19, color="444444"), '<w:spacing w:before="0" w:after="120"/><w:jc w:val="center"/>'))
        elif t == "section":
            out.append(_para(_run(b["text"], 24, bold=True, color="1F3864"),
                             '<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="1F3864"/></w:pBdr>'
                             '<w:spacing w:before="200" w:after="80"/>'))
        elif t == "item":
            runs = _run(b["left"], 21, bold=True)
            if b.get("right"):
                runs += "<w:r><w:tab/></w:r>" + _run(b["right"], 19, color="444444")
            out.append(_para(runs, '<w:tabs><w:tab w:val="right" w:pos="%d"/></w:tabs>'
                                   '<w:spacing w:before="80" w:after="20"/>' % _TEXT_WIDTH))
        elif t == "sub":
            out.append(_para(_run(b["text"], 19, italic=True, color="444444"), '<w:spacing w:before="0" w:after="20"/>'))
        elif t == "bullet":
            out.append(_para(_run("• " + b["text"], 20),
                             '<w:spacing w:before="0" w:after="20"/><w:ind w:left="300" w:hanging="200"/>'))
        else:
            out.append(_para(_run(b["text"], 20), '<w:spacing w:before="0" w:after="60"/>'))
    return "".join(out)


def write_docx(blocks, path):
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>%s'
           '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1021" w:right="1134" w:bottom="1021" '
           'w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>'
           % _docx_body(blocks))
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CT)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/document.xml", doc)
    return path


# ---------------------------------------------------------------- pdf (built-in fallback)
_HELV = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556,
         556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778,
         722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278,
         278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
         556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584]
_PAGE_W, _PAGE_H, _LEFT, _RIGHT, _TOP, _BOTTOM = 595.0, 842.0, 50.0, 545.0, 794.0, 52.0
_NO_LINE_START = set("，。、；：！？）》」』”’%,.;:!?)")
_ASCII_MAP = {"–": "-", "—": "-", " ": " ", "\t": " "}


def _clean(s):
    s = "".join(_ASCII_MAP.get(c, c) for c in str(s or ""))
    return "".join(c if ord(c) < 0x10000 else "?" for c in _XML_BAD.sub("", s))


# Characters drawn with Helvetica (WinAnsi) rather than the CJK font. The CJK font is not
# embedded, and viewers disagree about Latin-1 symbols in it (macOS shows "·" as "▲" and
# "©" as "£"), so everything cp1252 can encode reliably goes to the Latin font instead.
_LATIN_EXTRA = {"•": 350, "™": 1000, "€": 556, "·": 278, "©": 737, "®": 737, "°": 400, "±": 584,
                "×": 584, "÷": 584, "«": 556, "»": 556, "¡": 333, "¿": 611, "§": 556, "¶": 537}


def _latin(ch):
    o = ord(ch)
    return 0x20 <= o <= 0x7E or 0xA1 <= o <= 0xFF or ch in _LATIN_EXTRA


def _cw(ch, size):
    o = ord(ch)
    if 32 <= o <= 126:
        w = _HELV[o - 32]
    elif _latin(ch):
        w = _LATIN_EXTRA.get(ch, 667 if ch.isupper() else 556)
    else:
        w = 1000
    return w * size / 1000.0


def _width(s, size):
    return sum(_cw(c, size) for c in s)


def _wrap(text, size, width):
    lines, cur = [], ""
    for tok in re.findall(r"[\x21-\x7e]+|\s+|.", _clean(text)):
        if tok.isspace():
            tok = " "
        if _width(cur + tok, size) <= width or (len(tok) == 1 and tok in _NO_LINE_START):
            cur += tok
            continue
        if cur.strip():
            lines.append(cur.rstrip())
        cur = "" if tok == " " else tok
        while _width(cur, size) > width:                  # one unbreakable token wider than the line
            cut = max(1, next((i for i in range(1, len(cur) + 1) if _width(cur[:i], size) > width), len(cur)) - 1)
            lines.append(cur[:cut])
            cur = cur[cut:]
    if cur.strip():
        lines.append(cur.rstrip())
    return lines or [""]


def _show(text, x, y, size, bold=False, rgb=(0, 0, 0)):
    """PDF operators drawing one line: Helvetica for ASCII runs, CJK font for the rest."""
    ops = ["BT", "%.3f %.3f %.3f rg %.3f %.3f %.3f RG" % (rgb + rgb),
           "2 Tr 0.35 w" if bold else "0 Tr", "%.2f %.2f Td" % (x, y)]
    for is_latin, group in itertools.groupby(text, _latin):
        seg = "".join(group)
        if is_latin:                                   # cp1252 bytes, hex-encoded: nothing to escape
            ops.append("/F2 %.1f Tf <%s> Tj" % (size, seg.encode("cp1252", "replace").hex().upper()))
        else:
            ops.append("/F1 %.1f Tf <%s> Tj" % (size, seg.encode("utf-16-be").hex().upper()))
    ops.append("ET")
    return "\n".join(ops)


class _Canvas:
    def __init__(self):
        self.pages, self.ops, self.y = [], [], _TOP

    def need(self, h):
        if self.y - h < _BOTTOM:
            self.pages.append(self.ops)
            self.ops, self.y = [], _TOP

    def line(self, text, size, lead, x=_LEFT, bold=False, rgb=(0, 0, 0), center=False):
        self.need(lead)
        self.y -= lead
        if center:
            x = (_PAGE_W - _width(text, size)) / 2.0
        self.ops.append(_show(text, x, self.y, size, bold, rgb))


def _layout(blocks):
    c, grey, navy = _Canvas(), (0.27, 0.27, 0.27), (0.12, 0.22, 0.39)
    full = _RIGHT - _LEFT
    for b in blocks:
        t = b["t"]
        if t == "name":
            c.line(_clean(b["text"]), 18, 22, bold=True, center=True)
        elif t == "contact":
            for ln in _wrap(b["text"], 9.5, full):
                c.line(ln, 9.5, 14, rgb=grey, center=True)
            c.y -= 4
        elif t == "section":
            c.need(40)
            c.y -= 8
            c.line(_clean(b["text"]), 12, 15, bold=True, rgb=navy)
            c.ops.append("%.3f %.3f %.3f RG 0.7 w %.2f %.2f m %.2f %.2f l S" % (navy + (_LEFT, c.y - 4, _RIGHT, c.y - 4)))
            c.y -= 7
        elif t == "item":
            right = _clean(b.get("right") or "")
            rw = _width(right, 9.5)
            c.need(30)
            for i, ln in enumerate(_wrap(b["left"], 10.5, full - rw - 12)):
                c.line(ln, 10.5, 16 if i == 0 else 14, bold=True)
                if i == 0 and right:
                    c.ops.append(_show(right, _RIGHT - rw, c.y, 9.5, rgb=grey))
        elif t == "sub":
            for ln in _wrap(b["text"], 9.5, full):
                c.line(ln, 9.5, 13, rgb=grey)
        elif t == "bullet":
            for i, ln in enumerate(_wrap(b["text"], 10, full - 14)):
                c.line(ln, 10, 14.5, x=_LEFT + 14)
                if i == 0:
                    c.ops.append("0 0 0 rg %.2f %.2f 2.4 2.4 re f" % (_LEFT + 5, c.y + 2.6))
        else:
            for ln in _wrap(b["text"], 10, full):
                c.line(ln, 10, 14.5)
            c.y -= 2
    c.pages.append(c.ops)
    return c.pages


def write_pdf_builtin(blocks, path):
    pages = _layout(blocks)
    objs = [None, None,
            b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H "
            b"/DescendantFonts [4 0 R] >>",
            b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light /CIDSystemInfo << /Registry (Adobe) "
            b"/Ordering (GB1) /Supplement 2 >> /FontDescriptor 5 0 R /DW 1000 >>",
            b"<< /Type /FontDescriptor /FontName /STSong-Light /Flags 6 /FontBBox [-25 -254 1000 880] "
            b"/ItalicAngle 0 /Ascent 880 /Descent -120 /CapHeight 880 /StemV 93 >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    kids = []
    for ops in pages:
        stream = "\n".join(ops).encode("latin-1")
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R "
                    b"/Resources << /Font << /F1 3 0 R /F2 6 0 R >> >> >>" % len(objs))
        kids.append(len(objs))
    objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(kids), " ".join("%d 0 R" % k for k in kids).encode())
    out, offsets = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    Path(path).write_bytes(bytes(out))
    return path


def _soffice():
    for cand in (shutil.which("soffice"), shutil.which("libreoffice"),
                 "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if cand and Path(cand).exists():
            return cand
    return None


def write_pdf(blocks, docx_path, pdf_path, engine="auto"):
    """Returns (path or None, engine used). engine: auto | libreoffice | builtin | none."""
    if engine == "none":
        return None, "none"
    exe = _soffice() if engine in ("auto", "libreoffice") else None
    if exe:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(docx_path)],
                               timeout=120, capture_output=True, check=True)
                produced = Path(tmp) / (Path(docx_path).stem + ".pdf")
                if produced.exists():
                    shutil.copyfile(str(produced), str(pdf_path))
                    return pdf_path, "libreoffice"
        except (OSError, subprocess.SubprocessError):
            pass
    if engine == "libreoffice":
        return None, "libreoffice-unavailable"
    return write_pdf_builtin(blocks, pdf_path), "builtin"
