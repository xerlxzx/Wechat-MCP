"""Decode WeChat WXGF still images: a short header in front of one HEVC picture.

The HEVC stream is checked here (one VPS, one picture, bounded dimensions) and
then decoded by pillow-heif in process, or by an ffmpeg binary when pillow-heif
is not installed. A file with an alpha stream or more than one picture stays
unsupported: a first frame never stands in for the whole image.
"""
import io
import os
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass

from PIL import Image

from ..core.errors import BridgeError

DECODER_VERSION = "wxgf-hevc-jpeg95-v1"
JPEG_QUALITY = 95
FFMPEG_TIMEOUT = 15
# The first VPS sits after the header and an optional ICC profile; real files place it within the first kilobyte.
MAX_HEADER_BYTES = 65536
# HEVC level 6.2 tops out at 8192 x 4320; one side above 16384 is never a real photo.
MAX_SIDE = 16384
VPS, SPS, PPS = 32, 33, 34
FFMPEG_PATHS = ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")


@dataclass(frozen=True)
class HevcStill:
    """One validated HEVC picture: parameter sets, slice units and the SPS facts the container needs."""
    vps: bytes
    sps: bytes
    pps: tuple[bytes, ...]
    slices: tuple[bytes, ...]
    profile_tier_level: bytes
    sub_layers: int
    chroma_format: int
    luma_bits: int
    chroma_bits: int
    width: int
    height: int
    coded: tuple[int, int]

    def annex_b(self) -> bytes:
        """The picture as an Annex B byte stream with four-byte start codes."""
        return b"".join(b"\x00\x00\x00\x01" + unit for unit in (self.vps, self.sps, *self.pps, *self.slices))


def _units(stream: bytes) -> list[bytes]:
    starts, position = [], 0
    while (found := stream.find(b"\x00\x00\x01", position)) >= 0:
        starts.append(found + 3)
        position = found + 3
    units = []
    for index, begin in enumerate(starts):
        end = starts[index + 1] - 3 if index + 1 < len(starts) else len(stream)
        unit = stream[begin:end]
        # Zero bytes before the next start code belong to that start code.
        units.append(unit.rstrip(b"\x00") if index + 1 < len(starts) else unit)
    return [u for u in units if len(u) >= 2]


def _rbsp(unit: bytes) -> bytes:
    out, zeros = bytearray(), 0
    for byte in unit:
        if zeros >= 2 and byte == 3:
            zeros = 0
            continue
        out.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(out)


class _Bits:
    def __init__(self, data: bytes):
        self.data, self.position = data, 0

    def u(self, count: int) -> int:
        if self.position + count > len(self.data) * 8:
            raise BridgeError("malformed_image")
        value = 0
        for _ in range(count):
            value = (value << 1) | ((self.data[self.position >> 3] >> (7 - (self.position & 7))) & 1)
            self.position += 1
        return value

    def ue(self) -> int:
        zeros = 0
        while self.u(1) == 0:
            zeros += 1
            if zeros > 31:
                raise BridgeError("malformed_image")
        return (1 << zeros) - 1 + self.u(zeros)


def _parse_sps(unit: bytes) -> dict:
    bits = _Bits(_rbsp(unit)[2:])
    bits.u(4)
    sub_layers = bits.u(3)
    bits.u(1)
    start = bits.position
    bits.u(8); bits.u(32); bits.u(48); bits.u(8)
    profile_tier_level = bits.data[start // 8:start // 8 + 12]
    present = [(bits.u(1), bits.u(1)) for _ in range(sub_layers)]
    if sub_layers:
        bits.u(2 * (8 - sub_layers))
    for profile_present, level_present in present:
        bits.u(88 if profile_present else 0)
        bits.u(8 if level_present else 0)
    bits.ue()
    chroma = bits.ue()
    if chroma > 3:
        raise BridgeError("malformed_image")
    if chroma == 3:
        bits.u(1)
    width, height = bits.ue(), bits.ue()
    # Decoders allocate the coded size, before cropping, so the limits apply to it.
    coded = (width, height)
    if not 0 < width <= MAX_SIDE or not 0 < height <= MAX_SIDE:
        raise BridgeError("image_dimensions_limit")
    if bits.u(1):
        left, right, top, bottom = bits.ue(), bits.ue(), bits.ue(), bits.ue()
        step_x = 1 if chroma in (0, 3) else 2
        step_y = 2 if chroma == 1 else 1
        width -= step_x * (left + right)
        height -= step_y * (top + bottom)
    luma, chroma_bits = bits.ue() + 8, bits.ue() + 8
    if width < 1 or height < 1 or luma > 16 or chroma_bits > 16:
        raise BridgeError("malformed_image")
    return {"profile_tier_level": profile_tier_level, "sub_layers": sub_layers, "chroma_format": chroma,
            "luma_bits": luma, "chroma_bits": chroma_bits, "width": width, "height": height, "coded": coded}


def parse(raw: bytes, *, max_pixels: int) -> HevcStill:
    """Find and check the single HEVC picture in WXGF bytes.

    Raises unsupported_image_format for alpha, animated or unrecognized layouts,
    malformed_image for a broken stream and image_dimensions_limit past max_pixels.
    """
    if not raw.startswith(b"wxgf"):
        raise BridgeError("unsupported_image_format")
    start = raw.find(b"\x00\x00\x00\x01\x40\x01", 4, MAX_HEADER_BYTES)
    if start < 0:
        raise BridgeError("unsupported_image_format")
    units = _units(raw[start:])
    kinds = [(u[0] >> 1) & 0x3F for u in units]
    vps = [u for u, k in zip(units, kinds) if k == VPS]
    sps = [u for u, k in zip(units, kinds) if k == SPS]
    pps = [u for u, k in zip(units, kinds) if k == PPS]
    slices = [u for u, k in zip(units, kinds) if k < 32]
    # first_slice_segment_in_pic_flag opens each picture; more than one picture is animation.
    pictures = sum(1 for u in slices if len(u) > 2 and u[2] & 0x80)
    if len(vps) != 1 or len(sps) != 1 or not pps or pictures != 1 or not slices[0][2] & 0x80:
        raise BridgeError("unsupported_image_format")
    if any(u[0] & 0x01 or u[1] >> 3 for u in units):
        # nuh_layer_id other than zero carries an extra layer such as alpha.
        raise BridgeError("unsupported_image_format")
    facts = _parse_sps(sps[0])
    if facts["coded"][0] * facts["coded"][1] > max_pixels:
        raise BridgeError("image_dimensions_limit")
    return HevcStill(vps[0], sps[0], tuple(pps), tuple(slices), **facts)


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _full_box(kind: bytes, version: int, flags: int, payload: bytes) -> bytes:
    return _box(kind, struct.pack(">I", (version << 24) | flags) + payload)


def heif(still: HevcStill) -> bytes:
    """Wrap the picture in a minimal single-image HEIF file (ISO/IEC 23008-12)."""
    hvcc = (bytes([1]) + still.profile_tier_level + struct.pack(">H", 0xF000)
            + bytes([0xFC, 0xFC | still.chroma_format, 0xF8 | (still.luma_bits - 8), 0xF8 | (still.chroma_bits - 8)])
            + struct.pack(">H", 0) + bytes([((still.sub_layers + 1) & 7) << 3 | 0x04 | 0x03]))
    arrays = b""
    for kind, units in ((VPS, (still.vps,)), (SPS, (still.sps,)), (PPS, still.pps)):
        arrays += bytes([0x80 | kind]) + struct.pack(">H", len(units)) + b"".join(struct.pack(">H", len(u)) + u for u in units)
    hvcc += bytes([3]) + arrays
    data = b"".join(struct.pack(">I", len(u)) + u for u in still.slices)
    ftyp = _box(b"ftyp", b"heic" + struct.pack(">I", 0) + b"mif1heic")
    hdlr = _full_box(b"hdlr", 0, 0, struct.pack(">I", 0) + b"pict" + bytes(13))
    dinf = _box(b"dinf", _full_box(b"dref", 0, 0, struct.pack(">I", 1) + _full_box(b"url ", 0, 1, b"")))
    pitm = _full_box(b"pitm", 0, 0, struct.pack(">H", 1))
    iinf = _full_box(b"iinf", 0, 0, struct.pack(">H", 1) + _full_box(b"infe", 2, 0, struct.pack(">HH", 1, 0) + b"hvc1\x00"))
    pixi = _full_box(b"pixi", 0, 0, bytes([3, still.luma_bits, still.chroma_bits, still.chroma_bits]))
    ipco = _box(b"ipco", _box(b"hvcC", hvcc) + _full_box(b"ispe", 0, 0, struct.pack(">II", still.width, still.height)) + pixi)
    iprp = _box(b"iprp", ipco + _full_box(b"ipma", 0, 0, struct.pack(">IHB", 1, 1, 3) + bytes([0x81, 0x02, 0x83])))

    def meta(offset):
        iloc = _full_box(b"iloc", 0, 0, bytes([0x44, 0x00]) + struct.pack(">HHHHII", 1, 1, 0, 1, offset, len(data)))
        return _full_box(b"meta", 0, 0, hdlr + dinf + pitm + iloc + iinf + iprp)

    offset = len(ftyp) + len(meta(0)) + 8
    return ftyp + meta(offset) + _box(b"mdat", data)


def _pillow_heif():
    try:
        import pillow_heif
    except ImportError:
        return None
    return pillow_heif


def _ffmpeg():
    override = os.environ.get("WECHAT_BRIDGE_FFMPEG")
    if override:
        return override if os.path.isfile(override) and os.access(override, os.X_OK) else None
    for path in FFMPEG_PATHS:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return shutil.which("ffmpeg")


def available_decoders() -> list[str]:
    """Names of the WXGF decoders found on this machine, in the order they are tried."""
    return [name for name, found in (("pillow-heif", _pillow_heif()), ("ffmpeg", _ffmpeg())) if found]


def _with_pillow_heif(module, still: HevcStill) -> Image.Image:
    image = module.open_heif(heif(still), convert_hdr_to_8bit=True).to_pillow()
    image.load()
    return image


def _with_ffmpeg(path: str, still: HevcStill) -> Image.Image:
    # The stream holds exactly one picture (checked in parse), so -frames:v 1 drops nothing.
    # Input and output live in a private temporary folder that is removed afterwards;
    # stdin is closed, no shell runs, and -fs plus a size check bound the output.
    limit = still.width * still.height * 8 + 65536
    with tempfile.TemporaryDirectory(prefix="wechat-bridge-wxgf-") as folder:
        source, target = os.path.join(folder, "in.hevc"), os.path.join(folder, "out.png")
        with open(os.open(source, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(still.annex_b())
        command = [path, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
                   "-f", "hevc", "-i", source, "-frames:v", "1", "-fs", str(limit), "-c:v", "png", "-f", "image2", target]
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=FFMPEG_TIMEOUT, env={"PATH": "/usr/bin:/bin"}, check=False)
        except subprocess.TimeoutExpired:
            raise BridgeError("image_decode_timeout") from None
        except OSError:
            raise BridgeError("wxgf_decoder_unavailable") from None
        try:
            size = os.stat(target).st_size
        except OSError:
            raise BridgeError("wxgf_decode_failed") from None
        if size > limit:
            raise BridgeError("decoded_image_too_large")
        if result.returncode != 0 or size == 0:
            raise BridgeError("wxgf_decode_failed")
        with open(target, "rb") as handle:
            data = handle.read(limit + 1)
    if not data.startswith(b"\x89PNG"):
        raise BridgeError("wxgf_decode_failed")
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def decode(raw: bytes, *, max_pixels: int, max_raster_bytes: int | None = None) -> tuple[bytes, int, int]:
    """Return (JPEG bytes, width, height) for one WXGF still image.

    Tries pillow-heif, then ffmpeg. Raises wxgf_decoder_unavailable when neither
    is installed, wxgf_decode_failed when every installed decoder fails,
    unsupported_image_format for alpha or animated layouts, malformed_image for a
    broken stream, and image_dimensions_limit, decoded_image_too_large or
    image_decode_timeout.
    """
    still = parse(raw, max_pixels=max_pixels)
    # Same raster budget as the static-image path: four bytes per pixel, checked before any decoder runs.
    if max_raster_bytes is not None and still.coded[0] * still.coded[1] * 4 > max_raster_bytes:
        raise BridgeError("decoded_image_too_large")
    attempts = [(fn, found) for fn, found in ((_with_pillow_heif, _pillow_heif()), (_with_ffmpeg, _ffmpeg())) if found]
    if not attempts:
        raise BridgeError("wxgf_decoder_unavailable")
    failure = "wxgf_decode_failed"
    for decoder, found in attempts:
        try:
            image = decoder(found, still)
            if image.size != (still.width, still.height):
                raise BridgeError("wxgf_decode_failed")
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            out = io.BytesIO()
            image.save(out, format="JPEG", quality=JPEG_QUALITY)
            return out.getvalue(), still.width, still.height
        except BridgeError as error:
            failure = error.code
        except Exception:
            # Library messages stay inside the process; only the fixed code leaves.
            failure = "wxgf_decode_failed"
    raise BridgeError(failure)
