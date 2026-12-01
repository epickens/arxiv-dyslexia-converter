# arxiv-dyslexia-converter

Make a personal reading copy of an arXiv paper with your preferred text font and
line spacing. The default is **OpenDyslexic, matched to the original font's
lowercase height, with single spacing (1.0×)**.

The converter downloads the paper's LaTeX source and builds a new PDF. It uses
the paper's document class, macros, math fonts, figures, and column layout.
Some papers need manual edits. Check the layout of each PDF you create.

## Requirements

- [uv](https://docs.astral.sh/uv/) and Python 3.12+. `uv` can select Python.
- TeX Live with `latexmk`, LuaLaTeX or XeLaTeX, `fontspec`, `setspace`, and the
  packages the paper needs. MacTeX is the usual macOS option. LuaLaTeX is the
  default engine; use `--engine xelatex` if only XeLaTeX is installed.
- [OpenDyslexic](https://opendyslexic.org/) installed as a system font, or a
  different installed font passed with `--font`.

The script has no Python package dependencies.

## Usage

```bash
uv run arxiv_readable.py https://arxiv.org/abs/1706.03762
```

This writes `1706.03762-opendyslexic-spacing-1.0.pdf` in the current directory.
Filenames include the font and spacing so you can keep copies with different
settings.
Font names use lowercase letters and hyphens in place of spaces. Use `--output`
to choose an exact path. Running the same settings again replaces that copy.

Use a versioned URL to select a specific revision, or an unversioned URL for
the latest source. The script accepts abstract, PDF, HTML, and source URLs,
bare IDs, and legacy IDs.

### Common options

```bash
uv run arxiv_readable.py https://arxiv.org/pdf/1706.03762 \
  --font arial --output readable.pdf

uv run arxiv_readable.py 1706.03762 --spacing 1.5

uv run arxiv_readable.py 1706.03762v7 --engine xelatex

uv run arxiv_readable.py 1706.03762 \
  --font-dir "$HOME/Library/Fonts" --work-dir build/attention
```

The converter tries LuaLaTeX first. If compilation fails and `xelatex` is
installed, it retries with XeLaTeX. Use `--engine xelatex` to start with XeLaTeX.
A successful build with layout warnings does not trigger a retry.

Use `--font arial` (or `--font Arial`) for Arial, or `--font opendyslexic` for
the default font. You can use any installed font family. Put quotes around
names that contain spaces.

### Convert a folder

Pass a folder of previously downloaded arXiv PDFs:

```bash
uv run arxiv_readable.py ~/Downloads/papers

uv run arxiv_readable.py ~/Downloads/papers \
  --font arial --spacing 1.5 --output-dir output/pdf --work-dir build/papers
```

The converter reads IDs from filenames such as `2404.04722.pdf` or
`1706.03762v7.pdf` and downloads their source. A version suffix selects that
revision; filenames without one use the latest source. It also accepts uppercase
`.PDF` extensions and older filenames such as `hep-th9901001.pdf`.
Browser duplicates such as `2404.04722 (1).pdf` count as the same paper.
Each ID/version is converted once.

Converted copies go in the input folder's `readable/` subfolder by default;
use `--output-dir` to choose another folder. The original PDFs stay untouched.
The converter scans only the top-level folder. It reports and skips filenames
it cannot recognize, including names of converted copies. It reads the filename,
not the PDF contents, to find the ID. Papers run one at a time, with a short
pause after quick attempts to avoid a burst of source requests.

A failed paper does not stop the others. The final summary lists converted,
failed, and skipped counts, plus the failed IDs. The command returns status 1 if
any conversion fails or it finds no recognizable PDFs. It returns 0 when all
recognized papers convert. PDF paths go to stdout; progress, warnings, and the
summary go to stderr.

Use `--work-dir` to keep each paper's source and logs in a separate subfolder of
a new directory. Font, spacing, and engine options apply to the whole batch.
`--output` and `--source` work only for individual papers. Folder conversion uses
`--output-dir` and downloads each paper's source.

### Reuse downloaded source

To try different settings without downloading again, pass a saved source archive
or a folder containing the extracted source:

```bash
uv run arxiv_readable.py 1706.03762 \
  --source build/attention/source.download --font arial

uv run arxiv_readable.py 1706.03762 \
  --source build/attention/source --font arial --spacing 1.5
```

These produce `1706.03762-arial-spacing-1.0.pdf` and
`1706.03762-arial-spacing-1.5.pdf`. `--source` also accepts tar/gzip bundles and
individual TeX files. Each run copies the source into a new working directory
and replaces any reading settings from an earlier conversion. Your saved source
stays untouched. With `--source`, the URL or ID sets the output name; the script
does not download or look up a version. Use `--main` if the source contains
multiple documents.

### Fonts and spacing

`--font-dir` uses `OpenDyslexic-Regular.otf`, `OpenDyslexic-Bold.otf`,
`OpenDyslexic-Italic.otf`, and `OpenDyslexic-BoldItalic.otf` from that folder.
Without `--font-dir`, `fontspec` finds the installed font family. Regular and
sans-serif text use the selected font. Monospace text, mathematical symbols, and
text embedded in figures keep their original fonts.

The selected font uses `Scale=MatchLowercase` to match the original body font's
x-height: the height of a lowercase `x`. This keeps OpenDyslexic from looking
much taller at the same point size. Letter proportions stay natural, so character
widths and line breaks can still differ. Line spacing is a separate setting.
It defaults to 1.0×; use `--spacing 1.5` for more space between lines.

Title blocks keep their original fonts and line spacing to avoid overflowing
conference headers with fixed heights. Common displayed equation environments
also keep the original text fonts, including explanatory `\text{...}` inside math.
The reading font resumes afterward. This covers `equation`, `align`, `alignat`,
`flalign`, `gather`, `multline`, their starred forms, and `displaymath`.

**Tables keep the paper's original text fonts by default**, including captions
inside table floats. This applies to `table`, `table*`, `tabular`, `tabular*`,
`tabularx`, and `longtable`. It needs no extra package or option. The reading font
resumes after each table. Custom table environments and font commands in the paper
may need manual adjustment. Table font sizes follow the paper's rules; spacing
also follows the selected line spacing. Tables and page breaks can move.

`--spacing` is a literal multiplier passed to `\setstretch`, rather than
`setspace`'s `\onehalfspacing` preset. Captions, footnotes, and document classes
may apply their own spacing rules.

Run `uv run arxiv_readable.py --help` for all options.

## How it works

1. Download the source from `https://arxiv.org/src/<id>`, or reuse `--source`.
2. Extract its tar/gzip bundle, or single TeX file, into a separate directory.
   Local source directories are copied there instead.
3. Find the main file and insert font and spacing settings immediately before
   `\begin{document}`. Save the original text-font settings and restore them
   locally in title blocks, common table environments, and displayed equations.
   Match the reading font's lowercase height to the original default font,
   even when loading `fontspec` replaces a legacy font.
   Disable standalone `\pdfoutput=1` arXiv hints, since the selected engine
   already produces PDF. Apply the line spacing after the class's startup hooks.
4. Run `latexmk` with LuaLaTeX by default, then retry with XeLaTeX if needed and
   available. `latexmk` runs the passes needed to resolve citations and
   cross-references. Keep the main filename so the build can use a supplied `.bbl`.
5. Copy the generated PDF to the output path. An existing output is replaced
   only after the build succeeds.

The working directory keeps the source archive, edited source, and `build.log`,
even if the build fails. A XeLaTeX retry writes a separate `build-xelatex.log`.
The script prints the working directory's path. Use `--work-dir` to choose a
**new** directory instead of a temporary one.

Archives and single-file inputs are saved as `source.download`. If you pass a
source directory, the original stays at the path you gave to `--source`.
Keep `--work-dir` outside that source directory.

If the source contains several complete documents, the converter lists them.
Select one with `--main paper.tex`, relative to the submission root. Compilation
runs from that root, even when the main file is in a subfolder.

## Fixing build errors

When a build fails, the terminal shows the first TeX error and the source and
log paths:

```text
Error: LaTeX build failed: Package natbib Error: Bibliography not compatible with author-year citations.
  At: /path/to/work/source/main.aux:198
  Context: l.198 ...\NAT@force@numbers
  Main source: /path/to/work/source/main.tex
  Source folder: /path/to/work/source
  Build log: /path/to/work/build.log
```

`At` gives the file and line reported by TeX, when available. This may point to
a generated file such as `.aux`; `Main source` locates the editable document.
The message also includes nearby line context when available. `Build log`
contains the full compiler output.

If both engines fail, the terminal shows each error and its log path. The
conversion returns a failure status and keeps any existing output PDF.

After editing the working source, rerun with `--source /path/to/work/source`
and the same paper ID. This also works for individual papers from a folder run.
If you edit the generated font/spacing block, rebuild that source directly with
`latexmk` from the source folder. `--source` replaces that block, including edits
to the injected hooks and spacing settings. It keeps edits elsewhere in the
source.

## Limits and troubleshooting

- **Review the PDF's layout.** Wide equations, custom tables, and extra spacing
  can cause text to overflow or change page breaks. The converter reports
  overfull boxes, missing characters, and unresolved references from the final
  TeX log. It does not reflow tables, remove columns, or resize figures.
  A successful build does not guarantee that every page looks right.
- **Not every submission has usable LaTeX source.** PDF-only submissions, plain
  TeX, and unavailable sources produce an error. arXiv requires TeX source when
  available, but also accepts other submission formats.
- **Some templates need manual edits.** A paper designed for pdfLaTeX may use
  commands or packages that fail under other engines. The converter handles
  standalone `\pdfoutput=1` hints but leaves other pdfTeX-specific code intact.
  XeLaTeX can resolve some engine incompatibilities; inspect both logs if it
  also fails. Missing fonts, publisher styles, old bibliography formats,
  EPS figures, and external conversion tools can also prevent a build.
- **ACM `acmart`: misleading affiliation errors.** `No country present for an
  affiliation` can occur even when the source has correct `\country{...}` fields.
  The converter's title-font wrapper can undo settings the template needs for
  PDF metadata. This happened with `2603.03242v1` and `2606.11961v1`; both already
  include countries. These cases need manual changes to the generated
  `cmd/maketitle/before` and `cmd/maketitle/after` hooks. Removing the wrapper can
  change the title's appearance and expose the spacing error below.
- **ACM `acmart`: forbidden line-spacing changes.** `An attempt to redefine
  \baselinestretch detected. Please do not do this for ACM submissions!` is a
  fatal error. It occurred with the default `--spacing 1.0` after removing the
  title wrapper in both papers above. The converter stops and does not save an
  output PDF. For a personal reading copy, you may need to remove the generated
  spacing overrides or adjust the template's spacing check. The converter does
  not bypass these checks.
- **The paper can override your font and spacing.** The converter adds settings
  at the end of the preamble. Font or spacing commands later in the document
  still apply.
- **Downloaded TeX is not fully sandboxed.** Builds disable shell escape and
  ignore `.latexmkrc` files. Extraction rejects links and paths outside the
  working directory. Downloads and extracted files have size limits.

## Example builds

*Attention Is All You Need* rebuilt with embedded OpenDyslexic fonts and resolved
citations. Keeping the original table fonts removed the large table overflows
seen when those tables also used OpenDyslexic. Small overfull boxes remained.

Two more test builds used height-matched OpenDyslexic and 1.5× spacing:

| Paper | Layout | Original → reading-copy pages | Result |
| --- | --- | --- | --- |
| [PoLLMgraph (2404.04722)](https://arxiv.org/abs/2404.04722) | Two columns | 15 → 24 | Columns retained; no overfull boxes or missing glyphs. |
| [Implicit Bayesian Inference (2111.02080)](https://arxiv.org/abs/2111.02080) | Math-heavy | 30 → 48 | No missing glyphs; the five overfull equations match the original widths exactly. |

The converter scaled the reading font to about 77% and 84%, respectively, to
match each paper's original lowercase height. Without height matching, the
copies were 30 and 53 pages at the same 1.5× spacing.

These tests showed the need to handle pdfLaTeX output hints and keep the original
title and display-equation text fonts. The PDFs were rendered and reviewed;
no extracted text fell outside the page bounds. The math-heavy paper has a
duplicate equation label in both its original and converted builds.

## Checks

```bash
uv run --no-project --python 3.12 python -m unittest discover -s tests -v
```

Tests cover URL parsing, source extraction, archive path and link checks, size
limits, main-file selection, font and spacing edits, and failures. They also
check source reuse, replacement of previous reading settings, output names and
paths, folder conversion, duplicate IDs, unchanged inputs, and engine retries.

To run the local TeX integration tests as well, without network downloads:

```bash
ARXIV_READABLE_TEX_TESTS=1 uv run --no-project --python 3.12 \
  python -m unittest discover -s tests -v
```

The integration tests compare table fonts and widths, title fonts and spacing,
and display-equation text fonts with an unmodified document. They run under both
engines with legacy and Unicode fonts. They also check that the reading font
resumes afterward, matches the original x-height at normal and smaller sizes,
handles a sans-serif default body font, and supports pdfLaTeX output hints.

Reference behavior: [arXiv source bundles](https://info.arxiv.org/help/unpack.html),
[arXiv PDF submissions](https://info.arxiv.org/help/submit_pdf.html),
[fontspec](https://ctan.org/pkg/fontspec),
[setspace](https://ctan.org/pkg/setspace), and
[latexmk](https://ctan.org/pkg/latexmk).
