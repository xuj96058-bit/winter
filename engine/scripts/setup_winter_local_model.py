"""Install the two pinned public assets locally. Without --install this never downloads."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from winter_agents import vibe_local_model as llm


class HTTPSOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("Non-HTTPS redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, part, size, digest):
    if part.exists() and not llm.plain(part):
        raise ValueError("Unsafe output path")
    pos = part.stat().st_size if part.exists() else 0
    if pos > size:
        raise ValueError("Partial download is larger than expected")
    if pos < size:
        req = Request(url, headers={"User-Agent": "Winter-local-model/1", "Accept-Encoding": "identity",
                                    **({"Range": f"bytes={pos}-"} if pos else {})})
        with closing(build_opener(HTTPSOnly()).open(req, timeout=45)) as src:
            if pos and (src.status != 206 or not src.headers.get("Content-Range", "").startswith(f"bytes {pos}-")):
                raise ValueError("Server did not honor resume. Existing partial was preserved.")
            if not pos and src.status != 200:
                raise ValueError("Unexpected server response")
            with part.open("ab" if pos else "wb") as stream:
                for chunk in iter(lambda: src.read(4 << 20), b""):
                    pos += len(chunk)
                    if pos > size:
                        raise ValueError("Unexpected asset length")
                    stream.write(chunk)
    if pos != size or llm.sha(part) != digest:
        raise ValueError("Download did not match its published size and SHA-256. The partial file is preserved.")


def install_runtime(archive):
    if llm.runtime_ok():
        return
    if llm.BIN.exists():
        raise ValueError("Existing unverified runtime preserved. Inspect before reinstalling.")
    if archive.stat().st_size != llm.ARCHIVE_BYTES or llm.sha(archive) != llm.ARCHIVE_SHA:
        raise ValueError("Wrong llama.cpp release archive")
    manifest = llm._manifest()
    with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory(dir=llm.HOME) as tmp:
        dest = Path(tmp) / "bin"
        dest.mkdir()
        for name, expected in manifest.items():
            info = z.getinfo(name)
            if info.filename != Path(info.filename).name or info.file_size > 64 << 20:
                raise ValueError("Unexpected runtime member")
            data = z.read(info)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("Unexpected runtime content")
            (dest/name).write_bytes(data)
        dest.rename(llm.BIN)


def prepare_home():
    if os.name != "nt" or llm.sysconfig.get_platform().lower() != "win-amd64":
        raise ValueError("Pinned runtime requires Windows x64")
    llm.HOME.mkdir(exist_ok=True, parents=True)
    if not llm.plain(llm.HOME):
        raise ValueError("Refusing a redirected install directory")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    opts = parser.add_mutually_exclusive_group()
    opts.add_argument("--install", action="store_true", help="Download and verify model and runtime")
    opts.add_argument("--smoke", action="store_true", help="Test one synthetic headline locally without downloading")
    opts.add_argument("--runtime-archive", type=Path, help="Install runtime ONLY from an already downloaded pinned ZIP")
    args = parser.parse_args()
    if args.smoke:
        result = llm.annotate([{"id":"setup-test", "title":"Company reports quarterly earnings and updates annual earnings guidance."}])
        print(json.dumps(result, ensure_ascii=True))
        return 0 if result.get("labels") == [{"evidence_id":"setup-test", "topic":"earnings"}] else 2
    if args.install or args.runtime_archive:
        prepare_home()
        if args.runtime_archive:
            install_runtime(args.runtime_archive.resolve(strict=True))
        else:
            if not llm.runtime_ok():
                archive = llm.HOME / "llama-vulkan.zip.partial"
                fetch(llm.ARCHIVE_URL, archive, llm.ARCHIVE_BYTES, llm.ARCHIVE_SHA)
                install_runtime(archive)
                archive.unlink()
            if not llm.MODEL.exists():
                part = llm.HOME / (llm.MODEL_FILE + ".partial")
                remaining = llm.MODEL_BYTES - (part.stat().st_size if part.exists() else 0)
                if shutil.disk_usage(llm.HOME).free < remaining + (100 << 20):
                    raise OSError("Insufficient disk space")
                fetch(llm.MODEL_URL, part, llm.MODEL_BYTES, llm.MODEL_SHA)
                part.rename(llm.MODEL)
            if not llm.status()["available"]:
                raise ValueError("Installed assets failed verification. Existing files have been preserved.")
    print(json.dumps(llm.status(), ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
