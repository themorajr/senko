// Senko: read-only export of a Ghidra program for agents: info, functions, strings,
// imports, a risky-call attack surface, decompiled C and cross-references.
// Run through the ghidra-tool wrapper: analyzeHeadless ... -postScript SenkoGhidra.java <mode> <outfile> [arg]
//@category Senko
import java.io.File;
import java.io.FileWriter;
import java.io.PrintWriter;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;

import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Data;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionIterator;
import ghidra.program.model.listing.FunctionManager;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.ReferenceIterator;
import ghidra.program.model.symbol.Symbol;
import ghidra.program.model.symbol.SymbolIterator;
import ghidra.program.util.DefinedDataIterator;

public class SenkoGhidra extends GhidraScript {

    private static final int MAX_LINES = 5000;

    private static final String[][] RISKY = {
        {"memory", "strcpy", "strcat", "sprintf", "vsprintf", "gets", "scanf", "sscanf", "fscanf",
            "memcpy", "memmove", "strncpy", "strncat", "wcscpy", "wcscat", "lstrcpy", "lstrcat", "alloca"},
        {"command", "system", "popen", "execve", "execv", "execvp", "execl", "execlp", "posix_spawn",
            "createprocess", "winexec", "shellexecute", "shellexecuteex"},
        {"format", "printf", "fprintf", "syslog", "snprintf", "vsnprintf"},
        {"input", "recv", "recvfrom", "read", "fread", "fgets", "getenv", "readlink"},
        {"loading", "dlopen", "dlsym", "loadlibrary", "loadlibraryex", "getprocaddress"},
        {"crypto", "md5_init", "md5", "rc4", "des_set_key", "rand", "srand", "evp_md5", "evp_des_cbc"},
        {"file", "fopen", "open", "createfile", "unlink", "rename", "chmod", "mkstemp", "tmpnam"},
    };

    private PrintWriter w;
    private int lines;

    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        if (a.length < 2) {
            printerr("usage: SenkoGhidra.java <mode> <outfile> [arg]");
            return;
        }
        String mode = a[0];
        String arg = a.length > 2 ? a[2] : "";
        try (PrintWriter out = new PrintWriter(new FileWriter(new File(a[1])))) {
            w = out;
            switch (mode) {
                case "info": info(); break;
                case "functions": functions(arg); break;
                case "strings": strings(arg.isEmpty() ? 6 : Integer.parseInt(arg)); break;
                case "imports": imports(); break;
                case "surface": surface(); break;
                case "decompile": decompile(arg); break;
                case "xrefs": xrefs(arg); break;
                default: w.println("unknown mode: " + mode);
            }
            if (lines >= MAX_LINES) {
                w.println("... truncated at " + MAX_LINES + " lines: narrow the query");
            }
        }
    }

    private boolean emit(String line) {
        if (lines >= MAX_LINES) {
            return false;
        }
        w.println(line);
        lines++;
        return true;
    }

    private void info() {
        FunctionManager fm = currentProgram.getFunctionManager();
        emit("name\t" + currentProgram.getName());
        emit("format\t" + currentProgram.getExecutableFormat());
        emit("language\t" + currentProgram.getLanguageID());
        emit("compiler\t" + currentProgram.getCompilerSpec().getCompilerSpecID());
        emit("image_base\t" + currentProgram.getImageBase());
        emit("sha256\t" + currentProgram.getExecutableSHA256());
        emit("functions\t" + fm.getFunctionCount());
    }

    private void functions(String filter) {
        String f = filter.toLowerCase();
        emit("entry\tsize\tname");
        FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
        while (it.hasNext() && !monitor.isCancelled()) {
            Function fn = it.next();
            if (!f.isEmpty() && !fn.getName().toLowerCase().contains(f)) {
                continue;
            }
            String kind = fn.isThunk() ? " [thunk]" : "";
            if (!emit(fn.getEntryPoint() + "\t" + fn.getBody().getNumAddresses() + "\t" + fn.getName(true) + kind)) {
                return;
            }
        }
    }

    private void strings(int min) {
        emit("address\tstring");
        for (Data d : DefinedDataIterator.definedStrings(currentProgram)) {
            Object v = d.getValue();
            String s = v == null ? "" : v.toString();
            if (s.length() < min) {
                continue;
            }
            s = s.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t");
            if (s.length() > 300) {
                s = s.substring(0, 300) + "...";
            }
            if (!emit(d.getAddress() + "\t" + s)) {
                return;
            }
        }
    }

    private void imports() {
        TreeSet<String> names = new TreeSet<>();
        SymbolIterator it = currentProgram.getSymbolTable().getExternalSymbols();
        while (it.hasNext()) {
            Symbol s = it.next();
            names.add(s.getParentNamespace().getName() + "::" + s.getName());
        }
        for (String n : names) {
            if (!emit(n)) {
                return;
            }
        }
    }

    private static String normalize(String name) {
        String n = name.toLowerCase();
        while (n.startsWith("_")) {
            n = n.substring(1);
        }
        if (n.startsWith("imp_")) {
            n = n.substring(4);
        }
        int at = n.indexOf('@');
        if (at > 0) {
            n = n.substring(0, at);
        }
        if (n.endsWith("_chk")) {
            n = n.substring(0, n.length() - 4);
        }
        if ((n.endsWith("a") || n.endsWith("w")) && categoryOf(n.substring(0, n.length() - 1)) != null) {
            n = n.substring(0, n.length() - 1);
        }
        return n;
    }

    private static String categoryOf(String n) {
        for (String[] group : RISKY) {
            for (int i = 1; i < group.length; i++) {
                if (group[i].equals(n)) {
                    return group[0];
                }
            }
        }
        return null;
    }

    private void surface() {
        FunctionManager fm = currentProgram.getFunctionManager();
        Map<String, TreeSet<String>> callers = new TreeMap<>();
        List<Function> sinks = new ArrayList<>();
        FunctionIterator all = fm.getFunctions(true);
        while (all.hasNext()) {
            sinks.add(all.next());
        }
        FunctionIterator ext = fm.getExternalFunctions();
        while (ext.hasNext()) {
            sinks.add(ext.next());
        }
        TreeSet<String> jni = new TreeSet<>();
        for (Function sink : sinks) {
            if (monitor.isCancelled()) {
                break;
            }
            String raw = sink.getName();
            if (raw.startsWith("Java_") || raw.equals("JNI_OnLoad")) {
                jni.add(sink.getEntryPoint() + "\t" + raw);
            }
            String cat = categoryOf(normalize(raw));
            if (cat == null) {
                continue;
            }
            ReferenceIterator refs = currentProgram.getReferenceManager().getReferencesTo(sink.getEntryPoint());
            while (refs.hasNext()) {
                Reference r = refs.next();
                Function caller = getFunctionContaining(r.getFromAddress());
                if (caller == null || caller.isThunk()) {
                    continue;
                }
                String key = caller.getEntryPoint() + "\t" + caller.getName(true);
                callers.computeIfAbsent(key, k -> new TreeSet<>()).add(cat + ":" + normalize(raw));
            }
        }
        List<Map.Entry<String, TreeSet<String>>> ranked = new ArrayList<>(callers.entrySet());
        ranked.sort((x, y) -> y.getValue().size() - x.getValue().size());
        emit("# functions calling risky APIs (most distinct sinks first); a review order, not a verdict");
        emit("entry\tfunction\tsinks");
        for (Map.Entry<String, TreeSet<String>> e : ranked) {
            if (!emit(e.getKey() + "\t" + String.join(",", e.getValue()))) {
                return;
            }
        }
        if (!jni.isEmpty()) {
            emit("# JNI entry points (input from Java)");
            for (String j : jni) {
                if (!emit(j)) {
                    return;
                }
            }
        }
    }

    private Function resolve(String arg) {
        if (arg.isEmpty()) {
            return null;
        }
        if (arg.matches("(0x)?[0-9a-fA-F]{4,}")) {
            Address addr = toAddr(arg.startsWith("0x") ? arg.substring(2) : arg);
            if (addr != null) {
                Function f = getFunctionContaining(addr);
                if (f != null) {
                    return f;
                }
            }
        }
        List<Function> named = getGlobalFunctions(arg);
        if (named != null && !named.isEmpty()) {
            return named.get(0);
        }
        FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
        while (it.hasNext()) {
            Function f = it.next();
            if (f.getName().equalsIgnoreCase(arg)) {
                return f;
            }
        }
        return null;
    }

    private void decompile(String arg) {
        Function f = resolve(arg);
        if (f == null) {
            emit("no function at or named: " + arg);
            return;
        }
        DecompInterface d = new DecompInterface();
        try {
            d.openProgram(currentProgram);
            DecompileResults r = d.decompileFunction(f, 120, monitor);
            if (r != null && r.decompileCompleted() && r.getDecompiledFunction() != null) {
                emit("// " + f.getName(true) + " @ " + f.getEntryPoint() + " (Ghidra reconstruction: confirm in disassembly)");
                for (String line : r.getDecompiledFunction().getC().split("\n")) {
                    if (!emit(line)) {
                        return;
                    }
                }
            }
            else {
                emit("decompile failed: " + (r == null ? "no result" : r.getErrorMessage()));
            }
        }
        finally {
            d.dispose();
        }
    }

    private void xrefs(String arg) {
        Address target = null;
        Function f = resolve(arg);
        if (f != null) {
            target = f.getEntryPoint();
        }
        else if (arg.matches("(0x)?[0-9a-fA-F]{4,}")) {
            target = toAddr(arg.startsWith("0x") ? arg.substring(2) : arg);
        }
        if (target == null) {
            emit("no address or function: " + arg);
            return;
        }
        emit("from\ttype\tfunction");
        ReferenceIterator refs = currentProgram.getReferenceManager().getReferencesTo(target);
        while (refs.hasNext()) {
            Reference r = refs.next();
            Function caller = getFunctionContaining(r.getFromAddress());
            String name = caller == null ? "-" : caller.getName(true);
            if (!emit(r.getFromAddress() + "\t" + r.getReferenceType() + "\t" + name)) {
                return;
            }
        }
    }
}
