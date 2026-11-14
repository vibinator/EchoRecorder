// -postScript FindStrings.java <outFile> <regex>
// Lists defined strings matching the regex, with the functions that reference them.
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.*;
import ghidra.program.model.data.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;
import java.io.*;
import java.util.*;
import java.util.regex.*;

public class FindStrings extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        PrintWriter out = new PrintWriter(new FileWriter(args[0]));
        Pattern p = Pattern.compile(args[1]);
        DataIterator it = currentProgram.getListing().getDefinedData(true);
        int count = 0;
        while (it.hasNext() && !monitor.isCancelled()) {
            Data d = it.next();
            if (!(d.getValue() instanceof String)) continue;
            String s = (String) d.getValue();
            if (!p.matcher(s).find()) continue;
            Set<String> refs = new TreeSet<>();
            for (Reference r : getReferencesTo(d.getAddress())) {
                Function f = getFunctionContaining(r.getFromAddress());
                refs.add(f == null ? r.getFromAddress().toString() : f.getEntryPoint().toString());
            }
            out.println(d.getAddress() + "\t" + s + "\t" + refs);
            count++;
        }
        out.println("# " + count + " matches");
        out.close();
    }
}
