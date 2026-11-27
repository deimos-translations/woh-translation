// Usage: -postScript FindLanguageSites.java <outFile>
// Writes language_sites.tsv: the instructions patch.py changes to add Russian as a selectable language.
//
// In both language loaders (found by the name string they embed): the `CALL compare` of `language == 0` and the
// `LEA RDX,[slot of "language/engLanguage"]` on its equal path.
// In the options tab: the `CALL clickable_text` that draws the English button (the only one whose language folder always
// exists: a button is drawn only if its folder does), the `CALL compare` of
// `thing_pressed == "tTur"` and the `MOV RAX,9.0` it guards (stored through RCX), and the store of `language = 0`
// (two instructions) guarded by `thing_pressed == "tEng"`.
// Output rows (each instruction is `addr<TAB>len<TAB>bytes`):
//   `loader<TAB>call<TAB>lea<TAB>englishSlot`
//   `button<TAB>call<TAB>clickableText`
//   `compare<TAB>call<TAB>compareFunction`
//   `value<TAB>mov`
//   `english<TAB>store` (both instructions as one: kind, then value, through RAX)
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.scalar.Scalar;
import ghidra.program.model.symbol.Reference;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.List;

public class FindLanguageSites extends GhidraScript {
    private static final String[] LOADERS = { "gml_Room_init_room_Create", "gml_Script_scr_systemload" };
    private static final long NINE = 0x4022000000000000L; // double 9.0, the Turkish language index
    private Address compare;

    private static String row(Instruction ins) throws Exception {
        StringBuilder hex = new StringBuilder();
        for (byte b : ins.getBytes()) hex.append(String.format("%02x", b));
        return ins.getAddress() + "\t" + ins.getLength() + "\t" + hex;
    }

    private String cString(Address addr) throws Exception {
        java.io.ByteArrayOutputStream bytes = new java.io.ByteArrayOutputStream();
        byte value;
        while ((value = getByte(addr)) != 0) {
            bytes.write(value);
            addr = addr.add(1);
        }
        return bytes.toString(StandardCharsets.UTF_8);
    }

    private Function namedFunction(String name) throws Exception {
        byte[] pat = ("\0" + name + "\0").getBytes(StandardCharsets.ISO_8859_1);
        byte[] mask = new byte[pat.length];
        java.util.Arrays.fill(mask, (byte) 0xff);
        Address hit = currentProgram.getMemory().findBytes(currentProgram.getMinAddress(), pat, mask, true, monitor);
        if (hit == null) throw new IllegalStateException("name string not found: " + name);
        for (Reference ref : getReferencesTo(hit.add(1))) {
            Function fn = getFunctionContaining(ref.getFromAddress());
            if (fn != null) return fn;
        }
        throw new IllegalStateException("no function references " + name);
    }

    /** The text a startup initializer (`LEA RCX,[slot]` next to `LEA RDX,[literal]`) puts into the slot, or null. */
    private String slotText(Address slot) throws Exception {
        for (Reference ref : getReferencesTo(slot)) {
            Instruction lea = getInstructionAt(ref.getFromAddress());
            if (lea == null || !lea.getMnemonicString().equals("LEA") || lea.getRegister(0) == null
                    || !lea.getRegister(0).getName().equals("RCX")) continue;
            for (Instruction cand : new Instruction[] { lea.getNext(), lea.getPrevious() }) {
                if (cand != null && cand.getMnemonicString().equals("LEA") && cand.getRegister(0) != null
                        && cand.getRegister(0).getName().equals("RDX") && cand.getReferencesFrom().length > 0)
                    return cString(cand.getReferencesFrom()[0].getToAddress());
            }
        }
        return null;
    }

    /** The slot holding `text` that this instruction refers to, or null. */
    private Address slotOperand(Instruction ins, String text) throws Exception {
        for (Reference ref : ins.getReferencesFrom()) {
            Address to = ref.getToAddress();
            if (to.isMemoryAddress() && text.equals(slotText(to))) return to;
        }
        return null;
    }

    private static boolean calls(Instruction ins, Address target) {
        return ins.getMnemonicString().equals("CALL") && ins.getLength() == 5 && ins.getFlows().length == 1
                && ins.getFlows()[0].equals(target);
    }

    private List<Instruction> body(Function fn) {
        List<Instruction> all = new ArrayList<>();
        for (Instruction ins : currentProgram.getListing().getInstructions(fn.getBody(), true)) all.add(ins);
        return all;
    }

    /** The index of the only compare with the string in the slot holding `tag`. */
    private int compareWith(List<Instruction> body, String tag) throws Exception {
        List<Integer> found = new ArrayList<>();
        for (int i = 0; i < body.size(); i++) {
            if (!calls(body.get(i), compare)) continue;
            for (int back = Math.max(0, i - 25); back < i; back++) {
                if (slotOperand(body.get(back), tag) != null) {
                    found.add(i);
                    break;
                }
            }
        }
        if (found.size() != 1) throw new IllegalStateException("expected 1 compare with " + tag + ", found " + found.size());
        return found.get(0);
    }

    /** The first compare whose equal path loads the English folder; the chain tests 0 first. */
    private String loaderRow(String name) throws Exception {
        for (Instruction call : body(namedFunction(name))) {
            if (!calls(call, compare)) continue;
            Instruction cursor = call.getNext();
            for (int k = 0; k < 12 && cursor != null && !cursor.getMnemonicString().equals("TEST"); k++) cursor = cursor.getNext();
            if (cursor == null || !cursor.getMnemonicString().equals("TEST")) continue;
            Instruction jump = cursor.getNext();
            Instruction equal;
            if (jump.getMnemonicString().equals("JZ")) equal = getInstructionAt(jump.getFlows()[0]);
            else if (jump.getMnemonicString().equals("JNZ")) equal = jump.getNext();
            else continue;
            for (int k = 0; k < 6 && equal != null; k++, equal = equal.getNext()) {
                if (!equal.getMnemonicString().equals("LEA") || equal.getRegister(0) == null
                        || !equal.getRegister(0).getName().equals("RDX")) continue;
                Address slot = slotOperand(equal, "language/engLanguage");
                if (slot != null) return "loader\t" + row(call) + "\t" + row(equal) + "\t" + slot;
            }
        }
        throw new IllegalStateException(name + ": language == 0 compare not found");
    }

    @Override
    protected void run() throws Exception {
        compare = toAddr(Symbols.text("compare"));
        StringBuilder out = new StringBuilder();
        for (String name : LOADERS) out.append(loaderRow(name)).append('\n');

        List<Instruction> options = body(namedFunction("gml_Script_option_tab_options"));
        Address clickable = namedFunction("gml_Script_clickable_text").getEntryPoint();

        List<String> buttons = new ArrayList<>();
        for (int i = 0; i < options.size(); i++) {
            if (slotOperand(options.get(i), "ENGLISH") != null) {
                for (int k = i + 1; k < Math.min(i + 20, options.size()); k++) {
                    if (!calls(options.get(k), clickable)) continue;
                    boolean eightArguments = false;
                    for (int back = k - 6; back < k; back++)
                        eightArguments |= options.get(back).toString().equals("MOV R9D,0x8");
                    if (!eightArguments) throw new IllegalStateException("clickable_text does not get 8 arguments");
                    buttons.add("button\t" + row(options.get(k)) + "\t" + clickable);
                    break;
                }
            }
        }
        if (buttons.size() != 1) throw new IllegalStateException("expected 1 English button, found " + buttons.size());
        out.append(buttons.get(0)).append('\n');

        int english = compareWith(options, "tEng");
        Instruction store = null;
        for (int k = english + 1; k < Math.min(english + 40, options.size()) && store == null; k++) {
            if (options.get(k).toString().equals("MOV dword ptr [RAX + 0xc],0x0")
                    && options.get(k + 1).toString().equals("MOV qword ptr [RAX],0x0")) store = options.get(k);
        }
        if (store == null) throw new IllegalStateException("`language = 0` not found after the tEng compare");
        String tail = row(store.getNext());
        out.append("english\t").append(store.getAddress()).append('\t').append(store.getLength() + store.getNext().getLength())
           .append('\t').append(row(store).split("\t")[2]).append(tail.split("\t")[2]).append('\n');

        int click = compareWith(options, "tTur");
        out.append("compare\t").append(row(options.get(click))).append('\t').append(compare).append('\n');

        for (int k = click + 1; k < Math.min(click + 40, options.size()); k++) {
            Instruction ins = options.get(k);
            if (!ins.getMnemonicString().equals("MOV") || ins.getLength() != 10) continue;
            Object[] second = ins.getOpObjects(1);
            if (second.length != 1 || !(second[0] instanceof Scalar) || ((Scalar) second[0]).getValue() != NINE) continue;
            if (!ins.toString().startsWith("MOV RAX,") || !ins.getNext().toString().equals("MOV qword ptr [RCX],RAX"))
                throw new IllegalStateException("unexpected store of the language: " + ins + "; " + ins.getNext());
            out.append("value\t").append(row(ins)).append('\n');
            Files.writeString(new File(getScriptArgs()[0]).toPath(), out.toString());
            return;
        }
        throw new IllegalStateException("MOV RAX,9.0 not found after the tTur compare");
    }
}
