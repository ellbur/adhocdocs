"""Build the web corpus: the sample matter's story and noise with no PDFs,
for the browser demo, where nothing should need OCR or a PDF renderer.

The custodians' documents only; the public court documents (all PDFs) are
left out. Generated PDFs become Word documents, the scans become what the
same paper would be without a scanner, and the deposition is a plain-text
transcript (see build_synthetic.py). The directory gets a manifest.toml
like corpus/'s, so it ingests the same way:

    uv run python tools/corpus/build_web.py DIR
    uv run adhoc --matter M ingest --manifest DIR/manifest.toml
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CUSTODIANS = ["delacroix-m", "kettering-t", "muller-z", "okafor-d", "voss-r"]

MANIFEST = """# The web demo's matter: corpus/ without PDFs (tools/corpus/build_web.py).
# Ingest it with
#   uv run adhoc --matter M ingest --manifest manifest.toml
# Paths are relative to this file.
""" + "".join(f"""
[[collection]]
name = "{c}"
custodian = "{c}"
paths = ["{c}"]
""" for c in CUSTODIANS)

# Bytes that mean a PDF, wherever they are: a file, an attachment in an
# email, a .msg or the .pst.
PDF_SIGNS = (b"%PDF-", b"application/pdf", b"JVBERi0")       # the last is %PDF- in base64


def build(root: Path):
    if root.exists():
        if any(root.iterdir()):
            sys.exit(f"{root} is not empty")
    root.mkdir(parents=True, exist_ok=True)
    for script in ("build_synthetic.py", "build_noise.py"):
        subprocess.run([sys.executable, str(HERE / script), "--web", str(root)], check=True, cwd=HERE,
                       stdout=subprocess.DEVNULL)
    (root / "manifest.toml").write_text(MANIFEST, encoding="utf-8")


def pdfs(root: Path) -> list[str]:
    """Files that are, or carry, a PDF."""
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and (p.suffix.lower() == ".pdf" or any(s in p.read_bytes() for s in PDF_SIGNS)):
            out.append(str(p.relative_to(root)))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dir", type=Path, help="where to write it (new or empty)")
    ap.add_argument("--force", action="store_true", help="replace the directory if it exists")
    a = ap.parse_args()
    if a.force and a.dir.exists():
        shutil.rmtree(a.dir)
    build(a.dir)
    left = pdfs(a.dir)
    if left:
        sys.exit("PDFs in the web corpus:\n  " + "\n  ".join(left))
    files = [p for p in a.dir.rglob("*") if p.is_file()]
    print(f"{len(files)} files, {sum(p.stat().st_size for p in files) / 1e6:.1f} MB, no PDFs, in {a.dir}")


if __name__ == "__main__":
    main()
