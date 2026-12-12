"""Stage only the pinned legacy experiment evidence in a disposable test tree.

Each tuple pins the relative name, byte length and SHA-256 of an original file.
No directory traversal, external manifest entries, user stores, model request
files or credentials are needed to verify the saved experiment views.
"""
from hashlib import sha256
from pathlib import Path
import stat


_RUNS = (
    ("stage1-acceptance/acceptance.json", 2973,
     "95569e2ba1295abacf9727dabc50c51ea407b6ee69df72480df5b7c8069f56a9"),
    ("stage1-acceptance/rules/summary.json", 510,
     "e702e82052e8dccdf59333037e97fa33158069159cb20cb5031cd50bd0028116"),
    ("stage2-first/summary.json", 37287,
     "cd98a3c3888cb466d28034b6f0112e8e88a777c48f0507d9a993b8f8a3d97b00"),
    ("stage3-user-score-20261025/summary.json", 276196,
     "2c0e8a379925a5a468eac014a02ff93b992c6c889544802bcfc7b8453bcbb7fa"),
    ("stage3-user-score-20261025/protocol.json", 24645,
     "5e8aeb883fb098fcc29c5b09568f4a6e27e26b3ec7dcd79a47484df0fbe11c55"),
    ("stage4-diagnosed-20261025/summary.json", 533827,
     "0391208e77e3a7876ca860cfcbdc3ba4a4e5b7a5be94fb79f00bdfe977d093de"),
    ("stage4-diagnosed-20261025/selected_parameters.json", 117452,
     "706b0d39e06d2549b5f23db1eda7377ee174fe3b7732d94f069dc0250dcf11a1"),
    ("stage4-diagnosed-20261025/primary/curve.csv", 482804,
     "8ea30bb9fc98cef314c46093e267beba67810bd87ace0056d11f41648bc8d496"),
    ("stage4-diagnosed-20261025/primary/validation_metrics.json", 7838,
     "1fa39c5f1863fa96d551ddf03c1b55f2ba8bfd5900d8b888728d3022a8fac953"),
    ("stage4-diagnosed-20261025/primary/holdings.csv", 559295,
     "d800ea593d0aed14a41ec10c7744d48dfd811f70f56d0579ed372b712f572903"),
    ("stage4-diagnosed-20261025/fixed_half/curve.csv", 493653,
     "d0885efd3e2fc11e9e3c70bf5d1888847866d3bc0c9b91a6256221d5bfb232a1"),
)

_RESEARCH_HISTORY = (
    ("cross-news-v1/development_cases.json", 30513,
     "60cd5611c6506acc079b4881712f6d0fb5616c91478fdcf9543bc4e9928b22da"),
    ("factor-session-20261028/research_state.json", 88457,
     "72d6cec7086b7b138c33c3cc88c7e0a2d799c01a6bb728f60b025a3b3b12eeb9"),
    ("factor-session-20261028/candidates/distilled-r02-c01/primary/curve.csv", 492154,
     "345266f2268868ed13ac0dfbf6b9cec8e7ccd207dc06f9128cccb4284ab464f5"),
)


def _stage(source: Path, target: Path, files: tuple) -> int:
    source = source.resolve(strict=True)
    target = target.resolve()
    if source.is_relative_to(target) or target.is_relative_to(source):
        raise ValueError("Use a separate test directory for archived research")
    # Validate the entire allowlist before writing any of these small inputs.
    checked = []
    for relative, size, digest in files:
        original = source / relative
        destination = target / relative
        if (not original.is_relative_to(source) or not destination.is_relative_to(target)
                or original.resolve(strict=True) != original or destination.resolve() != destination):
            raise ValueError(f"Redirected archive path: {relative}")
        if destination.exists():
            raise FileExistsError(destination)
        if not original.is_file() or original.stat().st_size != size:
            raise ValueError(f"Unexpected archive file or size: {relative}")
        data = original.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"Archive checksum mismatch: {relative}")
        checked.append((destination, data))

    for destination, data in checked:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as output:
            output.write(data)
        destination.chmod(stat.S_IRUSR)
    return len(checked)


def stage_research_inputs(source: Path, target: Path) -> int:
    """Copy only the stage 1–4 evidence between runs directories."""
    return _stage(source, target, _RUNS)


def stage_development_inputs(source: Path, target: Path) -> int:
    """Stage only the issuer cases, factor provenance and curve from research_history."""
    return _stage(source, target, _RESEARCH_HISTORY)
