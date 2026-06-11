#pragma once

/*
    DebugLib - Arduino/ESP32 runtime debug helper

    Features:
    - Formatted logs with file/line and level
    - Interactive CLI over any Stream (Serial, USBSerial, etc.)
    - Runtime variable registry: get/set/list
    - Variable metadata: file, function, line, global/local
    - RAII guard for local variables
    - Blocking breakpoints that still allow CLI commands
    - Optional auto-update task on ESP32

    Recommended PlatformIO location:
      lib/debug_lib/debug_lib.h
      lib/debug_lib/debug_lib.cpp
*/

#include <Arduino.h>
#include <vector>
#include <functional>
#include <stdarg.h>
#include <type_traits>
#include <stdlib.h>

// -----------------------------------------------------------------------------
// Configuration
// -----------------------------------------------------------------------------

#ifndef DEBUGLIB_CMD_BUFFER_SIZE
#define DEBUGLIB_CMD_BUFFER_SIZE 128
#endif

#ifndef DEBUGLIB_PRINT_BUFFER_SIZE
#define DEBUGLIB_PRINT_BUFFER_SIZE 256
#endif

#ifndef DEBUGLIB_VECTOR_MAX_PRINT
#define DEBUGLIB_VECTOR_MAX_PRINT 32
#endif

#ifndef DEBUGLIB_FUNC
#define DEBUGLIB_FUNC __func__
#endif

// -----------------------------------------------------------------------------
// Log levels
// -----------------------------------------------------------------------------

enum DebugLevel {
    DEBUG_INFO,
    DEBUG_WARN,
    DEBUG_ERROR,
    DEBUG_DEBUG
};

// -----------------------------------------------------------------------------
// Type conversion helpers
// -----------------------------------------------------------------------------

template <typename T, typename Enable = void>
struct DebugTypeTraits {
    static String typeName() {
        return "unsupported";
    }

    static String toString(void*) {
        return "<unsupported type>";
    }

    static bool fromString(void*, const String&) {
        return false;
    }
};

template <typename T>
struct DebugTypeTraits<T, typename std::enable_if<std::is_same<T, bool>::value>::type> {
    static String typeName() {
        return "bool";
    }

    static String toString(void* p) {
        return (*(bool*)p) ? "true" : "false";
    }

    static bool fromString(void* p, const String& s) {
        String t = s;
        t.trim();
        t.toLowerCase();

        if (t == "1" || t == "true" || t == "on" || t == "yes") {
            *(bool*)p = true;
            return true;
        }

        if (t == "0" || t == "false" || t == "off" || t == "no") {
            *(bool*)p = false;
            return true;
        }

        return false;
    }
};

template <typename T>
struct DebugTypeTraits<T, typename std::enable_if<
    std::is_integral<T>::value &&
    !std::is_same<T, bool>::value &&
    std::is_signed<T>::value
>::type> {
    static String typeName() {
        return "int";
    }

    static String toString(void* p) {
        char buf[32];
        snprintf(buf, sizeof(buf), "%ld", (long)(*(T*)p));
        return String(buf);
    }

    static bool fromString(void* p, const String& s) {
        char* end = nullptr;
        long value = strtol(s.c_str(), &end, 0);
        if (end == s.c_str()) return false;
        *(T*)p = (T)value;
        return true;
    }
};

template <typename T>
struct DebugTypeTraits<T, typename std::enable_if<
    std::is_integral<T>::value &&
    !std::is_same<T, bool>::value &&
    std::is_unsigned<T>::value
>::type> {
    static String typeName() {
        return "uint";
    }

    static String toString(void* p) {
        char buf[32];
        snprintf(buf, sizeof(buf), "%lu", (unsigned long)(*(T*)p));
        return String(buf);
    }

    static bool fromString(void* p, const String& s) {
        char* end = nullptr;
        unsigned long value = strtoul(s.c_str(), &end, 0);
        if (end == s.c_str()) return false;
        *(T*)p = (T)value;
        return true;
    }
};

template <typename T>
struct DebugTypeTraits<T, typename std::enable_if<std::is_floating_point<T>::value>::type> {
    static String typeName() {
        return "float";
    }

    static String toString(void* p) {
        return String((double)(*(T*)p), 4);
    }

    static bool fromString(void* p, const String& s) {
        char* end = nullptr;
        double value = strtod(s.c_str(), &end);
        if (end == s.c_str()) return false;
        *(T*)p = (T)value;
        return true;
    }
};

template <>
struct DebugTypeTraits<String, void> {
    static String typeName() {
        return "String";
    }

    static String toString(void* p) {
        return *(String*)p;
    }

    static bool fromString(void* p, const String& s) {
        *(String*)p = s;
        return true;
    }
};

// -----------------------------------------------------------------------------
// Debug variable descriptor
// -----------------------------------------------------------------------------

struct DebugVar {
    String name;
    void* ptr = nullptr;
    size_t size = 0;

    String file;
    String function;
    int line = 0;

    bool isLocal = false;
    bool readOnly = false;

    String typeName;

    std::function<String(void*)> toString;
    std::function<bool(void*, const String&)> fromString;
};

// -----------------------------------------------------------------------------
// Main class
// -----------------------------------------------------------------------------

class DebugLib {
public:
    DebugLib();

    void begin(Stream* out = &Serial,
               uint32_t refreshMs = 50,
               bool autoUpdateTask = true,
               uint32_t taskStackSize = 4096,
               uint8_t taskPriority = 1);

    void update();

    void print(DebugLevel level, const char* file, int line, const char* fmt, ...);
    void setBreakpoint(const char* file, int line, const char* msg);

    void setRefreshMs(uint32_t refreshMs);
    void setGcTolerance(size_t bytes);

    // Enable periodic silent broadcast of all registered variables.
    // The monitor tool reads the ##VAR## lines; they are invisible in the log.
    void enableVarBroadcast(uint32_t intervalMs = 500);
    void disableVarBroadcast();

    void unregisterVar(void* ptr);
    void purgeLocalVars();

    template <typename T>
    void registerVar(const String& name,
                     T* var,
                     const char* file,
                     const char* function,
                     int line,
                     bool isLocal = false) {
        if (!var) return;

        DebugVar v;
        v.name = name;
        v.ptr = (void*)var;
        v.size = sizeof(T);
        v.file = String(file);
        v.function = String(function);
        v.line = line;
        v.isLocal = isLocal;
        v.readOnly = false;
        v.typeName = DebugTypeTraits<T>::typeName();

        v.toString = [](void* p) -> String {
            return DebugTypeTraits<T>::toString(p);
        };

        v.fromString = [](void* p, const String& s) -> bool {
            return DebugTypeTraits<T>::fromString(p, s);
        };

        upsertVar(v);
    }

    template <typename T>
    void registerVector(const String& name,
                        std::vector<T>* vec,
                        const char* file,
                        const char* function,
                        int line,
                        bool isLocal = false,
                        size_t maxElements = DEBUGLIB_VECTOR_MAX_PRINT) {
        if (!vec) return;

        DebugVar v;
        v.name = name;
        v.ptr = (void*)vec;
        v.size = sizeof(std::vector<T>);
        v.file = String(file);
        v.function = String(function);
        v.line = line;
        v.isLocal = isLocal;
        v.readOnly = true;
        v.typeName = "std::vector";

        v.toString = [maxElements](void* p) -> String {
            std::vector<T>* data = (std::vector<T>*)p;

            String out = "[";
            size_t n = data->size();
            size_t count = (n < maxElements) ? n : maxElements;

            for (size_t i = 0; i < count; i++) {
                if (i > 0) out += ", ";
                T temp = (*data)[i];
                out += DebugTypeTraits<T>::toString((void*)&temp);
            }

            if (n > maxElements) {
                if (count > 0) out += ", ";
                out += "... ";
                out += String(n);
                out += " total";
            }

            out += "]";
            return out;
        };

        v.fromString = [](void*, const String&) -> bool {
            return false;
        };

        upsertVar(v);
    }

    template <typename T, size_t N>
    void registerArray(const String& name,
                       T (&arr)[N],
                       const char* file,
                       const char* function,
                       int line,
                       bool isLocal = false,
                       size_t maxElements = DEBUGLIB_VECTOR_MAX_PRINT) {
        DebugVar v;
        v.name = name;
        v.ptr = (void*)arr;
        v.size = sizeof(T) * N;
        v.file = String(file);
        v.function = String(function);
        v.line = line;
        v.isLocal = isLocal;
        v.readOnly = true;
        v.typeName = "array";

        v.toString = [maxElements](void* p) -> String {
            T* data = (T*)p;
            String out = "[";
            size_t count = (N < maxElements) ? N : maxElements;

            for (size_t i = 0; i < count; i++) {
                if (i > 0) out += ", ";
                T temp = data[i];
                out += DebugTypeTraits<T>::toString((void*)&temp);
            }

            if (N > maxElements) {
                if (count > 0) out += ", ";
                out += "... ";
                out += String(N);
                out += " total";
            }

            out += "]";
            return out;
        };

        v.fromString = [](void*, const String&) -> bool {
            return false;
        };

        upsertVar(v);
    }

private:
    Stream* output = nullptr;
    std::vector<DebugVar> vars;

    uint32_t refreshTime = 50;
    size_t gcTolerance = 4096;

    bool printsEnabled = true;
    bool filterEnabled = false;
    DebugLevel filterLevel = DEBUG_INFO;

    bool inBreakpoint = false;
    bool breakpointEnabled = true;

    // Auto variable broadcast
    bool     varBroadcastEnabled = false;
    uint32_t varBroadcastMs      = 500;
    uint32_t varBroadcastLast    = 0;

    char cmdBuffer[DEBUGLIB_CMD_BUFFER_SIZE];
    size_t cmdIndex = 0;

#if defined(ARDUINO_ARCH_ESP32)
    bool autoTaskStarted = false;
    TaskHandle_t updateTaskHandle = nullptr;
#endif

    const char* levelToStr(DebugLevel level);
    DebugLevel strToLevel(const String& level, bool* ok);

    void processCommand(String cmd);
    void processListCommand(const String& cmd);
    void processGetCommand(const String& cmd);
    void processSetCommand(const String& cmd);

    void printHelp();
    void printStatus();
    void printVar(const DebugVar& v);
    void printVarShort(const DebugVar& v);
    void printVarsCompact();   // emits ##VAR## lines for the monitor tool

    void findMatches(const String& token, std::vector<DebugVar*>& matches);
    bool tokenMatchesVar(const String& token, const DebugVar& v);

    void upsertVar(const DebugVar& var);
    size_t garbageCollector();

    void out(const String& s);
    void outln(const String& s);
    void outPrintf(const char* fmt, ...);
    void flush(void);

#if defined(ARDUINO_ARCH_ESP32)
    static void updateTask(void* param);
#endif
};

// -----------------------------------------------------------------------------
// RAII guard for local variables
// -----------------------------------------------------------------------------

class DebugVarGuard {
public:
    template <typename T>
    DebugVarGuard(DebugLib& debugInstance,
                  const String& name,
                  T* var,
                  const char* file,
                  const char* function,
                  int line)
        : debug(&debugInstance), ptr((void*)var) {
        debug->registerVar<T>(name, var, file, function, line, true);
    }

    ~DebugVarGuard();

private:
    DebugLib* debug = nullptr;
    void* ptr = nullptr;

};

// -----------------------------------------------------------------------------
// Global instance
// -----------------------------------------------------------------------------

#ifndef DEBUGLIB_DISABLE_GLOBAL
extern DebugLib Debug;
#endif

// -----------------------------------------------------------------------------
// User macros
// -----------------------------------------------------------------------------

#define print_info(fmt, ...)    Debug.print(DEBUG_INFO,  __FILE__, __LINE__, fmt, ##__VA_ARGS__)
#define print_warn(fmt, ...)    Debug.print(DEBUG_WARN,  __FILE__, __LINE__, fmt, ##__VA_ARGS__)
#define print_error(fmt, ...)   Debug.print(DEBUG_ERROR, __FILE__, __LINE__, fmt, ##__VA_ARGS__)
#define print_debug(fmt, ...)   Debug.print(DEBUG_DEBUG, __FILE__, __LINE__, fmt, ##__VA_ARGS__)

#define breakpoint(msg)         Debug.setBreakpoint(__FILE__, __LINE__, msg)
#define break_here(msg)         Debug.setBreakpoint(__FILE__, __LINE__, msg)

#define DBG_REGISTER_VAR(name, var)      Debug.registerVar(name, &(var), __FILE__, DEBUGLIB_FUNC, __LINE__, false)
#define DBG_REGISTER_LOCAL(name, var)    Debug.registerVar(name, &(var), __FILE__, DEBUGLIB_FUNC, __LINE__, true)
#define DBG_REGISTER_VECTOR(name, vec)   Debug.registerVector(name, &(vec), __FILE__, DEBUGLIB_FUNC, __LINE__, false)
#define DBG_REGISTER_ARRAY(name, arr)    Debug.registerArray(name, arr, __FILE__, DEBUGLIB_FUNC, __LINE__, false)
#define DBG_UNREGISTER_VAR(var)          Debug.unregisterVar(&(var))

#define DEBUGLIB_CONCAT_IMPL(a, b) a##b
#define DEBUGLIB_CONCAT(a, b) DEBUGLIB_CONCAT_IMPL(a, b)

#define DBG_LOCAL(name, var) \
    DebugVarGuard DEBUGLIB_CONCAT(_debug_var_guard_, __LINE__)(Debug, name, &(var), __FILE__, DEBUGLIB_FUNC, __LINE__)
