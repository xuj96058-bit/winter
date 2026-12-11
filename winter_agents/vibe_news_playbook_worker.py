"""Interrogate only Vibe's bundled 0.1.20 playbook in an isolated process."""
from hashlib import sha256
from importlib.metadata import distribution
import json


def main():
    dist = distribution("vibe-trading-ai")
    if dist.version != "0.1.20":
        raise ValueError("Unexpected Vibe version")
    path = dist.locate_file("src/scheduled_research/playbooks/premarket-brief.md")
    digest = sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if digest != "39fd1d6991576ba47644cb8009c1173a6de0eb9285f4a0b94661ff3cfc2f2f88":
        raise ValueError("Changed Vibe template")
    from src.scheduled_research.playbooks import load_playbook_file
    from src.scheduled_research.verdict import parse_verdict_section, outcome_of
    b = load_playbook_file(path)
    # Confirm the upstream contract explicitly permits an empty verdict.
    # A headline mention alone is never an investment/trading call.
    status, calls = parse_verdict_section("## Verdict\n")
    if status != "ok":
        raise ValueError("Invalid playbook contract")
    print(json.dumps(dict(name=b.name, slug=b.slug, version=dist.version, sha256=digest,
                          capabilities=b.data_capabilities, verdict_contract=outcome_of(calls))))


if __name__ == "__main__":
    main()
