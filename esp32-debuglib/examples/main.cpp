/*
    debug_lib test — ESP32-C3 mini (no peripherals)

    Simula una app con:
      - Variables globales de todos los tipos soportados
      - Variables locales con RAII guard
      - Vectores y arrays registrados (read-only)
      - Prints de todos los niveles en distintos archivos simulados
      - Un breakpoint disparable por contador
      - Auto-broadcast de variables cada 500 ms
      - Mutación de variables en runtime para ver cambios en vivo
*/

#include <Arduino.h>
#include "debug_lib.h"

// ─────────────────────────────────────────────────────────────────────────────
// Global variables — todas registradas
// ─────────────────────────────────────────────────────────────────────────────

// Numerics
int       g_counter      = 0;
int       g_errorCount   = 0;
uint32_t  g_uptimeMs     = 0;
float     g_temperature  = 22.5f;
float     g_voltage      = 3.30f;
bool      g_heaterOn     = false;
bool      g_wifiConn     = false;

// String
String    g_status       = "IDLE";
String    g_lastError    = "none";

// Array & vector (read-only from CLI)
int       g_samples[8]   = {10, 20, 30, 40, 50, 60, 70, 80};
std::vector<float> g_history;   // filled during runtime

// ─────────────────────────────────────────────────────────────────────────────
// Simulated subsystem state (mutates over time)
// ─────────────────────────────────────────────────────────────────────────────

static uint32_t lastPrintMs     = 0;
static uint32_t lastMutationMs  = 0;
static uint32_t lastBreakMs     = 0;
static uint8_t  printPhase      = 0;
static uint8_t  mutationPhase   = 0;
static bool     breakpointFired = false;

// ─────────────────────────────────────────────────────────────────────────────
// Helper: simulate sensor read
// ─────────────────────────────────────────────────────────────────────────────

static float fakeSensorRead() {
    // Sawtooth 20–30 °C cycling slowly
    static float val = 20.0f;
    val += 0.3f;
    if (val > 30.0f) val = 20.0f;
    return val;
}

static float fakeBatteryVoltage() {
    static float v = 4.20f;
    v -= 0.005f;
    if (v < 3.00f) v = 4.20f;
    return v;
}

// ─────────────────────────────────────────────────────────────────────────────
// Simulated "sensor task" — runs inline, uses DBG_LOCAL
// ─────────────────────────────────────────────────────────────────────────────

void runSensorTask() {
    int rawADC = (int)(fakeSensorRead() * 100.0f);   // fake ADC value
    DBG_LOCAL("sensor/rawADC", rawADC);

    g_temperature = fakeSensorRead();
    g_voltage     = fakeBatteryVoltage();

    // Keep rolling history (max 16)
    g_history.push_back(g_temperature);
    if (g_history.size() > 16) g_history.erase(g_history.begin());

    if (g_temperature > 28.0f) {
        g_heaterOn = false;
        print_warn("sensor: high temp %.2f°C — heater OFF", g_temperature);
    } else if (g_temperature < 22.0f) {
        g_heaterOn = true;
        print_info("sensor: low temp %.2f°C — heater ON", g_temperature);
    }

    if (g_voltage < 3.30f) {
        print_warn("battery: low voltage %.3fV", g_voltage);
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Simulated "network task" — rotates status string
// ─────────────────────────────────────────────────────────────────────────────

void runNetworkTask() {
    static uint8_t netPhase = 0;

    switch (netPhase % 5) {
        case 0:
            g_status   = "CONNECTING";
            g_wifiConn = false;
            print_debug("net: attempting connection (phase %u)", netPhase);
            break;
        case 1:
            g_status   = "CONNECTED";
            g_wifiConn = true;
            print_info("net: WiFi connected, RSSI=-65 dBm");
            break;
        case 2:
            g_status = "TRANSMITTING";
            print_info("net: sending payload (%d bytes)", 64 + (g_counter % 32));
            break;
        case 3:
            g_status = "IDLE";
            print_debug("net: idle, waiting next cycle");
            break;
        case 4:
            // Simulate occasional error
            g_errorCount++;
            g_lastError = "TIMEOUT_" + String(g_errorCount);
            g_status    = "ERROR";
            g_wifiConn  = false;
            print_error("net: timeout error #%d", g_errorCount);
            break;
    }

    netPhase++;
}

// ─────────────────────────────────────────────────────────────────────────────
// Print rotation — one message per level on each call
// ─────────────────────────────────────────────────────────────────────────────

void runPrintRotation() {
    switch (printPhase % 6) {
        case 0:
            print_info("loop: tick #%d  uptime=%lums", g_counter, g_uptimeMs);
            break;
        case 1:
            print_debug("debug: heater=%s  wifi=%s  status=%s",
                        g_heaterOn  ? "ON"  : "OFF",
                        g_wifiConn  ? "YES" : "NO",
                        g_status.c_str());
            break;
        case 2:
            print_warn("warn: error count is now %d", g_errorCount);
            break;
        case 3:
            print_info("sensor: temp=%.2f°C  voltage=%.3fV",
                       g_temperature, g_voltage);
            break;
        case 4:
            print_error("error: last error was [%s]", g_lastError.c_str());
            break;
        case 5:
            print_debug("debug: history size=%u  samples[0]=%d",
                        (unsigned)g_history.size(), g_samples[0]);
            break;
    }
    printPhase++;
}

// ─────────────────────────────────────────────────────────────────────────────
// Mutation rotation — changes global vars so the monitor shows live updates
// ─────────────────────────────────────────────────────────────────────────────

void runMutations() {
    switch (mutationPhase % 8) {
        case 0:
            g_samples[0] = random(0, 255);
            break;
        case 1:
            g_samples[4] = g_counter % 100;
            break;
        case 2:
            g_status = (g_counter % 2 == 0) ? "RUNNING" : "STANDBY";
            break;
        case 3:
            g_heaterOn = !g_heaterOn;
            break;
        case 4:
            g_temperature += ((float)(random(-10, 10))) / 10.0f;
            break;
        case 5:
            g_lastError = (g_errorCount > 0)
                          ? ("ERR_" + String(g_errorCount))
                          : "none";
            break;
        case 6:
            g_wifiConn = (g_counter % 3 != 0);
            break;
        case 7:
            // Rotate through sample array
            for (int i = 0; i < 8; i++) {
                g_samples[i] = (g_samples[i] + 5) % 256;
            }
            break;
    }
    mutationPhase++;
}

// ─────────────────────────────────────────────────────────────────────────────
// setup()
// ─────────────────────────────────────────────────────────────────────────────

void setup() {
    Serial.begin(115200);
    delay(500);   // let serial settle on C3

    // Init debug lib — on ESP32 this starts the auto-update FreeRTOS task
    Debug.begin(&Serial, /*refreshMs=*/50, /*autoUpdateTask=*/true);

    // Enable periodic silent variable broadcast every 500 ms
    Debug.enableVarBroadcast(500);

    // ── Register all global variables ───────────────────────────────────────
    DBG_REGISTER_VAR("loop/counter",    g_counter);
    DBG_REGISTER_VAR("loop/errorCount", g_errorCount);
    DBG_REGISTER_VAR("loop/uptimeMs",   g_uptimeMs);

    DBG_REGISTER_VAR("sensor/temperature", g_temperature);
    DBG_REGISTER_VAR("sensor/voltage",     g_voltage);
    DBG_REGISTER_VAR("sensor/heaterOn",    g_heaterOn);

    DBG_REGISTER_VAR("net/wifiConn",   g_wifiConn);
    DBG_REGISTER_VAR("net/status",     g_status);
    DBG_REGISTER_VAR("net/lastError",  g_lastError);

    // Read-only aggregates
    DBG_REGISTER_ARRAY("sensor/samples",  g_samples);
    DBG_REGISTER_VECTOR("sensor/history", g_history);

    // Seed history with a few values so it's not empty at start
    for (int i = 0; i < 5; i++) g_history.push_back(20.0f + i * 0.5f);

    print_info("setup: debug_lib test started on ESP32-C3");
    print_info("setup: broadcast interval=500ms  refresh=50ms");
    print_debug("setup: free heap=%u bytes", (unsigned)ESP.getFreeHeap());
}

// ─────────────────────────────────────────────────────────────────────────────
// loop()
// ─────────────────────────────────────────────────────────────────────────────

void loop() {
    uint32_t now = millis();
    g_uptimeMs   = now;
    g_counter++;

    // ── Prints every 800 ms ──────────────────────────────────────────────────
    if (now - lastPrintMs >= 800) {
        lastPrintMs = now;
        runPrintRotation();
        runSensorTask();

        // Network task every ~4 seconds (every 5th print cycle)
        if (g_counter % 5 == 0) {
            runNetworkTask();
        }
    }

    // ── Mutations every 1200 ms ──────────────────────────────────────────────
    if (now - lastMutationMs >= 1200) {
        lastMutationMs = now;
        runMutations();
    }

    // ── Breakpoint once after 15 seconds, fires a single time ───────────────
    if (!breakpointFired && now >= 15000) {
        breakpointFired = true;
        print_warn("loop: triggering demo breakpoint now");
        breakpoint("demo: inspecting state after 15s of runtime");
        // Execution resumes here after the user sends 'continue' from the CLI
        print_info("loop: breakpoint released, continuing");
    }

    // If the auto-task is NOT running (non-ESP32 or disabled), call manually
    // Debug.update();

    delay(10);
}