"""YKArt v1 import, rendering, per-instance persistence and permissions."""

import hashlib
import json
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import ExifTags, Image, JpegImagePlugin
from pydantic import ValidationError

import ykart
from _api_forms import MAX_JSON_FORM_BYTES
from _security import Power_Level
from apps._artwork import (
    ArtworkBinding, ArtworkMapping, ArtworkSignal, ArtworkSlot, ArtworkState, channel_values, import_artwork,
    prepare_artwork, validate_artwork,
)
from apps.factorio import Factorio
from checks.storage_helpers import concurrent_edit, forward_workspace_json, game, workspace
from checks.workspace_shell_check import BASE, NODE, USER, runtime_summary
from node_api.artwork import InstanceArtwork, workspace_images
from node_auth import NodeApiScope
from web_api.artwork_routes import create_artwork_router
from web_api.browser import BrowserBodyLimitMiddleware
from web_dash.service import ModWebService

_BANNER = ArtworkSlot.BANNER
_ICON = ArtworkSlot.ICON
_NODE = "/api/node/apps/example/artwork"
_PORTAL = f"{BASE}/artwork"
_SOURCE = "layers/main.svg"
_MARK = '<g opacity="0.4" data-yk-channel="lights"><circle cx="300" cy="100" r="4" fill="#fc3"/></g>'


def svg(body: str = _MARK, box: str = "1280 256") -> bytes:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {box}">{body}</svg>'.encode()


def raster(fmt: str, size: tuple[int, int] = (1280, 256), *, rotate: bool = False) -> bytes:
    buf = BytesIO()
    image = Image.new("RGB", size, "#123456")
    if rotate:
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6
        image.save(buf, fmt, exif=exif)
    else:
        image.save(buf, fmt)
    return buf.getvalue()


def archive(manifest: bytes, data: bytes, *, source: str = _SOURCE, extra: str | None = None, link: bool = False) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", manifest)
        entry = zipfile.ZipInfo(source)
        if link:
            entry.external_attr = stat.S_IFLNK << 16
        z.writestr(entry, data)
        if extra:
            z.writestr(extra, b"other")
    return buf.getvalue()


def manifest(source: str = _SOURCE, **changes: object) -> bytes:
    return json.dumps({"version": 1, "width": 1280, "height": 256, "layers": [{"source": source}], **changes}).encode()


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_direct_imports_require_slot_dimensions_and_preserve_framing(fmt: str) -> None:
    filename = f"original.{fmt.lower()}"
    for slot, size in ((_BANNER, (1920, 384)), (_ICON, (256, 256))):
        upload = prepare_artwork(slot, filename, raster(fmt, size))
        assert prepare_artwork(slot, "new.ykart", upload.package) == upload
        canvas = upload.canvas
        assert (canvas.manifest.width, canvas.manifest.height) == size
        assert canvas.manifest.focus == ykart.Focus()
        assert canvas.manifest.layers[0].source == "layers/main.webp"
        image, = canvas.images
        assert Image.open(BytesIO(image)).size == size
        assert canvas.digests == (hashlib.sha256(image).hexdigest(),)
    for width, height in ((1920, 1080), (1281, 256), (1275, 255)):
        with pytest.raises(ValueError, match=f"5:1.*1280 × 256.*{width} × {height}"):
            import_artwork(_BANNER, filename, raster(fmt, (width, height)))
    for width, height in ((128, 128), (512, 512), (300, 256)):
        with pytest.raises(ValueError, match=f"256 × 256.*{width} × {height}"):
            import_artwork(_ICON, filename, raster(fmt, (width, height)))


def test_import_avoids_unnecessary_raster_decoding() -> None:
    screenshot = raster("JPEG", (1920, 1080))
    with patch.object(JpegImagePlugin.JpegImageFile, "load", side_effect=AssertionError("Decoded a rejected JPEG")):
        with pytest.raises(ValueError, match="1920 × 1080"):
            prepare_artwork(_BANNER, "screen.jpg", screenshot)
    for fmt in ("JPEG", "PNG", "WEBP"):
        data = raster(fmt)
        with patch.object(Image, "open", wraps=Image.open) as opened:
            upload = prepare_artwork(_BANNER, f"banner.{fmt.lower()}", data)
            assert opened.call_count == 1
        assert ykart.unpack(upload.package) == upload.canvas


def test_matching_webp_is_not_recompressed_and_png_key_remains_transparent() -> None:
    webp = raster("WEBP")
    assert ykart.unpack(import_artwork(_BANNER, "banner.webp", webp)).images == (webp,)
    stream = BytesIO()
    Image.new("RGB", (256, 256), "red").save(stream, "PNG", transparency=(255, 0, 0))
    icon = ykart.unpack(import_artwork(_ICON, "icon.png", stream.getvalue()))
    with Image.open(BytesIO(icon.images[0])) as image:
        assert image.getchannel("A").getextrema() == (0, 0)


def test_greyscale_png_preserves_tones_and_matches_transparency_at_full_precision() -> None:
    stream = BytesIO()
    source = Image.new("I;16", (256, 256))
    for x, value in enumerate((0, 32768, 32769, 65535)):
        source.putpixel((x, 0), value)
    source.save(stream, "PNG", transparency=32768)
    icon = prepare_artwork(_ICON, "icon.png", stream.getvalue())
    with Image.open(BytesIO(icon.canvas.images[0])) as image:
        assert image.getpixel((0, 0)) == (0, 0, 0, 255)
        assert image.getchannel("A").getpixel((1, 0)) == 0
        assert image.getpixel((2, 0)) == (128, 128, 128, 255)
        assert image.getpixel((3, 0)) == (255, 255, 255, 255)


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_orientation_is_applied_before_size_validation(fmt: str) -> None:
    filename = f"banner.{fmt.lower()}"
    banner = ykart.unpack(import_artwork(_BANNER, filename, raster(fmt, (256, 1280), rotate=True)))
    assert (banner.manifest.width, banner.manifest.height) == (1280, 256)
    with pytest.raises(ValueError, match="5:1.*256 × 1280"):
        import_artwork(_BANNER, filename, raster(fmt, rotate=True))


def test_packaged_layers_require_applied_orientation() -> None:
    webp = raster("WEBP", (256, 1280), rotate=True)
    source = "layers/main.webp"
    with pytest.raises(ValueError, match="orientation"):
        ykart.unpack(archive(manifest(source, width=256, height=1280), webp, source=source))


def test_svg_slots_require_correct_geometry_and_static_icons() -> None:
    assert import_artwork(_ICON, "art.svg", svg("", "256 256"))
    with pytest.raises(ValueError, match="static"):
        import_artwork(_ICON, "art.svg", svg(box="256 256"))
    for wrong in ("1280 257", "1280 255", "1275 255", "1920 1080"):
        with pytest.raises(ValueError, match="5:1"):
            import_artwork(_BANNER, "art.svg", svg(box=wrong))
    with pytest.raises(ValueError, match="5:1"):
        import_artwork(_BANNER, "art.ykart", archive(manifest(height=257), svg(box="1280 257")))


def test_attribution_and_authored_focus_round_trip_without_changing_the_image() -> None:
    credit = {
        "title": "Harbour", "author": "Illustrator", "licence": "Example terms",
        "source_url": "https://Example.org", "licence_url": "https://example.org/terms?v=1#credit",
        "modification_notes": "Adjusted contrast.\nAdded lamps.",
    }
    layer_credit = {**credit, "author": "Contributor", "source_url": "http://example.org/light"}
    document = manifest(
        **credit, focus={"x": 0.2, "y": 0.7}, layers=[{"source": _SOURCE, "attribution": layer_credit}],
    )
    data = archive(document, svg())
    assert import_artwork(_BANNER, "scene.ykart", data) == data
    canvas = ykart.unpack(data)
    assert canvas.manifest.focus == ykart.Focus(x=0.2, y=0.7)
    assert canvas.manifest.model_dump(include=set(credit)) == credit
    assert canvas.manifest.layers[0].attribution == ykart.Attribution.model_validate(layer_credit)
    assert ykart.unpack(ykart.pack(canvas.manifest, (svg(),))) == canvas
    raw = ykart.from_svg(svg())
    assert raw.manifest.focus == ykart.Focus()
    assert canvas.images == raw.images and canvas.digests == raw.digests
    assert canvas.identity != ykart.unpack(archive(manifest(**credit, focus={"x": 0.2, "y": 0.7}), svg())).identity


def test_v1_mapping_key_survives_optional_metadata_extensions() -> None:
    # Existing instances use this pre-attribution digest as the mapping filename.
    original = "425d91192f641c7885f8615a78e90b6e4ae312384f44e6bce3573f57b3033384"
    assert ykart.from_svg(svg()).identity == original
    document = manifest(
        source_url=None, licence_url=None, modification_notes=None, layers=[{"source": _SOURCE, "attribution": None}],
    )
    assert ykart.unpack(archive(document, svg())).identity == original
    changed = archive(manifest(modification_notes="Recoloured."), svg())
    assert ykart.unpack(changed).identity != original


@pytest.mark.parametrize(("field", "invalid"), [
    ("source_url", "file:///tmp/layer.svg"), ("source_url", "https:missing-host"),
    ("source_url", "https://example.org/a b"), ("source_url", "https://example.org/" + "a" * 2048),
    ("licence_url", "javascript:alert(1)"), ("licence_url", "https://user:secret@example.org"),
    ("licence_url", "terms.txt"), ("modification_notes", ""), ("modification_notes", "a" * 2049),
    ("modification_notes", "a\x00b"), ("extra", "unexpected"),
])
def test_attribution_validation_is_shared(field: str, invalid: str) -> None:
    credit = {field: invalid}
    for document in (manifest(**credit), manifest(layers=[{"source": _SOURCE, "attribution": credit}])):
        with pytest.raises(ValueError, match=field):
            ykart.unpack(archive(document, svg()))


def test_attribution_cannot_exceed_the_manifest_byte_budget() -> None:
    credit = ykart.Attribution(modification_notes="灯" * 1950)
    layers = tuple(ykart.Layer(source=f"layers/layer{i}.svg", attribution=credit) for i in range(12))
    # Eleven layers fit in UTF-8 when compactly encoded, but indentation would put them over the limit.
    fitting = ykart.Manifest(version=1, width=1280, height=256, layers=layers[:-1])
    assert ykart.unpack(ykart.pack(fitting, (svg(),) * len(fitting.layers))).manifest == fitting
    document = ykart.Manifest(version=1, width=1280, height=256, layers=layers)
    with pytest.raises(ValueError, match="64 KiB"):
        ykart.pack(document, (svg(),) * len(layers))
    with pytest.raises(ValueError, match="64 KiB"):
        ykart.unpack(archive(document.model_dump_json().encode(), svg()))


def test_animated_and_mislabelled_images_are_rejected() -> None:
    stream = BytesIO()
    first = Image.new("RGB", (1280, 256), "red")
    second = Image.new("RGB", first.size, "blue")
    first.save(stream, "WEBP", save_all=True, append_images=[second], duration=100)
    with pytest.raises(ValueError, match="Animated"):
        import_artwork(_BANNER, "animated.webp", stream.getvalue())
    with pytest.raises(ValueError, match="Animated"):
        ykart.unpack(archive(manifest("layers/a.webp"), stream.getvalue(), source="layers/a.webp"))
    with pytest.raises(ValueError):
        import_artwork(_BANNER, "image.png", raster("JPEG"))
    with pytest.raises(ValueError):
        import_artwork(_BANNER, "image.gif", raster("GIF"))


@pytest.mark.parametrize("data", [
    b"", archive(b"{}", svg()), archive(manifest(version=True), svg()), archive(manifest(version=2), svg()),
    archive(manifest(other=4), svg()), archive(manifest(width="1280"), svg()),
    archive(b'{"width":32,' + manifest()[1:], svg()), archive(manifest(width=2000), svg()),
    archive(manifest(layers=[{"source": _SOURCE, "opacity": 1.01}]), svg()),
    archive(manifest(), svg(), extra="README"), archive(manifest(), svg(), extra="layers/MAIN.svg"),
    archive(manifest(), svg(), extra="../other"), archive(manifest(), svg(), link=True),
    archive(manifest(), svg(), source="layers//main.svg"),
    archive(manifest("layers/a.png"), raster("PNG"), source="layers/a.png"),
    archive(manifest("layers/a.webp"), raster("PNG"), source="layers/a.webp"),
    archive(manifest("layers/a.webp"), raster("WEBP", (10, 10)), source="layers/a.webp"),
])
def test_package_is_closed_and_strict(data: bytes) -> None:
    with pytest.raises(ValueError):
        ykart.unpack(data)


@pytest.mark.parametrize("body", [
    '<image href="https://example.org"/>', '<style>path {fill:red}</style>', '<animate/>',
    '<script/>', '<rect onclick="alert(1)"/>', '<use href="#a"/>', '<g style="display:none"/>',
    '<rect fill="url(https://example.org)"/>', '<rect fill="url(#missing)"/>',
    '<g data-yk-channel="invalid name"/>', '<path id="a"/><path id="a"/>', '<foreignObject/>',
    '<rect xmlns="urn:elsewhere"/>', '<g>' * 40 + '</g>' * 40, '<g opacity="1.2"/>',
])
def test_svg_subset_rejects_invalid_input(body: str) -> None:
    with pytest.raises(ValueError):
        import_artwork(_BANNER, "test.svg", svg(body))


@pytest.mark.parametrize("prefix", [b'<!DOCTYPE svg>', b'<?xml-stylesheet href="style.css"?>'])
def test_xml_instructions_cannot_supply_content(prefix: bytes) -> None:
    with pytest.raises(ValueError):
        ykart.parse_svg(prefix + svg())


def test_mixed_layers_and_dynamic_groups_are_independent() -> None:
    layers = (ykart.Layer(source="layers/base.webp", channel="sky"), ykart.Layer(source=_SOURCE))
    document = ykart.Manifest(version=1, width=1280, height=256, layers=layers)
    art = ykart.pack(document, (raster("WEBP"), svg()))
    canvas = validate_artwork(_BANNER, art)
    assert canvas.channels == ("lights", "sky")
    assert canvas.inline_svg_sources == (_SOURCE,)
    bindings = (
        ArtworkBinding(channel="lights", signal=ArtworkSignal.OCCUPIED, on=0.8),
        ArtworkBinding(channel="sky", signal=ArtworkSignal.RUNNING, off=0.25),
    )
    with pytest.raises(ValidationError):
        ArtworkMapping(revision="none", bindings=bindings * 2)
    for running, players, sky, lights in (
        (True, 1, 1, 0.8), (True, None, 1, None), (True, 0, 1, 0), (False, None, 0.25, 0),
    ):
        values = channel_values(bindings, running=running, player_count=players)
        assert values["sky"] == sky
        assert values.get("lights") == lights
    assert canvas.digests == tuple(hashlib.sha256(data).hexdigest() for data in canvas.images)
    assert canvas.digests[1] != hashlib.sha256(svg()).hexdigest()


def test_slot_metadata_requires_matching_layer_assets() -> None:
    layers = (ykart.Layer(source=_SOURCE), ykart.Layer(source="layers/base.webp"))
    state = ArtworkState(
        slot=_BANNER, identity="a" * 64, revision="a" * 64, bindings=(), channels=("lights",),
        manifest=ykart.Manifest(version=1, width=1280, height=256, layers=layers),
        digests=("b" * 64, "c" * 64), inline_svg_sources=(_SOURCE,),
    ).model_dump()
    with pytest.raises(ValidationError, match="canvas identity"):
        ArtworkState.model_validate({**state, "identity": None})
    with pytest.raises(ValidationError, match="content digest"):
        ArtworkState.model_validate({**state, "digests": ("b" * 64,)})
    for sources in ((_SOURCE, _SOURCE), ("layers/missing.svg",), (layers[1].source,)):
        with pytest.raises(ValidationError, match="distinct installed SVG layer"):
            ArtworkState.model_validate({**state, "inline_svg_sources": sources})


def test_node_authority_revisions_storage_and_immutable_layers(tmp_path: Path) -> None:
    app = game(Factorio, tmp_path)
    root = f"{_NODE}/banner"
    upload = f"{root}/upload?revision=none"
    template = {"upload": ("scene.svg", svg())}
    with workspace(app) as (client, _, acl, access):
        acl.level_of.return_value = Power_Level.visitor
        assert client.get(root).json()["revision"] == "none"
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.ARTWORK_READ,)
        assert client.get(f"{root}/layers/{'a' * 64}").status_code == 404
        for level in (Power_Level.visitor, Power_Level.user):
            acl.level_of.return_value = level
            assert client.post(upload, content=b"bad").status_code == 403
            assert client.delete(f"{root}?revision=none").status_code == 403
            assert client.put(f"{root}/channels", json={"revision": "none", "bindings": []}).status_code == 403
        acl.level_of.return_value = Power_Level.admin
        assert client.post(upload, content=b"bad").status_code == 415
        assert client.post(upload, files={"other": ("scene.svg", svg())}).status_code == 422
        assert client.post(upload, files={"upload": ("scene.svg", b"x" * 3000)}).status_code == 413
        response = client.post(upload, files=template).raise_for_status()
        assert access.call_args.kwargs["scopes"] == (NodeApiScope.ARTWORK_WRITE,)
        state = ArtworkState.model_validate(response.json())
        assert state.channels == ("lights",)
        assert state.inline_svg_sources == (_SOURCE,)
        file = tmp_path / ".yukibot/banner.ykart"
        original = file.read_bytes()
        assert original == import_artwork(_BANNER, "scene.svg", svg())
        assert client.post(upload, files=template).status_code == 412
        replace_url = f"{root}/upload?revision={state.revision}"
        assert client.post(replace_url, files={"upload": ("bad.svg", svg("<script/>"))}).status_code == 422
        invalid = client.post(replace_url, files={"upload": ("wrong.webp", raster("WEBP", (1281, 256)))})
        assert invalid.status_code == 422
        assert "1280 × 256" in invalid.json()["detail"] and "1281 × 256" in invalid.json()["detail"]
        for filename, source in (("wide.svg", svg(box="10000 2000")), ("wide.png", raster("PNG", (10000, 1)))):
            oversized = client.post(replace_url, files={"upload": (filename, source)})
            assert oversized.status_code == 422
            assert "8192 px" in oversized.json()["detail"] and "10000 ×" in oversized.json()["detail"]
        assert file.read_bytes() == original
        digest, = state.digests
        url = f"{root}/layers/{digest}"
        first = client.get(url).raise_for_status()
        assert hashlib.sha256(first.content).hexdigest() == digest
        assert first.headers["etag"] == f'"{digest}"'
        assert first.headers["content-type"] == "image/svg+xml"
        assert client.get(f"{root}/layers/not-a-digest").status_code == 422
        assert first.headers["cache-control"] == "private, no-cache"
        assert "sandbox" in first.headers["content-security-policy"]
        assert ET.fromstring(first.content)[0].get("opacity") == "0.4"
        headers = {"If-None-Match": first.headers["etag"]}
        assert client.get(f"{_NODE}/icon/layers/{digest}", headers=headers).status_code == 404
        tag = first.headers["etag"]
        for value in ("*", tag, f'"outdated", W/{tag}'):
            assert client.get(url, headers={"If-None-Match": value}).status_code == 304
        binding = {"channel": "absent", "signal": "occupied"}
        payload = {"revision": state.revision, "bindings": [binding]}
        assert client.put(f"{root}/channels", json=payload).status_code == 422
        binding["channel"] = "lights"
        result = client.put(f"{root}/channels", json=payload).raise_for_status().json()
        assert file.read_bytes() == original
        assert client.put(f"{root}/channels", json=payload).status_code == 412
        assert client.delete(f"{root}?revision={state.revision}").status_code == 412
        acl.level_of.return_value = Power_Level.visitor
        assert result["identity"] == state.identity and result["digests"] == [digest]
        assert result["revision"] != state.revision
        assert client.get(url, headers=headers).status_code == 304
        assert client.get(url).content == first.content
        acl.level_of.return_value = Power_Level.guest
        assert client.get(url, headers=headers).status_code == 403
        acl.level_of.return_value = Power_Level.root
        icon = {"upload": ("icon.svg", svg("", "256 256"))}
        client.post(f"{_NODE}/icon/upload?revision=none", files=icon).raise_for_status()
        assert client.delete(f"{root}?revision={result['revision']}").raise_for_status().json()["manifest"] is None
        assert client.get(url, headers=headers).status_code == 404
        assert not file.exists() and file.with_name("icon.ykart").is_file()
        assert len(list((file.parent / "banner.channels").glob("*.json"))) == 1


def test_paths_and_changes_during_publish(tmp_path: Path) -> None:
    destination = tmp_path / ".yukibot"
    destination.mkdir()
    package = destination / "banner.ykart"
    outside = tmp_path / "other"
    outside.write_bytes(b"outside")
    package.symlink_to(outside)
    with workspace(game(Factorio, tmp_path)) as (client, *_):
        root = f"{_NODE}/banner"
        assert client.get(root).status_code == 409
        assert client.delete(f"{root}?revision=none").status_code == 409
        assert outside.read_bytes() == b"outside"
        package.unlink()
        with concurrent_edit(package, b"competing change"):
            response = client.post(f"{root}/upload?revision=none", files={"upload": ("art.svg", svg())})
            assert response.status_code == 412


def test_workspace_images_separate_identity_edits_and_channel_values(tmp_path: Path) -> None:
    directory = tmp_path / ".yukibot"
    directory.mkdir()
    assert workspace_images(tmp_path, False, None) == (None, None)
    with workspace(game(Factorio, tmp_path)) as (client, *_):
        root = f"{_NODE}/banner"
        document = manifest(focus={"x": 0.2, "y": 0.8}, author="Artist")
        response = client.post(f"{root}/upload?revision=none", files={"upload": ("banner.ykart", archive(document, svg()))})
        saved = ArtworkState.model_validate_json(response.raise_for_status().content)
        icon_source = raster("WEBP", (256, 256))
        icon_manifest = ykart.Manifest(
            version=1, width=256, height=256, layers=(ykart.Layer(source="layers/icon.webp", opacity=0.75),),
        )
        package = ykart.pack(icon_manifest, (icon_source,))
        icon = client.post(f"{_NODE}/icon/upload?revision=none", files={"upload": ("icon.ykart", package)})
        image, banner = workspace_images(tmp_path, False, None)
        assert image and image.revision == icon.raise_for_status().json()["revision"]
        assert image.digest == icon.json()["digests"][0] and image.opacity == 0.75
        response = client.get(f"{_NODE}/icon/layers/{image.digest}").raise_for_status()
        assert response.headers["content-type"] == "image/webp" and response.content == icon_source
        assert banner and banner.identity == banner.revision == saved.revision and not banner.values
        assert saved.manifest and saved.manifest.focus == ykart.Focus(x=0.2, y=0.8)
        assert workspace_images(tmp_path, True, 1) == (image, banner)
        summary = replace(runtime_summary(), icon=image, banner=banner)
        assert type(summary).from_mapping(summary.to_mapping()) == summary
        payload = {"revision": saved.revision, "bindings": [{"channel": "lights", "signal": "occupied"}]}
        bound = client.put(f"{root}/channels", json=payload).raise_for_status().json()
        dark = workspace_images(tmp_path, True, 0)
        lit = workspace_images(tmp_path, True, 1)
        assert dark[1] and lit[1] and dark[1].revision == lit[1].revision == bound["revision"]
        assert dark[1].identity == lit[1].identity == saved.identity
        assert dark[1].values == {"lights": 0} and lit[1].values == {"lights": 1}
        assert lit == workspace_images(tmp_path, True, 5)
        assert dark == workspace_images(tmp_path, False, None)
        unknown = workspace_images(tmp_path, True, None)[1]
        assert unknown and unknown.values == {}
        (directory / "banner.ykart").write_bytes(b"damaged")
        assert workspace_images(tmp_path, True, 1) == (image, None)


def test_metadata_and_etags_survive_canvas_eviction(tmp_path: Path) -> None:
    root = f"{_NODE}/banner"
    with workspace(game(Factorio, tmp_path)) as (client, *_):
        saved = client.post(f"{root}/upload?revision=none", files={"upload": ("art.svg", svg())}).raise_for_status()
        payload = {"revision": saved.json()["revision"], "bindings": [{"channel": "lights", "signal": "occupied"}]}
        bound = client.put(f"{root}/channels", json=payload).raise_for_status().json()
        _, banner = workspace_images(tmp_path, True, 1)
        assert banner
        digest, = bound["digests"]
        url = f"{root}/layers/{digest}"
        headers = {"If-None-Match": f'W/"{digest}"'}
        with (
            patch("node_api.artwork._canvas", side_effect=AssertionError("Unexpected image read")),
            patch.object(ArtworkMapping, "model_dump_json", side_effect=AssertionError("Unchanged bindings")),
        ):
            assert workspace_images(tmp_path, True, 4) == (None, banner)
            assert client.get(root).raise_for_status().json() == bound
            assert client.get(url, headers=headers).status_code == 304


def test_parallel_layer_reads_share_one_cold_decode(tmp_path: Path) -> None:
    artwork = InstanceArtwork(tmp_path, _BANNER)
    artwork.path.parent.mkdir()
    layers = tuple(ykart.Layer(source=f"layers/part{i}.webp") for i in range(8))
    document = ykart.Manifest(version=1, width=1280, height=256, layers=layers)
    images = (raster("WEBP"),) * len(layers)
    artwork.path.write_bytes(ykart.pack(document, images))
    start = Barrier(len(layers), timeout=5)

    def read(index: int) -> bytes:
        start.wait()
        snapshot = artwork.read()
        assert snapshot.stamp
        return artwork.layer(snapshot.stamp, index)

    with patch.object(ykart, "unpack", wraps=ykart.unpack) as unpack, ThreadPoolExecutor(len(layers)) as pool:
        assert tuple(pool.map(read, range(len(layers)))) == images
        assert unpack.call_count == 1


def test_metadata_does_not_pin_large_canvases_or_hide_file_changes(tmp_path: Path) -> None:
    instances = [InstanceArtwork(tmp_path / str(i), _BANNER) for i in range(8)]
    package = import_artwork(_BANNER, "art.svg", svg())
    for instance in instances:
        instance.path.parent.mkdir(parents=True)
        instance.path.write_bytes(package)
    with patch.object(ykart, "unpack", wraps=ykart.unpack) as unpack:
        for _ in range(2):
            for instance in instances:
                assert instance.display_state() is not None
        assert unpack.call_count == len(instances)
        instances[0].path.write_bytes(b"invalid")
        assert instances[0].display_state() is None
        assert instances[0].read().state.problem == "invalid_package"
        assert unpack.call_count == len(instances) + 1


def test_instance_remembers_each_banner_across_repacking_and_reset(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parents[1] / "resources/artwork/apps/example.svg"
    with workspace(game(Factorio, tmp_path), max_bytes=ykart.MAX_PACKAGE_BYTES) as (client, *_):
        root = f"{_NODE}/banner"

        def upload(previous: ArtworkState, data: bytes, filename: str = "scene.svg") -> ArtworkState:
            result = client.post(
                f"{root}/upload", params={"revision": previous.revision}, files={"upload": (filename, data)},
            ).raise_for_status()
            return ArtworkState.model_validate_json(result.content)

        def bind(previous: ArtworkState, signal: ArtworkSignal | None) -> ArtworkState:
            bindings = (ArtworkBinding(channel="lights", signal=signal),) if signal else ()
            edit = ArtworkMapping(revision=previous.revision, bindings=bindings)
            response = client.put(f"{root}/channels", json=edit.model_dump(mode="json")).raise_for_status()
            return ArtworkState.model_validate_json(response.content)

        initial = ArtworkState.model_validate_json(client.get(root).raise_for_status().content)
        first = upload(initial, example.read_bytes())
        assert first.channels == ("beacon", "lights")
        mapped = bind(first, ArtworkSignal.OCCUPIED)
        second = upload(mapped, svg())
        assert second.channels == ("lights",) and not second.bindings
        other = bind(second, ArtworkSignal.RUNNING)
        assert client.put(
            f"{root}/channels", json={"revision": mapped.revision, "bindings": []},
        ).status_code == 412

        assert first.manifest is not None
        repacked = BytesIO()
        with zipfile.ZipFile(repacked, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr(_SOURCE, example.read_bytes())
            bundle.writestr("manifest.json", json.dumps(first.manifest.model_dump(exclude_defaults=True), sort_keys=True))
        restored = upload(other, repacked.getvalue(), "repacked.ykart")
        assert restored == mapped
        client.delete(root, params={"revision": restored.revision}).raise_for_status()
        assert upload(initial, svg()) == other
        assert bind(other, None) == second
        assert upload(second, example.read_bytes()) == mapped
        assert upload(mapped, svg()) == second
        changed = archive(manifest(title="another scene"), svg())
        variant = upload(second, changed, "different.ykart")
        assert variant.revision != second.revision and not variant.bindings
        assert len(list((tmp_path / ".yukibot/banner.channels").glob("*.json"))) == 1


def test_damaged_overrides_can_be_repaired_conditionally(tmp_path: Path) -> None:
    with workspace(game(Factorio, tmp_path)) as (client, *_):
        root = f"{_NODE}/banner"
        upload = {"upload": ("art.svg", svg())}
        saved = client.post(f"{root}/upload?revision=none", files=upload).raise_for_status().json()
        bindings = [{"channel": "lights", "signal": "running"}]
        client.put(f"{root}/channels", json={"revision": saved["revision"], "bindings": bindings}).raise_for_status()
        directory = tmp_path / ".yukibot"
        mapping, = (directory / "banner.channels").glob("*.json")
        mapping.write_bytes(b"unreadable")
        invalid = client.get(root).raise_for_status().json()
        assert invalid["problem"] == "invalid_mapping" and invalid["bindings"] == []
        assert client.get(f"{root}/layers/{saved['digests'][0]}").status_code == 409
        assert client.delete(f"{root}?revision={saved['revision']}").status_code == 412
        repaired = client.put(f"{root}/channels", json={"revision": invalid["revision"], "bindings": []})
        assert repaired.raise_for_status().json() == saved and not mapping.exists()
        file = directory / "banner.ykart"
        file.write_bytes(b"bad zip")
        damaged = client.get(root).raise_for_status().json()
        assert damaged["problem"] == "invalid_package" and damaged["revision"] != "none"
        assert client.get(f"{root}/layers/{saved['digests'][0]}").status_code == 409
        assert client.post(f"{root}/upload?revision=none", files=upload).status_code == 412
        replaced = client.post(f"{root}/upload?revision={damaged['revision']}", files=upload)
        assert replaced.raise_for_status().json() == saved
        file.write_bytes(b"bad zip")
        revision = client.get(root).raise_for_status().json()["revision"]
        client.delete(f"{root}?revision={revision}").raise_for_status()
        assert not file.exists()


def test_channel_storage_rejects_linked_directories_and_large_updates(tmp_path: Path) -> None:
    with workspace(game(Factorio, tmp_path), max_bytes=ykart.MAX_PACKAGE_BYTES) as (client, *_):
        root = f"{_NODE}/banner"
        saved = client.post(f"{root}/upload?revision=none", files={"upload": ("a.svg", svg())}).raise_for_status().json()
        outside = tmp_path / "outside"
        outside.mkdir()
        (tmp_path / ".yukibot/banner.channels").symlink_to(outside, target_is_directory=True)
        assert client.get(root).status_code == 409
        payload = {"revision": saved["revision"], "bindings": [{"channel": "lights", "signal": "running"}]}
        assert client.put(f"{root}/channels", json=payload).status_code == 409
        assert not list(outside.iterdir())
        assert client.put(f"{root}/channels", content=b" " * (MAX_JSON_FORM_BYTES + 1)).status_code == 413


def test_upload_does_not_reparse_sources_and_unchanged_reads_are_cached(tmp_path: Path) -> None:
    with workspace(game(Factorio, tmp_path)) as (client, *_), patch.object(ykart, "parse_svg", wraps=ykart.parse_svg) as parse:
        root = f"{_NODE}/banner"
        response = client.post(f"{root}/upload?revision=none", files={"upload": ("a.svg", svg())}).raise_for_status()
        digest, = response.json()["digests"]
        assert parse.call_count == 1
        for _ in range(3):
            client.get(root).raise_for_status()
            client.get(f"{root}/layers/{digest}").raise_for_status()
        assert parse.call_count <= 2


def test_portal_actions_and_asset_access(tmp_path: Path) -> None:
    backend = ModWebService()
    api = FastAPI()
    api.add_middleware(BrowserBodyLimitMiddleware)
    api.include_router(create_artwork_router(backend))
    root = f"{_PORTAL}/banner"
    with (
        workspace(game(Factorio, tmp_path)) as (node, _, _, scopes),
        patch.object(backend, "workspace_access", AsyncMock(return_value=(USER, NODE))) as access,
        patch.object(backend, "_remote_json_async", AsyncMock(side_effect=forward_workspace_json(node, scopes))),
        patch.object(backend, "_remote_stream_response_async", AsyncMock(side_effect=HTTPException(404))) as image,
        patch.object(backend, "stream_workspace_upload", AsyncMock()) as stream,
        TestClient(api) as client,
    ):
        assert client.get(root).raise_for_status().json()["revision"] == "none"
        assert access.call_args.kwargs["level"] == Power_Level.visitor
        upload = f"{root}/upload?revision=none"
        assert client.post(upload, headers={"Origin": "https://other.invalid"}).status_code == 403
        stream.assert_not_awaited()
        credit = {"author": "Artist", "source_url": "https://example.org/art"}
        document = manifest(licence_url="https://example.org/terms", layers=[{"source": _SOURCE, "attribution": credit}])
        files = {"upload": ("art.ykart", archive(document, svg()))}
        uploaded = node.post(f"{_NODE}/banner/upload?revision=none", files=files).raise_for_status()
        payload = ArtworkState.model_validate_json(uploaded.content)
        stream.return_value = payload
        assert client.post(upload, files=files).raise_for_status().json() == uploaded.json()
        assert access.call_args.kwargs["level"] == Power_Level.admin
        assert stream.call_args.kwargs["scope"] == NodeApiScope.ARTWORK_WRITE
        assert stream.call_args.kwargs["params"] == {"revision": "none"}
        saved = ArtworkState.model_validate_json(client.get(root).raise_for_status().content)
        assert saved == payload and saved.manifest is not None
        assert saved.manifest.licence_url == "https://example.org/terms"
        assert saved.manifest.layers[0].attribution == ykart.Attribution.model_validate(credit)
        url = f"{root}/layers/{saved.digests[0]}"
        assert client.get(url, headers={"If-None-Match": '"cached"'}).status_code == 404
        assert image.call_args.kwargs["path"] == f"/apps/example/artwork/banner/layers/{saved.digests[0]}"
        assert image.call_args.kwargs["if_none_match"] == '"cached"'
        assert image.call_args.kwargs["scopes"] == (NodeApiScope.ARTWORK_READ,)
        edit = {"revision": payload.revision, "bindings": [{"channel": "lights", "signal": "running"}]}
        state = ArtworkState.model_validate_json(client.put(f"{root}/channels", json=edit).raise_for_status().content)
        assert access.call_args.kwargs["level"] == Power_Level.admin
        assert client.delete(f"{root}?revision={state.revision}").raise_for_status().json()["revision"] == "none"
        assert access.call_args.kwargs["level"] == Power_Level.admin


def test_bundled_banners_have_current_browser_fallbacks() -> None:
    root = Path(__file__).resolve().parents[1]
    generated = root / "frontend/src/generated"
    assert json.loads((generated / "ykart-v1.schema.json").read_text()) == ykart.Manifest.model_json_schema()
    assert json.loads((generated / "artwork-svg.json").read_text()) == ykart.svg_profile()
    positions = json.loads((generated / "banner-positions.json").read_text())
    for scope in ("factorio", "sevendays"):
        path = root / "resources/artwork/apps" / f"{scope}.ykart"
        canvas = validate_artwork(_BANNER, path.read_bytes())
        assert canvas.images == (path.with_suffix(".webp").read_bytes(),)
        focus = canvas.manifest.focus
        assert positions[scope] == f"{focus.x * 100:g}% {focus.y * 100:g}%"
