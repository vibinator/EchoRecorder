// -postScript HashedNames.java <outFile> <hashFuncAddr>
// Lists the string literals passed (in RCX, set by a nearby LEA) to calls of the name-hash function.
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;
import java.io.*;
import java.util.*;

public class HashedNames extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        PrintWriter out = new PrintWriter(new FileWriter(a[0]));
        Address fn = toAddr(a[1]);
        TreeSet<String> names = new TreeSet<>();
        for (Reference r : getReferencesTo(fn)) {
            if (!r.getReferenceType().isCall()) continue;
            Instruction ins = getInstructionAt(r.getFromAddress());
            for (int i = 0; i < 14 && ins != null; i++) {
                ins = ins.getPrevious();
                if (ins == null) break;
                boolean found = false;
                for (Reference rr : ins.getReferencesFrom()) {
                    Data d = getDataContaining(rr.getToAddress());
                    if (d != null && d.getValue() instanceof String) { names.add((String) d.getValue()); found = true; }
                }
                if (found) break;
            }
        }
        for (String s : names) out.println(s);
        out.close();
    }
}
