import contextlib
import io
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch

import arxiv_readable as app

DOCUMENT = b"\\documentclass{article}\n\\begin{document}A paper.\\end{document}\n"


class FolderConversionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.folder = self.root / "Downloaded papers"
        self.folder.mkdir()
        self.work = self.root / "builds"

    def make_inputs(self, names):
        originals = {}
        for name in names:
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            originals[path] = b"%PDF-original:" + name.encode()
            path.write_bytes(originals[path])
        return originals

    def build(self, source, main, engine, log):
        pdf = source / f"{main.stem}.pdf"
        pdf.write_bytes(b"%PDF-converted")
        return pdf

    def test_folder_downloads_unique_ids_and_preserves_originals(self):
        originals = self.make_inputs(
            [
                "1706.03762v7.pdf",
                "2111.02080.PDF",
                "2404.04722.pdf",
                "2404.04722 (1).pdf",
                "hep-th9901001.pdf",
                "notes.pdf",
                "2404.04722-arial-spacing-1.0.pdf",
                "notes.txt",
                "nested/2501.12345.pdf",
            ]
        )
        stdout, stderr = io.StringIO(), io.StringIO()

        def download(identifier, destination):
            destination.write_bytes(DOCUMENT)

        with (
            patch.object(app.shutil, "which", return_value="/example/latexmk"),
            patch.object(app, "download_source", side_effect=download) as downloaded,
            patch.object(app, "build_pdf", side_effect=self.build),
            patch.object(app.time, "sleep"),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            result = app.main(
                [str(self.folder), "--font", "arial", "--work-dir", str(self.work)]
            )
        self.assertEqual(result, 0)
        identifiers = [call.args[0] for call in downloaded.call_args_list]
        self.assertEqual(
            identifiers,
            ["1706.03762v7", "2111.02080", "2404.04722", "hep-th/9901001"],
        )
        expected = [
            self.folder
            / "readable"
            / f"{identifier.replace('/', '-')}-arial-spacing-1.0.pdf"
            for identifier in identifiers
        ]
        self.assertEqual(
            stdout.getvalue().splitlines(), [str(path) for path in expected]
        )
        for path in expected:
            self.assertEqual(path.read_bytes(), b"%PDF-converted")
        for path, contents in originals.items():
            self.assertEqual(path.read_bytes(), contents)
        for identifier in identifiers:
            source = self.work / identifier.replace("/", "-") / "source"
            self.assertIn("{Arial}", (source / "main.tex").read_text())
            self.assertEqual((source.parent / "source.download").read_bytes(), DOCUMENT)
        self.assertIn("4 converted, 0 failed, 3 skipped", stderr.getvalue())
        self.assertIn("duplicate ID 2404.04722", stderr.getvalue())
        self.assertIn("Skipping notes.pdf", stderr.getvalue())

    def test_failed_download_and_build_do_not_stop_later_papers(self):
        self.make_inputs(["1706.03762.pdf", "2111.02080.pdf", "2404.04722.pdf"])
        output_dir = self.root / "converted"
        output_dir.mkdir()
        existing = output_dir / "2111.02080-opendyslexic-spacing-1.0.pdf"
        existing.write_bytes(b"previous successful copy")

        def download(identifier, destination):
            if identifier == "1706.03762":
                raise app.ConversionError("source unavailable")
            destination.write_bytes(DOCUMENT)

        def build(source, main, engine, log):
            if source.parent.name == "2111.02080":
                raise app.ConversionError("build failed")
            return self.build(source, main, engine, log)

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(app.shutil, "which", return_value="/example/latexmk"),
            patch.object(app, "download_source", side_effect=download) as downloaded,
            patch.object(app, "build_pdf", side_effect=build),
            patch.object(app.time, "sleep"),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            result = app.main(
                [
                    str(self.folder),
                    "--output-dir",
                    str(output_dir),
                    "--work-dir",
                    str(self.work),
                ]
            )
        self.assertEqual(result, 1)
        self.assertEqual(downloaded.call_count, 3)
        output = output_dir / "2404.04722-opendyslexic-spacing-1.0.pdf"
        self.assertEqual(stdout.getvalue().strip(), str(output))
        self.assertEqual(output.read_bytes(), b"%PDF-converted")
        self.assertEqual(existing.read_bytes(), b"previous successful copy")
        self.assertTrue((self.work / "2111.02080/source.download").is_file())
        self.assertIn("1 converted, 2 failed, 0 skipped", stderr.getvalue())
        self.assertIn("Failed papers: 1706.03762, 2111.02080", stderr.getvalue())

    def test_folder_without_recognizable_pdfs_fails_without_downloading(self):
        self.make_inputs(["notes.pdf", "notes.txt", "nested/2404.04722.pdf"])
        stderr = io.StringIO()
        with (
            patch.object(app.shutil, "which", return_value="/example/latexmk"),
            patch.object(app, "download_source") as download,
            contextlib.redirect_stderr(stderr),
        ):
            result = app.main([str(self.folder), "--work-dir", str(self.work)])
        self.assertEqual(result, 1)
        download.assert_not_called()
        self.assertFalse(self.work.exists())
        self.assertFalse((self.folder / "readable").exists())
        self.assertIn("No PDFs with arXiv ID filenames", stderr.getvalue())

    def test_interrupted_response_fails_one_paper_and_batch_continues(self):
        self.make_inputs(["1706.03762.pdf", "2111.02080.pdf"])

        class InterruptedResponse(io.BytesIO):
            headers = {}

            def read(self, size):
                raise IncompleteRead(b"partial")

        complete = io.BytesIO(DOCUMENT)
        complete.headers = {"Content-Length": str(len(DOCUMENT))}
        stderr = io.StringIO()
        with (
            patch.object(app, "urlopen", side_effect=[InterruptedResponse(), complete]),
            patch.object(app.shutil, "which", return_value="/example/latexmk"),
            patch.object(app, "build_pdf", side_effect=self.build),
            patch.object(app.time, "sleep"),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            status = app.main([str(self.folder), "--work-dir", str(self.work)])
        self.assertEqual(status, 1)
        self.assertIn("1 converted, 1 failed", stderr.getvalue())
        self.assertIn("Failed papers: 1706.03762", stderr.getvalue())
        self.assertEqual(
            len(list((self.folder / "readable").glob("2111.02080-*.pdf"))), 1
        )

    def test_folder_rejects_single_paper_options(self):
        for options, message in (
            (["--output", str(self.root / "paper.pdf")], "Use --output-dir"),
            (
                ["--source", str(self.root / "source.download")],
                "--source applies to one paper",
            ),
        ):
            with (
                self.subTest(options=options),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
                self.assertRaises(SystemExit) as raised,
            ):
                app.main([str(self.folder), *options])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn(message, stderr.getvalue())

    def test_missing_build_tools_stop_before_starting_batch(self):
        self.make_inputs(["1706.03762.pdf", "2404.04722.pdf"])
        with (
            patch.object(app.shutil, "which", return_value=None),
            patch.object(app, "download_source") as download,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            result = app.main([str(self.folder), "--work-dir", str(self.work)])
        self.assertEqual(result, 1)
        download.assert_not_called()
        self.assertFalse(self.work.exists())
        self.assertIn("Missing latexmk", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
