"""Synthetic WXGF files: a gradient encoded with x265 through pillow-heif, then re-framed as WXGF.

STREAM is the stored output of encode_stream(), so the suite needs no encoder.
To regenerate, base64-encode the bytes that encode_stream() returns.
"""
import base64
import io
import struct

from PIL import Image

SIZE = (128, 64)


def gradient(size=SIZE):
    """A deterministic RGB test picture; no real image content."""
    image = Image.new("RGB", size)
    image.putdata([(x * 4 % 256, y * 5 % 256, (x + y) * 2 % 256) for y in range(size[1]) for x in range(size[0])])
    return image


def _boxes(data, start=0, end=None):
    end = len(data) if end is None else end
    while start < end:
        size, kind = struct.unpack(">I4s", data[start:start + 8])
        yield kind, start, start + size
        start += size


def _child(data, parent, kind, skip=0):
    _, begin, end = parent
    return next(b for b in _boxes(data, begin + 8 + skip, end) if b[0] == kind)


def encode_stream(size=SIZE):
    """Encode gradient() as a HEVC Annex B stream (VPS, SPS, PPS, slices); needs pillow-heif."""
    import pillow_heif
    out = io.BytesIO()
    pillow_heif.from_pillow(gradient(size)).save(out, quality=90)
    data = out.getvalue()
    meta = next(b for b in _boxes(data) if b[0] == b"meta")
    ipco = _child(data, _child(data, meta, b"iprp", 4), b"ipco")
    hvcc = _child(data, ipco, b"hvcC")
    record, units, position = data[hvcc[1] + 8:hvcc[2]], [], 23
    for _ in range(record[22]):
        count = struct.unpack(">H", record[position + 1:position + 3])[0]; position += 3
        for _ in range(count):
            length = struct.unpack(">H", record[position:position + 2])[0]
            units.append(record[position + 2:position + 2 + length]); position += 2 + length
    mdat = next(b for b in _boxes(data) if b[0] == b"mdat")
    payload, position = data[mdat[1] + 8:mdat[2]], 0
    while position < len(payload):
        length = struct.unpack(">I", payload[position:position + 4])[0]
        units.append(payload[position + 4:position + 4 + length]); position += 4 + length
    return b"".join(b"\x00\x00\x00\x01" + u for u in units)


STREAM = base64.b64decode(
    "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"
)


def annex_b():
    """The stored synthetic HEVC still picture."""
    return STREAM


def heif_boxes(data):
    """Return {path: (start, end)} for the boxes of a HEIF file this project writes."""
    found = {}

    def walk(begin, end, prefix, nested):
        for kind, start, stop in _boxes(data, begin, end):
            name = prefix + kind.decode("latin1")
            found[name] = (start, stop)
            if kind in nested:
                walk(start + 8 + nested[kind], stop, name + "/", nested)
    walk(0, len(data), "", {b"meta": 4, b"iprp": 0, b"ipco": 0, b"iinf": 6, b"dinf": 0, b"dref": 8})
    return found


class FakePillowHeif:
    """Stand-in for pillow-heif: checks the HEIF container the bridge built, then returns gradient() at its size.

    The suite never loads the real, GPLv2-licensed wheel.
    """
    opened = []

    @classmethod
    def open_heif(cls, data, convert_hdr_to_8bit=False):
        boxes = heif_boxes(data)
        assert data[8:12] == b"heic" and "meta/iprp/ipco/hvcC" in boxes and "mdat" in boxes
        start, _ = boxes["meta/iprp/ipco/ispe"]
        size = struct.unpack(">II", data[start + 12:start + 20])
        cls.opened.append(size)

        class Image:
            @staticmethod
            def to_pillow():
                return gradient(size)
        return Image


def wxgf(stream=None, *, header=b"\x13\x00\x02\x00\x80\x00\x40\x00\x00\x00\x00\x00"):
    """Frame an Annex B stream as WXGF: magic, a synthetic header, then the stream."""
    stream = annex_b() if stream is None else stream
    return b"wxgf" + header + struct.pack(">I", len(stream)) + stream
