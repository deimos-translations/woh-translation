# Draw-time translation hook and Russian language stubs for worldofhorror.exe. Assembled by pipeline/generate/hook/build.py (clang), injected by pipeline/act/patch.py.
#
# The game compares reals with an epsilon of 1e-5, so every `language` within it of 0 is English to every game check. Of
# those, a negative one is English and any other is Russian: the game's default 0 (so Russian is the default) and the
# 1e-6 of the РУССКИЙ button; the ENGLISH button is patched to store -1e-6. Both survive the save file (`%f`). `loader`
# records which is selected in the table's flag word; the draw hook only translates while it is set.
#
# Each hooked built-in (draw_text, string_width, ...) is registered at startup with `LEA RDX,[function]`. patch.py points that
# at a 16-byte stub: `lea r10,[info]; jmp common`. `info` = { int32 displacement from info to the original function;
# int32 index of the text argument }. `common` replaces the text argument by its translation (if the table has one), calls the
# original, and puts the original argument back, so the game never sees a changed value outside the draw call.
#
# Built-in ABI (Microsoft x64): rcx = Result*, rdx = self, r8 = other, r9d = argc, [rsp+0x28] on entry = RValue* args.
# RValue = { value @0, flags @8, kind @0xc (low 24 bits) }, kind 1 = string, value = RefString* = { char* @0, refcount @8,
# size @0xc }. A static RefString has refcount 1 and size = length | 0x80000000, like the game's own string constants.
#
# Table (g_table, resolved by patch.py): { uint32 mask; uint32 russian; uint32 pad[2]; entry[mask+1] }, entry = { uint32 fnv1a(key);
# uint32 keyOffset (0 = empty); uint32 refStringOffset; uint32 textOffset }, all offsets from g_table. Open addressing,
# linear probing. The hook stores the translated text address into the RefString on every hit, so the table holds no absolute
# pointers and survives address-space randomisation.
.intel_syntax noprefix
.text
.globl common
common:
    sub  rsp, 0x48                  # frame: [rsp+0x20] 5th arg, 0x28 info, 0x30 slot to restore, 0x38 arg slot, 0x40 hash/original
    mov  [rsp+0x50], rcx            # spill the register arguments into the caller's home area
    mov  [rsp+0x58], rdx
    mov  [rsp+0x60], r8
    mov  [rsp+0x68], r9
    mov  [rsp+0x28], r10
    mov  qword ptr [rsp+0x30], 0    # nothing replaced yet
    lea  rax, [rip + g_table]
    cmp  dword ptr [rax+4], 0       # Russian not selected: leave every text alone
    je   call_original
    mov  eax, [r10+4]               # index of the text argument
    cmp  dword ptr [rsp+0x68], eax  # argc must be greater than the index, or the argument does not exist
    jle  call_original
    mov  rcx, [rsp+0x70]            # RValue* args
    shl  rax, 4
    add  rax, rcx                   # &args[index]
    mov  [rsp+0x38], rax
    mov  ecx, [rax+0xc]
    and  ecx, 0xffffff
    cmp  ecx, 1                     # only strings
    jne  call_original
    mov  rdx, [rax]                 # RefString*
    test rdx, rdx
    jz   call_original
    mov  rdx, [rdx]                 # char*
    test rdx, rdx
    jz   call_original
    mov  ecx, 0x811c9dc5            # FNV-1a over the text
    mov  r8, rdx
hash_loop:
    movzx r9d, byte ptr [r8]
    test r9d, r9d
    jz   hashed
    xor  ecx, r9d
    imul ecx, ecx, 0x01000193
    inc  r8
    jmp  hash_loop
hashed:
    mov  [rsp+0x40], ecx
    lea  r9, [rip + g_table]
    mov  r11d, [r9]                 # mask
    and  r11d, ecx                  # first probe
probe:
    mov  eax, r11d
    shl  rax, 4
    lea  r8, [r9 + rax + 16]        # entry
    mov  r10d, [r8+4]               # key offset
    test r10d, r10d
    jz   call_original              # empty slot: not translated
    mov  eax, [rsp+0x40]
    cmp  [r8], eax
    jne  next
    add  r10, r9                    # key
    mov  rcx, rdx                   # text
cmp_loop:
    movzx eax, byte ptr [r10]
    cmp  al, byte ptr [rcx]
    jne  next
    test al, al
    jz   hit
    inc  r10
    inc  rcx
    jmp  cmp_loop
next:
    inc  r11d
    mov  eax, [r9]
    and  r11d, eax
    jmp  probe
hit:
    mov  eax, [r8+8]                # RefString offset
    add  rax, r9
    mov  ecx, [r8+12]               # translated text offset
    add  rcx, r9
    mov  [rax], rcx                 # RefString.text = translation
    mov  rcx, [rsp+0x38]            # &args[index]
    mov  rdx, [rcx]
    mov  [rsp+0x40], rdx            # original value, to put back
    mov  [rcx], rax
    mov  [rsp+0x30], rcx
call_original:
    mov  rcx, [rsp+0x50]
    mov  rdx, [rsp+0x58]
    mov  r8, [rsp+0x60]
    mov  r9, [rsp+0x68]
    mov  rax, [rsp+0x70]
    mov  [rsp+0x20], rax            # 5th argument
    mov  r10, [rsp+0x28]
    movsxd rax, dword ptr [r10]
    add  rax, r10                   # original function
    call rax
    mov  rcx, [rsp+0x30]
    test rcx, rcx
    jz   done
    mov  rdx, [rsp+0x40]
    mov  [rcx], rdx                 # put the original argument back
done:
    add  rsp, 0x48
    ret
.globl common_end
common_end:

# Language stubs. patch.py retargets calls in the game at them. All three share common's prolog (`sub rsp,0x48`), so one
# unwind description covers them. g_lang (built by table.build_language), every `disp` an int32 relative to g_lang:
#   +0x00 disp compare        +0x04 disp clickable_text   +0x08 object count   +0x0c swap count
#   +0x10 language value the click handler stores         +0x18 disp swap list
#   +0x20 selector RValue: the language folder the loader reads
#   +0x30 8 argument pointers, +0x70 4 coordinate RValues, +0xb0 result RValue: scratch of `button` (GML runs on one thread)
#   +0xc0 4 doubles: from the English button's x1, y1, x2, y2 to the Russian one's
#   +0xe0 disp of the objects: Russian folder, button tag, button label
#   +0xf0 -1e-6, what the ENGLISH button stores
#   +0xf8 disp of every string object
# String object: { RValue 16; RefString 16; chars }; its pointers are filled in here, so nothing depends on the load address.
# Swap: { disp game string slot; disp object; uint64 original RefString* (0 until the first swap) }.

# Replaces `compare(language, 0.0)` in both language loaders; r10 = the English folder slot (from a per-site stub).
.globl loader
loader:
    sub  rsp, 0x48
    mov  [rsp+0x20], r10
    mov  [rsp+0x28], rcx            # language RValue*
    lea  rax, [rip + g_lang]
    movsxd r10, dword ptr [rax]
    add  rax, r10
    call rax                        # compare: rcx, rdx, xmm2, r9d are still the caller's
    mov  [rsp+0x30], eax
    xor  edx, edx                   # edx = Russian selected
    test eax, eax
    jnz  flag_known
    mov  rcx, [rsp+0x28]
    test dword ptr [rcx+0xc], 0xffffff  # a real
    jnz  flag_known
    mov  rax, [rcx]
    test rax, rax                   # equal to 0 within epsilon: Russian unless the sign bit is set
    setns dl
flag_known:
    lea  rax, [rip + g_table]
    mov  [rax+4], edx
    lea  r8, [rip + g_lang]
    mov  ecx, [r8+0x08]
    lea  r9, [r8+0xf8]
object_loop:
    test ecx, ecx
    jz   objects_done
    movsxd rax, dword ptr [r9]
    add  rax, r8
    lea  r10, [rax+16]              # RefString
    mov  [rax], r10
    lea  r11, [rax+32]
    mov  [r10], r11
    add  r9, 4
    dec  ecx
    jmp  object_loop
objects_done:
    mov  ecx, [r8+0x0c]
    movsxd r9, dword ptr [r8+0x18]
    add  r9, r8
swap_loop:
    test ecx, ecx
    jz   swaps_done
    movsxd rax, dword ptr [r9]
    add  rax, r8                    # game slot
    mov  r11, [r9+8]                # saved original
    test edx, edx
    jz   restore
    test r11, r11
    jnz  replace
    mov  r11, [rax]
    mov  [r9+8], r11
replace:
    movsxd r10, dword ptr [r9+4]
    lea  r10, [r8+r10+16]
    mov  [rax], r10
    jmp  swap_next
restore:
    test r11, r11
    jz   swap_next
    mov  [rax], r11
swap_next:
    add  r9, 16
    dec  ecx
    jmp  swap_loop
swaps_done:
    mov  eax, [rsp+0x30]
    test eax, eax
    jnz  loader_done
    mov  rcx, [rsp+0x20]            # English folder
    test edx, edx
    jz   select
    movsxd rcx, dword ptr [r8+0xe0]
    add  rcx, r8                    # Russian folder
select:
    movups xmm0, [rcx]
    movups [r8+0x20], xmm0
loader_done:
    add  rsp, 0x48
    ret
.globl loader_end
loader_end:

# Replaces `compare(thing_pressed, "tTur")` in the options tab: also matches the Russian button, and records the value
# the following `language = ...` stores.
.globl click
click:
    sub  rsp, 0x48
    mov  [rsp+0x20], rcx
    mov  [rsp+0x28], r9
    movsd qword ptr [rsp+0x30], xmm2
    lea  rax, [rip + g_lang]
    movsxd r10, dword ptr [rax]
    add  rax, r10
    call rax
    movabs rcx, 0x4022000000000000  # 9.0, Turkish
    lea  r8, [rip + g_lang]
    mov  [r8+0x10], rcx
    test eax, eax
    jz   click_done
    mov  [rsp+0x38], eax
    mov  rcx, [rsp+0x20]
    movsxd rdx, dword ptr [r8+0xe4]
    add  rdx, r8
    mov  r9, [rsp+0x28]
    movsd xmm2, qword ptr [rsp+0x30]
    movsxd rax, dword ptr [r8]
    add  rax, r8
    call rax
    test eax, eax
    jnz  click_other
    movabs rcx, 0x3eb0c6f7a0b5ed8d  # 1e-6, Russian
    lea  r8, [rip + g_lang]
    mov  [r8+0x10], rcx
    jmp  click_done
click_other:
    mov  eax, [rsp+0x38]
click_done:
    add  rsp, 0x48
    ret
.globl click_end
click_end:

# Replaces the call of clickable_text that draws the English button: draws it, then the Russian one in the right column
# (args 0-3 are x1, y1, x2, y2, 4 the tag, 7 the label).
.globl button
button:
    sub  rsp, 0x48
    mov  [rsp+0x28], rcx
    mov  [rsp+0x30], rdx
    mov  [rsp+0x38], r8
    mov  r10, [rsp+0x70]            # args
    lea  r11, [rip + g_lang]
    xor  eax, eax
args_loop:
    mov  rcx, [r10+rax*8]
    mov  [r11+rax*8+0x30], rcx
    inc  eax
    cmp  eax, 8
    jne  args_loop
    xor  eax, eax
    lea  rdx, [r11+0x70]
coords_loop:
    mov  rcx, [r10+rax*8]
    movsd xmm0, qword ptr [rcx]
    addsd xmm0, qword ptr [r11+rax*8+0xc0]
    movsd qword ptr [rdx], xmm0
    mov  qword ptr [rdx+8], 0       # flags 0, kind real
    mov  [r11+rax*8+0x30], rdx
    add  rdx, 16
    inc  eax
    cmp  eax, 4
    jne  coords_loop
    movsxd rax, dword ptr [r11+0xe4]
    add  rax, r11
    mov  [r11+0x50], rax
    movsxd rax, dword ptr [r11+0xe8]
    add  rax, r11
    mov  [r11+0x68], rax
    mov  [rsp+0x20], r10
    mov  rcx, [rsp+0x28]            # rcx, rdx were used as scratch
    mov  rdx, [rsp+0x30]
    movsxd rax, dword ptr [r11+4]
    add  rax, r11
    call rax                        # English, with the caller's own arguments
    mov  [rsp+0x40], rax
    lea  r11, [rip + g_lang]
    lea  rax, [r11+0x30]
    mov  [rsp+0x20], rax
    mov  rcx, [rsp+0x28]
    mov  rdx, [rsp+0x30]
    lea  r8, [r11+0xb0]
    mov  qword ptr [r8], 0
    mov  rax, 0x500000000
    mov  [r8+8], rax                # kind undefined
    mov  r9d, 8
    movsxd rax, dword ptr [r11+4]
    add  rax, r11
    call rax                        # Russian
    mov  rax, [rsp+0x40]
    add  rsp, 0x48
    ret
.globl button_end
button_end:
