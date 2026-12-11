"""Install Winter's local document runtime; --verify-only rechecks it offline."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import venv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true")
    options = parser.parse_args()
    engine = Path(__file__).resolve().parents[1]
    env = engine / ".venv-documents"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not options.verify_only:
        if not python.is_file():
            venv.EnvBuilder(with_pip=True).create(env)
        subprocess.run([str(python), "-m", "pip", "--disable-pip-version-check", "install",
                        "--only-binary=:all:", "-r", str(engine / "requirements-document-parser.txt")],
                       check=True)
    worker = engine / "src" / "early_winter" / "document_parser_worker.py"
    subprocess.run([str(python), "-I", "-B", str(worker), "--check"], check=True)
    (env / ".winter-ocr-ready").write_text("raganything=1.4.4;rapidocr=3.10.0\n", encoding="ascii")


if __name__ == "__main__":
    main()
