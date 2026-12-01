import argparse
import contextlib
import gzip
import io
import os
import signal
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import arxiv_readable as app

DOCUMENT = r"""\documentclass{article}
% This is an example: \begin{document}
\title{A paper}
\begin{document}
\maketitle
The body, with $x^2$ and \textbf{bold text}.
\end{document}
"""


class ConverterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name).resolve()
        self.archive = self.work / "source.download"
        self.source = self.work / "source"

    def make_tar(self, files):
        with tarfile.open(self.archive, "w:gz") as archive:
            for name, data in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))

    def test_modern_legacy_and_versioned_urls(self):
        for value, expected in (
            ("https://arxiv.org/abs/1706.03762v7", "1706.03762v7"),
            ("https://arxiv.org/pdf/1706.03762.pdf?download=1", "1706.03762"),
            ("https://arxiv.org/html/2301.12345v2", "2301.12345v2"),
            ("https://arxiv.org/src/hep-th/9901001", "hep-th/9901001"),
            ("arXiv:0704.0001", "0704.0001"),
        ):
            with self.subTest(value=value):
                self.assertEqual(app.arxiv_id(value), expected)

    def test_rejects_other_hosts_and_injected_values(self):
        for value in (
            "https://arxiv.org.evil.example/abs/1706.03762",
            "https://user@arxiv.org/abs/1706.03762",
            "https://arxiv.org/src/../../etc/passwd",
            "1706.03762;ls",
        ):
            with (
                self.subTest(value=value),
                self.assertRaises(argparse.ArgumentTypeError),
            ):
                app.arxiv_id(value)

    def test_spacing_rejects_nonfinite_and_nonpositive(self):
        for value in ("nan", "inf", "-inf", "0", "-1"):
            with (
                self.subTest(value=value),
                self.assertRaises(argparse.ArgumentTypeError),
            ):
                app.positive_number(value)

    def test_font_cannot_inject_tex(self):
        self.assertEqual(app.font_name("opendyslexic"), "OpenDyslexic")
        self.assertEqual(app.font_name("Arial"), "Arial")
        with self.assertRaises(argparse.ArgumentTypeError):
            app.font_name(r"Arial}\input{secret}")

    def test_single_plain_and_gzipped_tex(self):
        for compressed in (False, True):
            with self.subTest(compressed=compressed):
                data = DOCUMENT.encode()
                self.archive.write_bytes(gzip.compress(data) if compressed else data)
                destination = self.work / str(compressed)
                app.unpack_source(self.archive, destination)
                self.assertEqual((destination / "main.tex").read_bytes(), data)

    def test_nested_tar_and_root_selection(self):
        self.make_tar(
            {
                "paper/main.tex": DOCUMENT.encode(),
                "sections/body.tex": b"Included text.",
                "main.bbl": b"Existing references.",
            }
        )
        app.unpack_source(self.archive, self.source)
        self.assertEqual(
            app.find_main(self.source, None), self.source / "paper/main.tex"
        )
        self.assertEqual(
            (self.source / "main.bbl").read_bytes(), b"Existing references."
        )

    def test_ambiguous_main_needs_selection(self):
        self.make_tar(
            {"paper.tex": DOCUMENT.encode(), "supplement.tex": DOCUMENT.encode()}
        )
        app.unpack_source(self.archive, self.source)
        with self.assertRaisesRegex(app.ConversionError, "--main"):
            app.find_main(self.source, None)
        self.assertEqual(
            app.find_main(self.source, "paper.tex"), self.source / "paper.tex"
        )
        with self.assertRaises(app.ConversionError):
            app.find_main(self.source, "../source.download")

    def test_archive_cannot_escape_or_create_links(self):
        for name, kind in (
            ("../escape.tex", tarfile.REGTYPE),
            ("link.tex", tarfile.SYMTYPE),
        ):
            with self.subTest(name=name):
                with tarfile.open(self.archive, "w") as archive:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    member.linkname = "../escape.tex" if kind == tarfile.SYMTYPE else ""
                    archive.addfile(member)
                with self.assertRaises(app.ConversionError):
                    app.unpack_source(self.archive, self.work / name.replace("/", "_"))
        self.assertFalse((self.work / "escape.tex").exists())

    def test_extraction_size_limit(self):
        self.make_tar({"paper.tex": DOCUMENT.encode()})
        with (
            patch.object(app, "MAX_EXTRACTED", 10),
            self.assertRaises(app.ConversionError),
        ):
            app.unpack_source(self.archive, self.source)

    def test_pdf_or_html_source_fails_clearly(self):
        for index, data in enumerate((b"%PDF-1.5 fake", b"<html>Unavailable</html>")):
            self.archive.write_bytes(data)
            with self.assertRaisesRegex(app.ConversionError, "No LaTeX source"):
                app.unpack_source(self.archive, self.work / f"bad-{index}")

    def test_patch_ignores_comments_and_keeps_body_and_encoding(self):
        self.source.mkdir()
        main = self.source / "paper.tex"
        original = DOCUMENT.replace("A paper", "Un caf\u00e9")
        main.write_bytes(original.encode("latin-1"))
        app.patch_preamble(self.source, main, "OpenDyslexic", 1.5, None)
        updated = main.read_bytes().decode("latin-1")
        self.assertTrue(updated.startswith(original.split(r"\begin{document}")[0]))
        self.assertIn(r"\setstretch{1.5}", updated)
        self.assertIn(
            r"\setmainfont[Ligatures=TeX,Scale=MatchLowercase]{OpenDyslexic}", updated
        )
        self.assertTrue(
            updated.endswith(original[original.rindex(r"\begin{document}") :])
        )
        self.assertIn("caf\u00e9", updated)

    def test_escaped_percent_does_not_hide_document_start(self):
        text = r"\% ordinary text" + "\n" + r"\\% \begin{document}" + "\n" + DOCUMENT
        masked = app.without_comments(text)
        self.assertEqual(len(masked), len(text))
        self.assertEqual(len(app.BEGIN_DOCUMENT.findall(masked)), 1)

    def test_reconversion_preserves_edits_on_both_sides_of_new_and_legacy_blocks(self):
        self.source.mkdir()
        main = self.source / "paper.tex"
        before = "\\newcommand{\\beforeprefs}{Before}\n"
        after = "\\newcommand{\\afterprefs}{After}\n"
        head = "\\documentclass{article}\n" + before
        body = "\\begin{document}\\beforeprefs\\afterprefs\\end{document}\n"
        main.write_text(head + body)
        app.patch_preamble(self.source, main, "Arial", 1.0, None)
        current = main.read_text().replace(body, after + body)
        legacy = (
            head
            + app.PREFERENCES_MARKER
            + "\\RequirePackage{setspace}\n"
            + "\\AddToHook{begindocument/end}{\\setstretch{1}\\normalfont}\n"
            + after
            + body
        )
        for old in (current, legacy, legacy.replace("\n", "\r\n")):
            with self.subTest(old=old[:40]):
                main.write_bytes(old.encode())
                app.patch_preamble(self.source, main, "OpenDyslexic", 1.5, None)
                updated = main.read_text()
                self.assertEqual(updated.count(app.PREFERENCES_MARKER), 1)
                self.assertEqual(updated.split(app.PREFERENCES_END)[1], after + body)
                self.assertTrue(updated.startswith(head))
                self.assertNotIn(r"\setstretch{1}", updated)

    def test_pdftex_output_hints_are_disabled_only_in_preamble(self):
        self.source.mkdir()
        main = self.source / "paper.tex"
        original = (
            "\\pdfoutput=1\n"
            "% \\pdfoutput=1 is a comment\n"
            "\\documentclass{article}\n"
            "  \\pdfoutput = 1 % an arXiv hint\n"
            "\\newcommand{\\pdfhint}{\\pdfoutput=1}\n"
            "\\begin{document}\n"
            "\\verb|\\pdfoutput=1|\n"
            "\\end{document}\n"
        )
        main.write_text(original)
        app.patch_preamble(self.source, main, "OpenDyslexic", 1.5, None)
        updated = main.read_text()
        self.assertEqual(updated.count("% arxiv-readable: PDF output"), 2)
        self.assertIn("% \\pdfoutput=1 is a comment", updated)
        self.assertIn("\\newcommand{\\pdfhint}{\\pdfoutput=1}", updated)
        self.assertTrue(
            updated.endswith(original[original.index(r"\begin{document}") :])
        )

    def test_local_fonts_are_copied_to_root_for_a_nested_main(self):
        self.source.mkdir()
        (self.source / "paper").mkdir()
        main = self.source / "paper/main.tex"
        main.write_text(DOCUMENT)
        fonts = self.work / "fonts"
        fonts.mkdir()
        for style in ("Regular", "Bold", "Italic", "BoldItalic"):
            (fonts / f"OpenDyslexic-{style}.otf").write_bytes(style.encode())
        app.patch_preamble(self.source, main, "OpenDyslexic", 1.5, fonts)
        self.assertIn("Path=arxiv-readable-fonts/", main.read_text())
        self.assertEqual(
            (self.source / "arxiv-readable-fonts/OpenDyslexic-Bold.otf").read_bytes(),
            b"Bold",
        )

    def test_final_log_warnings_are_reported(self):
        self.source.mkdir()
        main = self.source / "main.tex"
        main.write_text(DOCUMENT)
        (self.source / "main.pdf").write_bytes(b"%PDF-test")
        (self.source / "main.log").write_text(
            r"Overfull \hbox (50.0pt too wide)" + "\nMissing character: missing glyph\n"
            "LaTeX Warning: Float too large for page by 67.9695pt on input line 60.\n"
        )
        messages = io.StringIO()
        with patch.object(app, "run_latexmk", return_value=0) as run:
            with contextlib.redirect_stderr(messages):
                app.build_pdf(self.source, main, "lualatex", self.work / "build.log")
        self.assertIn("content overflows", messages.getvalue())
        self.assertIn("missing font glyphs", messages.getvalue())
        self.assertIn("67.9695pt on input line 60", messages.getvalue())
        self.assertEqual(run.call_args.args[1][-1], "./main.tex")

    def test_build_failure_shows_wrapped_error_and_source_locations(self):
        self.source.mkdir()
        main = self.source / "main.tex"
        main.write_text(DOCUMENT)
        log = self.work / "build.log"
        transcript = (
            "A preceding warning.\n"
            "./main.aux:198: Package natbib Error: Bibliography not compatible with author-y\n"
            "ear citations.\n"
            "(natbib)                Press <return> to continue in numerical citation style.\n"
            "\nSee the natbib package documentation for explanation.\n"
            "Type  H <return>  for immediate help.\n"
            "l.198 \\NAT@force@numbers\n"
            "./main.aux:198:  ==> Fatal error occurred, no output PDF file produced!\n"
        )

        def failed_build(source, command, log):
            log.write_text(transcript)
            return 1

        with (
            patch.object(app, "run_latexmk", side_effect=failed_build),
            self.assertRaises(app.ConversionError) as raised,
        ):
            app.build_pdf(self.source, main, "lualatex", log)
        message = str(raised.exception)
        self.assertIn(
            "Bibliography not compatible with author-year citations.", message
        )
        self.assertIn(f"At: {self.source / 'main.aux'}:198", message)
        self.assertIn(f"Main source: {main}", message)
        self.assertIn(f"Source folder: {self.source}", message)
        self.assertIn(f"Build log: {log}", message)
        self.assertNotIn("Press <return>", message)
        self.assertNotIn("Fatal error occurred", message)
        self.assertEqual(log.read_text(), transcript)

    def test_error_summary_handles_included_files_and_package_continuations(self):
        main = self.source / "main.tex"
        log = self.work / "build.log"
        cases = (
            (
                "./sections/a section.tex:24: Undefined control sequence.\n"
                "l.24 \\unknowncommand\n",
                "Undefined control sequence.",
                f"At: {self.source / 'sections/a section.tex'}:24",
            ),
            (
                "! Package fontspec Error:\n"
                "(fontspec)\n"
                '(fontspec) The font "Missing Font" cannot be found.\n\n'
                "l.12 \\setmainfont{Missing Font}\n",
                'Package fontspec Error: The font "Missing Font" cannot be found.',
                "Context: l.12",
            ),
            (
                "! LaTeX Error: File `absent.sty' not found.\n\n"
                "Type X to quit or <RETURN> to proceed.\n",
                "File `absent.sty' not found.",
                f"Main source: {main}",
            ),
        )
        for transcript, error, location in cases:
            with self.subTest(error=error):
                log.write_text(transcript)
                message = app.latex_failure(self.source, main, log)
                self.assertIn(error, message)
                self.assertIn(location, message)
                self.assertLessEqual(len(message.splitlines()), 6)

    def test_unknown_build_failure_still_shows_source_and_full_log(self):
        log = self.work / "build.log"
        log.write_text("latexmk exited unexpectedly\n")
        main = self.source / "main.tex"
        message = app.latex_failure(self.source, main, log)
        self.assertIn("see the full log", message)
        self.assertIn(f"Main source: {main}", message)
        self.assertIn(f"Source folder: {self.source}", message)
        self.assertIn(f"Build log: {log}", message)

    def test_download_uses_source_endpoint_and_limits_size(self):
        response = io.BytesIO(b"large payload")
        response.headers = {}
        with patch.object(app, "urlopen", return_value=response) as opened:
            with (
                patch.object(app, "MAX_DOWNLOAD", 4),
                self.assertRaises(app.ConversionError),
            ):
                app.download_source("1706.03762v7", self.archive)
        self.assertEqual(
            opened.call_args.args[0].full_url, "https://arxiv.org/src/1706.03762v7"
        )

    def test_short_response_with_content_length_fails(self):
        response = io.BytesIO(b"partial")
        response.headers = {"Content-Length": "50"}
        with (
            patch.object(app, "urlopen", return_value=response),
            self.assertRaisesRegex(app.ConversionError, "7 of 50"),
        ):
            app.download_source("1706.03762", self.archive)

    def test_failed_publication_preserves_previous_pdf_and_removes_staging(self):
        pdf = self.work / "build.pdf"
        pdf.write_bytes(b"new reading copy")
        output = self.work / "published" / "paper.pdf"
        output.parent.mkdir()
        output.write_bytes(b"previous copy")

        def short_write(src, dest):
            dest.write_bytes(src.read_bytes()[:3])
            raise OSError("simulated write failure")

        with (
            patch.object(app.shutil, "copyfile", side_effect=short_write),
            self.assertRaises(OSError),
        ):
            app.publish_pdf(pdf, output)
        self.assertEqual(list(output.parent.iterdir()), [output])
        self.assertEqual(output.read_bytes(), b"previous copy")

    def test_build_deadline_cleans_process_group_with_a_private_environment(self):
        self.source.mkdir()
        with (
            patch.dict(os.environ, {"EXAMPLE_CREDENTIAL": "fixture"}),
            patch.object(app, "sandbox_command", return_value=["isolated-tool"]),
            patch.object(subprocess, "Popen") as launch,
            patch.object(os, "killpg") as kill,
            self.assertRaisesRegex(app.ConversionError, "deadline"),
        ):
            process = launch.return_value.__enter__.return_value
            process.wait.side_effect = subprocess.TimeoutExpired("latexmk", 300)
            app.run_latexmk(self.source, ["latexmk"], self.work / "build.log")
        process.wait.assert_called_once_with(timeout=app.BUILD_TIMEOUT)
        kill.assert_called_once_with(process.pid, signal.SIGKILL)
        options = launch.call_args.kwargs
        self.assertTrue(options["start_new_session"])
        self.assertNotIn("EXAMPLE_CREDENTIAL", options["env"])
        self.assertNotEqual(options["env"]["HOME"], os.environ.get("HOME"))

    def test_linux_requires_bubblewrap_before_downloading(self):
        with (
            patch.object(app.sys, "platform", "linux"),
            patch.object(
                app.shutil,
                "which",
                side_effect=lambda name: (
                    None if name == "bwrap" else f"/usr/bin/{name}"
                ),
            ),
            patch.object(app, "download_source") as download,
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            result = app.main(["1706.03762"])
        self.assertEqual(result, 1)
        self.assertIn("bubblewrap", errors.getvalue())
        download.assert_not_called()

    def test_linux_wrapper_mounts_build_directory_and_system_tex(self):
        state = self.source / "arxiv-tex-private"
        with (
            patch.object(app.sys, "platform", "linux"),
            patch.object(app.shutil, "which", return_value="/usr/bin/bwrap"),
        ):
            command = app.sandbox_command(
                self.source, state, ["latexmk", "./paper.tex"]
            )
        self.assertEqual(command[0], "/usr/bin/bwrap")
        self.assertIn("--unshare-all", command)
        self.assertIn("--die-with-parent", command)
        self.assertEqual(
            [
                command[i + 1 : i + 3]
                for i, arg in enumerate(command)
                if arg == "--bind"
            ],
            [[str(self.source), str(self.source)]],
        )
        self.assertNotIn(str(Path.home()), command)
        self.assertEqual(command[-3:], ["--", "latexmk", "./paper.tex"])

    def test_cli_failure_retains_source_and_preserves_existing_output(self):
        fixture = self.work / "fixture.tex"
        fixture.write_text(DOCUMENT)
        output = self.work / "existing.pdf"
        output.write_bytes(b"original")

        def download(identifier, destination):
            destination.write_bytes(fixture.read_bytes())

        with patch.object(app.shutil, "which", return_value="/example/latexmk"):
            with patch.object(app, "download_source", side_effect=download):
                with patch.object(
                    app, "build_pdf", side_effect=app.ConversionError("build failed")
                ):
                    with contextlib.redirect_stderr(io.StringIO()):
                        result = app.main(
                            [
                                "1706.03762",
                                "--work-dir",
                                str(self.work / "conversion"),
                                "--output",
                                str(output),
                            ]
                        )
        self.assertEqual(result, 1)
        self.assertEqual(output.read_bytes(), b"original")
        self.assertTrue((self.work / "conversion/source.download").is_file())
        self.assertTrue((self.work / "conversion/source/main.tex").is_file())

    def test_engine_fallback_preserves_logs_and_only_publishes_success(self):
        fixture = self.work / "fixture.tex"
        fixture.write_text(DOCUMENT)
        cases = (
            ("lua-success", "lualatex", (), False, ["lualatex"], 0),
            (
                "retry-success",
                "lualatex",
                ("lualatex",),
                True,
                ["lualatex", "xelatex"],
                0,
            ),
            (
                "both-fail",
                "lualatex",
                ("lualatex", "xelatex"),
                True,
                ["lualatex", "xelatex"],
                1,
            ),
            ("missing-xe", "lualatex", ("lualatex",), False, ["lualatex"], 1),
            ("xe-success", "xelatex", (), True, ["xelatex"], 0),
            ("xe-failure", "xelatex", ("xelatex",), True, ["xelatex"], 1),
        )
        for name, engine, failures, has_xe, expected_engines, status in cases:
            with self.subTest(name=name):
                work = self.work / name
                output = self.work / f"{name}.pdf"
                output.write_bytes(b"previous successful copy")
                stdout, stderr = io.StringIO(), io.StringIO()

                def build(source, main, engine, log):
                    log.write_text(f"{engine} transcript")
                    pdf = source / f"{main.stem}.pdf"
                    pdf.write_bytes(f"%PDF-{engine}".encode())
                    if engine in failures:
                        raise app.ConversionError(
                            f"{engine} failed\n  Build log: {log}"
                        )
                    return pdf

                def which(executable):
                    if executable == "xelatex" and not has_xe:
                        return None
                    return f"/example/{executable}"

                with (
                    patch.object(app.shutil, "which", side_effect=which),
                    patch.object(app, "build_pdf", side_effect=build) as built,
                    patch.object(app, "download_source") as download,
                    contextlib.redirect_stdout(stdout),
                    contextlib.redirect_stderr(stderr),
                ):
                    result = app.main(
                        [
                            "1706.03762",
                            "--source",
                            str(fixture),
                            "--work-dir",
                            str(work),
                            "--output",
                            str(output),
                            "--engine",
                            engine,
                        ]
                    )
                self.assertEqual(result, status)
                download.assert_not_called()
                self.assertEqual(
                    [call.args[2] for call in built.call_args_list], expected_engines
                )
                for index, attempted in enumerate(expected_engines):
                    log = work / ("build.log" if index == 0 else "build-xelatex.log")
                    self.assertEqual(log.read_text(), f"{attempted} transcript")
                    if attempted in failures:
                        self.assertIn(str(log), stderr.getvalue())
                self.assertEqual(
                    "Retrying with xelatex" in stderr.getvalue(),
                    len(expected_engines) == 2,
                )
                if name == "missing-xe":
                    self.assertIn("xelatex is not installed", stderr.getvalue())
                if status:
                    self.assertEqual(output.read_bytes(), b"previous successful copy")
                    self.assertEqual(stdout.getvalue(), "")
                else:
                    self.assertEqual(
                        output.read_bytes(), f"%PDF-{expected_engines[-1]}".encode()
                    )
                    self.assertEqual(stdout.getvalue().strip(), str(output))

    def test_local_archive_skips_download_and_keeps_named_variants(self):
        self.make_tar({"main.tex": DOCUMENT.encode(), "main.bbl": b"References"})
        original = self.archive.read_bytes()
        built = self.work / "built.pdf"
        built.write_bytes(b"%PDF-test")
        cases = (
            ([], "1706.03762v7-opendyslexic-spacing-1.0.pdf"),
            (["--font", "arial"], "1706.03762v7-arial-spacing-1.0.pdf"),
            (
                ["--font", "Arial", "--spacing", "1.50"],
                "1706.03762v7-arial-spacing-1.5.pdf",
            ),
            (
                ["--font", "Times New Roman"],
                "1706.03762v7-times-new-roman-spacing-1.0.pdf",
            ),
        )
        with (
            patch.object(app.shutil, "which", return_value="/example/latexmk"),
            patch.object(app, "download_source") as download,
            patch.object(app, "build_pdf", return_value=built),
            contextlib.chdir(self.work),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            for index, (options, filename) in enumerate(cases):
                with self.subTest(options=options):
                    output = io.StringIO()
                    work = self.work / f"conversion-{index}"
                    with contextlib.redirect_stdout(output):
                        result = app.main(
                            [
                                "1706.03762v7",
                                "--source",
                                str(self.archive),
                                "--work-dir",
                                str(work),
                                *options,
                            ]
                        )
                    self.assertEqual(result, 0)
                    self.assertEqual(
                        output.getvalue().strip(), str(self.work / filename)
                    )
                    self.assertEqual((self.work / filename).read_bytes(), b"%PDF-test")
                    self.assertEqual((work / "source.download").read_bytes(), original)
                    self.assertEqual(
                        (work / "source/main.bbl").read_bytes(), b"References"
                    )
            download.assert_not_called()
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertTrue(all((self.work / filename).is_file() for _, filename in cases))

    def test_local_converted_directory_is_copied_and_output_override_is_respected(self):
        self.source.mkdir()
        (self.source / "paper").mkdir()
        main = self.source / "paper/main.tex"
        main.write_text(DOCUMENT)
        fonts = self.work / "fonts"
        fonts.mkdir()
        for style in ("Regular", "Bold", "Italic", "BoldItalic"):
            (fonts / f"OpenDyslexic-{style}.otf").write_bytes(style.encode())
        app.patch_preamble(self.source, main, "OpenDyslexic", 1.0, fonts)
        original = main.read_bytes()
        built = self.work / "built.pdf"
        built.write_bytes(b"%PDF-test")
        output = self.work / "custom/paper.pdf"
        work = self.work / "conversion"
        with (
            patch.object(app.shutil, "which", return_value="/example/latexmk"),
            patch.object(app, "download_source") as download,
            patch.object(app, "build_pdf", return_value=built),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            result = app.main(
                [
                    "hep-th/9901001",
                    "--source",
                    str(self.source),
                    "--work-dir",
                    str(work),
                    "--font-dir",
                    str(fonts),
                    "--spacing",
                    "1.5",
                    "--output",
                    str(output),
                ]
            )
            download.assert_not_called()
        self.assertEqual(result, 0)
        self.assertEqual(main.read_bytes(), original)
        updated = (work / "source/paper/main.tex").read_text()
        self.assertEqual(updated.count(app.PREFERENCES_MARKER), 1)
        self.assertIn(r"\setstretch{1.5}", updated)
        self.assertNotIn(r"\setstretch{1}", updated)
        self.assertEqual(output.read_bytes(), b"%PDF-test")

    def test_local_source_errors_do_not_download_or_modify_input(self):
        self.source.mkdir()
        for source, work, message in (
            (self.work / "missing", self.work / "conversion", "does not exist"),
            (self.source, self.source / "conversion", "must be outside"),
        ):
            with (
                self.subTest(source=source),
                patch.object(app.shutil, "which", return_value="/example/latexmk"),
                patch.object(app, "download_source") as download,
                contextlib.redirect_stderr(io.StringIO()) as messages,
            ):
                result = app.main(
                    ["1706.03762", "--source", str(source), "--work-dir", str(work)]
                )
                self.assertEqual(result, 1)
                self.assertIn(message, messages.getvalue())
                self.assertFalse(work.exists())
                download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
