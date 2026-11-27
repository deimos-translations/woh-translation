// Pre-script: switch off slow auto-analyzers; the queries only need disassembly, functions and references.
import ghidra.app.script.GhidraScript;

public class FastAnalysis extends GhidraScript {
    @Override
    protected void run() throws Exception {
        for (String analyzer : new String[] {
                "Decompiler Switch Analysis", "Stack", "Function ID", "Variadic Function Signature Override" }) {
            setAnalysisOption(currentProgram, analyzer, "false");
            println("disabled analyzer: " + analyzer);
        }
    }
}
