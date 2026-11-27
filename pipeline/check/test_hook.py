"""Native test of the real built hook against a fake built-in function. Runs only this test code.

Usage: python -I pipeline/check/test_hook.py   (Windows only, clang on PATH; builds the hook and its test stand-in, runs them in executable memory)
"""

import ctypes
import pathlib
import random
import struct
import sys
import tempfile

if sys.platform != "win32":
    print("skipped: the hook is Microsoft x64 code and needs Windows")
    sys.exit(0)

HERE = pathlib.Path(__file__).resolve().parent.parent / "generate" / "hook"
sys.path.insert(0, str(HERE))
import table

import build

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.VirtualAlloc.restype = ctypes.c_void_p
kernel32.VirtualAlloc.argtypes = [
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_uint32,
    ctypes.c_uint32,
]

STRING, NUMBER = 1, 0
LANGUAGE_OFF = 0x20000  # g_lang in the test region
COMPARE = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_double, ctypes.c_int
)
CLICKABLE = ctypes.CFUNCTYPE(
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_void_p,
)
RUSSIAN_VALUE = 1e-6


def assemble(source):
    with tempfile.TemporaryDirectory() as tmp:
        obj = pathlib.Path(tmp) / "t.obj"
        build.assemble(source, obj)
        return build.read_coff_text(obj)


def build_double():
    text, relocations, _ = assemble(HERE / "hook_test.s")
    assert not relocations
    return text


class Rig:
    """hook + stubs + fake builtin + table, copied into one executable region (position independent)."""

    def __init__(self, translations, arg_indices=(0, 2)):
        hook, relocations, self.symbols = assemble(HERE / "hook.s")
        self.double = build_double()
        self.base = kernel32.VirtualAlloc(None, 0x40000, 0x3000, 0x40)
        assert self.base
        self.table_off, self.double_off = 0x10000, 0x8000
        blob = bytearray(0x40000)
        hook = bytearray(hook)
        targets = {"g_table": self.table_off, "g_lang": LANGUAGE_OFF}
        for reloc in relocations:
            struct.pack_into(
                "<i",
                hook,
                reloc["offset"],
                targets[reloc["symbol"]] - (reloc["offset"] + 4),
            )
        blob[0 : len(hook)] = hook
        blob[self.double_off : self.double_off + len(self.double)] = self.double
        self.cap = self.base + self.double_off + len(self.double) - 80
        data = table.build_table(translations, russian=True)
        blob[self.table_off : self.table_off + len(data)] = data
        self.stubs = {}
        for n, index in enumerate(arg_indices):
            stub_off, info_off = 0x2000 + 16 * n, 0x3000 + 8 * n
            blob[stub_off : stub_off + 16] = table.stub(stub_off, info_off, 0)
            blob[info_off : info_off + 8] = table.info(info_off, self.double_off, index)
            self.stubs[index] = self.base + stub_off
        ctypes.memmove(self.base, bytes(blob), len(blob))
        self.fn = ctypes.CFUNCTYPE(
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
        )

    def invoke(self, address, args, argc=None):
        """args: list of (value, kind). Returns (return value, captured, args array bytes after the call)."""
        raw = (ctypes.c_char * (16 * max(len(args), 1)))()
        for n, (value, kind) in enumerate(args):
            struct.pack_into("<QII", raw, 16 * n, value, 0, kind)
        result = self.fn(address)(
            0xAAA0,
            0x11,
            0x22,
            len(args) if argc is None else argc,
            ctypes.addressof(raw),
        )
        captured = ctypes.string_at(self.cap, 80)
        return (
            result,
            struct.unpack("<10Q", captured),
            [struct.unpack_from("<QII", raw, 16 * n) for n in range(len(args))],
            ctypes.addressof(raw),
        )

    def call(self, index, args, argc=None):
        return self.invoke(self.stubs[index], args, argc)


class Strings:
    """Keeps game-style string objects (RefString) alive for the duration of the test."""

    def __init__(self):
        self.keep = []

    def make(self, text):
        chars = ctypes.create_string_buffer(text.encode("utf-8"))
        ref = (ctypes.c_char * 16)()
        struct.pack_into(
            "<QII", ref, 0, ctypes.addressof(chars), 1, len(text.encode()) | 0x80000000
        )
        self.keep += [chars, ref]
        return ctypes.addressof(ref)

    @staticmethod
    def read(ref_address):
        pointer = struct.unpack("<Q", ctypes.string_at(ref_address, 8))[0]
        return ctypes.string_at(pointer).decode("utf-8")


def number(value):
    """An RValue holding a real; returns the ctypes buffer (its address is the RValue pointer)."""
    raw = (ctypes.c_char * 16)()
    struct.pack_into("<dII", raw, 0, value, 0, NUMBER)
    return raw


def language_checks(strings, check):
    """The real loader, click and button code against a fake compare and clickable_text; the guard stub against two returns."""
    rig = Rig({"PREP": "ПОДГ"})
    base, keep = rig.base, []

    def rvalue(address):
        value, _flags, kind = struct.unpack("<QII", ctypes.string_at(address, 16))
        return value, kind

    def text(address):
        value, kind = rvalue(address)
        assert kind == STRING, kind
        return Strings.read(value)

    def real(address):
        return struct.unpack("<d", ctypes.string_at(address, 8))[0]

    def compare(first, second, epsilon, _zero):
        if rvalue(first)[1] == STRING:
            return 0 if text(first) == text(second) else 1
        difference = real(first) - real(second)
        return 0 if abs(difference) <= epsilon else (1 if difference > 0 else -1)

    calls = []

    def clickable(_self, _other, result, argc, args):
        pointers = struct.unpack(f"<{argc}Q", ctypes.string_at(args, 8 * argc))
        values = [text(p) if rvalue(p)[1] == STRING else real(p) for p in pointers]
        calls.append((result, pointers, values))
        return 0x1000 + len(calls)

    def far_jump(offset, callback):
        """The callbacks may be further than rel32 away: a jump inside the region."""
        keep.append(callback)
        address = ctypes.cast(callback, ctypes.c_void_p).value
        code = b"\x48\xb8" + struct.pack("<Q", address) + b"\xff\xe0"
        ctypes.memmove(base + offset, code, len(code))
        return base + offset

    compare_va = far_jump(0x4000, COMPARE(compare))
    clickable_va = far_jump(0x4020, CLICKABLE(clickable))

    # game string slots: RValue with the original RefString; one swapped slot, one folder slot
    slot_va, english_va = base + 0x5000, base + 0x5010
    original, english = strings.make("rolled"), strings.make("language/engLanguage")
    ctypes.memmove(slot_va, struct.pack("<QII", original, 0, STRING), 16)
    ctypes.memmove(english_va, struct.pack("<QII", english, 0, STRING), 16)
    block = table.build_language(
        base + LANGUAGE_OFF, compare_va, clickable_va, [(slot_va, "выпало")],
        row=1,
        folder="language/rusLanguage",
        name="РУССКИЙ",
    )
    ctypes.memmove(base + LANGUAGE_OFF, block, len(block))
    stub = table.stub(0x6000, 0x5010, rig.symbols["loader"])
    ctypes.memmove(base + 0x6000, stub, len(stub))
    load = COMPARE(base + 0x6000)
    zero = number(0.0)
    selector = base + LANGUAGE_OFF + table.LANG_SELECTOR
    flag = base + rig.table_off + 4

    for value, russian, equal in (
        (table.ENGLISH, False, True),  # before any swap
        (0.0, True, True),  # the game's default
        (RUSSIAN_VALUE, True, True),  # again: the saved original must survive
        (7.0, False, False),
        (RUSSIAN_VALUE, True, True),
        (table.ENGLISH, False, True),
    ):
        ctypes.memset(selector, 0, 16)
        language = number(value)
        result = load(ctypes.addressof(language), ctypes.addressof(zero), 1e-5, 0)
        name = f"loader, language {value!r}"
        check(f"{name}: compare result", (result == 0) == equal, result)
        check(
            f"{name}: flag",
            ctypes.string_at(flag, 4) == struct.pack("<I", russian),
        )
        folder = "language/rusLanguage" if russian else "language/engLanguage"
        if equal:
            check(f"{name}: folder", text(selector) == folder)
        else:
            check(
                f"{name}: folder not chosen",
                ctypes.string_at(selector, 16) == bytes(16),
            )
        check(
            f"{name}: string slot",
            text(slot_va) == ("выпало" if russian else "rolled")
            and (russian or rvalue(slot_va)[0] == original),
        )

    # click: runs after a loader call has filled in the strings
    click = COMPARE(base + rig.symbols["click"])
    turkish = (ctypes.c_char * 16)()
    struct.pack_into("<QII", turkish, 0, strings.make("tTur"), 0, STRING)
    chosen = base + LANGUAGE_OFF + table.LANG_CHOSEN
    for pressed, equal, value in (
        ("tTur", True, 9.0),
        ("tRus", True, RUSSIAN_VALUE),
        ("tUkr", False, None),
        ("tTur", True, 9.0),
    ):
        thing = (ctypes.c_char * 16)()
        struct.pack_into("<QII", thing, 0, strings.make(pressed), 0, STRING)
        result = click(ctypes.addressof(thing), ctypes.addressof(turkish), 1e-5, 0)
        check(f"click {pressed}: compare result", (result == 0) == equal, result)
        if equal:
            check(
                f"click {pressed}: stored language", real(chosen) == value, real(chosen)
            )

    # button: the game's arguments x1, y1, x2, y2, tag, colour, alpha, label
    label = (ctypes.c_char * 16)()
    struct.pack_into("<QII", label, 0, strings.make("ENGLISH"), 0, STRING)
    arguments = [number(v) for v in (6.0, 48.0, 120.0, 65.0)]
    arguments += [turkish, number(1.0), number(2.0), label]
    pointers = (ctypes.c_uint64 * 8)(*(ctypes.addressof(a) for a in arguments))
    before = bytes(pointers)
    returned = CLICKABLE(base + rig.symbols["button"])(
        0x11, 0x22, 0x33, 8, ctypes.addressof(pointers)
    )
    check("button: two buttons drawn", len(calls) == 2, len(calls))
    if len(calls) == 2:
        first, second = calls
        check(
            "button: English call unchanged",
            first[0] == 0x33
            and first[1] == tuple(pointers)
            and bytes(pointers) == before,
        )
        check(
            "button: Russian one in the right column",
            second[2] == [130.0, 67.0, 244.0, 84.0, "tRus", 1.0, 2.0, "РУССКИЙ"],
            second[2],
        )
        check("button: own result buffer", second[0] != 0x33)
        check("button: returns the first result", returned == 0x1001, returned)

    # the ENGLISH button's store, run as `store(RValue*)`: mov rax, rcx; <the 14 bytes>; ret
    code = b"\x48\x89\xc8" + table.english_store(0x7203, LANGUAGE_OFF + table.LANG_ENGLISH)
    ctypes.memmove(base + 0x7200, code + b"\xc3", len(code) + 1)
    stored = (ctypes.c_char * 16)()
    struct.pack_into("<QII", stored, 0, 123, 0, STRING)
    ctypes.CFUNCTYPE(None, ctypes.c_void_p)(base + 0x7200)(ctypes.addressof(stored))
    check(
        "english store: a real -1e-6",
        rvalue(ctypes.addressof(stored))[1] == NUMBER
        and real(ctypes.addressof(stored)) == table.ENGLISH,
    )

    # guard stub: into the block when the flag is set, to the old target otherwise
    for offset, value in ((0x7000, 1), (0x7010, 2)):
        ctypes.memmove(base + offset, b"\xb8" + struct.pack("<I", value) + b"\xc3", 6)
    guard = table.guard_stub(0x7100, rig.table_off + 4, 0x7000, 0x7010)
    ctypes.memmove(base + 0x7100, guard, len(guard))
    run_guard = ctypes.CFUNCTYPE(ctypes.c_int)(base + 0x7100)
    for russian, expected in ((1, 1), (0, 2)):
        ctypes.memmove(flag, struct.pack("<I", russian), 4)
        check(f"guard stub, flag {russian}", run_guard() == expected)


def main():
    strings = Strings()
    translations = {
        "PREP": "ПОДГ",
        "LOOK FOR#A WEAK SPOT": "ИЩИТЕ#СЛАБОЕ МЕСТО И ЕЩЁ ОЧЕНЬ ДЛИННОЕ ПРОДОЛЖЕНИЕ СТРОКИ",
        "\r\n\tritual 0 0": "x",
        "S.ATK": "СПЕЦ",
    }
    rig = Rig(translations)
    failures = []

    def check(name, condition, detail=""):
        print(
            ("ok   " if condition else "FAIL ")
            + name
            + ("" if condition else f" {detail}")
        )
        if not condition:
            failures.append(name)

    # 1. hit on a draw_text-style call (text at index 2)
    original = strings.make("PREP")
    ret, cap, after, args_ptr = rig.call(
        2, [(0, NUMBER), (0, NUMBER), (original, STRING)]
    )
    check(
        "hit: callee sees the translation",
        Strings.read(cap[2]) == "ПОДГ",
        Strings.read(cap[2]),
    )
    check("hit: callee gets a different object", cap[2] != original)
    check(
        "hit: argument restored after the call",
        after[2][0] == original and after[2][2] == STRING,
    )
    check("hit: other arguments untouched", cap[0] == 0 and cap[1] == 0)
    check("hit: return value passed through", ret == 0x1234, hex(ret or 0))
    check(
        "hit: Result/self/other/argc/args passed through",
        cap[3:8] == (0xAAA0, 0x11, 0x22, 3, args_ptr),
        cap[3:8],
    )
    check("callee entry stack alignment (rsp % 16 == 8)", cap[8] % 16 == 8, hex(cap[8]))

    # 2. miss
    unknown = strings.make("NOT TRANSLATED")
    ret, cap, after, _ = rig.call(2, [(0, NUMBER), (0, NUMBER), (unknown, STRING)])
    check(
        "miss: callee sees the original", cap[2] == unknown and after[2][0] == unknown
    )

    # 3. text at index 0 (string_width-style), long translation, '#' kept
    original = strings.make("LOOK FOR#A WEAK SPOT")
    ret, cap, after, _ = rig.call(0, [(original, STRING)])
    check(
        "index 0: long translation",
        Strings.read(cap[0]) == translations["LOOK FOR#A WEAK SPOT"],
        Strings.read(cap[0]),
    )
    check("index 0: restored", after[0][0] == original)

    # 4. control characters in the key
    original = strings.make("\r\n\tritual 0 0")
    ret, cap, after, _ = rig.call(2, [(0, NUMBER), (0, NUMBER), (original, STRING)])
    check("key with CR/LF/TAB", Strings.read(cap[2]) == "x")

    # 5. not a string, null string object, null characters, too few arguments
    ret, cap, after, _ = rig.call(
        2,
        [
            (0, NUMBER),
            (0, NUMBER),
            (struct.unpack("<Q", struct.pack("<d", 3.5))[0], NUMBER),
        ],
    )
    check("number argument untouched", after[2][2] == NUMBER)
    ret, cap, after, _ = rig.call(2, [(0, NUMBER), (0, NUMBER), (0, STRING)])
    check("null string object untouched", cap[2] == 0 and ret == 0x1234)
    empty_ref = (ctypes.c_char * 16)()
    ret, cap, after, _ = rig.call(
        2, [(0, NUMBER), (0, NUMBER), (ctypes.addressof(empty_ref), STRING)]
    )
    check(
        "null character pointer untouched",
        cap[2] == ctypes.addressof(empty_ref) and ret == 0x1234,
    )
    # argc 2 with index 2: args[2] does not exist; a poisoned pointer there must never be read
    ret, cap, after, _ = rig.call(2, [(0, NUMBER), (0, NUMBER)], argc=2)
    check("argc <= index: nothing read, original called", ret == 0x1234 and cap[6] == 2)
    poison = (ctypes.c_char * 48)()
    struct.pack_into("<QII", poison, 32, 0xDEAD0000, 0, STRING)
    ret = rig.fn(rig.stubs[2])(1, 2, 3, 2, ctypes.addressof(poison))
    check("argc 2, poisoned args[2]: no crash", ret == 0x1234)

    # 6. many entries with collisions in a small table, hits and misses
    random.seed(7)
    words = [
        f"w{random.randrange(10**6):06d}" + random.choice(["", "x", "yz"])
        for _ in range(400)
    ]
    words = list(dict.fromkeys(words))
    chosen, others = words[:150], words[150:]
    big = Rig({w: "Ж" + w for w in chosen})
    bad = 0
    for w in chosen:
        ret, cap, after, _ = big.call(
            2, [(0, NUMBER), (0, NUMBER), (strings.make(w), STRING)]
        )
        bad += Strings.read(cap[2]) != "Ж" + w
    check(
        f"{len(chosen)} translated words all hit (table of {len(table.build_table({w: w for w in chosen})) // 16} slots)",
        bad == 0,
        bad,
    )
    bad = 0
    for w in others:
        ref = strings.make(w)
        ret, cap, after, _ = big.call(2, [(0, NUMBER), (0, NUMBER), (ref, STRING)])
        bad += cap[2] != ref
    check(f"{len(others)} untranslated words all miss", bad == 0, bad)
    # prefix / extension of a key must not match
    for text in ("PRE", "PREPP", "prep", ""):
        ref = strings.make(text)
        ret, cap, after, _ = rig.call(2, [(0, NUMBER), (0, NUMBER), (ref, STRING)])
        check(f"near miss {text!r}", cap[2] == ref)

    # 7. Russian not selected: nothing is replaced
    ctypes.memset(rig.base + rig.table_off + 4, 0, 1)
    ref = strings.make("PREP")
    ret, cap, after, _ = rig.call(2, [(0, NUMBER), (0, NUMBER), (ref, STRING)])
    check("flag off: original text", cap[2] == ref and ret == 0x1234)

    language_checks(strings, check)

    print("\nALL PASSED" if not failures else f"\n{len(failures)} FAILED: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
