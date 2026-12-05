"""Validate install metadata and actual PNG dimensions using only stdlib."""
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import struct
import zlib

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend-app"
PUBLIC = FRONTEND / "public"


class _HTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def _manifest():
    return json.loads((PUBLIC / "manifest.webmanifest").read_text())


def _html():
    parser = _HTML()
    parser.feed((FRONTEND / "index.html").read_text())
    return parser.tags


def _png_size(path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    offset, size = 8, None
    image_data = bytearray()
    while offset < len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        payload = data[offset + 8:offset + 8 + length]
        crc = struct.unpack(">I", data[offset + 8 + length:offset + 12 + length])[0]
        assert zlib.crc32(kind + payload) & 0xffffffff == crc, path
        if kind == b"IHDR":
            size = struct.unpack(">II", payload[:8])
        if kind == b"IDAT":
            image_data.extend(payload)
        offset += 12 + length
        if kind == b"IEND":
            break
    assert size is not None and zlib.decompress(image_data), path
    return size


def test_manifest_parses_and_has_installable_scope_and_icons():
    manifest = _manifest()
    assert manifest["name"] and manifest["short_name"]
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == manifest["scope"] == "/"
    icons = manifest["icons"]
    assert {"192x192", "512x512"} <= {icon["sizes"] for icon in icons}
    assert any("maskable" in icon.get("purpose", "").split() for icon in icons)
    for icon in icons:
        assert icon["type"] == "image/png"
        expected = tuple(map(int, icon["sizes"].split("x")))
        assert _png_size(PUBLIC / icon["src"].lstrip("/")) == expected


def test_index_manifest_icons_and_entry_references_resolve():
    tags = _html()
    links = [attrs for tag, attrs in tags if tag == "link"]
    assert any(link.get("rel") == "manifest" and
               link.get("href") == "/manifest.webmanifest" for link in links)
    assert any(link.get("rel") == "apple-touch-icon" for link in links)
    for tag, attrs in tags:
        ref = attrs.get("href") if tag == "link" else attrs.get("src")
        if not ref:
            continue
        relative = ref.lstrip("/")
        assert (PUBLIC / relative).is_file() or (FRONTEND / relative).is_file(), ref
        if attrs.get("rel") == "apple-touch-icon":
            assert _png_size(PUBLIC / relative) == (180, 180)


def test_pwa_theme_colors_match_black_tech_theme():
    css = (FRONTEND / "src/theme-gold.css").read_text()
    accent = re.search(r"--gq-gold:\s*(#[0-9a-fA-F]{6})", css).group(1)
    background = re.search(r"--gq-bg:\s*(#[0-9a-fA-F]{6})", css).group(1)
    manifest = _manifest()
    theme_meta = [attrs["content"] for tag, attrs in _html()
                  if tag == "meta" and attrs.get("name") == "theme-color"]
    assert accent == "#43d9ff"
    assert background == "#05060a"
    assert theme_meta == ["#05060a"]
    assert manifest["theme_color"] == "#05060a"
    assert manifest["background_color"] == background
