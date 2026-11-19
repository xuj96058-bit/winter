"""Check release content without printing possible secrets.

By default inspect staged added/modified/renamed files exactly as stored in the
Git index. ``--all`` inspects every tracked file in the working tree, including
historical artifacts, but never walks ignored directories or runtime data.
This is a conservative release guard, not a complete secret detection service.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


@dataclass(frozen=True)
class Finding:
    path: str
    category: str
    line: int | None = None


SECRET_PATTERNS = (
    ("provider credential", re.compile(r"\bsk-(?:(?:proj|ant|or-v1)-)?[A-Za-z0-9_-]{20,}\b")),
    ("GitHub credential", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("Telegram bot credential", re.compile(r"\b[0-9]{8,12}:[A-Za-z0-9_-]{30,}\b")),
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
)
HOME_PATH = re.compile(r"(?:[A-Za-z]:[/\\]+Users[/\\]+|(?<![\w:/])/(?:Users|home)/)([^/\\\s\"'<>:,;]+)", re.IGNORECASE)
EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![\w.-])")
URL_USERINFO = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s\"'<>@]+@")
# Deliberately small, documented placeholders; do not exempt entire test files.
EXAMPLE_USERS = {"user", "username", "yourname", "your-user", "your_username", "your-user-name", "alice", "bob", "test", "tester", "example", "runner", "vscode", "public", "default"}
EXAMPLE_DOMAINS = {"example.com", "example.org", "example.net", "test.com", "test.invalid", "localhost.localdomain"}
EXAMPLE_MARKER = re.compile(r"(?:^|[-_])(?:example|placeholder|dummy|fake|test|your[-_]?key)(?:$|[-_])", re.IGNORECASE)


def is_example_token(value: str) -> bool:
    if EXAMPLE_MARKER.search(value):
        return True
    # Common documentation redactions, not arbitrary low-entropy real secrets.
    tail = value.rsplit(":", 1)[-1]
    return len(tail) >= 20 and len(set(tail)) == 1 and tail[0] in "xX0*"


def scan_bytes(path: str, content: bytes) -> list[Finding]:
    """Return locations and categories only; never retain matched values."""
    findings: list[Finding] = []
    name = PurePosixPath(path).name.lower()
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in {".exe", ".dll", ".msi", ".dmg", ".dylib", ".so"} or content.startswith((b"MZ", b"\x7fELF")):
        findings.append(Finding(path, "executable binary"))
    if "opend" in name and suffix in {".zip", ".7z", ".tar", ".gz", ".tgz"}:
        findings.append(Finding(path, "OpenD distribution archive"))
    if (name == ".env" or name.startswith(".env.") and not name.endswith((".example", ".sample", ".template"))) or name == "secrets.toml":
        findings.append(Finding(path, "private configuration file"))
    if suffix in {".db", ".sqlite", ".sqlite3"}:
        findings.append(Finding(path, "runtime database"))
    if b"\x00" in content[:8192]:
        return findings
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return findings
    reported: set[str] = set()
    for number, line in enumerate(text.splitlines(), 1):
        for category, pattern in SECRET_PATTERNS:
            if category not in reported and any(not is_example_token(match.group()) for match in pattern.finditer(line)):
                findings.append(Finding(path, category, number))
                reported.add(category)
        if "personal absolute path" not in reported and any(match.group(1).lower() not in EXAMPLE_USERS for match in HOME_PATH.finditer(line)):
            findings.append(Finding(path, "personal absolute path", number))
            reported.add("personal absolute path")
        # A URL authority such as user:password@host is not an email address.
        # Provider-secret detection still checks the original, unmasked line.
        email_line = URL_USERINFO.sub("https://", line)
        if "email address requiring review" not in reported and any(match.group(1).lower() not in EXAMPLE_DOMAINS and not match.group(1).lower().endswith((".example", ".invalid")) for match in EMAIL.finditer(email_line)):
            findings.append(Finding(path, "email address requiring review", number))
            reported.add("email address requiring review")
    return findings


def git_bytes(root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        # Git's stderr may contain local paths. Do not echo it in a release log.
        raise RuntimeError("Unable to read the requested Git index content")
    return result.stdout


def scan_repository(root: Path, all_tracked: bool = False) -> tuple[int, list[Finding]]:
    args = ("ls-files", "-z") if all_tracked else ("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    paths = [p.decode("utf-8") for p in git_bytes(root, *args).split(b"\x00") if p]
    findings: list[Finding] = []
    for path in paths:
        if all_tracked:
            target = root / path
            if not target.exists():
                continue
            # A tracked symlink may refer to private data outside the checkout.
            if target.is_symlink():
                findings.append(Finding(path, "symlink requiring review"))
                continue
            content = target.read_bytes()
        else:
            content = git_bytes(root, "show", ":" + path)
        findings.extend(scan_bytes(path, content))
    return len(paths), findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="Inspect all tracked working-tree files, including historical artifacts")
    parser.add_argument("--json", action="store_true", help="Emit safe structured findings without matched content")
    parser.add_argument("--max-findings", type=int, default=100, help="Maximum findings printed; exit status still reflects all findings")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    try:
        count, findings = scan_repository(args.root, args.all)
    except (OSError, RuntimeError, UnicodeError):
        print("Privacy check could not inspect the requested files; no content was printed.", file=sys.stderr)
        return 2
    visible = findings[:max(0, args.max_findings)]
    if args.json:
        print(json.dumps({"mode": "tracked working tree" if args.all else "staged index", "files_checked": count, "finding_count": len(findings), "findings": [asdict(item) for item in visible]}, ensure_ascii=False))
    else:
        for item in visible:
            location = item.path + (f":{item.line}" if item.line is not None else "")
            print(f"{location}: {item.category}")
        print(f"Privacy check: {count} files inspected; {len(findings)} findings. Matched values are never printed.")
        if len(findings) > len(visible):
            print(f"{len(findings) - len(visible)} additional findings omitted; use --max-findings to view locations.")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
