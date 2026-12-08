"""``adhoc setup``: check the prerequisites, then build the viewer and the
session image.

Every check runs before anything is built, and every missing piece is
reported at once, with what to install. The builds are safe to repeat:
cargo and podman reuse what is already built, so a second run takes
seconds and picks up any changes since the first.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .portable import WINDOWS, tesseract

REPO = Path(__file__).resolve().parents[2]


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""        # what to do when not ok
    needed_for: str = ""


def _run(*args) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None


def check_podman() -> Check:
    c = Check("podman", False, needed_for="the session container",
              fix="install Podman (e.g. `apt install podman`, `dnf install podman`, `pacman -S podman`)")
    if WINDOWS:
        c.fix = ("install Podman for Windows (https://podman.io, or `winget install RedHat.Podman`), "
                 "then `podman machine init` and `podman machine start`")
    if not shutil.which("podman"):
        return c
    r = _run("podman", "info", "--format", "{{.Host.Security.Rootless}}")
    if r is None or r.returncode != 0:
        c.detail = "installed, but `podman info` failed: " + ((r.stderr.strip().splitlines() or [""])[-1] if r else "")
        c.fix = ("start its VM: `podman machine start` (or `podman machine init` first)" if WINDOWS
                 else "run `podman info` to see what is wrong")
        return c
    if r.stdout.strip() != "true":
        c.detail = "installed, but not running rootless"
        c.fix = "run setup as your own user, not root, and see https://podman.io for rootless setup"
        return c
    c.ok, c.detail = True, "rootless"
    return c


def check_cargo() -> Check:
    c = Check("cargo", False, needed_for="building the viewer",
              fix="install Rust with rustup: https://rustup.rs (the viewer pins its version; rustup fetches it)")
    if not shutil.which("cargo"):
        return c
    c.ok = True
    c.detail = "with rustup" if shutil.which("rustup") else \
        "without rustup: the viewer's pinned toolchain (viewer/rust-toolchain.toml) won't be fetched"
    return c


def check_clang() -> Check:
    ok = bool(shutil.which("clang"))
    return Check("clang", ok, needed_for="building the viewer (its PDF library is compiled from C)",
                 fix="install LLVM (`winget install LLVM.LLVM`) and add its bin directory to PATH" if WINDOWS else
                 "install clang (e.g. `apt install clang`, `dnf install clang`, `pacman -S clang`)")


def check_msvc() -> Check:
    """Rust on Windows links with Microsoft's C++ build tools."""
    c = Check("Visual Studio C++ build tools", False, needed_for="building the viewer",
              fix="install the Visual Studio Build Tools with the \"Desktop development with C++\" workload "
                  "(`winget install Microsoft.VisualStudio.2022.BuildTools`; rustup offers this too)")
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.exists():
        return c
    r = _run(str(vswhere), "-latest", "-products", "*", "-requires",
             "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationVersion")
    if r is not None and r.returncode == 0 and r.stdout.strip():
        c.ok, c.detail = True, r.stdout.strip()
    return c


def check_webview2() -> Check:
    """The viewer's web view on Windows; part of Windows 11, and of Edge's updater on 10."""
    c = Check("WebView2 runtime", False, needed_for="running the viewer",
              fix="install the Microsoft Edge WebView2 Runtime: https://developer.microsoft.com/microsoft-edge/webview2/")
    import winreg
    key = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, sub in ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + key),
                      (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + key),
                      (winreg.HKEY_CURRENT_USER, "Software\\" + key)):
        try:
            with winreg.OpenKey(root, sub) as k:
                version = winreg.QueryValueEx(k, "pv")[0]
        except OSError:
            continue
        if version and version != "0.0.0.0":
            c.ok, c.detail = True, version
            return c
    return c


def check_c_build() -> Check:
    missing = [t for t in ("cc", "make") if not shutil.which(t)]
    return Check("cc and make", not missing, detail=("missing " + ", ".join(missing)) if missing else "",
                 needed_for="building the viewer",
                 fix="install a C toolchain (e.g. `apt install build-essential`, `dnf groupinstall "
                     "'Development Tools'`, `pacman -S base-devel`)")


def check_webkit() -> Check:
    c = Check("WebKitGTK 4.1", False, needed_for="building the viewer",
              fix="install the WebKitGTK 4.1 development files (e.g. `apt install libwebkit2gtk-4.1-dev`, "
                  "`dnf install webkit2gtk4.1-devel`, `pacman -S webkit2gtk-4.1`)")
    if not shutil.which("pkg-config"):
        c.name, c.fix = "pkg-config", "install pkg-config (e.g. `apt install pkg-config`, `dnf install pkgconf`)"
        return c
    r = _run("pkg-config", "--modversion", "webkit2gtk-4.1", "gtk+-3.0")
    if r is not None and r.returncode == 0:
        c.ok, c.detail = True, r.stdout.split()[0]
    return c


def check_tesseract() -> Check:
    from .extract.pdf import tessdata
    c = Check("tesseract (English)", False, needed_for="OCR of scanned pages when you add documents",
              fix="install tesseract with English data (e.g. `apt install tesseract-ocr tesseract-ocr-eng`, "
                  "`dnf install tesseract tesseract-langpack-eng`, `pacman -S tesseract tesseract-data-eng`)")
    if WINDOWS:
        c.fix = ("install tesseract with English data (e.g. UB Mannheim's installer: "
                 "https://github.com/UB-Mannheim/tesseract/wiki)")
    exe = tesseract()
    if not shutil.which(exe):
        return c
    r = _run(exe, *tessdata(), "--list-langs")
    langs = r.stdout.split() if r and r.returncode == 0 else []
    if "eng" not in langs:
        c.detail = "installed, but without English data"
        c.fix = ("install tesseract's English data, or put eng.traineddata in "
                 "~/.cache/adhocdocs/models/tessdata/")
        return c
    c.ok = True
    return c


if WINDOWS:
    CHECKS = (check_podman, check_cargo, check_msvc, check_clang, check_webview2, check_tesseract)
else:
    CHECKS = (check_podman, check_cargo, check_clang, check_c_build, check_webkit, check_tesseract)


def check_all() -> list[Check]:
    return [f() for f in CHECKS]


def say(msg=""):
    print(msg, file=sys.stderr, flush=True)


def log_path() -> Path:
    return Path.home() / ".cache" / "adhocdocs" / "setup.log"


class Progress:
    """Setup for the launcher (--progress): the builds' output goes to a log
    instead of a terminal, and what they're at is a JSON line on stdout,
    {"progress": {"phase", "text", "fraction"}}, for a progress bar. Cargo
    counts crates ("Building [==> ] 120/329") and podman counts the
    Containerfile's steps ("STEP 5/24: …"); each build is a share of the bar."""

    CARGO = re.compile(r"Building \[[^\]]*\] (\d+)/(\d+)")
    PODMAN = re.compile(r"STEP (\d+)/(\d+):")

    def __init__(self, phases: list[tuple[str, float]]):
        self.shares = dict(phases)                       # phase -> its share of the bar
        self.start = {}
        at = 0.0
        for name, share in phases:
            self.start[name], at = at, at + share
        self.path = log_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.log = open(self.path, "w", encoding="utf-8")

    def emit(self, phase: str, text: str, done: float = 0.0):
        done = min(1.0, max(0.0, done))
        f = self.start[phase] + self.shares[phase] * done if phase in self.shares else done    # "done": the whole bar
        print(json.dumps({"progress": {"phase": phase, "text": text, "fraction": round(f, 4)}}), flush=True)

    def run(self, argv, phase: str, label: str, pattern, unit: str, cwd=None, env=None) -> int:
        """Run a build to the log, reporting its steps. Returns its exit code."""
        self.emit(phase, label)
        self.log.write(f"\n== {' '.join(map(str, argv))} ==\n")
        self.log.flush()
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        last, buf = None, b""
        while chunk := p.stdout.read1(65536) if hasattr(p.stdout, "read1") else p.stdout.read(4096):
            buf += chunk
            *lines, buf = re.split(rb"[\r\n]", buf)     # cargo redraws its bar with \r
            for raw in lines:
                line = raw.decode("utf-8", "replace").rstrip()
                if not line:
                    continue
                self.log.write(line + "\n")
                m = pattern.search(line)
                if m and (n := (int(m[1]), int(m[2]))) != last:
                    last = n
                    self.emit(phase, f"{label}: {unit} {n[0]} of {n[1]}", n[0] / max(1, n[1]))
        self.log.write(buf.decode("utf-8", "replace") + "\n")
        self.log.flush()
        return p.wait()

    def fail(self, msg: str) -> "SetupError":
        return SetupError(f"{msg}. The full output is in {self.path}", log=str(self.path))


def build_viewer(progress: Progress | None = None):
    if progress:
        env = {**os.environ, "CARGO_TERM_PROGRESS_WHEN": "always", "CARGO_TERM_PROGRESS_WIDTH": "200"}
        code = progress.run(["cargo", "build", "--release"], "viewer", "Building the viewer", Progress.CARGO,
                            "crate", cwd=REPO / "viewer", env=env)
        if code:
            raise progress.fail("the viewer build failed")
        return
    say("\n== Building the viewer (cargo build --release in viewer/) ==")
    r = subprocess.run(["cargo", "build", "--release"], cwd=REPO / "viewer")
    if r.returncode != 0:
        raise SetupError("the viewer build failed (output above)")


def setup(check_only=False, viewer=True, image=True, no_cache=False, progress=False) -> dict:
    """Check, then build. Returns a summary; raises SetupError on failure.
    With ``progress`` (the launcher), the builds go to a log and their steps
    to stdout as JSON lines: see :class:`Progress`."""
    checks = check_all()
    say("Checking prerequisites:")
    for c in checks:
        mark = "ok     " if c.ok else "MISSING"
        say(f"  {mark} {c.name}" + (f" ({c.detail})" if c.detail else ""))
    missing = [c for c in checks if not c.ok]
    summary = {"checks": {c.name: c.ok for c in checks}}
    if check_only:
        summary.update(built())
    if missing:
        say("\nTo fix:")
        for c in missing:
            say(f"  - {c.name}, for {c.needed_for}: {c.fix}")
        raise SetupError(f"missing prerequisites: {', '.join(c.name for c in missing)}",
                         [{"name": c.name, "needed_for": c.needed_for, "fix": c.fix, "detail": c.detail} for c in missing],
                         summary)
    if check_only:
        return summary

    # the image is most of the time (minutes, the first time); the viewer, when cargo has little to do, seconds
    # and after the image, its copy for sessions (container.warm_image): about a minute, the first time
    prog = Progress([p for p in (("viewer", 0.25 if image else 1.0) if viewer else None,
                                 ("image", 0.55 if viewer else 0.75) if image else None,
                                 ("warm", 0.2 if viewer else 0.25) if image else None) if p]) if progress else None
    if viewer:
        build_viewer(prog)
        summary["viewer"] = str(REPO / "viewer" / "target" / "release" / ("adhoc-viewer.exe" if WINDOWS else "adhoc-viewer"))
    if image:
        from . import container
        if prog:
            def run(argv):
                if prog.run(argv, "image", "Building Claude's container", Progress.PODMAN, "step"):
                    raise prog.fail("the container build failed")
        else:
            run = None
            say("\n== Building the session image (a few minutes the first time) ==")
        try:
            container.build_image(no_cache, run)
        except (container.ContainerError, subprocess.CalledProcessError) as e:
            raise SetupError(f"the image build failed: {e}") from e
        summary["image"] = container.IMAGE
        summary["container"] = container.setup_status()
        # not needed for a session to start, only for it to start quickly: a failure here is a note
        try:
            if prog:
                if prog.run(["podman", *container.warm_args()], "warm",
                            "Preparing the image for sessions (a minute or so)", Progress.PODMAN, "step"):
                    raise container.ContainerError("see the log")
            else:
                say("\n== Preparing the image for sessions (a minute or so, after each build) ==")
                container.warm_image()
            summary["warmed"] = True
        except (container.ContainerError, subprocess.CalledProcessError, OSError) as e:
            summary["warmed"] = False
            say(f"  (not prepared: {e}; the first session will take a minute longer to start)")
    if prog:
        prog.emit("done", "Done", 1.0)
        prog.log.close()
        summary["log"] = str(prog.path)
    from . import gui
    entry = gui.install_desktop_entry() if viewer else None
    if entry:
        summary["desktop_entry"] = str(entry)
        say(f"\nadhocdocs is in your desktop's applications menu now ({entry}), or run `uv run adhoc gui`:\n"
            "it makes matters, adds documents and opens sessions without a command line.")
    say("\nSet up. Next: make a matter, e.g. the demo:\n"
        "  uv run adhoc init ~/matters/demo\n"
        "  uv run adhoc --matter ~/matters/demo ingest --manifest corpus/manifest.toml\n"
        "  uv run adhoc open ~/matters/demo")
    return summary


class SetupError(Exception):
    def __init__(self, msg, missing=None, summary=None, log=None):
        super().__init__(msg)
        self.missing = missing
        self.summary = {**(summary or {}), **({"log": log} if log else {})}


def built() -> dict:
    """What is built already: the viewer, the session image and its setup
    version (the launcher offers to build what isn't)."""
    from . import container
    from .view import NotRunning, viewer_binary
    out = {}
    try:
        out["viewer"] = viewer_binary()
    except NotRunning:
        out["viewer"] = None
    try:
        out["image"] = container.IMAGE if container.image_exists() else None
    except (container.ContainerError, OSError):
        out["image"] = None
    try:
        out["container"] = container.setup_status()
    except (container.ContainerError, OSError):
        out["container"] = None
    return out
