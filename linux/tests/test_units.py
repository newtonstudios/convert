"""The rules that don't need an external tool, and the writers.

Most of what Convert does is a conversation with ffmpeg or ImageMagick, which
the smoke test exercises on real files. What is here is what can be checked
without them: naming, sniffing, settings, availability, Markdown rendering and
the DOCX/ODT/RTF writers -- the parts that decide what happens *around* a tool.
"""

import base64
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
sys.path.insert(0, SRC)

from convert import (  # noqa: E402
    cli, core, docs, docwrite, formats, htmlclean, icns, images, kinds, markdown, pages, paths,
    tools, ui,
)
from convert.errors import ConvertError  # noqa: E402

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\x00" * 16


def write(folder, name, data):
    path = os.path.join(folder, name)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode, **({} if mode == "wb" else {"encoding": "utf-8"})) as f:
        f.write(data)
    return path


class TempFolderTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="convert-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name):
        return os.path.join(self.dir, name)


class TestNames(TempFolderTest):
    def test_next_free_name(self):
        original = write(self.dir, "song.mp3", b"x")
        self.assertEqual(paths.unique_output(original, "flac"), self.path("song.flac"))
        write(self.dir, "song.flac", b"x")
        self.assertEqual(paths.unique_output(original, "flac"), self.path("song 2.flac"))
        write(self.dir, "song 2.flac", b"x")
        self.assertEqual(paths.unique_output(original, "flac"), self.path("song 3.flac"))

    def test_name_with_dots_keeps_all_but_the_last(self):
        original = write(self.dir, "my.song.v2.wav", b"x")
        self.assertEqual(paths.unique_output(original, "mp3"), self.path("my.song.v2.mp3"))

    def test_never_overwrites(self):
        target = write(self.dir, "taken.mp3", b"original")
        with self.assertRaises(ConvertError):
            paths.write_new(target, b"new")
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"original")

    def test_move_into_place_keeps_what_is_there(self):
        source = write(self.dir, "temp.out", b"new")
        target = write(self.dir, "taken.mp3", b"original")
        with self.assertRaises(ConvertError):
            paths.move_into_place(source, target)
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"original")
        self.assertTrue(os.path.exists(source), "the temp file stays until it is moved")

    def test_read_only_folder_falls_back(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root can write anywhere")
        locked = os.path.join(self.dir, "locked")
        os.mkdir(locked)
        original = write(locked, "photo.png", PNG)
        os.chmod(locked, 0o500)
        self.addCleanup(os.chmod, locked, 0o700)
        fallback = os.path.join(self.dir, "downloads")
        os.mkdir(fallback)
        old = os.environ.get("CONVERT_FALLBACK_DIR")
        os.environ["CONVERT_FALLBACK_DIR"] = fallback
        self.addCleanup(lambda: os.environ.pop("CONVERT_FALLBACK_DIR", None)
                        if old is None else os.environ.__setitem__("CONVERT_FALLBACK_DIR", old))
        self.assertEqual(paths.unique_output(original, "jpg"),
                         os.path.join(fallback, "photo.jpg"))

    def test_temp_folders_are_separate(self):
        a = paths.temp_dir()
        b = paths.temp_dir()
        self.addCleanup(paths.try_delete, a)
        self.addCleanup(paths.try_delete, b)
        self.assertNotEqual(a, b)
        self.assertTrue(os.path.isdir(a) and os.path.isdir(b))


class TestKinds(TempFolderTest):
    def test_extension_decides_the_kind(self):
        self.assertEqual(kinds.of("/music/Song.MP3"), kinds.AUDIO)
        self.assertEqual(kinds.of("clip.MOV"), kinds.VIDEO)
        self.assertEqual(kinds.of("page.pdf"), kinds.PDF)
        self.assertEqual(kinds.of("font.woff2"), kinds.FONT)
        self.assertIsNone(kinds.of("archive.zip"))
        self.assertIsNone(kinds.of("noextension"))

    def test_video_and_audio_can_be_converted_together(self):
        self.assertTrue(kinds.compatible([kinds.AUDIO, kinds.VIDEO]))
        self.assertFalse(kinds.compatible([kinds.IMAGE, kinds.AUDIO]))
        self.assertTrue(kinds.compatible([kinds.IMAGE]))

    def test_transport_stream_sniffing(self):
        head = bytearray(188 * 4)
        for offset in range(0, len(head), 188):
            head[offset] = 0x47
        self.assertTrue(kinds.is_transport_stream(bytes(head)))

    def test_ts_is_text_or_video(self):
        script = write(self.dir, "types.ts", b"const answer: number = 42;\n")
        self.assertEqual(kinds.kind_of(script), kinds.DOCUMENT)
        stream = bytearray(188 * 4)
        for offset in range(0, len(stream), 188):
            stream[offset] = 0x47
        binary = write(self.dir, "show.ts", bytes(stream))
        self.assertEqual(kinds.kind_of(binary), kinds.VIDEO)

    def test_heic_is_recognised(self):
        actual = kinds.format_of(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic")
        self.assertEqual(actual.ext, "heic")
        self.assertIn(kinds.IMAGE, actual.kinds)

    def test_renamed_file_is_caught(self):
        path = write(self.dir, "song.mp3", JPEG)
        with self.assertRaises(ConvertError) as caught:
            kinds.verify(path, kinds.AUDIO)
        message = str(caught.exception)
        self.assertIn(".mp3", message)
        self.assertIn("JPEG", message)
        self.assertIn("Rename it to .jpg", message)

    def test_text_named_an_image_is_caught(self):
        path = write(self.dir, "photo.jpg", b"just some words\nand more\n")
        with self.assertRaises(ConvertError):
            kinds.verify(path, kinds.IMAGE)

    def test_pdf_behind_an_image_name_is_allowed(self):
        path = write(self.dir, "drawing.ai", b"%PDF-1.7\n%...\n")
        kinds.verify(path, kinds.IMAGE)  # no exception

    def test_agreeing_contents_pass(self):
        path = write(self.dir, "photo.png", PNG)
        kinds.verify(path, kinds.IMAGE)


class TestFormats(unittest.TestCase):
    def test_the_catalogue_is_the_macs(self):
        self.assertEqual(len(formats.CATALOGUE), 47)
        self.assertEqual(formats.CATALOGUE[0].id, "mp4-h264")
        self.assertEqual(formats.CATALOGUE[-1].id, "font-desktop")
        self.assertEqual(formats.BY_ID["he-aac"].label, "M4A (HE-AAC, small)")
        self.assertEqual(formats.BY_ID["he-aac"].ext, "m4a")
        self.assertEqual(formats.BY_ID["gif"].group, formats.VIDEO)
        self.assertEqual(formats.BY_ID["gif-img"].group, formats.IMAGE)

    def test_the_icons_come_after_bmp(self):
        ids = [t.id for t in formats.CATALOGUE]
        self.assertEqual(ids[ids.index("bmp"):ids.index("pdf-img") + 1],
                         ["bmp", "ico", "icns", "pdf-img"])
        self.assertEqual(formats.BY_ID["ico"].label, "ICO (icon, favicon)")
        self.assertEqual(formats.BY_ID["ico"].ext, "ico")
        self.assertEqual(formats.BY_ID["icns"].label, "ICNS (Mac icon)")
        self.assertEqual(formats.BY_ID["icns"].ext, "icns")
        for id in ("ico", "icns"):
            self.assertEqual(formats.BY_ID[id].group, formats.IMAGE)

    def test_icons_have_no_settings(self):
        # Their sizes are the format's, so neither maxSize nor imageQuality applies.
        self.assertFalse(formats.BY_ID["ico"].has_settings)
        self.assertFalse(formats.BY_ID["icns"].has_settings)
        self.assertTrue(formats.BY_ID["png"].has_settings)
        self.assertTrue(formats.BY_ID["bmp"].has_settings)
        self.assertFalse(formats.BY_ID["docx"].has_settings)
        self.assertFalse(formats.BY_ID["font-woff2"].has_settings)

    def test_icons_are_offered_wherever_imagemagick_is(self):
        for id in ("ico", "icns"):
            target = formats.BY_ID[id]
            self.assertEqual(formats.available(target, kinds.IMAGE, "jpg"), bool(tools.magick()))
            self.assertIn(formats.IMAGE, kinds.GROUPS_FOR_KIND[kinds.IMAGE])

    def test_every_target_is_in_its_group(self):
        for target in formats.CATALOGUE:
            self.assertIn(target.group, formats.GROUP_LABELS)

    def test_settings_defaults_match_the_mac(self):
        settings = formats.Settings()
        self.assertEqual(settings.videoQuality, 0.65)
        self.assertEqual(settings.imageQuality, 0.85)
        self.assertEqual(settings.pdfDPI, 150)
        self.assertTrue(settings.hardware)
        self.assertTrue(settings.keepAudio)
        self.assertTrue(settings.paperA4)

    def test_settings_are_partial(self):
        settings = formats.Settings.from_json('{"audioBitrate": 192}')
        self.assertEqual(settings.audioBitrate, 192)
        self.assertEqual(settings.sampleRate, 0)

    def test_a_typo_is_an_error(self):
        with self.assertRaises(ValueError) as caught:
            formats.Settings.from_json('{"videoQulaity": 0.5}')
        self.assertIn("videoQulaity", str(caught.exception))

    def test_settings_round_trip(self):
        settings = formats.Settings(videoQuality=0.9, pdfDPI=300)
        again = formats.Settings.from_json(settings.to_json())
        self.assertEqual(again.videoQuality, 0.9)
        self.assertEqual(again.pdfDPI, 300)

    def test_a_format_needing_a_missing_tool_is_not_offered(self):
        # Whatever the machine has, the answer has to agree with it.
        self.assertEqual(formats.available(formats.BY_ID["pdf-png"], kinds.PDF, "pdf"),
                         tools.has("pdftoppm"))
        self.assertEqual(formats.available(formats.BY_ID["pdf-docx"], kinds.PDF, "pdf"),
                         tools.has("pdftotext"))
        self.assertEqual(formats.available(formats.BY_ID["docx"], kinds.DOCUMENT, "docx"),
                         tools.has("soffice"))
        self.assertEqual(formats.available(formats.BY_ID["pdf-doc"], kinds.DOCUMENT, "docx"),
                         tools.has("soffice"))
        self.assertEqual(formats.available(formats.BY_ID["pdf-doc"], kinds.DOCUMENT, "md"),
                         tools.has("chrome"))
        have, brotli = tools.fonttools()
        self.assertEqual(formats.available(formats.BY_ID["font-woff2"], kinds.FONT, "ttf"),
                         have and brotli)

    def test_pdf_targets_need_a_pdf(self):
        self.assertFalse(formats.available(formats.BY_ID["pdf-png"], kinds.IMAGE, "png"))

    def test_markdown_and_text_need_nothing(self):
        self.assertTrue(formats.available(formats.BY_ID["html"], kinds.DOCUMENT, "md"))
        self.assertTrue(formats.available(formats.BY_ID["txt"], kinds.DOCUMENT, "md"))

    def test_a_video_is_offered_audio(self):
        offered = {t.id for t in formats.CATALOGUE
                   if t.group in kinds.GROUPS_FOR_KIND[kinds.VIDEO]}
        self.assertIn("mp3", offered)
        self.assertIn("mp4-h264", offered)
        self.assertNotIn("jpg", offered)

    def test_preferred_skips_the_format_the_file_already_is(self):
        offered = [formats.BY_ID["mp3"], formats.BY_ID["wav"]]
        self.assertEqual(formats.preferred(["/tmp/song.wav"], offered).id, "mp3")


class TestMarkdown(unittest.TestCase):
    def test_headings_and_inline(self):
        html = markdown.to_html("# Title\n\nSome **bold** and *slanted* and `code`.")
        self.assertIn("<h1>Title</h1>", html)
        self.assertIn("<strong>bold</strong>", html)
        self.assertIn("<em>slanted</em>", html)
        self.assertIn("<code>code</code>", html)

    def test_a_star_in_code_stays_a_star(self):
        html = markdown.to_html("Use `a * b` here")
        self.assertIn("<code>a * b</code>", html)
        self.assertNotIn("<em>", html)

    def test_lists_and_tables(self):
        html = markdown.to_html("- one\n- two\n\n| a | b |\n|---|---|\n| 1 | 2 |")
        self.assertIn("<ul>", html)
        self.assertEqual(html.count("<li>"), 2)
        self.assertIn("<table>", html)
        self.assertIn("<th", html)

    def test_code_block_is_escaped(self):
        html = markdown.to_html("```python\nif a < b:\n    print('<x>')\n```")
        self.assertIn("<pre>", html)
        self.assertIn("a &lt; b", html)
        self.assertNotIn("<x>", html)

    def test_links(self):
        html = markdown.to_html("See [the site](https://example.com/a?b=1&c=2).")
        self.assertIn('href="https://example.com/a?b=1&amp;c=2"', html)

    def test_plain_text_drops_the_markup(self):
        text = markdown.plain_text("# Title\n\n**bold** and [link](https://example.com)\n")
        self.assertIn("Title", text)
        self.assertIn("bold", text)
        self.assertNotIn("**", text)
        self.assertNotIn("](", text)

    def test_paper_size(self):
        self.assertIn("size: A4", markdown.page("x"))
        self.assertIn("size: Letter", markdown.page("x", paper_a4=False))

    def test_an_ampersand_in_a_title_is_escaped(self):
        self.assertIn("<title>Fish &amp; Chips</title>", markdown.page("x", "Fish & Chips"))


class TestDocWrite(TempFolderTest):
    def test_paragraphs_are_put_back_together(self):
        paragraphs = docwrite.split_paragraphs("first line\nsecond line\n\nnew paragraph\n")
        self.assertEqual(paragraphs, ["first line second line", "new paragraph"])

    def test_docx(self):
        path = self.path("out.docx")
        docwrite.write_docx(path, ["Hello <world>", "Second"])
        with zipfile.ZipFile(path) as z:
            self.assertIn("word/document.xml", z.namelist())
            self.assertIn("[Content_Types].xml", z.namelist())
            document = z.read("word/document.xml").decode()
        self.assertIn("Hello &lt;world&gt;", document)
        self.assertEqual(document.count("<w:p>"), 2)

    def test_odt(self):
        path = self.path("out.odt")
        docwrite.write_odt(path, ["Hello"])
        with zipfile.ZipFile(path) as z:
            self.assertEqual(z.read("mimetype"), b"application/vnd.oasis.opendocument.text")
            self.assertIn("META-INF/manifest.xml", z.namelist())
            self.assertIn("Hello", z.read("content.xml").decode())
            # The mimetype entry has to be first and uncompressed, or LibreOffice
            # won't open the file.
            first = z.infolist()[0]
            self.assertEqual(first.filename, "mimetype")
            self.assertEqual(first.compress_type, zipfile.ZIP_STORED)

    def test_rtf(self):
        path = self.path("out.rtf")
        docwrite.write_rtf(path, ["A {brace} and a backslash \\ here"])
        with open(path, encoding="ascii") as f:
            rtf = f.read()
        self.assertTrue(rtf.startswith("{\\rtf1"))
        self.assertIn("\\{brace\\}", rtf)
        self.assertIn("\\\\", rtf)
        self.assertTrue(rtf.rstrip().endswith("}"))

    def test_rtf_handles_non_ascii(self):
        path = self.path("out.rtf")
        docwrite.write_rtf(path, ["Zürich — 東京"])
        with open(path, encoding="ascii") as f:
            rtf = f.read()
        self.assertIn("\\u", rtf)
        self.assertTrue(all(ord(c) < 128 for c in rtf))


class TestConvertGuards(TempFolderTest):
    def test_an_unknown_format_is_named_back(self):
        with self.assertRaises(ConvertError) as caught:
            core.target_for("mp9")
        self.assertIn("mp9", str(caught.exception))
        self.assertIn("--list-targets", str(caught.exception))

    def test_a_target_is_found_by_its_label(self):
        self.assertEqual(core.target_for("MP4 (H.264)").id, "mp4-h264")

    def test_a_missing_file_says_so(self):
        with self.assertRaises(ConvertError) as caught:
            core.convert(self.path("gone.mp3"), "wav")
        self.assertIn("gone.mp3", str(caught.exception))

    def test_the_wrong_kind_is_refused_before_any_tool_runs(self):
        path = write(self.dir, "photo.png", PNG)
        with self.assertRaises(ConvertError) as caught:
            core.convert(path, "mp3")
        self.assertIn("can't become", str(caught.exception))

    def test_a_folder_is_not_a_file(self):
        folder = os.path.join(self.dir, "folder.mp3")
        os.mkdir(folder)
        with self.assertRaises(ConvertError):
            core.convert(folder, "wav")

    def test_a_batch_reports_each_failure_and_keeps_going(self):
        batch = core.Batch()
        done, failed = batch.run([self.path("a.mp3"), self.path("b.mp3")], "wav")
        self.assertEqual(done, [])
        self.assertEqual(len(failed), 2)
        self.assertIn("a.mp3", failed[0][1])

    def test_an_unavailable_format_says_what_is_missing(self):
        message = core.not_available_message(formats.BY_ID["mp3"])
        self.assertIn("ffmpeg", message)


class TestCommandLine(TempFolderTest):
    """The two outputs a program reads: the menu's table and a run's lines."""

    def test_matrix_is_a_table_of_known_formats(self):
        import contextlib
        import io
        import json

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(cli.main(["--matrix-json"]), 0)
        matrix = json.loads(buffer.getvalue())
        self.assertIn("png", matrix)
        ids = {entry[0] for entries in matrix.values() for entry in entries}
        for target_id in ids:
            self.assertIn(target_id, formats.BY_ID)
        for ext, entries in matrix.items():
            self.assertEqual(kinds.of("sample." + ext) is not None, True)
            for target_id, label in entries:
                self.assertEqual(formats.BY_ID[target_id].label, label)

    def test_matrix_offers_what_the_machine_has(self):
        import contextlib
        import io
        import json

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            cli.main(["--matrix-json"])
        matrix = json.loads(buffer.getvalue())
        # Markdown and text need nothing, so they are always there; a format
        # that needs a missing tool is not.
        self.assertIn(["html", "HTML"], matrix["md"])
        self.assertEqual(["pdf-png", "PNG (one per page)"] in matrix.get("pdf", []),
                         tools.has("pdftoppm"))

    def test_machine_output_is_progress_then_the_path(self):
        import contextlib
        import io

        source = write(self.dir, "note.md", "# Title\n\ntext\n")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(cli.main(["--machine", "html", source]), 0)
        lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
        self.assertTrue(all(line.startswith("PROGRESS ") for line in lines[:-1]), lines)
        self.assertTrue(lines[-1].endswith("note.html"), lines)
        self.assertTrue(os.path.exists(lines[-1]))

    def test_machine_output_reports_a_failure_as_an_error_line(self):
        import contextlib
        import io

        source = write(self.dir, "song.mp3", JPEG)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(cli.main(["--machine", "wav", source]), 1)
        output = buffer.getvalue()
        self.assertIn("ERROR ", output)
        self.assertIn("JPEG", output)

    def test_an_unknown_option_says_so(self):
        import contextlib
        import io

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["--nonsense"]), 2)
        self.assertIn("--nonsense", err.getvalue())


SVG = (b'<?xml version="1.0" encoding="UTF-8"?>\n'
       b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
       b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n'
       b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
       b'width="10" height="10"><defs><linearGradient id="g"/></defs>'
       b'<rect width="10" height="10" fill="url(#g)"/><use xlink:href="#g"/>'
       b'<image href="data:image/png;base64,AAAA"/></svg>\n')


class TestSvg(TempFolderTest):
    """SVG is drawn by rsvg-convert, and only when it refers to nothing outside itself."""

    def test_svg_is_recognised(self):
        self.assertEqual(kinds.format_of(SVG).ext, "svg")
        self.assertEqual(kinds.format_of(b"<svg xmlns='http://www.w3.org/2000/svg'/>").ext, "svg")
        self.assertIsNone(kinds.format_of(b"<!DOCTYPE html><html><body><svg></svg></body></html>"))
        kinds.verify(write(self.dir, "icon.svg", SVG), kinds.IMAGE)

    def test_a_self_contained_svg_passes(self):
        images.check_svg(SVG)

    def test_references_outside_the_file_are_refused(self):
        for bad in (
            b'<svg><image href="file:///etc/passwd"/></svg>',
            b'<svg><image xlink:href="text:/home/me/.ssh/id_rsa"/></svg>',
            b'<svg><image x:href = \'https://example.com/a.png\'/></svg>',
            b'<svg><use href="other.svg#icon"/></svg>',
            b'<svg><image href="&#x74;ext:/etc/passwd"/></svg>',
            b'<svg><rect style="fill:url(http://example.com/p)"/></svg>',
            b'<svg><style>@import "a.css";</style></svg>',
            b'<?xml-stylesheet href="a.css"?><svg/>',
            b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]><svg>&x;</svg>',
            b'<svg xmlns:xi="http://www.w3.org/2001/XInclude"><xi:include href=".?../a"/></svg>',
            b'<svg>\x00</svg>',
            b'\x1f\x8b\x08\x00',
        ):
            with self.assertRaises(ConvertError, msg=bad):
                images.check_svg(bad)

    def test_svg_needs_rsvg_convert(self):
        original = tools.find
        self.addCleanup(setattr, tools, "find", original)
        tools.find = lambda tool: None if tool == "rsvg-convert" else original(tool)
        self.assertFalse(formats.available(formats.BY_ID["png"], kinds.IMAGE, "svg"))


class TestImageDecoder(unittest.TestCase):
    """ImageMagick is told the decoder; it never guesses one from the contents."""

    def test_the_name_decides_when_the_contents_say_nothing(self):
        self.assertEqual(images.decoder_for("tga", b"\x00\x00\x02\x00"), "TGA")
        self.assertEqual(images.decoder_for("jfif", b""), "JPEG")
        self.assertEqual(images.decoder_for("hif", b""), "HEIC")
        self.assertEqual(images.decoder_for("srw", b""), "DNG")
        # Drawing instructions in a file called .tga are read as a TGA, not drawn.
        self.assertEqual(images.decoder_for("tga", b"viewbox 0 0 10 10\x01"), "TGA")

    def test_the_contents_win_over_the_name(self):
        self.assertEqual(images.decoder_for("png", JPEG), "JPEG")
        self.assertEqual(images.decoder_for("tga", SVG), "SVG")
        self.assertEqual(images.decoder_for("nef", b"MM\x00*" + b"\x00" * 12), "DNG")
        self.assertEqual(images.decoder_for("tif", b"II*\x00" + b"\x00" * 12), "TIFF")

    def test_a_pdf_or_a_fake_svg_never_reaches_imagemagick(self):
        with self.assertRaises(ConvertError):
            images.decoder_for("png", b"%PDF-1.7\n")
        with self.assertRaises(ConvertError):
            images.decoder_for("svg", b"\x01\x02 not xml")

    def test_every_accepted_extension_has_a_decoder(self):
        for ext in kinds.EXTENSIONS[kinds.IMAGE]:
            if ext != "svg":
                self.assertIn(ext, images.DECODER)


class TestImageMagickPolicy(TempFolderTest):
    def test_the_policy_is_read_last_and_only_denies(self):
        import xml.etree.ElementTree as ET

        env = tools.magick_env({"HOME": "/home/me", "MAGICK_CONFIGURE_PATH": "/somewhere"})
        self.assertNotIn("MAGICK_CONFIGURE_PATH", env)
        self.assertEqual(env["XDG_CONFIG_HOME"], tools.MAGICK_GUARD)
        self.assertEqual(env["HOME"], tools.MAGICK_GUARD)
        self.assertEqual(env["XDG_CACHE_HOME"], "/home/me/.cache")
        # Nothing ImageMagick would read after Convert's own policy.
        self.assertFalse(os.path.exists(os.path.join(tools.MAGICK_GUARD, ".config")))
        self.assertFalse(os.path.exists(os.path.join(tools.MAGICK_GUARD, ".magick")))

        policy = os.path.join(tools.MAGICK_GUARD, "ImageMagick", "policy.xml")
        rules = ET.parse(policy).getroot().findall("policy")
        self.assertTrue(rules)
        self.assertEqual({r.get("rights") for r in rules}, {"none"})
        by_domain = {}
        for rule in rules:
            by_domain.setdefault(rule.get("domain"), []).append(rule.get("pattern"))
        self.assertIn("*", by_domain["delegate"])
        self.assertIn("@*", by_domain["path"])
        coders = by_domain["coder"][0].strip("{}").split(",")
        for coder in ("MSL", "MVG", "SVG", "MSVG", "URL", "HTTPS", "TEXT", "EPHEMERAL", "PS"):
            self.assertIn(coder, coders)
        self.assertNotIn("XC", coders)   # the write probe draws with it
        self.assertNotIn("PDF", coders)  # the PDF image target writes it

    def test_every_imagemagick_call_names_the_decoder_and_runs_under_the_policy(self):
        calls = []

        def fake_run(cmd, runner=None, timeout=None, on_line=None, check=False, env=None):
            calls.append((cmd, env))
            with open(cmd[-1], "wb") as f:
                f.write(b"out")
            return (0, "", "")

        for name, value in (("run", fake_run), ("magick", lambda: "/usr/bin/magick"),
                            ("find", lambda tool: None)):
            self.addCleanup(setattr, tools, name, getattr(tools, name))
            setattr(tools, name, value)
        source = write(self.dir, "photo.png", JPEG)
        images.convert(source, formats.BY_ID["tiff"], formats.Settings(), tools.Runner(),
                       lambda f: None)
        self.assertEqual(len(calls), 1)
        cmd, env = calls[0]
        self.assertTrue(any(a.startswith("JPEG:") and a.endswith("input.png[0]") for a in cmd), cmd)
        self.assertEqual(env["XDG_CONFIG_HOME"], tools.MAGICK_GUARD)


def png_header(width, height):
    """The start of a PNG: enough for anything that only reads its size."""
    import struct
    import zlib

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    chunk = b"IHDR" + ihdr
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + chunk
            + struct.pack(">I", zlib.crc32(chunk) & 0xFFFFFFFF))


class TestIcons(TempFolderTest):
    """ICO and ICNS: which sizes go in, and the ICNS container Convert writes itself."""

    def read_icns(self, data):
        """An ICNS file as [(type, data)], checking every length on the way."""
        import struct

        self.assertEqual(data[:4], b"icns")
        self.assertEqual(struct.unpack(">I", data[4:8])[0], len(data))
        entries = []
        offset = 8
        while offset < len(data):
            kind = data[offset:offset + 4].decode("ascii")
            length = struct.unpack(">I", data[offset + 4:offset + 8])[0]
            self.assertGreaterEqual(length, 8)
            entries.append((kind, data[offset + 8:offset + length]))
            offset += length
        self.assertEqual(offset, len(data))
        return entries

    def test_sizes_never_blow_the_picture_up(self):
        self.assertEqual(images.icon_sizes("ico", 4000), [16, 32, 48, 256])
        self.assertEqual(images.icon_sizes("ico", 256), [16, 32, 48, 256])
        self.assertEqual(images.icon_sizes("ico", 255), [16, 32, 48])
        self.assertEqual(images.icon_sizes("ico", 40), [16, 32])
        self.assertEqual(images.icon_sizes("icns", 4000), [16, 32, 64, 128, 256, 512, 1024])
        self.assertEqual(images.icon_sizes("icns", 1024), [16, 32, 64, 128, 256, 512, 1024])
        self.assertEqual(images.icon_sizes("icns", 320), [16, 32, 64, 128, 256])
        self.assertEqual(images.icon_sizes("icns", 16), [16])

    def test_a_tiny_picture_still_gets_the_smallest_size(self):
        self.assertEqual(images.icon_sizes("ico", 10), [16])
        self.assertEqual(images.icon_sizes("icns", 1), [16])

    def test_icns_layout(self):
        pngs = {size: png_header(size, size) + b"pixels %d" % size
                for size in (16, 32, 64, 128, 256, 512, 1024)}
        entries = self.read_icns(icns.pack(pngs))
        self.assertEqual([kind for kind, _ in entries],
                         ["icp4", "icp5", "ic07", "ic08", "ic09", "ic10",
                          "ic11", "ic12", "ic13", "ic14"])
        sizes = {"icp4": 16, "icp5": 32, "ic07": 128, "ic08": 256, "ic09": 512, "ic10": 1024,
                 "ic11": 32, "ic12": 64, "ic13": 256, "ic14": 512}
        for kind, data in entries:
            self.assertEqual(data, pngs[sizes[kind]], kind)
        # The @2x slots reuse the PNG of the same pixel size, byte for byte.
        by_kind = dict(entries)
        self.assertEqual(by_kind["icp5"], by_kind["ic11"])
        self.assertEqual(by_kind["ic08"], by_kind["ic13"])
        self.assertEqual(by_kind["ic09"], by_kind["ic14"])

    def test_icns_holds_only_the_sizes_it_was_given(self):
        pngs = {16: b"a" * 5, 32: b"bb", 64: b"c"}
        data = icns.pack(pngs)
        self.assertEqual([kind for kind, _ in self.read_icns(data)],
                         ["icp4", "icp5", "ic11", "ic12"])
        self.assertEqual(len(data), 8 + (8 + 5) + (8 + 2) + (8 + 2) + (8 + 1))
        self.assertEqual(icns.pack({}), b"icns\x00\x00\x00\x08")

    def test_png_size(self):
        path = write(self.dir, "a.png", png_header(320, 200) + b"rest")
        self.assertEqual(images.png_size(path), (320, 200))
        self.assertEqual(images.png_size(write(self.dir, "one.png", PNG)), (1, 1))
        with self.assertRaises(ConvertError):
            images.png_size(write(self.dir, "not.png", JPEG))
        with self.assertRaises(ConvertError):
            images.png_size(self.path("missing.png"))

    def _fake_tools(self, drawn=(1024, 768)):
        """ImageMagick and rsvg-convert replaced by what they would write."""
        calls = []

        def fake_run(cmd, runner=None, timeout=None, on_line=None, check=False, env=None):
            calls.append((cmd, env))
            if cmd[0] == "/usr/bin/rsvg-convert":
                with open(cmd[cmd.index("-o") + 1], "wb") as f:
                    f.write(png_header(*drawn))
                return (0, "", "")
            for i, arg in enumerate(cmd):
                if arg == "-write":
                    path = cmd[i + 1].split(":", 1)[1]
                    size = int(os.path.basename(path).split("-")[1].split(".")[0])
                    with open(path, "wb") as f:
                        f.write(png_header(size, size) + b"%d" % size)
            last = cmd[-1]
            if last.startswith("PNG32:"):
                with open(last.split(":", 1)[1], "wb") as f:
                    f.write(png_header(320, 200))
            elif last != "null:":
                with open(last, "wb") as f:
                    f.write(b"\x00\x00\x01\x00")
            return (0, "", "")

        def fake_find(tool):
            return "/usr/bin/rsvg-convert" if tool == "rsvg-convert" else None

        for name, value in (("run", fake_run), ("magick", lambda: "/usr/bin/magick"),
                            ("find", fake_find)):
            self.addCleanup(setattr, tools, name, getattr(tools, name))
            setattr(tools, name, value)
        return calls

    def test_ico_holds_each_size_made_from_the_full_picture(self):
        calls = self._fake_tools()
        source = write(self.dir, "photo.jpg", JPEG)
        settings = formats.Settings(maxSize=100, imageQuality=0.2)
        written = images.convert(source, formats.BY_ID["ico"], settings, tools.Runner(),
                                 lambda f: None)
        self.assertEqual(written, [self.path("photo.ico")])
        self.assertEqual(len(calls), 2)
        (upright, env1), (sizes, env2) = calls
        self.assertTrue(any(a.startswith("JPEG:") and a.endswith("input.jpg[0]") for a in upright))
        self.assertIn("-auto-orient", upright)
        self.assertTrue(upright[-1].startswith("PNG32:"))
        self.assertEqual(env1["XDG_CONFIG_HOME"], tools.MAGICK_GUARD)
        self.assertEqual(env2["XDG_CONFIG_HOME"], tools.MAGICK_GUARD)
        # The 320 x 200 picture holds every ICO size, largest first, each from the full picture.
        boxes = [sizes[i + 1] for i, a in enumerate(sizes) if a == "-resize"]
        self.assertEqual(boxes, ["256x256", "48x48", "32x32", "16x16"])
        self.assertEqual(sizes.count("-clone"), 4)
        self.assertEqual(sizes[sizes.index("-background") + 1], "none")
        self.assertEqual(sizes[sizes.index("-gravity") + 1], "center")
        self.assertEqual(sizes[-3:-1], ["-delete", "0"])
        for cmd in (upright, sizes):
            self.assertNotIn("-quality", cmd)
            self.assertNotIn("100x100>", cmd)
        self.assertEqual(sorted(os.listdir(self.dir)), ["photo.ico", "photo.jpg"])

    def test_icns_is_packed_from_the_sizes_imagemagick_wrote(self):
        self._fake_tools()
        source = write(self.dir, "photo.png", PNG)
        written = images.convert(source, formats.BY_ID["icns"], formats.Settings(),
                                 tools.Runner(), lambda f: None)
        with open(written[0], "rb") as f:
            entries = self.read_icns(f.read())
        # 320 x 200: nothing above 256.
        self.assertEqual([kind for kind, _ in entries],
                         ["icp4", "icp5", "ic07", "ic08", "ic11", "ic12", "ic13"])
        for kind, data in entries:
            self.assertTrue(data.startswith(b"\x89PNG"), kind)
        self.assertEqual(dict(entries)["ic08"], png_header(256, 256) + b"256")

    def test_an_svg_is_drawn_at_1024_for_an_icon(self):
        calls = self._fake_tools()
        source = write(self.dir, "icon.svg", SVG)
        images.convert(source, formats.BY_ID["icns"], formats.Settings(), tools.Runner(),
                       lambda f: None)
        rsvg = calls[0][0]
        self.assertEqual(rsvg[0], "/usr/bin/rsvg-convert")
        self.assertEqual(rsvg[rsvg.index("-w") + 1], "1024")
        self.assertEqual(rsvg[rsvg.index("-h") + 1], "1024")
        self.assertIn("-a", rsvg)
        self.assertTrue(any(a.startswith("PNG:") for a in calls[1][0]))

    def test_an_svg_is_drawn_at_its_own_size_otherwise(self):
        calls = self._fake_tools()
        source = write(self.dir, "icon.svg", SVG)
        images.convert(source, formats.BY_ID["png"], formats.Settings(), tools.Runner(),
                       lambda f: None)
        self.assertNotIn("-w", calls[0][0])

    def test_a_failed_step_leaves_nothing_behind(self):
        self._fake_tools()
        failing = tools.run

        def fail_second(cmd, **kwargs):
            if cmd[-1] == "null:" or "-delete" in cmd:
                return (1, "", "convert: no images defined\n")
            return failing(cmd, **kwargs)

        tools.run = fail_second
        source = write(self.dir, "photo.png", PNG)
        for id in ("ico", "icns"):
            with self.assertRaises(ConvertError) as caught:
                images.convert(source, formats.BY_ID[id], formats.Settings(), tools.Runner(),
                               lambda f: None)
            self.assertIn("no images defined", str(caught.exception))
        self.assertEqual(os.listdir(self.dir), ["photo.png"])


class TestHtmlCleaning(unittest.TestCase):
    PAGE = (
        "﻿<!DOCTYPE html><html><head>"
        '<meta http-equiv="refresh" content="0;url=http://e.example"><base href="http://e.example/">'
        '<link rel="stylesheet" href="http://e.example/a.css"><title>T</title>'
        "<style>@import url(http://e.example/x.css); body{background:url('file:///etc/passwd');"
        "color:red} @font-face{font-family:x;src:url(http://e.example/f.woff)}</style>"
        "<style>p{background:u\\72l(http://e.example)}</style>"
        '</head><body onload="go()"><h1 ONCLICK="x" style="color:blue;background:url(http://e)">Hi</h1>'
        "<SCRIPT >alert(1)</SCRIPT ><script/x>bad()</script>"
        '<img src="x" onerror="fetch(\'http://1.2.3.4\')"><img src="data:image/png;base64,AAAA">'
        '<iframe src="file:///etc/passwd"><p>inner</p></iframe><object data="x"><embed src="y"></object>'
        '<svg><image xlink:href="file:///etc/passwd"/><script>x()</script></svg>'
        '<a href="javascript:alert(1)">js</a><a href="#s">in</a><a href="https://ok.example/">web</a>'
        '<a href="file:///home">f</a><form action="http://e"><input type="image" src="x"></form>'
        '<video poster="x"><source src="y"></video><noscript><img src="http://e"></noscript>'
        "<p>2 &gt; 1 &amp; &lt;b&gt;</p></body></html>"
    )

    def setUp(self):
        self.out = htmlclean.clean(self.PAGE, '<meta charset="utf-8">')
        self.lower = self.out.lower()

    def test_nothing_that_runs_or_loads_is_left(self):
        for gone in ("<script", "alert", "bad()", "<iframe", "inner", "<object", "<embed",
                     "<link", "<base", "refresh", "<video", "<source", "<noscript",
                     "onload", "onclick", "onerror", "javascript:", "file:", "http://e",
                     "1.2.3.4", "@import", "@font-face", "url(", "xlink:href", "poster",
                     "action="):
            self.assertNotIn(gone, self.lower)

    def test_words_and_web_links_stay(self):
        self.assertIn("<h1", self.out)
        self.assertIn(">Hi</h1>", self.out)
        self.assertIn('href="https://ok.example/"', self.out)
        self.assertIn('href="#s"', self.out)
        self.assertIn('src="data:image/png;base64,AAAA"', self.out)
        self.assertIn("color:red", self.out)
        self.assertIn("2 &gt; 1 &amp; &lt;b&gt;", self.out)

    def test_convert_head_goes_first_in_head_after_the_doctype(self):
        self.assertTrue(self.out.startswith("<!DOCTYPE html>"))
        self.assertIn('<head><meta charset="utf-8">', self.out)
        self.assertEqual(self.out.count("<meta"), 1)

    def test_a_page_without_head_still_gets_it(self):
        out = htmlclean.clean("<p>hello</p>", "<style>X</style>")
        self.assertTrue(out.startswith("<style>X</style><p>"), out)
        self.assertEqual(htmlclean.clean("just text", "<i></i>"), "<i></i>just text")

    def test_escaped_css_is_dropped_whole(self):
        self.assertEqual(htmlclean.clean_css("a{background:u\\72l(x)}"), "")
        self.assertEqual(htmlclean.clean_css("a{color:red}"), "a{color:red}")

    def test_html_for_libreoffice_is_cleaned_in_its_own_folder(self):
        work = tempfile.mkdtemp(prefix="convert-test-")
        self.addCleanup(shutil.rmtree, work, True)
        staged = write(work, "input.html", self.PAGE)
        feed = docs._cleaned_feed(staged, work)
        self.assertNotEqual(os.path.dirname(feed), work)
        with open(feed, encoding="utf-8") as f:
            self.assertNotIn("<script", f.read().lower())



# ── Pages ────────────────────────────────────────────────────────────────

# The real document every platform's tests read, at the top of the repository.
SAMPLE_PAGES = os.path.join(os.path.dirname(os.path.dirname(SRC)), "Tests", "Fixtures",
                            "sample.pages")
SAMPLE_TEXT = [
    "Convert sample",
    "This document was written in Pages. It has a heading, a paragraph with some bold words, "
    "and a second paragraph.",
    "Grüße aus Zürich: äöü, “quotes”, "
    "and an emoji-free last line.",
]


def varint(n):
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if not n:
            out.append(byte)
            return bytes(out)
        out.append(byte | 0x80)


def number(field, value):
    return varint(field << 3) + varint(value)


def blob(field, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return varint(field << 3 | 2) + varint(len(data)) + data


def iwa_object(id, *messages):
    """One object of an index: a header listing its messages, then the messages."""
    header = number(1, id) + b"".join(blob(2, number(1, type) + number(3, len(data)))
                                      for type, data in messages)
    return varint(len(header)) + header + b"".join(data for _, data in messages)


def storage(kind, text, runs=(), type=2001):
    """A text storage; ``runs`` is [(UTF-16 start, style id)]."""
    table = b"".join(blob(1, number(1, start) + blob(2, number(1, style))) for start, style in runs)
    return (type, number(1, kind) + blob(3, text) + blob(5, table))


def paragraph_style(identifier=None, name=None, parent=None):
    base = b""
    if name is not None:
        base += blob(1, name)
    if identifier is not None:
        base += blob(2, identifier)
    if parent is not None:
        base += blob(3, number(1, parent))
    return (2022, blob(1, base))


def snappy_literals(data):
    """Snappy with nothing but literals: valid, if not small."""
    out = varint(len(data))
    for i in range(0, len(data), 1 << 16):
        piece = data[i:i + (1 << 16)]
        n = len(piece) - 1
        if n < 60:
            out += bytes([n << 2])
        elif n < 256:
            out += bytes([60 << 2, n])
        else:
            out += bytes([61 << 2]) + n.to_bytes(2, "little")
        out += piece
    return out


def iwa(index):
    """An .iwa file: the index as chunks of a zero byte, a length and Snappy data."""
    out = b""
    for i in range(0, len(index), 50000):
        packed = snappy_literals(index[i:i + 50000])
        out += b"\x00" + len(packed).to_bytes(3, "little") + packed
    return out


def u16(text):
    return len(text.encode("utf-16-le")) // 2


class TestPagesReading(TempFolderTest):
    """Pages documents are read by Convert itself: the text and the headings."""

    def pages_file(self, name, entries):
        path = self.path(name)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for entry, data in entries:
                z.writestr(entry, data)
        return path

    def test_the_sample_document(self):
        found = pages.paragraphs(SAMPLE_PAGES)
        self.assertEqual([p.text for p in found], SAMPLE_TEXT)
        self.assertEqual([p.level for p in found], [0, 0, 0])

    def test_headings_and_the_order_of_the_storages(self):
        # The emoji is two UTF-16 units: counted any other way, "Sub part"
        # would start one unit early and lose its heading.
        body = ("My title\nIntro text\n\U0001F600 emoji line\nSub part\nVaried\n\n\n\n"
                "End of it￼\n")
        at = lambda line: u16(body[:body.index(line)])  # noqa: E731
        runs = [(0, 10), (at("Intro"), 14), (at("\U0001F600"), 14), (at("Sub part"), 11),
                (at("Varied"), 13), (at("End"), 14)]
        index = b"".join([
            iwa_object(1, storage(2, "A footnote")),
            iwa_object(2, storage(1, "Page header")),
            iwa_object(3, storage(3, "  In a box  ", type=2005), storage(5, "A cell")),
            iwa_object(4, storage(0, body, runs)),
            iwa_object(10, paragraph_style("text-0-paragraphstyle-Title", "Titel")),
            iwa_object(11, paragraph_style("text-11-paragraphstyle-Heading 2", "Überschrift 2")),
            iwa_object(12, paragraph_style(None, "Heading")),
            iwa_object(13, paragraph_style(None, None, parent=12)),
            iwa_object(14, paragraph_style("text-0-paragraphstyle-Body", "Body")),
        ])
        self.assertEqual(pages.paragraphs_in_index(index), [
            ("My title", 1), ("Intro text", 0), ("\U0001F600 emoji line", 0), ("Sub part", 2),
            ("Varied", 1), ("", 0), ("End of it", 0), ("In a box", 0), ("A footnote", 0),
        ])

    def test_heading_levels(self):
        self.assertEqual(pages.heading_level("text-0-paragraphstyle-Title"), 1)
        self.assertEqual(pages.heading_level("Heading"), 1)
        self.assertEqual(pages.heading_level("text-11-paragraphstyle-Heading 1"), 1)
        self.assertEqual(pages.heading_level("Heading 2"), 2)
        self.assertEqual(pages.heading_level("Heading 3"), 3)
        self.assertEqual(pages.heading_level("Heading 6"), 3)
        self.assertEqual(pages.heading_level("Heading 0"), 0)
        self.assertEqual(pages.heading_level("text-0-paragraphstyle-Body"), 0)
        self.assertEqual(pages.heading_level("Headings"), 0)

    def test_split_tidies_the_empty_paragraphs(self):
        self.assertEqual(pages.split("\n\nA\r\x0c\x0cB\x0bC﻿\n\n", []),
                         [("A", 0), ("", 0), ("B C", 0)])
        # An empty paragraph is never a heading.
        self.assertEqual(pages.split("A\n \nB", [(0, 1)]), [("A", 1), ("", 0), ("B", 1)])

    def test_the_index_is_every_iwa_entry_in_order(self):
        index = iwa_object(1, storage(0, "Hello\nThere"))
        path = self.pages_file("doc.pages", [
            ("preview.jpg", b"\xff\xd8\xff"),
            ("Index/Document.iwa", iwa(index[:5])),
            ("Index/Tables/DataList.iwa", iwa(index[5:])),
        ])
        self.assertEqual(pages.paragraphs(path), [("Hello", 0), ("There", 0)])

    def test_a_document_with_no_text_says_so(self):
        path = self.pages_file("empty.pages",
                               [("Index/Document.iwa", iwa(iwa_object(1, storage(0, ""))))])
        with self.assertRaises(ConvertError) as caught:
            pages.paragraphs(path)
        self.assertEqual(str(caught.exception), "This Pages document has no text Convert can read")

    def test_password_old_and_not_a_zip(self):
        locked = self.pages_file("locked.pages", [("Index/Document.iwa", b"\x01encrypted")])
        with self.assertRaises(ConvertError) as caught:
            pages.paragraphs(locked)
        self.assertEqual(str(caught.exception), "This Pages document is protected with a password")

        old = self.pages_file("old.pages", [("index.xml.gz", b"x"), ("QuickLook/Preview.pdf", b"x")])
        with self.assertRaises(ConvertError) as caught:
            pages.paragraphs(old)
        self.assertIn("It may be from Pages ’09 or earlier", str(caught.exception))

        with open(SAMPLE_PAGES, "rb") as f:
            cut = f.read()[:300]
        for name, data in (("text.pages", b"just words"), ("cut.pages", cut)):
            with self.assertRaises(ConvertError) as caught:
                pages.paragraphs(write(self.dir, name, data))
            self.assertEqual(str(caught.exception), "Couldn't read this Pages document")

    def test_declared_sizes_over_the_ceiling_are_refused_before_reading(self):
        path = self.pages_file("big.pages", [("Index/Document.iwa", b"\x00" * 3000),
                                             ("Index/Other.iwa", b"\x00" * 3000)])
        self.addCleanup(setattr, pages, "MAXIMUM_UNPACKED", pages.MAXIMUM_UNPACKED)
        pages.MAXIMUM_UNPACKED = 4096
        with self.assertRaises(ConvertError) as caught:
            pages.paragraphs(path)
        self.assertEqual(str(caught.exception), "This Pages document is too big to convert")


class TestPagesFormat(unittest.TestCase):
    """Snappy and the message walk: right where they're right, a clean refusal everywhere else."""

    def chunk(self, snappy):
        return b"\x00" + len(snappy).to_bytes(3, "little") + bytes(snappy)

    def unpack(self, snappy):
        return pages.unpack(self.chunk(snappy))

    def refused(self, call, argument):
        with self.assertRaises(ConvertError, msg=repr(argument)):
            call(argument)

    def test_back_references(self):
        self.assertEqual(self.unpack(b"\x0a\x00\x61\x15\x01"), b"a" * 10)  # runs into itself
        self.assertEqual(self.unpack(b"\x08\x0cabcd\x01\x04"), b"abcdabcd")  # one-byte offset
        self.assertEqual(self.unpack(b"\x08\x0cabcd\x0e\x04\x00"), b"abcdabcd")  # two-byte offset
        self.assertEqual(self.unpack(b"\x09\x08abc\x17\x03\x00\x00\x00"), b"abcabcabc")  # four
        data = bytes(range(256)) * 3
        self.assertEqual(self.unpack(snappy_literals(data)), data)  # long literals
        self.assertEqual(pages.unpack(self.chunk(b"\x01\x00x") + self.chunk(b"\x01\x00y")), b"xy")

    def test_malformed_snappy_is_refused(self):
        self.refused(pages.unpack, b"\x00\x0a\x00\x00\x05\x10hello")      # chunk cut off
        self.refused(pages.unpack, self.chunk(b"\x01\x00x") + b"\x01")    # a chunk without its zero
        self.refused(pages.unpack, b"\x00\x01")                           # chunk header cut off
        self.refused(self.unpack, b"\x05\x01\x05")                        # offset before the start
        self.refused(self.unpack, b"\x05\x00a\x01\x00")                   # offset 0
        self.refused(self.unpack, b"\x02\x00a\x01\x01")                   # copy past the length
        self.refused(self.unpack, b"\x02\x08abc")                         # literal past the length
        self.refused(self.unpack, b"\x05\x10abc")                         # literal past the end
        self.refused(self.unpack, b"\x03\x00a")                           # shorter than it said
        self.refused(self.unpack, b"\x05\xf0")                            # long literal, no length
        self.refused(self.unpack, b"\x05\x00a\x0e\x01")                   # two-byte offset cut off
        self.refused(self.unpack, b"\x80\x80")                            # length cut off

    def test_a_length_over_the_ceiling_is_refused_before_unpacking(self):
        with self.assertRaises(ConvertError) as caught:
            self.unpack(varint(1 << 30) + b"\x00a")
        self.assertEqual(str(caught.exception), "This Pages document is too big to convert")
        with self.assertRaises(ConvertError):
            pages.unpack(self.chunk(b"\x0a\x00a\x15\x01"), 9)

    def test_malformed_messages_are_refused(self):
        good = iwa_object(1, storage(0, "text"))
        self.assertEqual(pages.paragraphs_in_index(good), [("text", 0)])
        self.refused(pages.paragraphs_in_index, good[:-1])                           # message past the end
        self.refused(pages.paragraphs_in_index, b"\x7f" + good[1:])                  # header past the end
        self.refused(pages.paragraphs_in_index, iwa_object(1, (2001, b"\x0b")))      # wire type 3
        self.refused(pages.paragraphs_in_index, iwa_object(1, (2001, b"\x1a\x05ab")))  # field past the end
        self.refused(pages.paragraphs_in_index, iwa_object(1, (2001, b"\x08\xff")))  # number cut off
        self.refused(pages.paragraphs_in_index, iwa_object(1, (2001, b"\x09\x00")))  # 8 bytes cut off
        self.refused(pages.paragraphs_in_index, b"\xff" * 11)                        # number too long
        # A message nobody reads is stepped over, whatever is in it.
        self.assertEqual(pages.paragraphs_in_index(iwa_object(1, (9999, b"\x0b\xff"))), [])


class TestPagesConversion(TempFolderTest):
    def test_the_page_is_escaped_and_self_contained(self):
        found = [("A <b> & c", 0), ("Head & <i>", 1), ("", 0), ("Sub", 2), ("x", 3)]
        page = pages.to_html([pages.Paragraph(*p) for p in found], "R&D <draft>")
        self.assertIn("<p>A &lt;b&gt; &amp; c</p>", page)
        self.assertIn("<h1>Head &amp; &lt;i&gt;</h1>", page)
        self.assertIn("<h2>Sub</h2>", page)
        self.assertIn("<h3>x</h3>", page)
        self.assertIn("<title>R&amp;D &lt;draft&gt;</title>", page)
        self.assertIn('<meta charset="utf-8">', page)
        for loads in ("src=", "href=", "url(", "http", "<script", "<link", "@import"):
            self.assertNotIn(loads, page.lower())

    def test_text_is_one_paragraph_per_line(self):
        self.assertEqual(pages.to_text([pages.Paragraph("A", 1), pages.Paragraph("", 0),
                                        pages.Paragraph("B", 0)]), "A\n\nB\n")

    def test_pages_is_a_document_with_html_and_text_always_offered(self):
        sample = self.path("report.pages")
        shutil.copyfile(SAMPLE_PAGES, sample)
        self.assertEqual(kinds.kind_of(sample), kinds.DOCUMENT)
        kinds.verify(sample, kinds.DOCUMENT)  # a zip inside, which a document may be
        offered = {t.id for t in formats.offered_for(sample)}
        self.assertTrue({"html", "txt"} <= offered)
        for id in ("docx", "doc", "odt", "rtf"):
            self.assertEqual(id in offered, tools.has("soffice"))
        self.assertEqual("pdf-doc" in offered, tools.has("soffice") or tools.has("chrome"))

    def test_to_text_and_html_next_to_the_original(self):
        sample = self.path("report [1].pages")
        shutil.copyfile(SAMPLE_PAGES, sample)
        written = core.convert(sample, "txt")
        self.assertEqual(written, [self.path("report [1].txt")])
        with open(written[0], encoding="utf-8") as f:
            self.assertEqual(f.read(), "\n".join(SAMPLE_TEXT) + "\n")
        written = core.convert(sample, "html")
        self.assertEqual(written, [self.path("report [1].html")])
        with open(written[0], encoding="utf-8") as f:
            page = f.read()
        self.assertIn("<title>report [1]</title>", page)
        self.assertIn("<p>%s</p>" % SAMPLE_TEXT[2], page)
        self.assertEqual(sorted(os.listdir(self.dir)),
                         ["report [1].html", "report [1].pages", "report [1].txt"])

    def test_a_broken_document_leaves_nothing_behind(self):
        broken = write(self.dir, "broken.pages", b"PK\x03\x04 not really")
        with self.assertRaises(ConvertError) as caught:
            core.convert(broken, "txt")
        self.assertEqual(str(caught.exception), "Couldn't read this Pages document")
        self.assertEqual(os.listdir(self.dir), ["broken.pages"])

    def test_the_picker_says_what_a_pages_document_becomes(self):
        self.assertEqual(ui.note_for(["/a/b.docx"]), "")
        self.assertEqual(ui.note_for(["/a/b.docx", "/a/Report.PAGES"]),
                         "Pages documents are converted as text and headings, "
                         "without pictures, tables or layout.")

if __name__ == "__main__":
    unittest.main()
