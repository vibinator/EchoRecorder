// Usage (headless): -postScript DecompileAt.java <outFile> <addr> [<addr> ...]
// Writes the decompiled C of the function containing each address, plus its callers and callees.
import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.*;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;
import java.io.*;
import java.util.*;

public class DecompileAt extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        PrintWriter out = new PrintWriter(new FileWriter(args[0]));
        DecompInterface di = new DecompInterface();
        di.openProgram(currentProgram);
        for (int i = 1; i < args.length; i++) {
            Address a = toAddr(args[i]);
            Function f = getFunctionContaining(a);
            out.println("\n==================== " + args[i] + " ====================");
            if (f == null) { out.println("(no function here)"); continue; }
            out.println("function " + f.getName() + " @ " + f.getEntryPoint() + " size " + f.getBody().getNumAddresses());
            Set<String> callers = new TreeSet<>();
            for (Reference r : getReferencesTo(f.getEntryPoint())) {
                Function c = getFunctionContaining(r.getFromAddress());
                callers.add(r.getFromAddress() + " in " + (c == null ? "?" : c.getName() + "@" + c.getEntryPoint()) + " [" + r.getReferenceType() + "]");
            }
            out.println("callers (" + callers.size() + "):");
            int n = 0;
            for (String s : callers) { if (n++ > 40) { out.println("  ..."); break; } out.println("  " + s); }
            Set<String> callees = new TreeSet<>();
            for (Function c : f.getCalledFunctions(monitor)) callees.add(c.getName() + "@" + c.getEntryPoint());
            out.println("calls: " + callees);
            DecompileResults r = di.decompileFunction(f, 120, monitor);
            out.println(r.decompileCompleted() ? r.getDecompiledFunction().getC() : "decompile failed: " + r.getErrorMessage());
        }
        out.close();
        di.dispose();
    }
}
