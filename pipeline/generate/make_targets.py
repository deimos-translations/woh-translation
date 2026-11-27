"""Builds targets.tsv (every code-referenced copy of every translatable string) for the analyzed build.

Usage: python -I pipeline/generate/make_targets.py <pool_strings.tsv> <exe_strings.txt> <patch_sites.tsv> <targets.tsv>

pool_strings.tsv (ExportPoolStrings.java) is code-reference driven: it also finds copies a byte search misses (after binary data or
inside a longer literal).

Translatable: the document's sources plus every other referenced text except `gml_*` and asset names, texts without a letter,
invalid UTF-8, texts containing "debug", and the damage keys and labels patch.py handles itself.
Output: `<hex VA>\t<text escaped as in the document>`. Document texts without a code reference are reported.
"""

import collections
import pathlib
import re
import sys

sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parent.parent)
)  # -I does not add the script directory
from common import LABEL_KEYS, escape, parse_entry, unescape, unescape_pool


# Names of in-game assets (objects, events, items, spells, cards, quests) that code looks up by name; not displayed text.
ASSET_PREFIX = re.compile(r"(?:enm_|nenm_|fol_|o_|evt_|itm_|spl_|stat_|card_|cardgod_|treat_|ending_|upg_|q\d{3}_)")


def is_addable(text):
    """Engine symbol names (`gml_*`), in-game asset names, texts without any letter (digits, symbols only), texts
    with a replacement character (bytes that are not valid UTF-8, decoded by ExportPoolStrings.java) and debug texts
    (containing "debug", any case) are left out."""
    return (
        not text.startswith("gml_")
        and not ASSET_PREFIX.match(text)
        and "�" not in text
        and "debug" not in text.lower()
        and bool(re.search(r"[^\W\d_]", text))
    )


def label_literals(patch_sites_path):
    """The literals patch.py repoints itself (the label slots' Polish text); translating them here would collide."""
    return {
        line.split("\t")[6].rstrip("\n")
        for line in pathlib.Path(patch_sites_path).open(encoding="utf-8")
        if line.startswith("slot\t")
    }


def main(pool_path, document_path, patch_sites_path, targets_path):
    pool = []  # (VA, text) in address order
    with pathlib.Path(pool_path).open(encoding="utf-8", newline="") as file:
        for line in file:
            va, text, _count = line.rstrip("\n").split("\t")
            pool.append((va, unescape_pool(text)))

    excluded = set(LABEL_KEYS) | label_literals(patch_sites_path)
    wanted = {}  # insertion-ordered set: the document's order is the order of earlier target lists
    document = pathlib.Path(document_path)
    if document.exists():
        with pathlib.Path(document).open(encoding="utf-8", newline="") as file:
            for line in file:
                text = unescape(parse_entry(line.rstrip("\r\n"))[1])
                if text not in excluded:
                    wanted[text] = None

    added = []
    for _va, text in pool:
        if text not in wanted and text not in excluded and is_addable(text):
            wanted[text] = None
            added.append(text)

    copies = collections.defaultdict(list)
    for va, text in pool:
        if text in wanted:
            copies[text].append(va)

    lines = [f"{va}\t{escape(text)}\n" for text in wanted for va in copies[text]]
    with pathlib.Path(targets_path).open("w", encoding="utf-8", newline="") as out:
        out.writelines(lines)

    missing = [text for text in wanted if not copies[text]]
    print(
        f"{len(wanted) - len(missing)} texts with code-referenced copies, {len(lines)} copies, {len(added)} added from code references"
    )
    for text in missing:
        print(f"  no code reference: {text!a}")


if __name__ == "__main__":
    main(*sys.argv[1:5])
