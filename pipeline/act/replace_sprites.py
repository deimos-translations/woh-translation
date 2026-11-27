"""Replaces sprite frames (<sprite>_<frame>.png) and font atlases (<font>.png) in data.win through replace_sprites.csx.

Unknown sprites and frames are skipped with a message. A frame must be the padded bounding box of the original (as exported) and a
font the size of its atlas, otherwise the run fails.

Usage:
  python -I pipeline/act/replace_sprites.py [--images DIR] [--fonts DIR] [--data DATA.WIN] [--out OUT.WIN] [--utmt UndertaleModCli.exe]
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # -I does not add the script directory
import common


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--images",
        type=Path,
        default=common.ROOT / "img" / "translation",
        help="folder of <sprite>_<frame>.png files",
    )
    parser.add_argument(
        "--fonts",
        type=Path,
        default=common.ROOT / "img" / "translation" / "font",
        help="folder of <font>.png atlases",
    )
    parser.add_argument(
        "--data",
        type=Path,
        default=common.STEAM / common.DATA_WIN,
        help="data.win to read",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=common.OUTPUT / common.DATA_WIN,
        help="modified data.win to write",
    )
    parser.add_argument(
        "--utmt",
        help="UndertaleModCli executable (default: common.utmt_command())",
    )
    args = parser.parse_args()

    if not args.images.is_dir():
        sys.exit(f"Image folder not found: {args.images}")
    if not args.fonts.is_dir():
        sys.exit(f"Font folder not found: {args.fonts}")

    common.require_pristine(args.data)
    args.out.parent.mkdir(parents=True, exist_ok=True)

    env = {
        **os.environ,
        "WOH_IN": str(args.images.resolve()),
        "WOH_FONTS": str(args.fonts.resolve()),
    }
    subprocess.run(
        [
            *([args.utmt] if args.utmt else common.utmt_command()),
            "load",
            str(args.data.resolve()),
            "-s",
            str(HERE / "replace_sprites.csx"),
            "-o",
            str(args.out.resolve()),
            "-f",
        ],
        env=env,
        check=True,
    )
    common.record_produced(args.out)


if __name__ == "__main__":
    main()
