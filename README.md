# ESP32 DebugLib Monitor

Un sistema de debugging en tiempo real para ESP32 (y familia: S3, C3, C6, etc.) compuesto por una biblioteca Arduino/PlatformIO y una herramienta de escritorio en Python.

![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white)
![PyQt6](https://img.shields.io/badge/UI-PyQt6-41cd52?logo=qt&logoColor=white)
![PlatformIO](https://img.shields.io/badge/PlatformIO-ESP32-orange?logo=platformio&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green)

---

## Contenido del repo

```
├── lib/
│   └── debug_lib/
│       ├── debug_lib.h       # Biblioteca Arduino/PlatformIO
│       └── debug_lib.cpp
├── src/
│   └── main.cpp              # Main de ejemplo / test completo
├── esp32_debug_monitor.py    # Herramienta de escritorio (Python)
└── README.md
```

---

## debug_lib — Biblioteca para ESP32

### Qué hace

- Logs con nivel, archivo y línea de origen
- CLI interactiva por Serial (set/get/list de variables en runtime)
- Registro de variables en tiempo real: escalares, strings, vectores y arrays
- Metadatos por variable: archivo, función, línea, scope (global/local)
- RAII guard para variables locales (se desregistran automáticamente al salir del scope)
- Breakpoints bloqueantes con CLI disponible mientras está pausado
- **Broadcast silencioso de variables** para la herramienta de escritorio (prefijo `##VAR##`)
- Task FreeRTOS automática en ESP32 (o llamada manual a `update()`)

### Instalación (PlatformIO)

Copiá los archivos en `lib/debug_lib/` de tu proyecto. PlatformIO los detecta automáticamente.

```ini
; platformio.ini
[env:lolin_c3_mini]
platform      = espressif32
board         = lolin_c3_mini
framework     = arduino
monitor_speed = 115200
```

### Uso básico

```cpp
#include "debug_lib.h"

int    g_counter   = 0;
float  g_temp      = 22.5f;
bool   g_heaterOn  = false;
String g_status    = "IDLE";

void setup() {
    Serial.begin(115200);
    Debug.begin(&Serial);

    // Activar broadcast automático de variables cada 500 ms
    Debug.enableVarBroadcast(500);

    // Registrar variables globales
    DBG_REGISTER_VAR("app/counter",  g_counter);
    DBG_REGISTER_VAR("app/temp",     g_temp);
    DBG_REGISTER_VAR("app/heater",   g_heaterOn);
    DBG_REGISTER_VAR("app/status",   g_status);
}

void loop() {
    g_counter++;
    print_info("tick #%d", g_counter);
    print_warn("temperatura: %.2f°C", g_temp);
    print_error("algo salió mal: %s", g_status.c_str());
    print_debug("debug interno: heater=%s", g_heaterOn ? "ON" : "OFF");
    delay(1000);
}
```

### Macros disponibles

#### Prints

```cpp
print_info("mensaje %d", valor);
print_warn("advertencia");
print_error("error: %s", descripcion);
print_debug("valor interno: %f", x);
```

Formato emitido: `[archivo.cpp:línea] [nivel] mensaje`

#### Registro de variables

```cpp
DBG_REGISTER_VAR("nombre", variable);          // global — persiste
DBG_REGISTER_LOCAL("nombre", variable);        // local — hay que desregistrar manualmente
DBG_LOCAL("nombre", variable);                 // local con RAII: se desregistra al salir del scope
DBG_REGISTER_VECTOR("nombre", miVector);       // std::vector (read-only desde CLI)
DBG_REGISTER_ARRAY("nombre", miArray);         // array estático (read-only desde CLI)
DBG_UNREGISTER_VAR(variable);                  // desregistrar manualmente
```

#### Breakpoints

```cpp
breakpoint("mensaje descriptivo");
// La ejecución se pausa aquí hasta que el usuario envía 'continue' por Serial
```

#### Broadcast automático

```cpp
Debug.enableVarBroadcast(500);    // cada 500 ms emite todas las variables con prefijo ##VAR##
Debug.disableVarBroadcast();      // desactivar
```

### CLI por Serial

Mientras el firmware corre, podés escribir comandos directamente por el monitor serial:

| Comando | Descripción |
|---|---|
| `help` | Lista todos los comandos disponibles |
| `list` | Muestra todas las variables registradas |
| `list global` / `list local` | Filtra por scope |
| `list file <archivo>` | Filtra por archivo fuente |
| `get <nombre>` | Muestra el valor de una variable |
| `set <nombre>=<valor>` | Modifica una variable en runtime |
| `continue` / `c` | Reanuda la ejecución desde un breakpoint |
| `disable` | Reanuda y deshabilita todos los breakpoints |
| `mute` / `unmute` | Silencia o reactiva los prints |
| `filter <nivel>` | Filtra prints por nivel (info/warn/error/debug/all) |
| `purge locals` | Elimina todas las variables locales del registro |
| `gc` | Garbage collector: elimina entradas con puntero nulo |
| `status` | Muestra el estado actual de debug_lib |

### Tipos soportados

| Tipo C++ | Nombre interno | Set desde CLI |
|---|---|---|
| `bool` | `bool` | ✅ `true/false`, `0/1`, `on/off`, `yes/no` |
| `int`, `int8_t`…`int64_t` | `int` | ✅ decimal y hex (`0xFF`) |
| `unsigned`, `uint8_t`…`uint64_t` | `uint` | ✅ decimal y hex |
| `float`, `double` | `float` | ✅ |
| `String` | `String` | ✅ |
| `std::vector<T>` | `std::vector` | ❌ read-only |
| `T arr[N]` | `array` | ❌ read-only |

### Configuración (defines opcionales)

```cpp
#define DEBUGLIB_CMD_BUFFER_SIZE    128    // tamaño del buffer de comandos Serial
#define DEBUGLIB_PRINT_BUFFER_SIZE  256    // tamaño del buffer de sprintf
#define DEBUGLIB_VECTOR_MAX_PRINT   32     // elementos máximos a mostrar en vectores/arrays
#define DEBUGLIB_DISABLE_GLOBAL            // deshabilita la instancia global `Debug`
```

---

## esp32_debug_monitor.py — Herramienta de escritorio

Interfaz gráfica en Python/PyQt6 para monitorear el ESP32 en tiempo real.

### Requisitos

- Python 3.10 o superior
- PyQt6
- pyserial

```bash
pip install PyQt6 pyserial
```

### Uso

```bash
python3 esp32_debug_monitor.py
```

### Funcionalidades

**Panel de log:**

- Columnas: timestamp | archivo:línea | nivel | mensaje
- Colores por nivel: INFO (celeste), WARN (amarillo), ERROR (rojo), DEBUG (violeta), BREAKPOINT (naranja)
- Barra de filtros en vivo:
  - Filtro por archivo (substring, case-insensitive)
  - Checkboxes por nivel (INFO / WARN / ERROR / DEBUG / BREAK)
  - Al cambiar filtros, re-renderiza todo el historial en memoria
- Los mensajes de sistema (feedback CLI, comandos enviados) son siempre visibles

**Panel de variables:**

- Se actualiza automáticamente vía las líneas `##VAR##` del broadcast (silenciosas en el log)
- También se actualiza con la respuesta del comando `list` manual
- Por variable muestra: badge de scope (GLOBAL/LOCAL), badge de tipo, nombre, valor actual
- Las variables que cambian de valor flashean en amarillo brevemente
- Campo de edición por variable con validación de tipo antes de enviar:
  - `int`/`uint`: rechaza texto, acepta hex
  - `float`: rechaza texto
  - `bool`: solo acepta `true/false`, `0/1`, `on/off`, `yes/no`
  - Variables `read-only` (arrays, vectores) no tienen campo de edición
- Botón "↑ Actualizar" o Enter para enviar el `set nombre=valor` al firmware

**Barra de conexión:**

- Selector de puerto COM con autodetección (se refresca cada 2 segundos)
- Selector de baud rate (9600 a 921600, default 115200)
- Indicador de estado con punto verde/gris

**Barra de comandos:**

- Campo libre para cualquier comando de la CLI del debug_lib
- Botones rápidos: `list`, `help`, `▶ continue`

**Analizador de Guru Meditation:**

- Botón "💀 Guru Meditation" en la barra superior
- Detección automática de `addr2line` en:
  - PATH del sistema
  - `~/.platformio/packages/` (toolchains de PlatformIO)
  - `~/.espressif/tools/` (toolchain del IDF)
- Si no se encuentra, ofrece instalar automáticamente via `pio platform install espressif32`
- Extrae direcciones del crash dump (PC register + backtrace completo)
- Muestra función y archivo:línea para cada dirección
- Soporta variantes: `xtensa-esp32-elf`, `xtensa-esp32s3-elf`, `xtensa-esp32s2-elf`, `riscv32-esp-elf`

---

## Ejemplo de output Serial

```
[DebugLib] Started
[src/main.cpp:42] [info] setup: debug_lib test started
[src/main.cpp:43] [info] setup: broadcast interval=500ms
##VAR## loop/counter=0|src/main.cpp:10|setup|global|int
##VAR## sensor/temperature=22.50|src/main.cpp:20|setup|global|float
##VAR## net/status=IDLE|src/main.cpp:30|setup|global|String
[src/main.cpp:88] [warn] sensor: high temp 28.50°C — heater OFF
[src/main.cpp:55] [error] net: timeout error #1
[BREAKPOINT] src/main.cpp:120 -> demo: inspecting state after 15s
```

Las líneas `##VAR##` son filtradas por la herramienta y nunca aparecen en el log visible.

---

## Notas de compatibilidad

- Probado en ESP32, ESP32-S3, ESP32-C3, ESP32-C6
- La task FreeRTOS automática solo se compila en `ARDUINO_ARCH_ESP32`; en otras plataformas hay que llamar `Debug.update()` manualmente en `loop()`
- El RAII guard (`DBG_LOCAL`) requiere C++11 o superior (default en Arduino/ESP32)
- Los punteros a variables locales que se van del scope sin RAII no se limpian solos — usá siempre `DBG_LOCAL` para variables de stack

---

## Licencia

MIT
