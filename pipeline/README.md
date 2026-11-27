# World of Horror: pipeline and reverse engineering notes

Target: `worldofhorror.exe` (PE32+ x64, GameMaker YYC build). Addresses, function names and md5s change with every build, so none are stored: the
scripts find them again. The patched exe has not been run in the game: it is verified statically and by native tests only.

## Pipeline

`uv run woh.py <command>` (`--help` lists them) runs, in order and only as needed:

1. **Reverse engineer** (`reverse/`): headless Ghidra finds patch sites, draw hooks, strings and string value flow. Variable slots and runtime
   helpers are read directly from the exe.
2. **Generate** (`generate/`): the hook binary, string target lists, save codes.
3. **Act** (`act/`): patch the exe, write language files, replace sprites, write a save.

Game files are read from the Steam install (`--game DIR` otherwise). Derived files live in `build/<exe md5:8>-<data md5:8>/`. A stage is skipped
while its outputs exist, unless a declared input (`translation/exe_strings.txt` for `targets`) is newer or a stage it needs changed its outputs in
the same run. Editing a script does not invalidate outputs: use `--force STAGE`.

- `woh.py build` writes to `output/` and never touches the game folder; options are in the `woh.py` header. Files the pipeline wrote are recorded
  in `build/produced.md5` and refused as input, as is any exe with our sections: after installing, run Steam's "Verify integrity of game files".
- `woh.py sync` writes the tracked `translation/*.txt`; run it after a game update. `exe_strings.txt` is kept by hand: missing exe texts go to
  `out/exe_strings_candidates.txt` in the build cache.
- `hashes.txt` records the sha256 of the game files the translation was made against (exe, and the source frames and font atlases that have a
  translation). `build` refuses to write if one changed; review those translations, then `woh.py hashes` accepts the new files.

### Setup

Set `GHIDRA_HEADLESS` (path of `analyzeHeadless`), `WOH_GHIDRA_JAVA` (`JAVA_HOME` for Ghidra, if needed) and `UTMT_CLI` (UndertaleModCli). Clang
and uv are taken from PATH. The native tests (`check/test_hook.py`, `check_patched.py`, `image_check.py`) need Windows.

After a game update, if `FindPatchSites` throws, the draw events changed shape; if `resolve_helpers.py` stops, the rule for the helper it names
needs changing. Read the log the error points to.

## Engine facts

- String literals are NUL-terminated UTF-8 in `.rdata`. Per-script startup initializers wrap each into a string object in a global slot (16-byte
  value, tag 1). Length comes from a runtime strlen, so **a replacement can be any length**.
- Literals are not deduplicated across scripts, and a copy can directly follow binary data: find copies through code references, not byte scans.
- Builtin calls look like `call(self, other, &ret, argc, builtin_id_slot, args)`. Builtin and variable slots are 16 bytes in `.data`; the name
  pointer sits 8 bytes BEFORE the id.
- `RValue` = {value @0, flags @8, kind @0xc (low 24 bits)}; kind 1 = string, value -> `RefString` {char\* @0, refcount @8, size @0xc}.
- `data.win` holds sprites, fonts, objects and rooms (no `CODE`/`VARI`/`FUNC`). Assets are referenced by `SPRT` index, never by name. The game
  calls native sprite helpers, not the registered `draw_sprite*` built-ins.

## Combat damage labels

The damage type is a string value (`STA`, `REA`, `ALL`, `DOOM`, ...): enemy scripts produce it and `gml_Script_newcombat_penalty` compares it, so
**those literals must never be edited**. The three combat draw events show the raw type, except in per-language `lang == N` blocks. The
`lang == 7` (Polish) block only assigns labels; `patch.py` also enters it for Russian and swaps its 12 label strings.

## Russian as a selectable language

The button label and folder come from `translation/language.toml`; "Russian" and `rusLanguage` below mean that language. If the folder is a game stub
(`ukrLanguage`, `turLanguage`), `patch.py` hides the stub's own button by redirecting its path strings.

- GML compares reals with an epsilon of 1e-5, so every `language` within it of 0 is English to the game; only the patch reads the sign: negative is
  English, otherwise Russian. The default 0 is therefore Russian (also for an old English save), РУССКИЙ stores `0.000001` and ENGLISH `-0.000001`.
  A new index would not work: the loaders are `if language == 0..9` chains without `else`.
- Both loaders (`gml_Room_init_room_Create`, `gml_Script_scr_systemload`) read `language/rusLanguage` while Russian is selected.
- A language button in `gml_Script_option_tab_options` is drawn only if its folder exists. РУССКИЙ takes the first free row of the right column.
- Sprites are not localized by the game, so translated frames show in every language.
- `--replace-english` writes to `engLanguage` instead, adds no language option and applies the patches whatever is selected.

## Patching

The changes are listed in the `act/patch.py` header, the hook and table layouts in `generate/hook/hook.s`. `patch.py` appends `.ruloc` (RW data)
and `.ruhook` (RX code), verifies every original byte first and never overwrites its input.

### Translating exe strings

The format of `exe_strings.txt` is described in the root README.md, "Как заполнять `exe_strings.txt`".

- Unmarked lines are translated at draw time only: logic values are never changed. Only a string passed **whole** to `draw_text*` or
  `string_width/height*` is translated; a longer translation may overflow a layout.
- A `!` line also swaps every copy's string object, for text that is concatenated or modified before drawing. This can break logic: the patch
  refuses texts classed `logic` in `usage.tsv` (rules in the `generate/classify_usage.py` header). The analysis cannot see values persisted in a
  save or ini, content-dependent work on the string, or counterparts in `data.win`.
- Some candidates are logic keys (`SVR KICK`, `ALLY ATK`, `NO CASH`; action IDs such as `PREP` are both button text and key).
- Only copies loaded by a RIP-relative `lea` can be changed; `patch.py` warns about translated texts without one.
- Candidate selection is described in the `generate/make_targets.py` header. Never scanned: strings under 2 characters, UTF-16 text, mixed-case
  single words and `data.win`.

## Save file

Format confirmed against a game-written save; unlocks are **not** yet confirmed in the game.

- `%LOCALAPPDATA%\wohgame\save.ito`: plain-text INI, CRLF, `key="value"` (reals quoted too), no checksum or encryption.
- `"yes"` in `[achievement]` and `[pantheon]` is only the in-run marker. When a run ends, `endgame_check_achievements` and
  `endgame_check_pantheon` rewrite it to a per-cell code, and the unlock checks compare against the code. `[events]`, `[enemies]` and
  `[mysteries]` really store `"yes"`.
- `woh.py save [existing save.ito] <out>` unlocks achievements, pantheon 001..005, events, enemies and mysteries. Not touched (semantics unknown):
  `challenges`, `city`, `translation`, the `options` unlock flags and pantheon 006..009.

## Debug features

Read from the game's code, not tried in the game. They help check translations in context.

**Enable:** on the title screen press **Ctrl+Shift+H** (a woof confirms; again to disable). The `debug` flag starts off on every launch and
everything below needs it, except `Ctrl+N`.

### Title screen

| Key    | Effect                                                                                                                  |
| ------ | ----------------------------------------------------------------------------------------------------------------------- |
| I      | FPS readout                                                                                                             |
| U      | **Translation line tester**: browse the language files line by line                                                     |
| Ctrl+N | Toggles mod debugging (no `debug` needed): `N` then shows the debug overlay of custom events and enemies from `extra content` |

In the line tester: Left/Right change the file, Up/Down the line (Shift: by 10, Ctrl+Shift: by 100), F2 the right-hand language, F3 the line-break
mode, U leaves.

File numbers (`woh_*.jn`): 1 add, 2 hal, 3 chl, 4 cha, 5 cbt, 6 enm, 7 evt, 8 go, 9 home, 10 ichi, 11 mys, 12 ni, 13 palette, 14 perk, 15 san,
16 small, 17 spell, 18 ui, 19 shichi, 20 roku, 21 nana, 22 hachi (Right may stop before 22). `dec`, `mod`, `ver` and `yon` are not listed.

### Any screen

| Key              | Effect                                                         |
| ---------------- | -------------------------------------------------------------- |
| 5 (main row)     | logs `can_load`                                                |
| F2               | toggles `language` between 0 and 1 (English / Japanese) live   |
| F3               | toggles `short_ini` (saved as `[translation] cut`)             |
| F4               | cycles screen scale 1-3                                        |
| F5               | toggles Japanese combat text                                   |

### During a run

**Debug tab** (right-click on the run screen): unlock achievements (three buttons of 27 cells), +100 experience, stamina/reason ±3, doom ±5%, all
stats 12 or 1, force new mysteries (then reroll on the mystery board), list the 1.2.2 items and status cards, give the good or stamina ending.
Unlocks persist only once the run ends (for example with "Give good ending").

**Numpad spawn** (any run screen): press the mode key, type the three-digit asset ID (`NNN` of `itm_NNN_*` etc. in `data.win`), press the mode key
again.

| Numpad | 0    | 1      | 2     | 4    | 5     | 9     |
| ------ | ---- | ------ | ----- | ---- | ----- | ----- |
| Spawns | item | status | event | perk | enemy | spell |

Numpad 2 also accepts `kill` (closes all events) and `chara` (spawns allies).

**Hold B and press:** E stamina and reason +3; R stamina 0; A doom 99; J `status_meme` 5; K otherworld event; S `card_eyescene_OLD`; I village
shop card.

**Specific screens:**

| Screen             | Key                | Effect                                                    |
| ------------------ | ------------------ | --------------------------------------------------------- |
| Event / combat     | V                  | close event / destroy combat                              |
| Event card         | right mouse        | close event                                               |
| Perk card          | middle mouse       | remove it                                                 |
| Clothes card       | right mouse        | advance it                                                |
| Endless map        | V                  | advance progress by 8                                     |
| Town map           | Ctrl+U / O / I     | doom 0 / `stat_doomcheck` 0 / log timeline                |
| Town map           | arrows             | Left creep; Up perk and spell; Right quest 18; Down mysteries 18-21 |
| Mystery board      | right mouse        | log locked slots                                          |
| Home card          | Alt                | log mystery, endless state, platform                      |
| Quest 007 map      | Enter / Ctrl       | mystery timer 8, timeline 1 / timeline 1                  |
| Quest 008 map      | D                  | cycle weather                                             |
| Quest 017 map      | Ctrl               | `path` 0                                                  |
| Quest 020          | Down               | close boss prelude                                        |
| Tarot deck item    | Space              | doom 91, experience 100                                   |
| Dream devourer     | M / N              | clear story-fight flags / enemy health 0                  |
| Shiro the gardener | U                  | effect and flag                                           |
| Forest-fear card   | B / M / N          | add three items / toggle card, event 231 / item 192       |

`omenu_debug` and the other title-screen debug buttons need `god_debug`, which no code sets: unreachable.

Code, for re-checking after an update: `gml_Object_omenu_front_KeyPress_*`, `gml_Object_overload_KeyPress_*`, `gml_Object_o_newgod_*`,
`gml_Script_newgod_debug`, `gml_Object_omenu_front_Draw_0`.
