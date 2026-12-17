# Decisiones — cki

## 2026-10-17 — Composición por CLI

`cki` conecta `cki-authentication` y `cki-endpoint-resolution` a través de sus contratos CLI: captura el JSON de `ckia token`, traduce host/token a variables de entorno y ejecuta `ckite.py`. No importa código entre repositorios ni evalúa shell; stdout/stderr y el código de salida de la ejecución se conservan.

Las opciones CLI prevalecen sobre sus variables de entorno. El modo de query predeterminado es Scratchpad y el perfil `dev`; `default` equivale a `dev`. QSQL de query requiere assembly e instance. Query posicional prevalece sobre `KX_QUERY`, y esta sobre stdin.

## 2026-10-17 — Catálogo DAP como acción QSQL

`cki available daps` invoca la acción homónima de `ckite.py` en modo QSQL, sin requerir assembly ni instance. Si el usuario configura explícitamente Scratchpad, se rechaza la operación. El resultado enumera DAPs del catálogo metadata; no se interpreta como disponibilidad runtime.

## 2026-10-19 — Proxy local temporal para la versión provisional (sustituida el 2026-10-20)

`cki.py` pasa `HTTP_PROXY`, `HTTPS_PROXY` y sus variantes en minúsculas a `ckia` y `ckite.py`. Resuelve el valor en orden `KX_PROXY_URL`, `KXI_PROXY_URL` y un proxy por defecto fijado en el código. Esta configuración era temporal y exclusiva del wrapper provisional. Queda sustituida por la decisión de gestionar el proxy fuera del wrapper.

## 2026-10-20 — Proxy gestionado desde la shell

`cki.py` hereda el entorno del invocador y no fija ni reescribe variables de proxy. Cada instalación configura el proxy que necesite fuera de `cki`.

## 2026-10-20 — Login interactivo bajo demanda

`cki` solo inicia `ckia login` cuando `ckia token` responde con `LOGIN_REQUIRED`. Si puede abrir `/dev/tty`, usa esa terminal para el login y vuelve a solicitar el token una sola vez; así también funciona cuando la query llegó por stdin. Sin terminal conserva el error original, y los fallos operativos no disparan otro login. `ckia token` mantiene su contrato no interactivo.

## 2026-11-04 — Selector explícito de fichero QSQL

`--file PATH` y `Q_FILE=1` llevan la ruta al endpoint para ejecutar su contenido como QSQL, sin convertirlo en Scratchpad ni aplicar el wrapper de clasificación. El selector de entorno usa la ruta posicional o `KX_QUERY`; sin path falla como error de uso. Se conserva el tratamiento previo de un archivo pasado como query posicional normal, evitando cambiar sus resultados. El modo fichero requiere QSQL y la salida fija `Loaded` más newline; `KX_RAW` y formatos de salida no pretty se rechazan antes de autenticación.

## 2026-11-12 — Integrar los componentes en un monorepo

`cki`, `ckia`, `ckite` y `ckidl` se distribuyen juntos desde una única raíz `pyproject.toml`; sus módulos, CLIs y contratos siguen separados. `cki` resuelve `ckia.py` y `ckite.py` en el mismo directorio y los ejecuta con el mismo intérprete, eliminando las rutas a repos hermanos. El renderer se importa desde el mismo checkout/instalación. Los repos previos se conservan sin sincronización; el monorepo es la copia integrada para cambios futuros. Se mantendrá la separación en repos solo si aparecen consumidores o releases realmente independientes.

## 2026-12-17 — Definir las opciones una sola vez

`ckiopts.py` define argumento, variable, valor por defecto y validación de cada opción; `cki`, `ckite` y `ckia` la consultan. Antes cada CLI las leía y validaba por su cuenta: `cki` no exponía `--timeout` ni `--output`, y algunos valores no válidos se detectaban en `ckite`, ya autenticado. Es un módulo interno sobre `argparse`, no un componente: con unas 15 opciones, Click o ConfigArgParse añadirían una dependencia sin resolver las incompatibilidades ni el paso de variables entre procesos. Los CLIs siguen ejecutándose como procesos separados; solo comparten este módulo, lo que matiza la decisión del 2026-10-17 de no importar código entre componentes.

- `cki` expone todas las opciones de usuario. `ckite` conserva las suyas y añade `--format`; el modo sigue siendo solo `KX_MODE` (D-18 de cki-endpoint-resolution).
- La configuración viaja de `cki` a `ckite` por variables; la query, `--file` y `--output`, por stdin o argumentos. `--output` no tiene variable porque, exportada, cada query sobrescribiría el mismo fichero.
- El argumento prevalece siempre. `--file` con `Q_FILE=1` deja de ser un error, lo que sustituye esa parte de las decisiones del 2026-11-04 y D-36.
- Una variable vacía equivale a no definida, también en timeouts y separador CSV. Modo, perfil y formato no distinguen mayúsculas tampoco como argumento.
- `KX_RAW`, `KX_BACKTRACE` y `Q_FILE` solo admiten `1` o `0`. Antes `KX_RAW=true` se ignoraba en silencio y `Q_FILE=0` era un error.
- Una variable que no aplica se ignora, porque puede estar exportada para otras ejecuciones. `--format`, `--csv-separator`, `--output` y `--raw` fallan si no aplican, porque se han pedido expresamente.

## 2026-12-17 — Proceso de pruebas único y exhaustivo

`TESTING.md` sustituye las instrucciones repartidas por los README. `test_ckiopts.py` exige que toda opción tenga casos offline, caso live y documentación. El smoke `test_ckite_live.py` pasa a ser `test_cki_live.py` y cubre todas las opciones; incluye siempre los casos de error, por lo que desaparece `--errors`. Elige KX Insights local si está disponible; DEV exige autorización explícita y PROD no se admite. Se añade al repositorio el hook `.githooks/pre-commit`, que la documentación citaba pero no existía.

## 2026-12-17 — Fichero de perfiles común a `cki` y `ckia`

`ckiopts.py` lee y valida el fichero de perfiles; antes había una lista de nombres en `ckiopts.py` y otra con los hosts en `ckia.py`. `cki` detecta un fichero ausente o no válido antes de autenticarse, como error de uso. Los detalles están en las decisiones de cki-authentication. `ckite` no usa perfiles y no lee el fichero.

## 2026-12-17 — Script para crear el fichero de perfiles

`configure.py` pregunta el nombre y el host de cada perfil y crea el fichero, con el primero como `default`. El realm (`insights`) y el cliente (`insights-app`) no se preguntan; quien necesite otros edita el fichero. Solo lo crea: si ya existe no lo toca, para no perder perfiles configurados; los cambios posteriores se hacen editándolo. Reutiliza la ruta y la validación de `ckiopts.py`, así que lo que acepta es lo que después leen `cki` y `ckia`. No instala el paquete ni inicia sesión, y no se instala como comando porque solo se usa una vez.
