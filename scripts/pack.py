"""构建独立代码包。数据库和凭据通过不同渠道初始化。"""
import argparse
from pathlib import Path
import shutil
import subprocess
import tarfile

from kizashi.version import MODEL_NAME

ROOT = Path(__file__).resolve().parents[1]


def files():
    paths = ["serve.py", "scripts/deploy.sh", "requirements.txt", "requirements.lock.txt",
             "proxy/scheduler.json", "proxy/gen.py", "proxy/local_pool.py", "kizashi/weights/shape.pkl",
             f"kizashi/weights/{MODEL_NAME}.pkl"]
    for folder in ("backend", "kizashi/inference", "scripts"):
        for path in (ROOT / folder).rglob("*.py"):
            if path.parent.name == "ingest" and path.name.startswith("enrich"):
                continue
            paths.append(path.relative_to(ROOT).as_posix())
    paths.extend(["kizashi/__init__.py", "kizashi/version.py", "frontend/dist/index.html"])
    for folder in ("proxy/systemd", "scripts/systemd", "frontend/dist"):
        for path in (ROOT / folder).rglob("*"):
            if path.is_file() and path.suffix in {".timer", ".service", ".sh", ".js", ".css", ".png", ".svg", ".ico", ".webmanifest", ".txt"}:
                paths.append(path.relative_to(ROOT).as_posix())
    for name in sorted(set(paths)):
        path = ROOT / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"文件缺失或为链接 {name}")
        yield name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-build", action="store_true", help="使用本地已构建的前端")
    args = parser.parse_args()
    if not args.skip_build:
        npm = shutil.which("npm")
        if not npm:
            parser.error("请先安装 Node.js 和 npm")
        for cmd in (["ci", "--no-audit", "--no-fund"], ["run", "build"]):
            subprocess.run([npm, *cmd], cwd=ROOT / "frontend", check=True)
    out = ROOT / "cache" / "aniheat.tar.gz"
    out.parent.mkdir(exist_ok=True)
    with tarfile.open(out, "w:gz") as tar:
        for name in files():
            tar.add(ROOT / name, arcname=name, recursive=False)
    print(out)


if __name__ == "__main__":
    main()
