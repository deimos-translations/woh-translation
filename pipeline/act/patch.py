"""Patches worldofhorror.exe to show the translation, without changing any value the game logic uses.

Usage: python -I pipeline/act/patch.py [--game DIR] [--output EXE] [--strings FILE] [--replace-english]   (usually `woh.py build`)

1. Language selection (language_sites.tsv): adds the language of translation/language.toml ("Russian" here and in the code).
2. Combat damage labels (patch_sites.tsv): `DOOM`, `STA`, `REA`, `ALL` replace the labels of the `language == 7` block, which
   Russian also enters; an empty entry shows the English key. Logic literals are untouched.
3. Draw-time translation (draw_hooks.tsv): the text drawing and measuring built-ins get the translation of a string passed whole.
4. `!source|translation` lines: the exe's string objects of the source are swapped too. Refused if the code compares the text
   (usage.tsv, class == logic); copies loaded directly (refs.tsv) cannot be swapped and are reported.

With --replace-english the translation applies whatever is selected: no change 1, label guards removed, and change 4 redirects the
code references instead. Adds `.ruloc` (data) and `.ruhook` (code) with `.pdata` unwind entries; every original byte is verified
before it is changed. Without a strings document the output is an identical copy.
"""

import argparse
import ast
import json
import pathlib
import struct
import sys
from collections import Counter, defaultdict

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [
    str(HERE.parent),
    str(HERE.parent / "generate" / "hook"),
    str(HERE.parent / "reverse"),
]  # -I does not add the script directory
import common
import slotstrings
import table
from common import LABEL_KEYS, SEPARATOR, unescape

IMAGE_BASE = 0x140000000
FILE_ALIGN = 0x200
SECT_ALIGN = 0x1000
DATA_FLAGS, CODE_FLAGS = (
    0xC0000040,
    0x60000020,
)  # initialized data read/write; code execute/read
UNWIND_ALLOC_0x48 = bytes(
    [0x01, 0x04, 0x01, 0x00, 0x04, 0x82, 0x00, 0x00]
)  # prolog `sub rsp,0x48` (4 bytes), one code, padded
HOOK_FUNCTIONS = [
    "common",
    "loader",
    "click",
    "button",
]  # in .text order, as .pdata is sorted by address
LOAD_NINE = bytes.fromhex("48b80000000000002240")  # mov rax, 9.0
STORE_ZERO = bytes.fromhex(
    "c7400c0000000048c70000000000"
)  # mov dword [rax+0xc], 0; mov qword [rax], 0


def align(value, to):
    return (value + to - 1) // to * to


class Pool:
    """Bytes appended to the new data section; hands out VAs. Text is deduplicated."""

    def __init__(self, base_va):
        self.base_va, self.data, self.cache = base_va, bytearray(), {}

    def add(self, text):
        if text not in self.cache:
            self.cache[text] = self.add_bytes(text.encode("utf-8") + b"\0", 1)
        return self.cache[text]

    def add_bytes(self, blob, alignment):
        self.data += b"\0" * (-len(self.data) % alignment)
        va = self.base_va + len(self.data)
        self.data += blob
        return va


def read_translations(path):
    """-> ({source: translation}, sources marked for literal replacement); entries without a translation are left out of both."""
    translations, marked = {}, set()
    with pathlib.Path(path).open(encoding="utf-8", newline="\n") as file:
        for number, raw_line in enumerate(file, 1):
            # CRLF documents: control characters inside strings are escaped, so none is real
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            literal, source, separator, translation = common.parse_entry(line)
            if not separator:
                raise SystemExit(f"{path}:{number}: missing {SEPARATOR}")
            if translation:
                source = unescape(source)
                if source in translations:
                    raise SystemExit(f"{path}:{number}: duplicate {source!r}")
                translations[source] = unescape(translation)
                if literal:
                    marked.add(source)
    return translations, marked


def read_tsv(path):
    with pathlib.Path(path).open(encoding="utf-8", newline="") as file:
        return [line.rstrip("\n").split("\t") for line in file if line.strip()]


def main(src, dst, tables, strings_path=None, replace_english=False):
    """Write the patched exe to dst. Returns False when nothing changed (dst is then an identical copy of src)."""
    data = bytearray(pathlib.Path(src).read_bytes())

    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    opt = pe + 24
    sec_table = opt + struct.unpack_from("<H", data, pe + 20)[0]
    sections = [
        struct.unpack_from("<8sIIII", data, sec_table + 40 * i) for i in range(nsec)
    ]

    def to_offset(va):
        rva = va - IMAGE_BASE
        for _, vsize, vaddr, rsize, rptr in sections:
            if vaddr <= rva < vaddr + max(vsize, rsize):
                return rptr + rva - vaddr
        raise ValueError(f"VA {va:#x} not in any section")

    first_free_rva = max(
        vaddr + align(max(vs, rs), SECT_ALIGN) for _, vs, vaddr, rs, _ in sections
    )
    pool = Pool(
        IMAGE_BASE + first_free_rva
    )  # the data section comes first, so its VAs are known from the start

    def repoint(lea_va, length, expected_hex, target_va, new_va):
        """Rewrite the disp32 of a verified RIP-relative LEA so it loads new_va instead of target_va."""
        off = to_offset(lea_va)
        original = data[off : off + length]
        assert original.hex() == expected_hex, (
            f"LEA {lea_va:#x} bytes differ from the export"
        )
        assert (
            length == 7
            and original[0] in (0x48, 0x4C)
            and original[1] == 0x8D
            and original[2] & 0xC7 == 0x05
        ), f"LEA {lea_va:#x} is not a RIP-relative lea"
        assert (
            lea_va + length + struct.unpack_from("<i", original, 3)[0] == target_va
        ), f"LEA {lea_va:#x} target differs"
        struct.pack_into("<i", data, off + 3, new_va - (lea_va + length))

    def retarget(call_va, expected_hex, old_target_va, new_target_va):
        """Redirect a verified `call rel32`."""
        off = to_offset(call_va)
        original = data[off : off + 5]
        assert original.hex() == expected_hex and original[0] == 0xE8, (
            f"CALL {call_va:#x} bytes differ from the export"
        )
        assert (
            call_va + 5 + struct.unpack_from("<i", original, 1)[0] == old_target_va
        ), f"CALL {call_va:#x} target differs"
        struct.pack_into("<i", data, off + 1, new_target_va - (call_va + 5))

    if not strings_path:
        # a zero-size section makes the image invalid (loader error 193), so add none
        pathlib.Path(dst).write_bytes(data)
        print(f"wrote {dst}: nothing to change, identical to the input")
        return False

    translations, marked = read_translations(strings_path)
    marked -= set(LABEL_KEYS)
    if not replace_english:
        # renames the ENGLISH button, which must keep its name beside the added one
        translations.pop("ENGLISH", None)
        marked.discard("ENGLISH")
    if marked:  # refuse before changing anything
        classes = {}
        for row in read_tsv(tables / "usage.tsv")[1:]:
            classes[ast.literal_eval(row[5])] = row[0]
        compared = sorted(text for text in marked if classes.get(text) == "logic")
        if compared:
            raise SystemExit(
                "marked `!` but compared by the game (usage.tsv: logic), remove the mark:\n"
                + "\n".join(f"  {common.escape(text)}" for text in compared)
            )

    texts = {
        text: translation
        for text, translation in translations.items()
        if text not in LABEL_KEYS
    }
    # first in .ruloc: the flag word that turns the draw hook on follows the mask
    table_va = pool.add_bytes(table.build_table(texts, russian=replace_english), 16)
    swaps = []  # (game string slot VA, Russian text): the loader swaps them

    # battle labels
    guards = []
    if any(translations.get(key) for key in LABEL_KEYS):
        rows = read_tsv(tables / "patch_sites.tsv")
        guards = [row for row in rows if row[0] == "guard"]
        slots = [row for row in rows if row[0] == "slot"]
        if len(guards) != 3 or len(slots) != 12:
            raise SystemExit(
                f"expected 3 guards and 12 slots, got {len(guards)} and {len(slots)}"
            )
        for index, (_, slot, lea, length, expected, literal, _text) in enumerate(slots):
            key = LABEL_KEYS[index % 4]
            label = translations.get(key) or key
            if replace_english:
                repoint(
                    int(lea, 16),
                    int(length),
                    expected,
                    int(literal, 16),
                    pool.add(label),
                )
                continue
            off = to_offset(int(lea, 16))
            assert data[off : off + int(length)].hex() == expected, (
                f"LEA {lea} bytes differ from the export"
            )
            swaps.append((int(slot, 16), label))
        print(
            "labels: "
            + ", ".join(f"{key}={translations.get(key) or key}" for key in LABEL_KEYS)
        )
    else:
        print("labels: all empty, left unchanged")

    # literal replacement of the marked entries (checked above)
    refs = defaultdict(dict)  # literal VA -> {VA of a lea loading it: (length, bytes)}
    copies_of_marked = []  # (literal VA, text)
    if marked:
        for va, from_va, kind, length, hexbytes in read_tsv(tables / "refs.tsv"):
            if (
                kind == "LEA"
            ):  # other kinds are value-propagation entries, not address loads
                refs[int(va, 16)][int(from_va, 16)] = (int(length), hexbytes)
        for va, escaped in read_tsv(tables / "targets.tsv"):
            text = unescape(escaped)
            if text in marked:
                copies_of_marked.append((int(va, 16), text))
    if marked and replace_english:
        loads = Counter()
        for va, text in copies_of_marked:
            for lea, (length, expected) in refs[va].items():
                repoint(lea, length, expected, va, pool.add(texts[text]))
                loads[text] += 1
        print(f"literal: {len(loads)} marked texts, {loads.total()} loads repointed")
        for text in sorted(marked - loads.keys()):
            print(f"  marked, no code copy in this build: {common.escape(text)}")
    elif marked:  # their string objects
        objects = defaultdict(
            list
        )  # literal VA -> [(slot VA, VA of the initializer's lea)]
        for slot, literal, lea, _text in slotstrings.initializers(src):
            objects[literal].append((slot, lea))
        swapped, direct = Counter(), Counter()
        for va, text in copies_of_marked:
            copies = objects.get(va, [])
            swaps += [(slot, texts[text]) for slot, _ in copies]
            swapped[text] += len(copies)
            direct[text] += len(refs[va].keys() - {lea for _, lea in copies})
        print(
            f"literal: {len(+swapped)} marked texts, {swapped.total()} string objects swapped"
        )
        for text in sorted(marked - (+swapped).keys()):
            print(f"  marked, no string object in this build: {common.escape(text)}")
        for text, count in sorted((+direct).items()):
            print(f"  marked, {count} direct loads stay English: {common.escape(text)}")

    sites = defaultdict(list)
    language_va = (
        table_va  # replacing English: the language functions are never reached
    )
    if not replace_english:
        for kind, *fields in read_tsv(tables / "language_sites.tsv"):
            sites[kind].append(fields)
        counts = {kind: len(rows) for kind, rows in sites.items()}
        if counts != {"loader": 2, "button": 1, "compare": 1, "value": 1, "english": 1}:
            raise SystemExit(f"language_sites.tsv: unexpected rows {counts}")
        ((click_va, _, click_hex, compare),) = sites["compare"]
        ((button_va, _, button_hex, clickable),) = sites["button"]
        ((value_va, _, value_hex),) = sites["value"]
        ((english_va, _, english_hex),) = sites["english"]
        compare_va, clickable_va = int(compare, 16), int(clickable, 16)
        # a language button is drawn only if its folder exists: Russian takes the first free row of the right column
        # below POLSKI (row 0). Ukrainian (1) and Turkish (2) are stubs in the exe, whose folders the current game lacks
        folder = common.ADDED.as_posix()
        stubs = ("language/ukrLanguage", "language/turLanguage")
        game = pathlib.Path(src).parent
        button_row = next(
            (
                row
                for row, stub in enumerate(stubs, 1)
                if stub.casefold() == folder.casefold() or not (game / stub).is_dir()
            ),
            3,
        )
        # the added language in a stub's folder would also show the stub's own button: point its path nowhere
        stub = next((s for s in stubs if s.casefold() == folder.casefold()), None)
        if stub:
            copies = [row for row in slotstrings.initializers(src) if row[3] == stub]
            if not copies:
                raise SystemExit(f"no startup string {stub} to hide the game's own button")
            nowhere = pool.add("language/?")  # not a valid Windows name: never exists
            for _slot, literal, lea, _text in copies:
                off = to_offset(lea)
                repoint(lea, 7, data[off : off + 7].hex(), literal, nowhere)
        language_va = pool.add_bytes(b"", 16)
        pool.add_bytes(
            table.build_language(
                language_va,
                compare_va,
                clickable_va,
                swaps,
                button_row,
                folder,
                common.ADDED_NAME,
            ),
            16,
        )
    unwind_va = pool.add_bytes(UNWIND_ALLOC_0x48, 4)
    hook_sites = read_tsv(tables / "draw_hooks.tsv")
    print(
        f"hook: {len(texts)} texts in the table, {len(hook_sites)} built-ins hooked, {len(swaps)} string swaps"
    )

    last_end = max(rptr + rsize for _, _, _, rsize, rptr in sections)
    header_off = sec_table + 40 * nsec
    first_raw = min(rptr for *_, rptr in sections)
    assert header_off + 40 * 2 <= first_raw and last_end == len(data), (
        "no header room or trailing data"
    )

    data_rva, data_size = first_free_rva, len(pool.data)
    code_rva = data_rva + align(data_size, SECT_ALIGN)
    code_va = IMAGE_BASE + code_rva
    meta = json.loads((tables / "hook.json").read_text())
    symbols = meta["symbols"]
    code = bytearray((tables / "hook.bin").read_bytes())
    for name in HOOK_FUNCTIONS:
        assert code[symbols[name] : symbols[name] + 4] == b"\x48\x83\xec\x48", (
            "UNWIND_ALLOC_0x48 describes a prolog of exactly `sub rsp,0x48`"
        )
    data_symbols = {"g_table": table_va, "g_lang": language_va}
    for reloc in meta["relocations"]:
        assert reloc["symbol"] in data_symbols, (
            f"unresolved hook symbol {reloc['symbol']}"
        )
        struct.pack_into(
            "<i",
            code,
            reloc["offset"],
            data_symbols[reloc["symbol"]] - (code_va + reloc["offset"] + 4),
        )

    def append(blob):
        """Add generated code at the next 16-byte boundary and return its VA."""
        code.extend(b"\xcc" * (-len(code) % 16))
        va = code_va + len(code)
        code.extend(blob)
        return va

    # draw hooks: a stub per built-in, then their infos
    stubs_va = append(b"")
    infos_va = stubs_va + 16 * len(hook_sites)
    stubs, infos = bytearray(), bytearray()
    for n, (_name, arg_index, lea, length, expected, function) in enumerate(hook_sites):
        original_va = int(function, 16)
        stub_va, info_va = stubs_va + 16 * n, infos_va + 8 * n
        stubs += table.stub(stub_va, info_va, code_va + symbols["common"])
        infos += table.info(info_va, original_va, int(arg_index))
        repoint(int(lea, 16), int(length), expected, original_va, stub_va)
    code += stubs + infos

    # language loaders: a stub per site passes its English folder slot
    for call_va, _, call_hex, lea_va, length, lea_hex, english in sites["loader"]:
        stub_va = append(bytes(16))
        code[-16:] = table.stub(stub_va, int(english, 16), code_va + symbols["loader"])
        retarget(int(call_va, 16), call_hex, compare_va, stub_va)
        repoint(
            int(lea_va, 16),
            int(length),
            lea_hex,
            int(english, 16),
            language_va + table.LANG_SELECTOR,
        )

    # options tab
    if not replace_english:
        retarget(int(click_va, 16), click_hex, compare_va, code_va + symbols["click"])
        retarget(
            int(button_va, 16), button_hex, clickable_va, code_va + symbols["button"]
        )
        value_va = int(value_va, 16)
        off = to_offset(value_va)
        assert data[off : off + 10].hex() == value_hex == LOAD_NINE.hex(), (
            f"MOV {value_va:#x} bytes differ"
        )
        data[off : off + 10] = (  # mov rax, [the value `click` chose]; nop
            b"\x48\x8b\x05"
            + struct.pack("<i", language_va + table.LANG_CHOSEN - (value_va + 7))
            + b"\x90" * 3
        )
        english_va = int(english_va, 16)
        off = to_offset(english_va)
        assert data[off : off + 14].hex() == english_hex == STORE_ZERO.hex(), (
            f"MOV {english_va:#x} bytes differ"
        )
        data[off : off + 14] = table.english_store(
            english_va, language_va + table.LANG_ENGLISH
        )

    # label guards
    for _, address, length, expected, _ in guards:
        guard_va = int(address, 16)
        off = to_offset(guard_va)
        original = data[off : off + int(length)]
        assert original.hex() == expected and original[:2] == b"\x0f\x85", (
            f"guard {address} bytes differ"
        )
        if replace_english:  # every language runs the label block
            data[off : off + int(length)] = b"\x90" * int(length)
            continue
        skip_va = guard_va + 6 + struct.unpack_from("<i", original, 2)[0]
        stub_va = append(bytes(32))
        code[-32:] = table.guard_stub(stub_va, table_va + 4, guard_va + 6, skip_va)
        struct.pack_into("<i", data, off + 2, stub_va - (guard_va + 6))

    # headers
    def add_section(index, name, virtual_size, rva, raw_ptr, flags):
        raw_size = align(virtual_size, FILE_ALIGN)
        data[header_off + 40 * index : header_off + 40 * index + 40] = struct.pack(
            "<8sIIIIIIHHI",
            name,
            virtual_size,
            rva,
            raw_size,
            raw_ptr,
            0,
            0,
            0,
            0,
            flags,
        )
        return raw_size

    data_raw = add_section(0, b".ruloc", data_size, data_rva, last_end, DATA_FLAGS)
    code_raw = add_section(
        1, b".ruhook", len(code), code_rva, last_end + data_raw, CODE_FLAGS
    )
    body = bytes(pool.data) + b"\0" * (data_raw - data_size)
    body += bytes(code) + b"\0" * (code_raw - len(code))
    size_of_image = code_rva + align(len(code), SECT_ALIGN)

    # unwind entries so an exception passing through an added function can be unwound: append to .pdata, which sorts by address
    entries = b"".join(
        struct.pack(
            "<III",
            code_rva + symbols[name],
            code_rva + symbols[name + "_end"],
            unwind_va - IMAGE_BASE,
        )
        for name in HOOK_FUNCTIONS
    )
    dir_off = opt + 112 + 3 * 8
    pdata_rva, pdata_size = struct.unpack_from("<II", data, dir_off)
    for index, (_, vsize, vaddr, rsize, rptr) in enumerate(sections):
        if vaddr == pdata_rva:
            assert pdata_size + len(entries) <= rsize and vsize + len(entries) <= align(
                vsize, SECT_ALIGN
            ), ".pdata has no room"
            assert (
                struct.unpack_from("<I", data, rptr + pdata_size - 12)[0] < code_rva
            ), ".pdata is not sorted below the hook"
            data[rptr + pdata_size : rptr + pdata_size + len(entries)] = entries
            struct.pack_into(
                "<I", data, sec_table + 40 * index + 8, vsize + len(entries)
            )  # VirtualSize
            break
    else:
        raise SystemExit("exception directory is not inside any section")
    struct.pack_into("<I", data, dir_off + 4, pdata_size + len(entries))

    struct.pack_into("<H", data, pe + 6, nsec + 2)
    struct.pack_into("<I", data, opt + 56, size_of_image)
    data += body
    pathlib.Path(dst).write_bytes(data)
    print(
        f"wrote {dst}: .ruloc at RVA {data_rva:#x} ({data_size} bytes), .ruhook at RVA {code_rva:#x} ({len(code)} bytes)"
    )
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--game", help="game folder (default: the Steam install)")
    parser.add_argument(
        "--output", type=pathlib.Path, default=common.OUTPUT / common.EXE
    )
    parser.add_argument(
        "--strings", type=pathlib.Path, default=common.TRANSLATION / "exe_strings.txt"
    )
    parser.add_argument(
        "--replace-english",
        action="store_true",
        help="translate over English instead of adding a language",
    )
    arguments = parser.parse_args()
    game = common.game_dir(arguments.game)
    common.require_pristine_game(game)
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    if main(
        game / common.EXE,
        arguments.output,
        common.cache_dir(game) / "out",
        arguments.strings,
        arguments.replace_english,
    ):
        common.record_produced(
            arguments.output
        )  # an identical copy is the original game file, not our output
