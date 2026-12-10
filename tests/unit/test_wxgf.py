"""WXGF still images decode through pillow-heif or ffmpeg; other layouts stay explicit."""
import io
import os
import stat
import sys

import pytest
from PIL import Image, ImageChops, ImageStat

from tests.support.images import dat
from tests.support.wxgf import SIZE, annex_b, gradient, wxgf
from wechat_bridge.core.errors import BridgeError


def mean_error(jpeg):
    with Image.open(io.BytesIO(jpeg)) as image:
        return max(ImageStat.Stat(ImageChops.difference(image.convert("RGB"), gradient())).mean)


def no_pillow_heif(monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    monkeypatch.setattr(module, "_pillow_heif", lambda: None)


def fake_ffmpeg(tmp_path, monkeypatch, body):
    """Point the bridge at a stand-in ffmpeg script; the real binary is not required by the suite."""
    script = tmp_path / "ffmpeg"
    script.write_text(f"#!{sys.executable}\nimport sys, io\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("WECHAT_BRIDGE_FFMPEG", str(script))
    return script


def test_wxgf_still_decodes_to_labeled_jpeg_through_decode_image():
    from wechat_bridge.attachments.images import decode_image
    from wechat_bridge.attachments.wxgf import DECODER_VERSION
    result = decode_image(io.BytesIO(wxgf()), material=None)
    assert result.format == "JPEG" and result.data.startswith(b"\xff\xd8")
    assert (result.width, result.height) == SIZE
    assert result.decoder_version == DECODER_VERSION
    assert mean_error(result.data) < 8


def test_encrypted_v2_dat_holding_wxgf_decodes():
    from wechat_bridge.attachments.images import decode_image, ImageKeyMaterial
    material = ImageKeyMaterial(((b"0123456789abcdef", 77),))
    result = decode_image(io.BytesIO(dat(wxgf())), material=material)
    assert (result.format, result.width, result.height) == ("JPEG", *SIZE)


def test_ffmpeg_is_used_when_pillow_heif_is_absent(tmp_path, monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    no_pillow_heif(monkeypatch)
    received = tmp_path / "stdin.hevc"
    fake_ffmpeg(tmp_path, monkeypatch, f"""
assert sys.stdin.read() == ''  # stdin is closed
assert sys.argv[sys.argv.index('-protocol_whitelist') + 1] == 'file' and sys.argv[sys.argv.index('-f') + 1] == 'hevc'
assert int(sys.argv[sys.argv.index('-fs') + 1]) > 0
open({str(received)!r}, 'wb').write(open(sys.argv[sys.argv.index('-i') + 1], 'rb').read())
from PIL import Image
Image.new('RGB', {SIZE!r}, (10, 20, 30)).save(sys.argv[-1], 'PNG')""")
    assert module.available_decoders() == ["ffmpeg"]
    jpeg, width, height = module.decode(wxgf(), max_pixels=10**6)
    assert (width, height) == SIZE and jpeg.startswith(b"\xff\xd8")
    # Only the checked picture reaches ffmpeg, never the WXGF header.
    assert received.read_bytes() == module.parse(wxgf(), max_pixels=10**6).annex_b()


def test_ffmpeg_failure_and_timeout_are_explicit(tmp_path, monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    no_pillow_heif(monkeypatch)
    fake_ffmpeg(tmp_path, monkeypatch, "sys.exit(1)")
    with pytest.raises(BridgeError, match="^wxgf_decode_failed$"):
        module.decode(wxgf(), max_pixels=10**6)
    fake_ffmpeg(tmp_path, monkeypatch, "open(sys.argv[-1], 'wb').write(b'x' * 10**7)")
    with pytest.raises(BridgeError, match="^decoded_image_too_large$"):
        module.decode(wxgf(), max_pixels=10**6)
    fake_ffmpeg(tmp_path, monkeypatch, "open(sys.argv[-1], 'wb').write(b'not a png')")
    with pytest.raises(BridgeError, match="^wxgf_decode_failed$"):
        module.decode(wxgf(), max_pixels=10**6)
    fake_ffmpeg(tmp_path, monkeypatch, "import time; time.sleep(5)")
    monkeypatch.setattr(module, "FFMPEG_TIMEOUT", 0.5)
    with pytest.raises(BridgeError, match="image_decode_timeout"):
        module.decode(wxgf(), max_pixels=10**6)


def test_wrong_size_from_a_decoder_is_rejected(tmp_path, monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    no_pillow_heif(monkeypatch)
    fake_ffmpeg(tmp_path, monkeypatch, """
from PIL import Image
Image.new('RGB', (2, 2)).save(sys.argv[-1], 'PNG')""")
    with pytest.raises(BridgeError, match="^wxgf_decode_failed$"):
        module.decode(wxgf(), max_pixels=10**6)


def test_pillow_heif_errors_map_to_a_fixed_code(monkeypatch):
    from wechat_bridge.attachments import wxgf as module

    class Broken:
        @staticmethod
        def open_heif(*args, **kwargs):
            raise RuntimeError("library detail that must not leak")
    monkeypatch.setattr(module, "_pillow_heif", lambda: Broken)
    monkeypatch.setattr(module, "_ffmpeg", lambda: None)
    with pytest.raises(BridgeError) as caught:
        module.decode(wxgf(), max_pixels=10**6)
    assert caught.value.code == "wxgf_decode_failed" and "library" not in str(caught.value)


def test_ffmpeg_that_cannot_start_is_unavailable(tmp_path, monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    no_pillow_heif(monkeypatch)
    script = fake_ffmpeg(tmp_path, monkeypatch, "")
    script.write_text("#!/nonexistent/interpreter\n")
    with pytest.raises(BridgeError, match="^wxgf_decoder_unavailable$"):
        module.decode(wxgf(), max_pixels=10**6)


def test_no_decoder_keeps_wxgf_unsupported(monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    from wechat_bridge.attachments.images import decode_image
    no_pillow_heif(monkeypatch)
    monkeypatch.setattr(module, "_ffmpeg", lambda: None)
    assert module.available_decoders() == []
    with pytest.raises(BridgeError, match="^wxgf_decoder_unavailable$"):
        decode_image(io.BytesIO(wxgf()), material=None)


def test_ffmpeg_override_must_be_executable(tmp_path, monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    plain = tmp_path / "ffmpeg"; plain.write_text("")
    monkeypatch.setenv("WECHAT_BRIDGE_FFMPEG", str(plain))
    assert module._ffmpeg() is None


def units(stream):
    return [b"\x00\x00\x00\x01" + u for u in stream.split(b"\x00\x00\x00\x01") if u]


@pytest.mark.parametrize("change", ["second_vps", "second_picture", "alpha_layer", "no_vps"])
def test_alpha_animated_and_unknown_layouts_are_unsupported(change):
    from wechat_bridge.attachments.images import decode_image
    parts = units(annex_b())
    if change == "second_vps":
        stream = b"".join(parts) + b"".join(parts)
    elif change == "second_picture":
        stream = b"".join(parts) + parts[-1]
    elif change == "alpha_layer":
        layered = bytearray(parts[-1]); layered[5] |= 0x08  # nuh_layer_id 1
        stream = b"".join(parts[:-1]) + bytes(layered)
    else:
        stream = b"".join(parts[1:])
    with pytest.raises(BridgeError, match="unsupported_image_format"):
        decode_image(io.BytesIO(wxgf(stream)), material=None)


def test_real_decoders_never_load_in_the_suite():
    from wechat_bridge.attachments import wxgf as module
    from tests.support.wxgf import FakePillowHeif
    assert module._pillow_heif() is FakePillowHeif and module._ffmpeg() is None
    assert module.available_decoders() == ["pillow-heif"]


def test_dimensions_are_checked_before_any_decoder_runs(monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    monkeypatch.setattr(module, "_pillow_heif", lambda: pytest.fail("decoder ran"))
    with pytest.raises(BridgeError, match="image_dimensions_limit"):
        module.decode(wxgf(), max_pixels=SIZE[0] * SIZE[1] - 1)


def test_raster_budget_is_checked_before_any_decoder_runs(monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    from wechat_bridge.attachments.images import decode_image
    monkeypatch.setattr(module, "_pillow_heif", lambda: pytest.fail("decoder ran"))
    with pytest.raises(BridgeError, match="^decoded_image_too_large$"):
        module.decode(wxgf(), max_pixels=10**6, max_raster_bytes=SIZE[0] * SIZE[1] * 4 - 1)
    with pytest.raises(BridgeError, match="^decoded_image_too_large$"):
        decode_image(io.BytesIO(wxgf()), material=None, max_bytes=len(wxgf()) + 10)


def test_coded_size_and_side_limits_apply_before_cropping(monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    monkeypatch.setattr(module, "MAX_SIDE", SIZE[0] - 1)
    with pytest.raises(BridgeError, match="^image_dimensions_limit$"):
        module.parse(wxgf(), max_pixels=10**6)
    monkeypatch.setattr(module, "MAX_SIDE", 16384)
    still = module.parse(wxgf(), max_pixels=10**6)
    assert still.coded[0] * still.coded[1] >= still.width * still.height


def test_truncated_parameter_set_is_malformed():
    from wechat_bridge.attachments import wxgf as module
    parts = units(annex_b())
    sps = next(p for p in parts if (p[4] >> 1) & 0x3F == 33)
    stream = b"".join(sps[:9] if p is sps else p for p in parts)
    with pytest.raises(BridgeError, match="malformed_image"):
        module.parse(wxgf(stream), max_pixels=10**6)


def test_temporary_files_are_removed(tmp_path, monkeypatch):
    from wechat_bridge.attachments import wxgf as module
    no_pillow_heif(monkeypatch)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp")); (tmp_path / "tmp").mkdir()
    import tempfile; monkeypatch.setattr(tempfile, "tempdir", None)
    fake_ffmpeg(tmp_path, monkeypatch, f"""
import os
assert oct(os.stat(os.path.dirname(sys.argv[-1])).st_mode & 0o777) == '0o700'
from PIL import Image
Image.new('RGB', {SIZE!r}).save(sys.argv[-1], 'PNG')""")
    module.decode(wxgf(), max_pixels=10**6)
    assert list((tmp_path / "tmp").iterdir()) == []


def test_heif_container_matches_the_picture():
    import struct
    from tests.support.wxgf import heif_boxes
    from wechat_bridge.attachments import wxgf as module
    still = module.parse(wxgf(), max_pixels=10**6)
    data = module.heif(still)
    boxes = heif_boxes(data)
    assert data[8:12] == b"heic" and data[16:24] == b"mif1heic"
    start, _ = boxes["meta/iprp/ipco/ispe"]
    assert struct.unpack(">II", data[start + 12:start + 20]) == SIZE
    start, end = boxes["meta/iprp/ipco/hvcC"]
    record = data[start + 8:end]
    assert record[0] == 1 and record[1:13] == still.profile_tier_level and record[22] == 3
    assert all(unit in record for unit in (still.vps, still.sps, *still.pps))
    # iloc points at the length-prefixed slices inside mdat.
    start, _ = boxes["meta/iloc"]
    offset, length = struct.unpack(">II", data[start + 22:start + 30])
    mdat_start, mdat_end = boxes["mdat"]
    assert offset == mdat_start + 8 and offset + length == mdat_end
    assert data[offset:offset + length] == b"".join(struct.pack(">I", len(u)) + u for u in still.slices)


def test_ambiguous_xor_byte_for_a_wxgf_dat_is_refused():
    from wechat_bridge.attachments.images import decode_image, ImageKeyMaterial
    key = b"0123456789abcdef"
    # Same AES key, two XOR bytes, wrong one first: the bridge must not guess.
    material = ImageKeyMaterial(((key, 12), (key, 77)))
    with pytest.raises(BridgeError, match="^image_key_ambiguous$"):
        decode_image(io.BytesIO(dat(wxgf(), key=key)), material=material)
    # One XOR byte per key decodes as before.
    result = decode_image(io.BytesIO(dat(wxgf(), key=key)), material=ImageKeyMaterial(((key, 77),)))
    assert result.format == "JPEG"
