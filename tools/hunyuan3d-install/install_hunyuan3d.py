#!/usr/bin/env python3
"""
Installs Hunyuan3D-2mini (the `hy3dgen` package) into THIS Python environment.

Run it with the same Python that runs the 3D server, e.g.:
    /path/to/server/venv/bin/python install_hunyuan3d.py
    C:\\path\\to\\server\\venv\\Scripts\\python.exe install_hunyuan3d.py

Options:
    --check            only diagnose, install nothing
    --no-models        skip pre-downloading the model weights (~several GB)
    --cuda cu124       PyTorch CUDA build to use when an NVIDIA GPU is found
"""
import argparse
import importlib
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

REPO_ZIP = "https://github.com/Tencent/Hunyuan3D-2/archive/refs/heads/main.zip"
MODEL_REPO = "tencent/Hunyuan3D-2mini"
MODEL_SUBFOLDER = "hunyuan3d-dit-v2-mini"


def say(msg):
    print(f"\n==> {msg}", flush=True)


def run_pip(*args):
    cmd = [sys.executable, "-m", "pip", *args]
    print("   $ " + " ".join(cmd), flush=True)
    subprocess.check_call(cmd)


def has_nvidia_gpu():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return False
    try:
        out = subprocess.run([exe, "-L"], capture_output=True, text=True, timeout=20)
        return out.returncode == 0 and "GPU" in out.stdout
    except Exception:
        return False


def gpu_names():
    if platform.system() != "Windows":
        return []
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_VideoController).Name"],
            capture_output=True, text=True, timeout=30)
        return [l.strip() for l in out.stdout.splitlines() if l.strip()]
    except Exception:
        return []


def torch_status():
    try:
        import torch  # noqa
        cuda = torch.cuda.is_available()
        name = torch.cuda.get_device_name(0) if cuda else None
        return torch.__version__, cuda, name
    except Exception:
        return None, False, None


def check_import():
    importlib.invalidate_caches()
    try:
        import hy3dgen  # noqa
        from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline  # noqa
        return True, None
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def report():
    say("Environment")
    print(f"   Python      : {sys.version.split()[0]}  ({sys.executable})")
    print(f"   System      : {platform.system()} {platform.machine()}")
    print(f"   NVIDIA GPU  : {'yes' if has_nvidia_gpu() else 'no'}")
    names = gpu_names()
    if names:
        print(f"   Graphics    : {', '.join(names)}")
    tv, cuda, name = torch_status()
    print(f"   PyTorch     : {tv or 'not installed'}"
          + (f"  | CUDA: {'yes - ' + name if cuda else 'no'}" if tv else ""))
    ok, err = check_import()
    print(f"   hy3dgen     : {'OK' if ok else 'missing - ' + err}")
    return ok


def ensure_pip():
    if importlib.util.find_spec("pip") is None:
        say("pip is missing - installing it")
        subprocess.check_call([sys.executable, "-m", "ensurepip", "--upgrade"])
    run_pip("install", "--upgrade", "pip", "setuptools", "wheel")


def ensure_torch(cuda_tag):
    gpu = has_nvidia_gpu()
    tv, cuda, _ = torch_status()
    system = platform.system()
    if tv and (cuda or not gpu):
        say(f"PyTorch {tv} already fine - keeping it")
        return
    if gpu and system in ("Windows", "Linux"):
        say(f"Installing PyTorch with CUDA ({cuda_tag}) for the NVIDIA GPU")
        run_pip("install", "--upgrade", "torch", "torchvision",
            "--index-url", f"https://download.pytorch.org/whl/{cuda_tag}")
    else:
        say("Installing PyTorch (no NVIDIA GPU found - it will be slow)")
        run_pip("install", "--upgrade", "torch", "torchvision")


def download_source(workdir):
    say("Downloading Hunyuan3D-2 source from GitHub")
    zpath = os.path.join(workdir, "hunyuan3d.zip")
    urllib.request.urlretrieve(REPO_ZIP, zpath)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(workdir)
    src = os.path.join(workdir, "Hunyuan3D-2-main")
    if not os.path.isfile(os.path.join(src, "setup.py")):
        raise RuntimeError("Downloaded archive does not look like Hunyuan3D-2")
    return src


def install_package(src):
    say("Installing dependencies (this can take a while)")
    run_pip("install", "-r", os.path.join(src, "requirements.txt"))
    say("Installing the hy3dgen package")
    run_pip("install", "--no-deps", src)
    run_pip("install", "huggingface_hub")


def download_models():
    say(f"Pre-downloading model weights {MODEL_REPO}/{MODEL_SUBFOLDER} (several GB)")
    try:
        from huggingface_hub import snapshot_download
        path = snapshot_download(repo_id=MODEL_REPO, allow_patterns=[f"{MODEL_SUBFOLDER}/*"])
        print(f"   saved in: {path}")
    except Exception as e:
        print(f"   ! could not pre-download ({e}). They will download on first run instead.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--no-models", action="store_true")
    ap.add_argument("--cuda", default="cu124")
    a = ap.parse_args()

    if report() and a.check:
        print("\nAll good - hy3dgen is installed in this Python.")
        return 0
    if a.check:
        print("\nhy3dgen is not installed in this Python. Run again without --check.")
        return 1

    if sys.version_info < (3, 9) or sys.version_info >= (3, 13):
        print("\n! Python 3.10-3.12 is recommended. Other versions may fail to install "
              "some packages (pymeshlab, onnxruntime).")

    ensure_pip()
    ensure_torch(a.cuda)
    with tempfile.TemporaryDirectory() as tmp:
        install_package(download_source(tmp))
    if not a.no_models:
        download_models()

    ok = report()
    if ok:
        print("\nDONE. Restart the 3D server and try the reconstruction again.")
        return 0
    print("\nInstall finished but hy3dgen still fails to import - send this whole output.")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as e:
        print(f"\nFAILED while running: {' '.join(map(str, e.cmd))}\nSend this whole output.")
        sys.exit(1)
