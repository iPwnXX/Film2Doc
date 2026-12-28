"""把称呼（含中文）画成一条字，贴在每张脸上方。用 macOS 自带的排字功能，不装字体、不联网。别的系统画不了，返回 None，由命令的文字输出对照。"""
import ctypes as C
import sys
from functools import lru_cache

HEIGHT, SIZE, SMALL = 26, 17, 11  # 字条高度；字号从大往小试，太长就截断加省略号。全名总在命令的文字输出里


class _Rect(C.Structure):
    _fields_ = [(k, C.c_double) for k in "xywh"]


@lru_cache(1)
def _lib():
    if sys.platform != "darwin":
        return None
    try:
        cf, cg, ct = (C.CDLL(f"/System/Library/Frameworks/{n}.framework/{n}") for n in ("CoreFoundation", "CoreGraphics", "CoreText"))
    except OSError:
        return None
    P, D, L = C.c_void_p, C.c_double, C.c_long
    for lib, name, res, args in (
            (cf, "CFStringCreateWithBytes", P, [P, C.c_char_p, L, C.c_uint32, C.c_bool]), (cf, "CFRelease", None, [P]),
            (cf, "CFDictionaryCreate", P, [P, P, P, L, P, P]), (cf, "CFAttributedStringCreate", P, [P, P, P]),
            (cg, "CGColorSpaceCreateDeviceGray", P, []), (cg, "CGBitmapContextCreate", P, [P, C.c_size_t, C.c_size_t, C.c_size_t, C.c_size_t, P, C.c_uint32]),
            (cg, "CGContextSetTextPosition", None, [P, D, D]), (cg, "CGContextSetGrayFillColor", None, [P, D, D]),
            (ct, "CTFontCreateWithName", P, [P, D, P]), (ct, "CTLineCreateWithAttributedString", P, [P]),
            (ct, "CTLineGetTypographicBounds", D, [P, P, P, P]), (ct, "CTLineDraw", None, [P, P])):
        f = getattr(lib, name)
        f.restype, f.argtypes = res, args
    return cf, cg, ct


def _line(text, size):
    cf, _, ct = _lib()
    s = lambda x: cf.CFStringCreateWithBytes(None, x.encode(), len(x.encode()), 0x08000100, False)
    face, words = s("PingFangSC-Semibold"), s(text)
    font = ct.CTFontCreateWithName(face, size, None)
    keys = (C.c_void_p * 2)(*(C.c_void_p.in_dll(ct, k).value for k in ("kCTFontAttributeName", "kCTForegroundColorFromContextAttributeName")))
    vals = (C.c_void_p * 2)(font, C.c_void_p.in_dll(cf, "kCFBooleanTrue").value)
    call = lambda k: C.addressof(C.c_char.in_dll(cf, k))
    attr = cf.CFDictionaryCreate(None, keys, vals, 2, call("kCFTypeDictionaryKeyCallBacks"), call("kCFTypeDictionaryValueCallBacks"))
    rich = cf.CFAttributedStringCreate(None, words, attr)
    line = ct.CTLineCreateWithAttributedString(rich)
    for x in (face, words, font, attr, rich):
        cf.CFRelease(x)
    return line, ct.CTLineGetTypographicBounds(line, None, None, None)


def strip(text, width) -> bytes | None:
    """黑底白字的一条，宽 width、高 HEIGHT 的 RGB。画不了返回 None。"""
    if not _lib():
        return None
    cf, cg, ct = _lib()
    text, size = " ".join(str(text or "").split()), SIZE
    line, long = _line(text, size)
    while long > width - 8 and (size > SMALL or len(text) > 2):
        cf.CFRelease(line)
        if size > SMALL:
            size -= 1
        else:
            text = text.rstrip("…")[:-1] + "…"
        line, long = _line(text, size)
    buf, space = (C.c_ubyte * (width * HEIGHT))(), cg.CGColorSpaceCreateDeviceGray()
    ctx = cg.CGBitmapContextCreate(buf, width, HEIGHT, 8, width, space, 0)
    if ctx:
        cg.CGContextSetGrayFillColor(ctx, 1, 1)
        cg.CGContextSetTextPosition(ctx, 4, 7)
        ct.CTLineDraw(line, ctx)
        cf.CFRelease(ctx)
    cf.CFRelease(space)
    cf.CFRelease(line)
    return bytes(x for g in bytes(buf) for x in (g, g, g)) if ctx else None
