// -postScript DumpTables.java <outFile> : dumps the two 256-entry qword tables used by the name hash
import ghidra.app.script.GhidraScript;
import java.io.*;

public class DumpTables extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        PrintWriter out = new PrintWriter(new FileWriter(a[0]));
        for (String base : new String[]{"1416cf920", "1416d0120"}) {
            out.println("# " + base);
            for (int i = 0; i < 256; i++) {
                long v = currentProgram.getMemory().getLong(toAddr(base).add(i * 8L));
                out.println(String.format("%016x", v));
            }
        }
        out.close();
    }
}
