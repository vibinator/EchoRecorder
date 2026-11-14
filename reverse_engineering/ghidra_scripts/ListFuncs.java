// -postScript ListFuncs.java <outFile> <startAddr> <endAddr>
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;
import java.io.*;

public class ListFuncs extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        PrintWriter out = new PrintWriter(new FileWriter(a[0]));
        AddressSet set = new AddressSet(toAddr(a[1]), toAddr(a[2]));
        for (Function f : currentProgram.getFunctionManager().getFunctions(set, true)) {
            int callers = 0;
            for (Reference r : getReferencesTo(f.getEntryPoint())) callers++;
            out.println(f.getEntryPoint() + "\tsize " + f.getBody().getNumAddresses() + "\tcallers " + callers + "\tcalls " + f.getCalledFunctions(monitor).size());
        }
        out.close();
    }
}
