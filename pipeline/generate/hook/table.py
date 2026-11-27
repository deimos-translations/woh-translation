"""The translation table the hook reads, the language block of the language stubs (layouts described in hook.s) and the generated stubs."""

import struct

FNV_OFFSET, FNV_PRIME = 0x811C9DC5, 0x01000193
RUSSIAN_TAG = "tRus"  # internal id of the added button, whatever its language
LANG_CHOSEN, LANG_SELECTOR, LANG_ENGLISH, LANG_OBJECTS = (
    0x10,
    0x20,
    0xF0,
    0xF8,
)  # offsets in the language block
COLUMN, ROW = (
    124.0,
    19.0,
)  # options tab: from the left column of language buttons to the right one; the row height
TURKISH = 9.0
ENGLISH = -1e-6  # equal to 0 for the game; the sign tells `loader` that English was chosen, not left at the default
# the game keeps these strings and releases them (also at exit): the count must never reach 0, which would free our memory
PINNED = 0x40000000


def build_language(base_va, compare_va, clickable_va, swaps, row, folder, name):
    """swaps: [(VA of a game string slot, its Russian text)]; row: where in the right column the Russian button goes, 0 being the
    row of ENGLISH; folder, name: the added language's path and button label. Returns the block's bytes; it must be placed at base_va (16-aligned).

    Everything inside is relative to base_va, so the image can load at any address."""
    texts = [
        folder,
        RUSSIAN_TAG,
        name,
        *dict.fromkeys(text for _, text in swaps),
    ]
    swaps_off = (LANG_OBJECTS + 4 * len(texts) + 7) // 8 * 8
    offset = (swaps_off + 16 * len(swaps) + 15) // 16 * 16
    objects, offsets = bytearray(), {}
    for text in texts:
        chars = text.encode("utf-8")
        offsets[text] = offset + len(objects)
        # RValue {pointer, flags, kind 1 = string}, RefString {chars, refcount, length}; the pointers are set by `loader`
        objects += struct.pack("<QIIQII", 0, 0, 1, 0, PINNED, len(chars) | 0x80000000)
        objects += chars + b"\0"
        objects += b"\0" * (-len(objects) % 16)
    block = bytearray(offset)
    struct.pack_into(
        "<iiIIdi",
        block,
        0,
        compare_va - base_va,
        clickable_va - base_va,
        len(texts),
        len(swaps),
        TURKISH,
        swaps_off,
    )
    struct.pack_into("<4d", block, 0xC0, COLUMN, ROW * row, COLUMN, ROW * row)
    struct.pack_into("<iii", block, 0xE0, *(offsets[text] for text in texts[:3]))
    struct.pack_into("<d", block, LANG_ENGLISH, ENGLISH)
    struct.pack_into(
        f"<{len(texts)}i", block, LANG_OBJECTS, *(offsets[text] for text in texts)
    )
    for n, (slot_va, text) in enumerate(swaps):
        struct.pack_into(
            "<iiQ", block, swaps_off + 16 * n, slot_va - base_va, offsets[text], 0
        )
    return bytes(block + objects)


def english_store(store_va, value_va):
    """The 14 bytes replacing `language = 0` (through rax) with the double at value_va: mov rcx,[value]; mov [rax],rcx;
    and dword [rax+0xc],0 (kind real). rcx and the flags are not used afterwards."""
    load = b"\x48\x8b\x0d" + struct.pack("<i", value_va - (store_va + 7))
    return load + b"\x48\x89\x08" + b"\x83\x60\x0c\x00"


def guard_stub(stub_va, flag_va, block_va, skip_va):
    """Where a `language == 7` guard's JNZ now goes: into the label block when the flag word is set, to its old target otherwise."""
    code = b"\x83\x3d" + struct.pack(
        "<iB", flag_va - (stub_va + 7), 0
    )  # cmp dword [flag], 0
    code += b"\x0f\x85" + struct.pack("<i", block_va - (stub_va + 13))  # jnz block
    code += b"\xe9" + struct.pack("<i", skip_va - (stub_va + 18))  # jmp skip
    return code.ljust(32, b"\xcc")


def fnv1a(data):
    value = FNV_OFFSET
    for byte in data:
        value = ((value ^ byte) * FNV_PRIME) & 0xFFFFFFFF
    return value


def build_table(translations, russian=False):
    """translations: {original text: translated text}; russian: the initial flag word, which `loader` rewrites if it is
    installed. Returns the bytes of the table + keys + texts + string objects.

    Offsets inside are relative to the first byte (g_table), so the blob can sit at any address.
    """
    count = 4
    while count < 2 * max(len(translations), 1):
        count *= 2
    header = 16 + 16 * count
    body = bytearray()
    entries = [None] * count
    for original, translated in translations.items():
        key, text = original.encode("utf-8") + b"\0", translated.encode("utf-8") + b"\0"
        key_off = header + len(body)
        body += key
        text_off = header + len(body)
        body += text
        body += b"\0" * (-(header + len(body)) % 8)
        refstring_off = header + len(body)
        body += struct.pack(
            "<QII", 0, 1, (len(text) - 1) | 0x80000000
        )  # text pointer is filled in by the hook
        slot = fnv1a(key[:-1]) & (count - 1)
        while entries[slot] is not None:
            slot = (slot + 1) & (count - 1)
        entries[slot] = (fnv1a(key[:-1]), key_off, refstring_off, text_off)
    table = struct.pack("<IIII", count - 1, russian, 0, 0)
    for entry in entries:
        table += struct.pack("<IIII", *(entry or (0, 0, 0, 0)))
    return table + bytes(body)


def stub(stub_va, info_va, common_va):
    """lea r10,[info]; jmp common; padded to 16 bytes (addresses are VAs or RVAs of the same base)."""
    lea = b"\x4c\x8d\x15" + struct.pack("<i", info_va - (stub_va + 7))
    jmp = b"\xe9" + struct.pack("<i", common_va - (stub_va + 12))
    return (lea + jmp).ljust(16, b"\xcc")


def info(info_va, original_va, arg_index):
    return struct.pack("<ii", original_va - info_va, arg_index)
