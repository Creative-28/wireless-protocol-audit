"""Positive conformance checks for versioned RFC text and C header declarations."""

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

from .submission import read_section

SAMPLES = Path(__file__).resolve().parents[2] / "RFCAudit 论文样本"
CATALOG = Path(__file__).with_name("protocols.json")
# Only literal numeric macros and explicit enum entries. Never evaluate C expressions.
_LITERAL = re.compile(r"(0[xX][0-9a-fA-F]+|0|[1-9][0-9]*)[uUlL]*")


def catalog() -> dict:
    data = json.loads(CATALOG.read_bytes())
    numbers = []
    for name, profile in data["protocols"].items():
        numbers.extend(profile["cases"])
        symbols = [rule["symbol"] for rule in profile["rules"]]
        if not symbols or len(set(symbols)) != len(symbols):
            raise ValueError(f"Missing or duplicate rule ID in {name}.")
    if sorted(numbers) != list(range(1, 48)):
        raise ValueError("The case register must cover RFCAudit IDs 1 through 47 exactly once.")
    return data


def protocol_name(value: str, profiles: dict) -> str:
    key = value.casefold().strip()
    if key == "dhcp":
        key = "dhcpv4"
    for name in profiles:
        if name.casefold() == key:
            return name
    raise ValueError(f"Unknown protocol {value}. Choose from {', '.join(profiles)}.")


def checked_bytes(file: Path, expected: str) -> bytes:
    raw = file.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"Version mismatch for {file.name}. Check the sample archive or RFC.")
    return raw


def load_headers(samples: Path, data: dict, profiles: dict, checkout: Path | None) -> dict:
    """Read only the declared headers. Load a shared ZIP once even for several protocols."""
    headers = {}
    for project in sorted({profile["archive"] for profile in profiles.values()}):
        paths = {r["file"] for p in profiles.values() if p["archive"] == project for r in p["rules"]}
        if checkout is not None:
            for path in paths:
                file = (checkout / path).resolve()
                if not file.is_relative_to(checkout.resolve()):
                    raise ValueError("Header outside the supplied source tree.")
                headers[path] = file.read_bytes()
            continue
        spec = data["archives"][project]
        raw = checked_bytes(samples / "03-开源实现参考" / spec["file"], spec["sha256"])
        with zipfile.ZipFile(io.BytesIO(raw)) as package:
            if package.comment.decode() != spec["commit"]:
                raise ValueError(f"Unexpected commit for {project}.")
            prefix = package.namelist()[0].split("/")[0]
            for path in paths:
                headers[path] = package.read(f"{prefix}/{path}")
    return headers


def declaration(header: str, symbol: str) -> tuple[int | None, int | None]:
    """Return (line, value). Ambiguous or nonliteral definitions stay unassessed."""
    clean = re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: " " + "\n" * m[0].count("\n"), header, flags=re.S)
    name = re.escape(symbol)
    pattern = re.compile(rf"(?:#\s*define\s+{name}\b\s*|{name}\s*=\s*)(.*)")
    hits = [(i, match[1].strip()) for i, line in enumerate(clean.splitlines(), 1)
            if (match := pattern.fullmatch(line.strip()))]
    if len(hits) != 1:
        return None, None
    line, raw = hits[0]
    value = _LITERAL.fullmatch(raw.removesuffix(",").strip())
    return line, int(value[1], 0) if value else None


def check_headers(samples: Path, profile: dict, headers: dict) -> list[dict]:
    rfc = samples / "02-RFC规范" / f"rfc{profile['rfc']}.txt"
    checked_bytes(rfc, profile["rfc_sha256"])
    sections = {}
    results = []
    for rule in profile["rules"]:
        section = rule["section"]
        if section not in sections:
            sections[section] = read_section(rfc, section)
        part = sections[section]
        if int(part.number) != profile["rfc"] or rule["quote"] not in " ".join(part.text.split()):
            raise ValueError(f"Cannot confirm the RFC quotation for {rule['symbol']}.")
        raw = headers[rule["file"]]
        line, actual = declaration(raw.decode("utf-8-sig"), rule["symbol"])
        status = "unresolved" if actual is None else "passed" if actual == rule["expected"] else "failed"
        results.append({
            **rule, "id": f"{part.rule_id}#{rule['symbol']}", "source_sha256": hashlib.sha256(raw).hexdigest(),
            "line": line, "actual": actual, "status": status,
        })
    return results
