"""Runs the patched exe's own hook stubs, table and code (not the game) against a fake built-in.

Usage: python -I pipeline/check/check_patched.py <patched exe> <exe_strings.txt> <draw_hooks.tsv> <hook.json>
       <language_sites.tsv> <patch_sites.tsv>   (Windows only)

Checks every hooked built-in, where the language sites and label guards lead, and the `.pdata` unwind entries. A --replace-english
build has no language sites and no guards.
"""

import ctypes
import json
import pathlib
import struct
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parent.parent)
)  # -I does not add the script directory
import common
import test_hook

IMAGE_BASE = 0x140000000


def main(exe_path, strings_path, hooks_path, meta_path, language_path, patch_path):
    data = pathlib.Path(exe_path).read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    opt = pe + 24
    sections = common.pe_sections(data)
    failures = []

    def check(name, condition, detail=""):
        print(
            ("ok   " if condition else "FAIL ")
            + name
            + ("" if condition else f" {detail}")
        )
        if not condition:
            failures.append(name)

    def to_offset(rva):
        for vsize, base, rsize, raw in sections.values():
            if base <= rva < base + max(vsize, rsize):
                return raw + rva - base
        raise ValueError(hex(rva))

    translations = {}
    with pathlib.Path(strings_path).open(encoding="utf-8", newline="") as file:
        for line in file:
            _literal, source, _, translation = common.parse_entry(line.rstrip("\r\n"))
            if translation and source not in common.LABEL_KEYS:
                translations[common.unescape(source)] = common.unescape(translation)
    assert translations, "the document has no hook translations"

    meta = json.loads(pathlib.Path(meta_path).read_text())
    dvsize, drva, _, draw = sections[".ruloc"]
    cvsize, crva, _, craw = sections[".ruhook"]
    span = crva + cvsize - drva
    region = kernel_alloc(span + 0x1000)
    ctypes.memmove(region, data[draw : draw + dvsize], dvsize)
    ctypes.memmove(region + (crva - drva), data[craw : craw + cvsize], cvsize)
    flag = region + 4  # the table is the first thing in .ruloc
    replaces_english = data[draw + 4] == 1
    ctypes.memmove(flag, struct.pack("<I", 1), 4)
    fake_off = span + 0x100
    double = test_hook.build_double()
    ctypes.memmove(region + fake_off, double, len(double))
    cap = region + fake_off + len(double) - 80

    with pathlib.Path(hooks_path).open(encoding="utf-8") as file:
        rows = [line.rstrip("\n").split("\t") for line in file if line.strip()]
    check("16 hooked built-ins", len(rows) == 16)
    strings = test_hook.Strings()
    prototype = ctypes.CFUNCTYPE(
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
    )
    sample = next(iter(translations))

    def run(address, args):
        raw = (ctypes.c_char * (16 * 4))()
        for n, (value, kind) in enumerate(args):
            struct.pack_into("<QII", raw, 16 * n, value, 0, kind)
        result = prototype(address)(1, 2, 3, len(args), ctypes.addressof(raw))
        return (
            result,
            struct.unpack("<10Q", ctypes.string_at(cap, 80)),
            [struct.unpack_from("<QII", raw, 16 * n) for n in range(len(args))],
        )

    for name, arg_text, lea, length, _expected, function in rows:
        arg_index = int(arg_text)
        lea_off = to_offset(int(lea, 16) - IMAGE_BASE)
        disp = struct.unpack_from("<i", data, lea_off + 3)[0]
        stub_rva = int(lea, 16) - IMAGE_BASE + int(length) + disp
        check(
            f"{name}: lea now points into .ruhook",
            crva <= stub_rva < crva + cvsize,
            hex(stub_rva),
        )
        stub_off = stub_rva - drva
        stub = ctypes.string_at(region + stub_off, 12)
        info_rva = stub_rva + 7 + struct.unpack_from("<i", stub, 3)[0]
        check(
            f"{name}: stub shape (lea r10 / jmp common)",
            stub[:3] == b"\x4c\x8d\x15" and stub[7] == 0xE9,
        )
        orig_rva_stored = struct.unpack_from(
            "<i", ctypes.string_at(region + (info_rva - drva), 8), 0
        )[0]
        check(
            f"{name}: info points at the original function {function}",
            info_rva + orig_rva_stored == int(function, 16) - IMAGE_BASE,
        )
        check(
            f"{name}: text argument index",
            struct.unpack_from(
                "<i", ctypes.string_at(region + (info_rva - drva), 8), 4
            )[0]
            == arg_index,
        )
        # test only: redirect the info to the fake built-in
        ctypes.memmove(
            region + (info_rva - drva),
            struct.pack("<i", fake_off - (info_rva - drva)),
            4,
        )

        for text, expect in (
            (sample, translations[sample]),
            ("zzz not in the table", None),
        ):
            ref = strings.make(text)
            args = [(0, 0)] * arg_index + [(ref, 1)]
            result, captured, after = run(region + stub_off, args)
            seen = test_hook.Strings.read(captured[arg_index])
            check(
                f"{name}: {'translated' if expect else 'untouched'} text",
                seen == (expect or text)
                and after[arg_index][0] == ref
                and result == 0x1234,
                seen,
            )
        _, captured, after = run(region + stub_off, [(0, 0)] * arg_index + [(0, 0)])
        check(f"{name}: non-string untouched", after[arg_index][2] == 0)
        ctypes.memmove(flag, struct.pack("<I", 0), 4)
        ref = strings.make(sample)
        _, captured, _ = run(region + stub_off, [(0, 0)] * arg_index + [(ref, 1)])
        check(f"{name}: English selected, untouched", captured[arg_index] == ref)
        ctypes.memmove(flag, struct.pack("<I", 1), 4)

    symbols = meta["symbols"]

    def target(va, opcode_length, length):
        """RVA a rip-relative instruction of the patched exe refers to."""
        rva = va - IMAGE_BASE
        disp = struct.unpack_from("<i", data, to_offset(rva) + opcode_length)[0]
        return rva + length + disp

    def rows_of(path):
        with pathlib.Path(path).open(encoding="utf-8") as file:
            return [line.rstrip("\n").split("\t") for line in file if line.strip()]

    for kind, *fields in [] if replaces_english else rows_of(language_path):
        va = int(fields[0], 16)
        if kind == "loader":
            stub_rva = target(va, 1, 5)
            stub = data[to_offset(stub_rva) : to_offset(stub_rva) + 12]
            check(
                f"loader {va:#x}: through a stub into `loader` with the English slot",
                crva <= stub_rva < crva + cvsize
                and stub_rva + 7 + struct.unpack_from("<i", stub, 3)[0]
                == int(fields[6], 16) - IMAGE_BASE
                and stub_rva + 12 + struct.unpack_from("<i", stub, 8)[0]
                == crva + symbols["loader"],
            )
            selector = target(int(fields[3], 16), 3, 7)
            check(
                f"loader {va:#x}: folder read from .ruloc",
                drva <= selector < drva + dvsize,
            )
        elif kind == "compare":
            check(
                "click compare retargeted", target(va, 1, 5) == crva + symbols["click"]
            )
        elif kind == "button":
            check(
                "button call retargeted", target(va, 1, 5) == crva + symbols["button"]
            )
        elif kind == "english":
            offset = to_offset(va - IMAGE_BASE)
            stored = target(va, 3, 7)
            check(
                "ENGLISH button stores the negative value",
                data[offset : offset + 3] == b"\x48\x8b\x0d"
                and data[offset + 7 : offset + 14] == b"\x48\x89\x08\x83\x60\x0c\x00"
                and struct.unpack_from("<d", data, to_offset(stored))[0] == -1e-6,
            )
        elif kind == "value":
            offset = to_offset(va - IMAGE_BASE)
            chosen = target(va, 3, 7)
            check(
                "language value loaded from .ruloc",
                data[offset : offset + 3] == b"\x48\x8b\x05"
                and data[offset + 7 : offset + 10] == b"\x90" * 3
                and struct.unpack_from("<d", data, to_offset(chosen))[0] == 9.0,
            )
    for kind, address, *_ in rows_of(patch_path):
        if kind != "guard":
            continue
        va = int(address, 16)
        if replaces_english:
            offset = to_offset(va - IMAGE_BASE)
            check(f"guard {address}: removed", data[offset : offset + 6] == b"\x90" * 6)
            continue
        stub_rva = target(va, 2, 6)
        stub = data[to_offset(stub_rva) : to_offset(stub_rva) + 18]
        check(
            f"guard {address}: stub tests the flag and enters the block",
            crva <= stub_rva < crva + cvsize
            and stub_rva + 7 + struct.unpack_from("<i", stub, 2)[0] == drva + 4
            and stub_rva + 13 + struct.unpack_from("<i", stub, 9)[0]
            == va - IMAGE_BASE + 6,
        )

    # unwind entries: last in .pdata, sorted after the previous entry, describing `sub rsp,0x48`
    functions = ["common", "loader", "click", "button"]
    dir_rva, dir_size = struct.unpack_from("<II", data, opt + 112 + 3 * 8)
    base = to_offset(dir_rva) + dir_size - 12 * len(functions)
    previous, *entries = (
        struct.unpack_from("<III", data, base - 12 + 12 * i)
        for i in range(len(functions) + 1)
    )
    check("unwind entries: sorted after the previous entry", previous[0] < crva)
    for name, entry in zip(functions, entries, strict=True):
        check(
            f"unwind entry covers {name}",
            entry[:2] == (crva + symbols[name], crva + symbols[name + "_end"]),
        )
        unwind = data[to_offset(entry[2]) : to_offset(entry[2]) + 8]
        check(
            f"unwind info of {name}: version 1, prolog 4, 1 code, ALLOC_SMALL",
            unwind == bytes([1, 4, 1, 0, 4, 0x82, 0, 0]),
            unwind.hex(),
        )
    print("\nALL PASSED" if not failures else f"\n{len(failures)} FAILED")
    return 1 if failures else 0


def kernel_alloc(size):
    address = test_hook.kernel32.VirtualAlloc(None, size, 0x3000, 0x40)
    assert address
    return address


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:7]))
