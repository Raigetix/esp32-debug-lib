#include "debug_lib.h"

#ifndef DEBUGLIB_DISABLE_GLOBAL
DebugLib Debug;
#endif

DebugLib::DebugLib() {
    cmdBuffer[0] = '\0';
}

void DebugLib::begin(Stream* out_serial,
                     uint32_t refreshMs,
                     bool autoUpdateTask,
                     uint32_t taskStackSize,
                     uint8_t taskPriority) {
    output = out_serial;
    refreshTime = refreshMs;

    outln("");
    outln("[DebugLib] Started");
    outln("Type 'help' for commands.");
    out("> ");

#if defined(ARDUINO_ARCH_ESP32)
    if (autoUpdateTask && !autoTaskStarted) {
        BaseType_t result = xTaskCreate(
            DebugLib::updateTask,
            "DebugUpdateTask",
            taskStackSize,
            this,
            taskPriority,
            &updateTaskHandle
        );

        if (result == pdPASS) {
            autoTaskStarted = true;
            outln("");
            outln("[DebugLib] Auto-update task started");
            out("> ");
        } else {
            outln("");
            outln("[DebugLib] Failed to start auto-update task. Call Debug.update() manually.");
            out("> ");
        }
    }
#else
    (void)autoUpdateTask;
    (void)taskStackSize;
    (void)taskPriority;
    outln("");
    outln("[DebugLib] Auto-update task is available only on ESP32. Call Debug.update() manually.");
    out("> ");
#endif
}

#if defined(ARDUINO_ARCH_ESP32)
void DebugLib::updateTask(void* param) {
    DebugLib* dbg = static_cast<DebugLib*>(param);

    for (;;) {
        dbg->update();
        vTaskDelay(pdMS_TO_TICKS(dbg->refreshTime));
    }
}
#endif

void DebugLib::setRefreshMs(uint32_t refreshMs) {
    refreshTime = refreshMs;
}

void DebugLib::setGcTolerance(size_t bytes) {
    gcTolerance = bytes;
}

void DebugLib::enableVarBroadcast(uint32_t intervalMs) {
    varBroadcastMs      = intervalMs;
    varBroadcastEnabled = true;
    varBroadcastLast    = 0;   // fire immediately on next update()
}

void DebugLib::disableVarBroadcast() {
    varBroadcastEnabled = false;
}

const char* DebugLib::levelToStr(DebugLevel level) {
    switch (level) {
        case DEBUG_INFO:  return "info";
        case DEBUG_WARN:  return "warn";
        case DEBUG_ERROR: return "error";
        case DEBUG_DEBUG: return "debug";
        default:          return "unknown";
    }
}

DebugLevel DebugLib::strToLevel(const String& level, bool* ok) {
    String l = level;
    l.trim();
    l.toLowerCase();

    if (l == "info")  { if (ok) *ok = true; return DEBUG_INFO;  }
    if (l == "warn")  { if (ok) *ok = true; return DEBUG_WARN;  }
    if (l == "error") { if (ok) *ok = true; return DEBUG_ERROR; }
    if (l == "debug") { if (ok) *ok = true; return DEBUG_DEBUG; }

    if (ok) *ok = false;
    return DEBUG_INFO;
}

void DebugLib::flush(void) {
    if (output) output->flush();
}

void DebugLib::out(const String& s) {
    if (output) output->print(s);
}

void DebugLib::outln(const String& s) {
    if (output) output->println(s);
}

void DebugLib::outPrintf(const char* fmt, ...) {
    if (!output) return;

    char buffer[DEBUGLIB_PRINT_BUFFER_SIZE];

    va_list args;
    va_start(args, fmt);
    vsnprintf(buffer, sizeof(buffer), fmt, args);
    va_end(args);

    output->print(buffer);
}

void DebugLib::print(DebugLevel level, const char* file, int line, const char* fmt, ...) {
    if (!output) return;
    if (!printsEnabled) return;
    if (filterEnabled && level != filterLevel) return;

    char msg[DEBUGLIB_PRINT_BUFFER_SIZE];

    va_list args;
    va_start(args, fmt);
    vsnprintf(msg, sizeof(msg), fmt, args);
    va_end(args);

    outPrintf("[%s:%d] [%s] %s\n", file, line, levelToStr(level), msg);

    if (cmdIndex > 0) {
        out("> ");
        output->write((const uint8_t*)cmdBuffer, cmdIndex);
    }

    flush();
}

void DebugLib::setBreakpoint(const char* file, int line, const char* msg) {
    if (!output) return;
    if (!breakpointEnabled) return;

    inBreakpoint = true;

    outPrintf("\n[BREAKPOINT] %s:%d -> %s\n", file, line, msg);
    outln("Commands available while stopped:");
    outln("  continue | c    resume execution");
    outln("  disable         resume and disable all breakpoints");
    outln("  list/get/set    inspect or edit registered variables");
    out("> ");

    flush();

    while (inBreakpoint) {
        bool shouldSelfProcess = true;

#if defined(ARDUINO_ARCH_ESP32)
        if (autoTaskStarted && updateTaskHandle != nullptr) {
            if (xTaskGetCurrentTaskHandle() != updateTaskHandle) {
                shouldSelfProcess = false; // update task will process CLI
            }
        }
#endif

        if (shouldSelfProcess) {
            update();
        }

        delay(10);
    }
}

void DebugLib::update() {
    if (!output) return;

    garbageCollector();

    // Periodic silent variable broadcast
    if (varBroadcastEnabled && !vars.empty()) {
        uint32_t now = millis();
        if ((now - varBroadcastLast) >= varBroadcastMs) {
            varBroadcastLast = now;
            printVarsCompact();
        }
    }

    while (output->available()) {
        char c = (char)output->read();

        if (c == '\r') {
            continue;
        }

        if (c == '\n') {
            cmdBuffer[cmdIndex] = '\0';
            outln("");

            String cmd(cmdBuffer);
            cmd.trim();

            processCommand(cmd);

            cmdIndex = 0;
            cmdBuffer[0] = '\0';
            out("> ");
        } else if (c == '\b' || c == 127) {
            if (cmdIndex > 0) {
                cmdIndex--;
                cmdBuffer[cmdIndex] = '\0';
                out("\b \b");
            }
        } else {
            if (cmdIndex < DEBUGLIB_CMD_BUFFER_SIZE - 1) {
                cmdBuffer[cmdIndex++] = c;
                cmdBuffer[cmdIndex] = '\0';
                output->write((uint8_t)c);
            }
        }
    }
}

void DebugLib::processCommand(String cmd) {
    cmd.trim();

    if (cmd.length() == 0) return;

    if (cmd == "help" || cmd == "?") {
        printHelp();
    }
    else if (cmd == "status") {
        printStatus();
    }
    else if (cmd.startsWith("list")) {
        processListCommand(cmd);
    }
    else if (cmd.startsWith("get ")) {
        processGetCommand(cmd);
    }
    else if (cmd.startsWith("set ")) {
        processSetCommand(cmd);
    }
    else if (cmd == "mute") {
        printsEnabled = false;
        outln("Prints muted");
    }
    else if (cmd == "unmute") {
        printsEnabled = true;
        outln("Prints unmuted");
    }
    else if (cmd.startsWith("filter ")) {
        String arg = cmd.substring(7);
        arg.trim();

        if (arg == "all") {
            filterEnabled = false;
            outln("Filter disabled. Showing all print levels.");
            return;
        }

        bool ok = false;
        DebugLevel level = strToLevel(arg, &ok);
        if (!ok) {
            outln("Unknown filter level. Use: info, warn, error, debug, all");
            return;
        }

        filterEnabled = true;
        filterLevel = level;
        outPrintf("Filter set to [%s]\n", levelToStr(filterLevel));
    }
    else if (cmd == "nofilter") {
        filterEnabled = false;
        outln("Filter disabled. Showing all print levels.");
    }
    else if (cmd == "continue" || cmd == "c") {
        inBreakpoint = false;
        outln("Continuing execution");
    }
    else if (cmd == "disable") {
        inBreakpoint = false;
        breakpointEnabled = false;
        outln("Breakpoints disabled");
    }
    else if (cmd == "enable bkp" || cmd == "enable breakpoint" || cmd == "enable breakpoints") {
        breakpointEnabled = true;
        outln("Breakpoints enabled");
    }
    else if (cmd == "gc") {
        size_t removed = garbageCollector();
        outPrintf("GC removed %u variable(s)\n", (unsigned)removed);
    }
    else if (cmd == "purge locals") {
        purgeLocalVars();
        outln("Local variables purged");
    }
    else {
        outln("Unknown command. Type 'help' for available commands.");
    }
}

void DebugLib::printHelp() {
    outln("Available commands:");
    outln("  help | ?                     show this help");
    outln("  status                       show debugger status");
    outln("");
    outln("Variables:");
    outln("  list                         show all registered variables");
    outln("  list global                  show only global/persistent variables");
    outln("  list local                   show only local variables");
    outln("  list file <filename>         show variables registered in a file");
    outln("  list func <function>         show variables registered in a function");
    outln("  get <var>                    show a variable value");
    outln("  get <var>@global             show global variable with that name");
    outln("  get <var>@local              show local variable with that name");
    outln("  get <var>@<function>         show variable registered in function");
    outln("  set <var>=<value>            edit a variable");
    outln("  set <var>@global=<value>     edit global variable");
    outln("  set <var>@<function>=<value> edit variable in function");
    outln("");
    outln("Prints:");
    outln("  mute                         disable all prints");
    outln("  unmute                       enable prints");
    outln("  filter <level>               show only one level: info, warn, error, debug");
    outln("  filter all | nofilter        disable print filter");
    outln("");
    outln("Breakpoints:");
    outln("  continue | c                 resume from breakpoint");
    outln("  disable                      resume and disable all breakpoints");
    outln("  enable bkp                   enable breakpoints again");
    outln("");
    outln("Maintenance:");
    outln("  gc                           remove invalid/null duplicated debug entries");
    outln("  purge locals                 remove all local variables from registry");
}

void DebugLib::printStatus() {
    outln("DebugLib status:");
    outPrintf("  prints:      %s\n", printsEnabled ? "enabled" : "muted");
    outPrintf("  filter:      %s", filterEnabled ? "enabled" : "disabled");
    if (filterEnabled) outPrintf(" [%s]", levelToStr(filterLevel));
    outln("");
    outPrintf("  breakpoint:  %s\n", breakpointEnabled ? "enabled" : "disabled");
    outPrintf("  stopped:     %s\n", inBreakpoint ? "yes" : "no");
    outPrintf("  variables:   %u\n", (unsigned)vars.size());
    outPrintf("  refresh ms:  %lu\n", (unsigned long)refreshTime);
}

void DebugLib::processListCommand(const String& cmd) {
    if (cmd == "list") {
        outln("All variables:");
        for (const auto& v : vars) printVar(v);
        return;
    }

    if (cmd == "list global") {
        outln("Global variables:");
        for (const auto& v : vars) {
            if (!v.isLocal) printVar(v);
        }
        return;
    }

    if (cmd == "list local") {
        outln("Local variables:");
        for (const auto& v : vars) {
            if (v.isLocal) printVar(v);
        }
        return;
    }

    if (cmd.startsWith("list file ")) {
        String fileName = cmd.substring(10);
        fileName.trim();

        outPrintf("Variables in file '%s':\n", fileName.c_str());

        for (const auto& v : vars) {
            if (v.file.endsWith(fileName)) printVar(v);
        }
        return;
    }

    if (cmd.startsWith("list func ")) {
        String funcName = cmd.substring(10);
        funcName.trim();

        outPrintf("Variables in function '%s':\n", funcName.c_str());

        for (const auto& v : vars) {
            if (v.function == funcName) printVar(v);
        }
        return;
    }

    outln("Unknown list option. Use:");
    outln("  list");
    outln("  list global");
    outln("  list local");
    outln("  list file <filename>");
    outln("  list func <function>");
}

void DebugLib::processGetCommand(const String& cmd) {
    String token = cmd.substring(4);
    token.trim();

    if (token.length() == 0) {
        outln("Usage: get <var> or get <var>@<scope>");
        return;
    }

    std::vector<DebugVar*> matches;
    findMatches(token, matches);

    if (matches.empty()) {
        outln("Variable not found");
        return;
    }

    if (matches.size() == 1) {
        printVar(*matches[0]);
        return;
    }

    outln("Multiple matches:");
    for (auto* v : matches) printVar(*v);
    outln("Specify scope: get <var>@global, get <var>@local, or get <var>@<function>");
}

void DebugLib::processSetCommand(const String& cmd) {
    int sep = cmd.indexOf('=');
    if (sep < 0) {
        outln("Usage: set <var>=<value> or set <var>@<scope>=<value>");
        return;
    }

    String token = cmd.substring(4, sep);
    String value = cmd.substring(sep + 1);
    token.trim();
    value.trim();

    if (token.length() == 0) {
        outln("Missing variable name");
        return;
    }

    std::vector<DebugVar*> matches;
    findMatches(token, matches);

    if (matches.empty()) {
        outln("Variable not found");
        return;
    }

    if (matches.size() > 1) {
        outln("Multiple matches. Refusing to edit an ambiguous variable:");
        for (auto* v : matches) printVarShort(*v);
        outln("Specify scope: set <var>@global=<value>, set <var>@local=<value>, or set <var>@<function>=<value>");
        return;
    }

    DebugVar* v = matches[0];

    if (v->readOnly) {
        outln("Variable is read-only from CLI");
        printVar(*v);
        return;
    }

    if (!v->fromString || !v->fromString(v->ptr, value)) {
        outln("Could not parse value for this variable type");
        printVar(*v);
        return;
    }

    out("Updated ");
    printVar(*v);
}

void DebugLib::printVar(const DebugVar& v) {
    if (!v.ptr) {
        outPrintf("  %s = <null> (%s:%d, %s) [%s, %s]\n",
                  v.name.c_str(),
                  v.file.c_str(),
                  v.line,
                  v.function.c_str(),
                  v.isLocal ? "local" : "global",
                  v.typeName.c_str());
        return;
    }

    String value = v.toString ? v.toString(v.ptr) : "<no converter>";

    outPrintf("  %s = %s (%s:%d, %s) [%s, %s%s]\n",
              v.name.c_str(),
              value.c_str(),
              v.file.c_str(),
              v.line,
              v.function.c_str(),
              v.isLocal ? "local" : "global",
              v.typeName.c_str(),
              v.readOnly ? ", read-only" : "");
}

void DebugLib::printVarShort(const DebugVar& v) {
    outPrintf("  %s (%s:%d, %s) [%s, %s%s]\n",
              v.name.c_str(),
              v.file.c_str(),
              v.line,
              v.function.c_str(),
              v.isLocal ? "local" : "global",
              v.typeName.c_str(),
              v.readOnly ? ", read-only" : "");
}

bool DebugLib::tokenMatchesVar(const String& token, const DebugVar& v) {
    String name = token;
    String scope;

    int at = token.indexOf('@');
    if (at >= 0) {
        name = token.substring(0, at);
        scope = token.substring(at + 1);
        name.trim();
        scope.trim();
    }

    if (v.name != name) return false;

    if (scope.length() == 0) return true;

    String scopeLower = scope;
    scopeLower.toLowerCase();

    if (scopeLower == "global") return !v.isLocal;
    if (scopeLower == "local") return v.isLocal;

    if (v.function == scope) return true;
    if (v.file.endsWith(scope)) return true;

    return false;
}

void DebugLib::findMatches(const String& token, std::vector<DebugVar*>& matches) {
    matches.clear();

    for (auto& v : vars) {
        if (tokenMatchesVar(token, v)) {
            matches.push_back(&v);
        }
    }
}

void DebugLib::upsertVar(const DebugVar& var) {
    // Avoid duplicate entries when a local variable is repeatedly registered
    // from the same file/function/line without RAII unregister.
    for (auto& existing : vars) {
        bool sameRegistration =
            existing.name == var.name &&
            existing.file == var.file &&
            existing.function == var.function &&
            existing.line == var.line &&
            existing.isLocal == var.isLocal;

        if (sameRegistration) {
            existing = var;
            return;
        }
    }

    vars.push_back(var);
}

void DebugLib::unregisterVar(void* ptr) {
    if (!ptr) return;

    for (auto it = vars.begin(); it != vars.end(); ) {
        if (it->ptr == ptr) {
            it = vars.erase(it);
        } else {
            ++it;
        }
    }
}

void DebugLib::purgeLocalVars() {
    for (auto it = vars.begin(); it != vars.end(); ) {
        if (it->isLocal) {
            it = vars.erase(it);
        } else {
            ++it;
        }
    }
}

// Emits one compact line per variable, prefixed with ##VAR## so the desktop
// monitor can parse and suppress them from the visible log.
// Format: ##VAR## name=value|file:line|function|scope|type[|ro]
void DebugLib::printVarsCompact() {
    for (const auto& v : vars) {
        if (!v.ptr) continue;

        String value = v.toString ? v.toString(v.ptr) : "";

        outPrintf("##VAR## %s=%s|%s:%d|%s|%s|%s%s\n",
                  v.name.c_str(),
                  value.c_str(),
                  v.file.c_str(),
                  v.line,
                  v.function.c_str(),
                  v.isLocal ? "local" : "global",
                  v.typeName.c_str(),
                  v.readOnly ? "|ro" : "");
    }
}

size_t DebugLib::garbageCollector() {
    size_t removed = 0;

    for (auto it = vars.begin(); it != vars.end(); ) {
        if (it->ptr == nullptr) {
            it = vars.erase(it);
            removed++;
        } else {
            ++it;
        }
    }

    // NOTE:
    // We intentionally do not try to detect expired stack pointers here.
    // In C/C++, a pointer to a local variable is not automatically set to null
    // after the function returns. Use DBG_LOCAL(...) for automatic RAII cleanup,
    // or DBG_UNREGISTER_VAR(...) for manual cleanup.

    (void)gcTolerance;
    return removed;
}

DebugVarGuard::~DebugVarGuard() {
    if (debug && ptr) {
        debug->unregisterVar(ptr);
        ptr = nullptr;
    }
}
