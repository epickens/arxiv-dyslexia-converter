#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Download an arXiv LaTeX submission and rebuild it with reading preferences."""

from __future__ import annotations

import argparse
import gzip
import io
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

MAX_DOWNLOAD = 100 * 1024 * 1024
MAX_EXTRACTED = 500 * 1024 * 1024
MAX_MEMBERS = 10_000
BUILD_TIMEOUT = 300
ID_PATTERN = r"(?:\d{4}\.\d{4,5}|[a-z][a-z.-]*/\d{7})(?:v[1-9]\d*)?"
DOCUMENT_CLASS = re.compile(r"\\documentclass\s*(?:\[[^\]]*\]\s*)?\{")
BEGIN_DOCUMENT = re.compile(r"\\begin\s*\{document\}")
PREFERENCES_MARKER = "\n% Reading preferences added by arxiv-readable.\n"
PREFERENCES_END = "% End reading preferences added by arxiv-readable.\n"


class ConversionError(Exception):
    """A conversion failure that can be reported without a traceback."""


def arxiv_id(value: str) -> str:
    """Accept modern/legacy IDs and arXiv abstract, PDF, HTML, or source URLs."""
    value = value.strip()
    if value.startswith("arXiv:"):
        value = value[6:]
    if "://" in value:
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or url.netloc.lower() not in {
            "arxiv.org",
            "www.arxiv.org",
            "export.arxiv.org",
        }:
            raise argparse.ArgumentTypeError("Use an arxiv.org URL or an arXiv ID.")
        match = re.fullmatch(r"/(?:abs|pdf|html|src|e-print)/(.+?)/?", url.path)
        if not match:
            raise argparse.ArgumentTypeError("Unrecognized arXiv article URL.")
        value = unquote(match[1])
    value = value.removesuffix(".pdf")
    if not re.fullmatch(ID_PATTERN, value):
        raise argparse.ArgumentTypeError(
            "Invalid arXiv ID; try 1706.03762 or hep-th/9901001."
        )
    return value


def paper_or_folder(value: str) -> str | Path:
    try:
        return arxiv_id(value)
    except argparse.ArgumentTypeError as exc:
        directory = Path(value).expanduser()
        if directory.is_dir():
            return directory.resolve()
        raise argparse.ArgumentTypeError(
            f"{exc} You can also provide an existing folder of arXiv PDFs."
        ) from exc


def arxiv_pdf_id(path: Path) -> str:
    # Browsers append (1), (2), etc. when the same PDF is downloaded again.
    name = re.sub(r" \(\d+\)$", "", path.stem)
    # Older IDs lose their category separator in downloaded PDF filenames.
    legacy = re.fullmatch(r"([a-z][a-z.-]*)(\d{7}(?:v[1-9]\d*)?)", name)
    if legacy:
        name = f"{legacy[1]}/{legacy[2]}"
    return arxiv_id(name)


def output_filename(identifier: str, font: str, spacing: float) -> str:
    font_slug = re.sub(r"[^\w]+", "-", font.lower()).strip("-")
    return f"{identifier.replace('/', '-')}-{font_slug}-spacing-{spacing}.pdf"


def positive_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("Must be a finite number greater than zero.")
    return number


def font_name(value: str) -> str:
    if value.lower().replace("-", "").replace(" ", "") == "opendyslexic":
        return "OpenDyslexic"
    if value.lower() == "arial":
        return "Arial"
    if not re.fullmatch(r"[\w][\w .+\-]*", value):
        raise argparse.ArgumentTypeError("Use a font family name, such as 'Arial'.")
    return value


def without_comments(text: str) -> str:
    """Mask TeX comments without changing offsets; respect escaped percent signs."""
    return re.sub(
        r"\\[^\n]|%[^\n]*",
        lambda match: " " * len(match[0]) if match[0].startswith("%") else match[0],
        text,
    )


def read_tex(path: Path) -> tuple[str, str]:
    data = path.read_bytes()
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


def download_source(identifier: str, destination: Path) -> None:
    request = Request(
        f"https://arxiv.org/src/{identifier}",
        headers={"User-Agent": "arxiv-readable/0.1 (personal LaTeX reader)"},
    )
    try:
        with urlopen(request, timeout=60) as response, destination.open("wb") as output:
            length = response.headers.get("Content-Length")
            try:
                expected = int(length) if length is not None else None
            except ValueError as exc:
                raise ConversionError(
                    "Invalid Content-Length in the arXiv response."
                ) from exc
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_DOWNLOAD:
                    raise ConversionError("Source download exceeds the 100 MiB limit.")
                output.write(chunk)
            if expected is not None and total != expected:
                raise ConversionError(
                    f"Incomplete arXiv source download ({total} of {expected} bytes)."
                )
    except HTTPError as exc:
        raise ConversionError(
            f"arXiv returned HTTP {exc.code}; check the ID and source availability."
        ) from exc
    except (HTTPException, URLError, TimeoutError) as exc:
        raise ConversionError(f"Could not download the arXiv source: {exc}") from exc


def unpack_source(archive: Path, destination: Path) -> None:
    """Handle tar(.gz), single gzipped TeX, and uncompressed TeX responses."""
    destination.mkdir()
    try:
        package = tarfile.open(archive, "r:*")
    except EOFError as exc:
        raise ConversionError(
            "The source archive ended before it was complete."
        ) from exc
    except tarfile.ReadError:
        package = None
    if package is not None:
        with package:
            total = 0
            for count, member in enumerate(package, start=1):
                target = (destination / member.name).resolve()
                if not target.is_relative_to(destination.resolve()):
                    raise ConversionError(f"Unsafe source archive path: {member.name}")
                if not (member.isfile() or member.isdir()):
                    raise ConversionError(f"Unsupported archive entry: {member.name}")
                total += member.size
                if total > MAX_EXTRACTED or count > MAX_MEMBERS:
                    raise ConversionError("Source archive exceeds extraction limits.")
                package.extract(member, destination, filter="data")
        return

    data = archive.read_bytes()
    if data.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
                data = compressed.read(MAX_EXTRACTED + 1)
        except (OSError, EOFError) as exc:
            raise ConversionError(
                "arXiv returned an invalid gzip source file."
            ) from exc
    if len(data) > MAX_EXTRACTED:
        raise ConversionError("Source file exceeds extraction limits.")
    text = data.decode("latin-1")
    if not DOCUMENT_CLASS.search(without_comments(text)):
        raise ConversionError(
            "No LaTeX source found. This submission may be PDF-only, plain TeX, "
            "or an arXiv error response."
        )
    (destination / "main.tex").write_bytes(data)


def find_main(source: Path, requested: str | None) -> Path:
    if requested:
        candidate = (source / requested).resolve()
        if not candidate.is_relative_to(source.resolve()) or not candidate.is_file():
            raise ConversionError(
                "--main must name a file inside the source directory."
            )
        candidates = [candidate]
    else:
        candidates = sorted(source.rglob("*.tex"))
    mains = []
    for path in candidates:
        text, _ = read_tex(path)
        text = without_comments(text)
        if DOCUMENT_CLASS.search(text) and BEGIN_DOCUMENT.search(text):
            mains.append(path)
    if len(mains) == 1:
        return mains[0]
    if not mains:
        raise ConversionError(
            "No complete LaTeX document found; check --main or source availability."
        )
    names = ", ".join(str(path.relative_to(source)) for path in mains)
    raise ConversionError(
        f"Several LaTeX documents found: {names}. Select one with --main."
    )


def patch_preamble(
    source: Path, main: Path, font: str, spacing: float, font_dir: Path | None
) -> None:
    text, encoding = read_tex(main)
    begin = BEGIN_DOCUMENT.search(without_comments(text))
    if begin is None:
        raise ConversionError("Main file has no \\begin{document}.")
    # arXiv templates often request pdfLaTeX this way. Both supported engines
    # already produce PDF; leave other pdfTeX-specific code for manual review.
    # Replace our previous settings when rebuilding an already converted source.
    preamble = text[: begin.start()]
    start_marker = re.search(
        r"\r?\n" + re.escape(PREFERENCES_MARKER.strip()) + r"\r?\n", preamble
    )
    following = ""
    if start_marker:
        old_settings = preamble[start_marker.end() :]
        preamble = preamble[: start_marker.start()]
        end = re.search(
            r"(?m)^" + re.escape(PREFERENCES_END.rstrip()) + r"\r?\n", old_settings
        )
        if end is None:
            # Older copies ended the generated block with this hook.
            end = re.search(
                r"(?m)^\\AddToHook\{begindocument/end\}\{\\setstretch\{[^{}\n]+\}"
                r"\\normalfont\}\r?\n",
                old_settings,
            )
            if end is None:
                raise ConversionError(
                    "Cannot locate the end of the old reading settings. "
                    "Add the end marker after the generated block or reuse the archive."
                )
        following = old_settings[end.end() :]
    output_hints = list(
        re.finditer(
            r"(?m)^[ \t]*\\pdfoutput[ \t]*=?[ \t]*1[ \t]*\r?$",
            without_comments(preamble),
        )
    )
    for hint in reversed(output_hints):
        preamble = (
            preamble[: hint.start()]
            + "% arxiv-readable: PDF output is handled by the build. "
            + preamble[hint.start() :]
        )
    options = "Ligatures=TeX,Scale=MatchLowercase"
    name = font
    if font_dir is not None:
        if font != "OpenDyslexic":
            raise ConversionError(
                "--font-dir supports the OpenDyslexic .otf family only."
            )
        names = [
            f"OpenDyslexic-{style}.otf"
            for style in ("Regular", "Bold", "Italic", "BoldItalic")
        ]
        for filename in names:
            if not (font_dir / filename).is_file():
                raise ConversionError(f"Missing font file: {font_dir / filename}")
        # The build runs from the submission root, even for a nested main file.
        fonts = source / "arxiv-readable-fonts"
        fonts.mkdir(exist_ok=True)
        for filename in names:
            shutil.copyfile(font_dir / filename, fonts / filename)
        name = "OpenDyslexic-Regular.otf"
        options += (
            ",Path=arxiv-readable-fonts/,BoldFont=OpenDyslexic-Bold.otf,"
            "ItalicFont=OpenDyslexic-Italic.otf,"
            "BoldItalicFont=OpenDyslexic-BoldItalic.otf"
        )
    # Save before loading fontspec: legacy papers may use a different encoding.
    defaults = (
        "encodingdefault",
        "familydefault",
        "rmdefault",
        "sfdefault",
        "ttdefault",
    )
    original_fonts = "".join(
        f"\\edef\\arxivreadable{default}{{\\{default}}}\n" for default in defaults
    )
    original_fonts += (
        "\\edef\\arxivreadablestretch{\\baselinestretch}\n"
        "\\newcommand{\\arxivreadableoriginalfont}{%\n"
        "\\ifdefined\\arxivreadableoriginalfontsactive\\else\n"
        "\\let\\arxivreadableoriginalfontsactive\\empty%\n"
    )
    original_fonts += "".join(
        f"\\let\\{default}\\arxivreadable{default}%\n" for default in defaults
    )
    # Keep explicit \textsf/\textrm selections in the original encoding, too.
    original_fonts += "".join(
        f"\\renewcommand{{\\{family}family}}{{\\fontencoding{{\\encodingdefault}}"
        f"\\fontfamily{{\\{family}default}}\\selectfont}}%\n"
        for family in ("rm", "sf", "tt")
    )
    original_fonts += (
        "\\fontencoding{\\encodingdefault}\\fontfamily{\\familydefault}\\selectfont\n"
        "\\fi}\n"
    )
    original_fonts += "".join(
        f"\\AddToHook{{env/{environment}/begin}}{{\\arxivreadableoriginalfont}}\n"
        for environment in (
            "table",
            "table*",
            "tabular",
            "tabular*",
            "tabularx",
            "longtable",
            "equation",
            "equation*",
            "align",
            "align*",
            "alignat",
            "alignat*",
            "flalign",
            "flalign*",
            "gather",
            "gather*",
            "multline",
            "multline*",
            "displaymath",
        )
    )
    acm_spacing_notice = (
        "\\typeout{arxiv-readable: acmart keeps its class line spacing}%\n"
        if spacing != 1
        else ""
    )
    override = (
        PREFERENCES_MARKER + original_fonts + "\\makeatletter\n"
        "\\begingroup\\ttfamily\\xdef\\arxivreadablettencoding{\\f@encoding}\\endgroup\n"
        "\\@ifpackageloaded{fontspec}{}{\\RequirePackage[no-math]{fontspec}}\n"
        # acmart typesets the title inside its own group. An extra group around
        # maketitle loses class state, and acmart checks the exact stretch macro.
        "\\@ifclassloaded{acmart}{%\n"
        "\\AddToHook{cmd/@mktitle/before}{\\arxivreadableoriginalfont}%\n"
        f"{acm_spacing_notice}"
        "}{%\n\\RequirePackage{setspace}\n"
        "\\AddToHook{cmd/maketitle/before}{\\begingroup\\arxivreadableoriginalfont"
        "\\setstretch{\\arxivreadablestretch}}\n"
        "\\AddToHook{cmd/maketitle/after}{\\endgroup}\n"
        f"\\AddToHook{{begindocument/end}}{{\\setstretch{{{spacing:g}}}}}%\n"
        "}\n\\makeatother\n"
        # Loading fontspec may replace a legacy font. Restore the original
        # default as the height reference, then let setmainfont replace it.
        "\\let\\encodingdefault\\arxivreadableencodingdefault\n"
        "\\let\\rmdefault\\arxivreadablefamilydefault\n"
        "\\renewcommand{\\familydefault}{\\rmdefault}\n"
        f"\\setmainfont[{options}]{{{name}}}\n"
        f"\\setsansfont[{options}]{{{name}}}\n"
        "\\let\\ttdefault\\arxivreadablettdefault\n"
        "\\AddToHook{ttfamily}{\\fontencoding{\\arxivreadablettencoding}}\n"
        "\\AddToHook{begindocument/end}{\\normalfont}\n" + PREFERENCES_END
    )
    try:
        main.write_bytes(
            (preamble + override + following + text[begin.start() :]).encode(encoding)
        )
    except UnicodeEncodeError as exc:
        raise ConversionError(
            "The requested font name cannot be encoded in this legacy TeX file."
        ) from exc


def latex_failure(source: Path, main: Path, log: Path) -> str:
    """Extract a short error and navigable paths from the build transcript."""
    lines = log.read_text(errors="replace").splitlines()
    details = []
    summary = "LaTeX build failed; see the full log for details."
    for index, line in enumerate(lines):
        if line.startswith(("bwrap:", "sandbox-exec:")):
            summary = f"Could not start the TeX sandbox: {line}"
            break
        located = re.match(r"^(.+?):(\d+):\s*(.+)$", line)
        message = located[3] if located else line[2:] if line.startswith("! ") else None
        if message is None or message.startswith("==>"):
            continue
        if located:
            path = (source / located[1].strip('"')).resolve()
            details.append(f"  At: {path}:{located[2]}")
        previous = line
        for continuation in lines[index + 1 : index + 7]:
            clean = re.sub(r"^\([\w.-]+\)\s*", "", continuation).strip()
            if not clean:
                if message.rstrip().endswith(":"):
                    continue
                break
            if re.match(r"(?:l\.\d+|<|See |Type |For |Press )", clean):
                break
            # TeX wraps output at 79 columns, sometimes in the middle of a word.
            separator = (
                ""
                if len(previous) >= 79
                and not previous[-1].isspace()
                and not continuation[0].isspace()
                and not continuation.startswith("(")
                else " "
            )
            message += separator + clean
            previous = continuation
        summary = "LaTeX build failed: " + textwrap.shorten(message, width=240)
        for context in lines[index + 1 : index + 25]:
            if re.match(r"^l\.\d+\s", context):
                details.append(f"  Context: {textwrap.shorten(context, width=160)}")
                break
        break
    return "\n".join(
        [
            summary,
            *details,
            f"  Main source: {main.resolve()}",
            f"  Source folder: {source.resolve()}",
            f"  Build log: {log.resolve()}",
        ]
    )


MACOS_TEX_PROFILE = """
(version 1)
(deny default)
(import "system.sb")
(allow process-exec process-fork)
(allow signal (target same-sandbox))
(deny syscall-unix (syscall-number SYS_setsid SYS_setpgid))
(allow file-read-metadata)
(allow file-read* file-map-executable
  (subpath "/bin") (subpath "/usr/bin") (subpath "/usr/local/texlive")
  (subpath "/Library/TeX") (subpath "/Library/Fonts")
  (subpath "/Library/Perl") (subpath "/System")
  (subpath "/opt/homebrew/Cellar") (subpath "/opt/homebrew/opt")
  (subpath (param "FONTS")))
(allow mach-lookup (global-name "com.apple.fonts"))
(allow file-read* file-write* (subpath (param "SOURCE")))
"""


def sandbox_executable() -> str:
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        return "/usr/bin/sandbox-exec"
    if sys.platform == "linux" and (binary := shutil.which("bwrap")):
        return binary
    raise ConversionError(
        "Isolated builds require macOS sandbox-exec or Linux bubblewrap (bwrap)."
    )


def sandbox_command(source: Path, state: Path, command: list[str]) -> list[str]:
    executable = sandbox_executable()
    if sys.platform == "darwin":
        return [
            executable,
            "-D",
            f"SOURCE={source}",
            "-D",
            f"FONTS={Path.home() / 'Library/Fonts'}",
            "-p",
            MACOS_TEX_PROFILE,
            *command,
        ]
    wrapper = [
        executable,
        "--unshare-all",
        "--die-with-parent",
        "--cap-drop",
        "ALL",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ]
    # Mount runtime data individually so the host home and unrelated /etc files
    # are absent. Keep the source path stable for latexmk and error locations.
    for path in (
        "/usr",
        "/bin",
        "/sbin",
        "/lib",
        "/lib64",
        "/etc/alternatives",
        "/etc/fonts",
        "/etc/texmf",
        "/etc/ld.so.cache",
        "/etc/localtime",
        "/etc/papersize",
        "/var/lib/texmf",
        "/var/cache/fontconfig",
    ):
        wrapper.extend(["--ro-bind-try", path, path])
    wrapper.extend(["--bind", str(source), str(source)])
    for relative in (".fonts", ".local/share/fonts"):
        wrapper.extend(
            ["--ro-bind-try", str(Path.home() / relative), str(state / relative)]
        )
    return [*wrapper, "--chdir", str(source), "--", *command]


def run_latexmk(source: Path, command: list[str], log: Path) -> int:
    with (
        tempfile.TemporaryDirectory(dir=source, prefix="arxiv-tex-") as scratch,
        log.open("wb") as output,
    ):
        state = Path(scratch).resolve()
        tex_bin = Path(shutil.which("latexmk") or "/usr/bin/latexmk").absolute().parent
        env = {
            "PATH": os.pathsep.join((str(tex_bin), "/usr/bin", "/bin")),
            "HOME": str(state),
            "TMPDIR": str(state),
            "LANG": "en_US.UTF-8",
            # LuaTeX's restricted file API needs a relative writable cache.
            "TEXMFCACHE": f"{state.name}:$TEXMFSYSVAR",
            "TEXMFOUTPUT": str(state),
            "openout_any": "p",
        }
        if sys.platform == "darwin":
            env["OSFONTDIR"] = (
                f"{Path.home() / 'Library/Fonts'}:/Library/Fonts:/System/Library/Fonts"
            )
        with subprocess.Popen(
            sandbox_command(source, state, command),
            cwd=source,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process:
            try:
                return process.wait(timeout=BUILD_TIMEOUT)
            except subprocess.TimeoutExpired as exc:
                raise ConversionError(
                    f"LaTeX exceeded the {BUILD_TIMEOUT}s build deadline. Log: {log}"
                ) from exc
            finally:
                # Also clean up helpers left behind after an exit or interruption.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def build_pdf(source: Path, main: Path, engine: str, log: Path) -> Path:
    command = [
        "latexmk",
        "-norc",
        "-cd-",
        f"-{engine}",
        "-bibtex-cond",
        "-interaction=nonstopmode",
        "-halt-on-error",
        "-file-line-error",
        "-no-shell-escape",
        "./" + str(main.relative_to(source)),
    ]
    status = run_latexmk(source, command, log)
    pdf = source / f"{main.stem}.pdf"
    if status or pdf.is_symlink() or not pdf.is_file():
        raise ConversionError(latex_failure(source, main, log))
    final_log = pdf.with_suffix(".log")
    if final_log.is_symlink() or not final_log.is_file():
        raise ConversionError(f"Missing regular TeX log file: {final_log}")
    messages = final_log.read_text(errors="replace")
    issues = []
    if re.search(r"Overfull \\[hv]box", messages):
        issues.append("content overflows (check wide tables and equations)")
    for warning in dict.fromkeys(
        re.findall(
            r"Float too large for page by [\d.]+pt(?:\s+on input line \d+)?", messages
        )
    ):
        issues.append(" ".join(warning.split()))
    if "arxiv-readable: acmart keeps its class line spacing" in messages:
        issues.append("acmart kept its class line spacing")
    if "Missing character:" in messages:
        issues.append("missing font glyphs")
    if (
        "There were undefined references" in messages
        or "There were undefined citations" in messages
    ):
        issues.append("unresolved references or citations")
    if issues:
        print(
            f"PDF built with layout/content warnings: {'; '.join(issues)}. "
            f"Details: {final_log}",
            file=sys.stderr,
        )
    return pdf


def publish_pdf(pdf: Path, output: Path) -> None:
    """Replace the destination only after the complete copy has closed."""
    output.parent.mkdir(parents=True, exist_ok=True)
    if pdf == output:
        return
    with tempfile.TemporaryDirectory(
        dir=output.parent, prefix=".arxiv-readable-"
    ) as temp:
        staging = Path(temp) / "output.pdf"
        shutil.copyfile(pdf, staging)
        if output.exists():
            staging.chmod(stat.S_IMODE(output.stat().st_mode) & 0o777)
        os.replace(staging, output)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "url",
        type=paper_or_folder,
        metavar="INPUT",
        help="arXiv URL, ID (with optional version), or folder of downloaded PDFs",
    )
    cli.add_argument(
        "--source",
        type=Path,
        help="reuse a local source archive, TeX file, or directory without downloading",
    )
    cli.add_argument(
        "--font",
        type=font_name,
        default="OpenDyslexic",
        help="OpenDyslexic, Arial, or another installed font family (default: OpenDyslexic)",
    )
    cli.add_argument(
        "--spacing",
        type=positive_number,
        default=1.0,
        help="baseline multiplier (default: 1.0, single spaced)",
    )
    destination = cli.add_mutually_exclusive_group()
    destination.add_argument(
        "-o",
        "--output",
        type=Path,
        help="PDF destination (default: <id>-<font>-spacing-<multiplier>.pdf)",
    )
    destination.add_argument(
        "--output-dir",
        type=Path,
        help="PDF folder (default: current directory, or INPUT/readable for folder input)",
    )
    cli.add_argument(
        "--engine",
        choices=("lualatex", "xelatex"),
        default="lualatex",
        help="initial engine (default: lualatex, with xelatex fallback on build failure)",
    )
    cli.add_argument(
        "--main", help="main .tex path relative to the submission root, if ambiguous"
    )
    cli.add_argument(
        "--font-dir",
        type=Path,
        help="folder containing the four OpenDyslexic .otf files",
    )
    cli.add_argument(
        "--work-dir",
        type=Path,
        help="new source/log directory, with per-paper subfolders for folder input",
    )
    return cli


def convert(args: argparse.Namespace) -> int:
    work = None
    try:
        local_source = args.source.resolve() if args.source is not None else None
        if local_source is not None and not (
            local_source.is_file() or local_source.is_dir()
        ):
            raise ConversionError(f"Local source does not exist: {local_source}")
        if args.work_dir is not None:
            requested_work = args.work_dir.resolve()
            if (
                local_source is not None
                and local_source.is_dir()
                and requested_work.is_relative_to(local_source)
            ):
                raise ConversionError(
                    "The working directory must be outside the reused source directory."
                )
            requested_work.mkdir(parents=True, exist_ok=False)
            work = requested_work
        else:
            work = Path(
                tempfile.mkdtemp(prefix=f"arxiv-readable-{args.url.replace('/', '-')}-")
            ).resolve()
        print(f"Working directory: {work}", file=sys.stderr, flush=True)
        archive = work / "source.download"
        source = work / "source"
        if local_source is not None and local_source.is_dir():
            if work.is_relative_to(local_source):
                raise ConversionError(
                    "The working directory must be outside the reused source directory."
                )
            print(f"Copying local source directory: {local_source}", file=sys.stderr)
            shutil.copytree(local_source, source, symlinks=True)
            if any(path.is_symlink() for path in source.rglob("*")):
                raise ConversionError(
                    "Local source directories must contain regular files and directories, without links."
                )
        else:
            if local_source is not None:
                print(f"Reusing local source: {local_source}", file=sys.stderr)
                shutil.copyfile(local_source, archive)
            else:
                print(
                    f"Downloading LaTeX source for {args.url}...",
                    file=sys.stderr,
                    flush=True,
                )
                download_source(args.url, archive)
            unpack_source(archive, source)
        root = find_main(source, args.main)
        print(f"Main file: {root.relative_to(source)}", file=sys.stderr, flush=True)
        patch_preamble(source, root, args.font, args.spacing, args.font_dir)
        print(f"Building with {args.engine}...", file=sys.stderr, flush=True)
        try:
            pdf = build_pdf(source, root, args.engine, work / "build.log")
        except ConversionError as exc:
            if args.engine != "lualatex":
                raise
            if not shutil.which("xelatex"):
                raise ConversionError(
                    f"{exc}\n  XeLaTeX fallback unavailable: xelatex is not installed."
                ) from exc
            print(f"{exc}\nRetrying with xelatex...", file=sys.stderr, flush=True)
            pdf = build_pdf(source, root, "xelatex", work / "build-xelatex.log")
        output = (
            args.output
            or (args.output_dir or Path.cwd())
            / output_filename(args.url, args.font, args.spacing)
        ).resolve()
        publish_pdf(pdf, output)
        print(output)
        return 0
    except (ConversionError, OSError, tarfile.TarError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if work is not None:
            print(f"Source and logs retained at: {work}", file=sys.stderr)
        return 1


def convert_folder(args: argparse.Namespace) -> int:
    folder = args.url
    papers = []
    seen = set()
    skipped = 0
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        try:
            identifier = arxiv_pdf_id(path)
        except argparse.ArgumentTypeError:
            print(
                f"Skipping {path.name}: filename is not an arXiv ID.", file=sys.stderr
            )
            skipped += 1
            continue
        if identifier in seen:
            print(f"Skipping {path.name}: duplicate ID {identifier}.", file=sys.stderr)
            skipped += 1
            continue
        seen.add(identifier)
        papers.append((path, identifier))
    if not papers:
        raise ConversionError(f"No PDFs with arXiv ID filenames found in {folder}.")

    output_dir = (args.output_dir or folder / "readable").resolve()
    work_dir = args.work_dir.resolve() if args.work_dir is not None else None
    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=False)
    failed = []
    for number, (path, identifier) in enumerate(papers, start=1):
        print(f"[{number}/{len(papers)}] {path.name} -> {identifier}", file=sys.stderr)
        paper_args = argparse.Namespace(
            **{
                **vars(args),
                "url": identifier,
                "output_dir": output_dir,
                "work_dir": work_dir / identifier.replace("/", "-")
                if work_dir
                else None,
            }
        )
        started = time.monotonic()
        if convert(paper_args):
            failed.append(identifier)
        # Keep quick failures from causing a burst of source requests.
        if number < len(papers):
            time.sleep(max(0, 3 - (time.monotonic() - started)))
    print(
        f"Batch complete: {len(papers) - len(failed)} converted, "
        f"{len(failed)} failed, {skipped} skipped.",
        file=sys.stderr,
    )
    if failed:
        print(f"Failed papers: {', '.join(failed)}", file=sys.stderr)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    is_folder = isinstance(args.url, Path)
    if is_folder:
        if args.output is not None:
            cli.error("Use --output-dir instead of --output for a folder of PDFs.")
        if args.source is not None:
            cli.error(
                "--source applies to one paper; folder input downloads each source."
            )
    try:
        for executable in ("latexmk", args.engine):
            if not shutil.which(executable):
                raise ConversionError(
                    f"Missing {executable}; install TeX Live (MacTeX on macOS)."
                )
        sandbox_executable()
        return convert_folder(args) if is_folder else convert(args)
    except (ConversionError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
