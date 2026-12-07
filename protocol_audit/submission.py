"""Read submitted source files and one numbered RFC section."""

import hashlib
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .index_agent import SourceIndex

SOURCE_SUFFIXES = {".py", ".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"}
IGNORED_DIRS = {".git", ".venv", "__pycache__", "build", "dist", "results"}
STOP = set("the and any are can has have this that from with must should may will for when then shall into only not".split())
HEADER = re.compile(r"(?m)^([0-9]+(?:\.[0-9]+)*)\.?[ \t]+([A-Za-z][^\r\n]*)")
RFC_ID = re.compile(r"(?:Request for Comments:\s*|\bRFC[ -]?)(\d+)", re.IGNORECASE)
MAX_FILE_SIZE = 1_000_000
MAX_SOURCE_FILES = 300
MAX_SECTION_SIZE = 16_000
WINDOW_LINES = 76
WINDOW_STEP = 60
MAX_WINDOW_CHARS = 14_000


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def resolve_review(workspace: Path, run_path: Path) -> Path:
    run_path = run_path.resolve()
    if run_path.parent != (workspace / "reviews").resolve():
        raise ValueError("Use the review directory in the selected output workspace.")
    return run_path


@dataclass(frozen=True)
class RfcSection:
    number: str
    section: str
    heading: str
    text: str
    line: int

    @property
    def rule_id(self) -> str:
        return f"rfc{self.number}:{self.section}"

    def model_context(self) -> dict:
        return {"reference": self.rule_id, "heading": self.heading, "text": self.text}


@dataclass(frozen=True)
class SourceWindow:
    id: str
    file: str
    start: int
    end: int
    score: int
    terms: tuple[str, ...]

    def summary(self) -> dict:
        return vars(self).copy()


def read_section(path: Path, section: str) -> RfcSection:
    text = path.read_text(encoding="utf-8-sig")
    identifier = RFC_ID.search(text[:8000]) or RFC_ID.search(path.stem)
    if identifier is None:
        raise ValueError("The RFC file must identify its RFC number in its header or filename.")
    headers = [match for match in HEADER.finditer(text) if "..." not in match[2]]
    selected = [i for i, match in enumerate(headers) if match[1] == section]
    if not selected:
        raise ValueError(f"Section {section} was not found in {path.name}.")

    index = selected[-1]
    heading = headers[index]
    stops = (match.start() for match in headers[index + 1:] if not match[1].startswith(section + "."))
    excerpt = text[heading.start():next(stops, len(text))].strip()
    if len(excerpt) > MAX_SECTION_SIZE:
        raise ValueError("Select a smaller numbered subsection.")
    return RfcSection(identifier[1], section, heading[2].strip(), excerpt,
                      text.count("\n", 0, heading.start()) + 1)


def read_sources(path: Path) -> dict[str, str]:
    path = path.resolve()
    if path.is_file():
        candidates = [path]
        root = path.parent.resolve()
    elif path.is_dir():
        root = path.resolve()
        candidates = []
        for directory, subdirs, files in os.walk(root):
            subdirs[:] = sorted(name for name in subdirs if name not in IGNORED_DIRS and not name.startswith("."))
            candidates.extend(Path(directory) / name for name in sorted(files)
                              if Path(name).suffix.lower() in SOURCE_SUFFIXES)
            if len(candidates) > MAX_SOURCE_FILES:
                raise ValueError(f"Select a source subdirectory with at most {MAX_SOURCE_FILES} files.")
    else:
        raise ValueError(f"Source path does not exist: {path}")

    sources = {}
    for file in candidates:
        if file.suffix.lower() not in SOURCE_SUFFIXES:
            raise ValueError(f"Unsupported source extension: {file.suffix}")
        if not file.resolve().is_relative_to(root):
            raise ValueError(f"Source entry is outside the selected directory: {file.name}")
        if file.stat().st_size > MAX_FILE_SIZE:
            raise ValueError(f"Source file exceeds {MAX_FILE_SIZE} bytes: {file.name}")
        sources[file.relative_to(root).as_posix()] = file.read_bytes().decode("utf-8")
    if not sources or not any(content.strip() for content in sources.values()):
        raise ValueError("No nonempty Python or C/C++ source files were found.")
    return sources


def terms(text: str) -> list[str]:
    return [word for word in re.findall(r"[a-z][a-z0-9]{2,}", text.lower()) if word not in STOP]


def build_review_index(sources: dict[str, str], rfc: RfcSection, protocol: str) -> tuple[dict, list[SourceWindow]]:
    key_terms = set(terms(rfc.heading + " " + protocol))
    words = key_terms | set(terms(rfc.text))
    inventory = []
    windows = []

    for file, source in sources.items():
        lines = source.splitlines()
        file_data = {"file": file, "lines": len(lines), "source_sha256": fingerprint(source)}
        if Path(file).suffix.lower() == ".py":
            try:
                groups = SourceIndex({file: source}).summary()["modules"]
                file_data["functions"] = next(iter(groups.values()))[0]["functions"]
            except SyntaxError:
                file_data["parse_status"] = "unparsed"
        inventory.append(file_data)

        for start in range(0, len(lines), WINDOW_STEP):
            end = min(start + WINDOW_LINES, len(lines))
            snippet = "\n".join(lines[start:end])
            matches = Counter(word for word in terms(file + " " + snippet) if word in words)
            score = sum(min(value, 4) * (3 if word in key_terms else 1) for word, value in matches.items())
            if not snippet.strip():
                continue
            if len(snippet) > MAX_WINDOW_CHARS:
                raise ValueError(f"Review a smaller excerpt of {file}, starting near line {start + 1}.")
            hints = tuple(word for word, _ in matches.most_common(8))
            windows.append(SourceWindow(f"w{len(windows) + 1}", file, start + 1, end, score, hints))
            if end == len(lines):
                break

    return {"files": inventory, "windows": len(windows)}, sorted(windows, key=lambda w: (-w.score, w.file, w.start))
