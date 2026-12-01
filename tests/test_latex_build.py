"""Optional tests against installed TeX engines; no arXiv requests are made."""

import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import arxiv_readable as app


@unittest.skipUnless(
    os.environ.get("ARXIV_READABLE_TEX_TESTS") == "1",
    "set ARXIV_READABLE_TEX_TESTS=1 to run local TeX builds",
)
class LatexBuildTests(unittest.TestCase):
    def test_sandbox_can_read_the_paper_and_cannot_read_a_sibling_file(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            source = root / "source"
            source.mkdir()
            for path in (source / "paper.txt", root / "sibling.txt"):
                path.write_text("sandbox fixture\n")
            log = root / "probe.log"
            self.assertEqual(app.run_latexmk(source, ["/bin/cat", "paper.txt"], log), 0)
            self.assertEqual(log.read_text(), "sandbox fixture\n")
            self.assertNotEqual(
                app.run_latexmk(source, ["/bin/cat", str(root / "sibling.txt")], log), 0
            )

    def test_failure_points_to_included_source_file_and_line(self):
        for engine in ("lualatex", "xelatex"):
            with self.subTest(engine=engine):
                if not shutil.which(engine) or not shutil.which("latexmk"):
                    self.skipTest(f"{engine} and latexmk are required")
                with tempfile.TemporaryDirectory(
                    prefix="arxiv-readable-error-"
                ) as work:
                    source = Path(work).resolve()
                    (source / "sections").mkdir()
                    main = source / "main.tex"
                    main.write_text(
                        "\\documentclass{article}\n\\begin{document}\n"
                        "\\input{sections/broken}\n\\end{document}\n"
                    )
                    broken = source / "sections/broken.tex"
                    broken.write_text("Reading text.\n\\unknownreadablecommand\n")
                    log = source / "build.log"
                    with self.assertRaises(app.ConversionError) as raised:
                        app.build_pdf(source, main, engine, log)
                    message = str(raised.exception)
                    self.assertIn("Undefined control sequence.", message)
                    self.assertIn(f"At: {broken}:2", message)
                    self.assertIn(r"\unknownreadablecommand", message)
                    self.assertIn(f"Main source: {main}", message)
                    self.assertIn(f"Build log: {log}", message)

    def test_layout_fonts_and_table_width_are_preserved_without_leaking_to_body(self):
        styles = {
            "legacy": r"\usepackage[T1]{fontenc}\usepackage{mathptmx,helvet,courier}",
            "legacy-sans": (
                r"\usepackage[T1]{fontenc}\usepackage{helvet}"
                r"\renewcommand{\familydefault}{\sfdefault}"
            ),
            "unicode": r"""\usepackage[no-math]{fontspec}
\setmainfont{lmroman10-regular.otf}[
  BoldFont=lmroman10-bold.otf,ItalicFont=lmroman10-italic.otf]
\setsansfont{lmsans10-regular.otf}
""",
        }
        body = r"""
\usepackage{array,tabularx,longtable,amsmath}
\makeatletter
\newcommand{\reportfont}[1]{%
  \typeout{FONT-#1:\f@encoding/\f@family/\f@series/\f@shape}%
  \typeout{XHEIGHT-#1:\the\fontdimen5\font}}
\makeatother
\title{\reportfont{title}\typeout{TITLE-STRETCH:\baselinestretch}A short title}
\author{A. Author}\date{}
\begin{document}
\reportfont{body-before}Reading text before the tables.
\maketitle
\newsavebox{\measuredtable}
\sbox{\measuredtable}{\begin{tabular}{ll}
\reportfont{tabular}Regular & \textbf{\reportfont{bold}Bold} \\
\textit{\reportfont{italic}Italic} & \textsf{\reportfont{sans}Sans} \\
\textrm{\reportfont{roman}Roman} & \texttt{\reportfont{mono}Code} \\
\end{tabular}}
\typeout{TABLE-WIDTH:\the\wd\measuredtable}
\usebox{\measuredtable}
\begin{table}[ht]
\small\sffamily
\reportfont{float}
\begin{tabular}{ll}\reportfont{nested-tabular}Column & Value \\ One & 1 \\\end{tabular}
\caption{\reportfont{caption}A table caption.}
\end{table}
\begin{table*}[ht]
\reportfont{float-star}A wide table.
\end{table*}
\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}ll}
\reportfont{tabular-star}Column & Value \\\end{tabular*}
\begin{tabularx}{\linewidth}{lX}
\reportfont{tabularx}Column & A paragraph-width column. \\\end{tabularx}
\begin{longtable}{ll}
\reportfont{longtable}Column & Value \\\end{longtable}
\begin{equation}
x = \text{\reportfont{equation}an explanation inside an equation}
\end{equation}
\begin{align*}
x &= \text{\reportfont{align}a description in an aligned equation} \\
y &= 1 + \text{another description}
\end{align*}
\[x = \text{\reportfont{bracket-display}a bracketed display}\]
\reportfont{body-after}Reading text after the tables.
\texttt{\reportfont{inline-code}example()}
{\small\reportfont{body-small}Smaller reading text.}
{\sffamily\reportfont{body-sans}Sans-serif reading text.}
\end{document}
"""
        for engine in ("lualatex", "xelatex"):
            for style, preamble in styles.items():
                with self.subTest(engine=engine, style=style):
                    if not shutil.which(engine) or not shutil.which("latexmk"):
                        self.skipTest(f"{engine} and latexmk are required")
                    with tempfile.TemporaryDirectory() as work:
                        logs = []
                        for modified in (False, True):
                            source = Path(work).resolve() / str(modified)
                            source.mkdir()
                            main = source / "main.tex"
                            main.write_text(
                                r"\documentclass{article}" + preamble + body
                            )
                            if modified:
                                # Reusing a converted directory replaces its old settings.
                                app.patch_preamble(
                                    source, main, "lmsans10-regular.otf", 1.0, None
                                )
                                app.patch_preamble(
                                    source, main, "lmroman12-regular.otf", 1.5, None
                                )
                            try:
                                pdf = app.build_pdf(
                                    source, main, engine, source / "build.log"
                                )
                            except app.ConversionError as exc:
                                details = (source / "build.log").read_text(
                                    errors="replace"
                                )
                                self.fail(f"{exc}\n{details[-6000:]}")
                            log = pdf.with_suffix(".log").read_text(errors="replace")
                            self.assertNotIn("Missing character:", log)
                            logs.append(log)
                        self.assertEqual(
                            set(
                                re.findall(
                                    r"LaTeX Font Warning:\s+Font shape `([^']+)'",
                                    logs[0],
                                )
                            ),
                            set(
                                re.findall(
                                    r"LaTeX Font Warning:\s+Font shape `([^']+)'",
                                    logs[1],
                                )
                            ),
                        )
                        original, converted = (
                            re.findall(r"^FONT-(.*)$", log, re.MULTILINE)
                            for log in logs
                        )
                        self.assertEqual(
                            [font for font in original if not font.startswith("body-")],
                            [
                                font
                                for font in converted
                                if not font.startswith("body-")
                            ],
                        )
                        self.assertEqual(
                            re.findall(r"^TABLE-WIDTH:(.*)$", logs[0], re.MULTILINE),
                            re.findall(r"^TABLE-WIDTH:(.*)$", logs[1], re.MULTILINE),
                        )
                        self.assertEqual(
                            re.findall(r"^TITLE-STRETCH:(.*)$", logs[0], re.MULTILINE),
                            re.findall(r"^TITLE-STRETCH:(.*)$", logs[1], re.MULTILINE),
                        )
                        reading_fonts = [
                            font.split(":", 1)[1]
                            for font in converted
                            if font.startswith(("body-before:", "body-after:"))
                        ]
                        self.assertEqual(len(reading_fonts), 2)
                        self.assertEqual(reading_fonts[0], reading_fonts[1])
                        self.assertNotEqual(original[0], converted[0])
                        xheights = [
                            dict(
                                (label, float(height))
                                for label, height in re.findall(
                                    r"^XHEIGHT-(body-[^:]+):([\d.]+)pt$",
                                    log,
                                    re.MULTILINE,
                                )
                            )
                            for log in logs
                        ]
                        self.assertEqual(set(xheights[0]), set(xheights[1]))
                        for label in ("body-before", "body-after", "body-small"):
                            self.assertAlmostEqual(
                                xheights[0][label], xheights[1][label], delta=0.01
                            )
                        # The chosen reading font has the same height in either family.
                        self.assertAlmostEqual(
                            xheights[1]["body-before"],
                            xheights[1]["body-sans"],
                            delta=0.01,
                        )

    def test_acmart_affiliation_title_state_and_class_spacing(self):
        document = r"""\documentclass[manuscript,screen]{acmart}
\title{Reading copy}
\author{Example Author}
\affiliation{\institution{Example University}\city{Philadelphia}\country{USA}}
\begin{document}
\maketitle
\makeatletter
\if@ACM@maketitle@typeset\typeout{ACM-TITLE-COMPLETE}\fi
\makeatother
Body text.
\end{document}
"""
        for engine in ("lualatex", "xelatex"):
            for spacing in (1.0, 1.5):
                with (
                    self.subTest(engine=engine, spacing=spacing),
                    tempfile.TemporaryDirectory() as work,
                ):
                    source = Path(work).resolve()
                    main = source / "main.tex"
                    main.write_text(document)
                    app.patch_preamble(
                        source, main, "lmroman10-regular.otf", spacing, None
                    )
                    pdf = app.build_pdf(source, main, engine, source / "build.log")
                    log = pdf.with_suffix(".log").read_text(errors="replace")
                    self.assertIn("ACM-TITLE-COMPLETE", log)
                    self.assertEqual(
                        "acmart keeps its class line spacing" in log, spacing != 1
                    )

    def test_nested_document_with_existing_bibliography_and_spacing_override(self):
        for engine in ("lualatex", "xelatex"):
            with self.subTest(engine=engine):
                if not shutil.which(engine) or not shutil.which("latexmk"):
                    self.skipTest(f"{engine} and latexmk are required")
                with tempfile.TemporaryDirectory(prefix="arxiv-readable-test-") as work:
                    source = Path(work).resolve()
                    (source / "paper").mkdir()
                    (source / "sections").mkdir()
                    main = source / "paper/main.tex"
                    main.write_text(r"""\pdfoutput=1
\documentclass{article}
\pdfoutput = 1 % arXiv templates also put the hint after the class
\usepackage{fontspec}
\defaultfontfeatures{
  BoldFont=lmroman10-bold.otf,
  ItalicFont=lmroman10-italic.otf,
  BoldItalicFont=lmroman10-bolditalic.otf
}
\AtBeginDocument{\def\baselinestretch{1}}
\begin{document}
\typeout{READABLE-SPACING:\baselinestretch}
\section{A readable paper}\label{sec:paper}
\input{sections/body}
\bibliographystyle{plain}
\bibliography{unavailable}
\end{document}
""")
                    (source / "sections/body.tex").write_text(r"""
Section~\ref{sec:paper} includes \textbf{bold}, \textit{italic},
a citation~\cite{example}, and mathematics: $\sum_{i=1}^n x_i^2$.
""")
                    # arXiv submissions often include only prebuilt bibliography data.
                    (source / "main.bbl").write_text(r"""\begin{thebibliography}{1}
\bibitem{example} An Author. A reference. 2026.
\end{thebibliography}
""")
                    # Reading a project rc would fail the build immediately.
                    (source / ".latexmkrc").write_text('die "PROJECT_RC_WAS_READ";\n')
                    # Use TeX's bundled font files without relying on an OS font cache.
                    app.patch_preamble(source, main, "lmroman10-regular.otf", 1.7, None)
                    try:
                        pdf = app.build_pdf(source, main, engine, source / "build.log")
                    except app.ConversionError as exc:
                        details = (source / "build.log").read_text(errors="replace")
                        self.fail(f"{exc}\n{details[-6000:]}")
                    self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
                    log = pdf.with_suffix(".log").read_text(errors="replace")
                    self.assertIn("READABLE-SPACING:1.7", log)
                    self.assertNotIn("There were undefined references", log)
                    self.assertNotIn("Citation `example'", log)
                    self.assertNotIn("Missing character:", log)
                    self.assertNotIn("Overfull", log)


if __name__ == "__main__":
    unittest.main()
