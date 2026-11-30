"""Build the optional matching library with GCC or Clang on x86-64."""

import argparse
import os
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default=os.environ.get("CXX", "g++"))
    parser.add_argument("--name", default="matching")
    parser.add_argument("--arch", default="native")
    parser.add_argument("--lto", action="store_true")
    parser.add_argument("--prefetch", action="store_true")
    parser.add_argument("--unroll", action="store_true")
    parser.add_argument("--profile", choices=("generate", "use"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    directory = root / "build" / "native"
    directory.mkdir(parents=True, exist_ok=True)
    if Path(args.name).name != args.name:
        parser.error("--name must be a basename")
    file = directory / (args.name + (".dll" if os.name == "nt" else ".so"))
    flags = ["-std=c++20", "-O3", "-g", "-DNDEBUG", f"-march={args.arch}", "-shared"]
    if os.name == "nt":
        flags.append("-static")
    else:
        flags.append("-fPIC")
    if args.lto:
        flags.append("-flto")
    if args.prefetch:
        flags.append("-DQB_PREFETCH")
    if args.unroll:
        flags.append("-DQB_UNROLL")
    if args.profile:
        flags.append(f"-fprofile-{args.profile}")
    subprocess.run([args.compiler, *flags, str(root / "native" / "engine.cpp"), "-o", str(file)],
                   cwd=directory, check=True)
    print(file)


if __name__ == "__main__":
    main()
