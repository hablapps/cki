# Decisiones — cki-data-layer

El alcance actual está en [README.md](README.md); las acciones pendientes, en [TODO.md](TODO.md).

## 2026-10-19 — ckidl es una librería de presentación llamada por ckite

`ckite` controla autenticación, transporte, consulta y construcción del envelope. En el mismo proceso importa y llama a `ckidl`, que recibe el envelope y produce la presentación. `ckidl` no importa ni llama a `ckite`, no hace peticiones HTTP y no conoce las fuentes QSQL/Scratchpad más allá de lo declarado en el envelope.

Esta dirección mantiene una sola dependencia de código: `ckite → ckidl`. La dependencia inversa es solo el contrato de datos que consume la librería.

## 2026-10-19 — Campos de clasificación como hermanos (sustituida)

La propuesta inicial colocaba `query_result` directamente en `response` y exponía `alias_type` y `table_schema` como campos hermanos. Queda sustituida por la decisión siguiente.

## 2026-10-19 — Anidar clasificación en `response` (adaptación sustituida)

`ckite` desempaqueta el wrapper `[query_result, alias_type, table_schema]` y construye `response={value, alias_type, table_schema}`. `source` identifica `qsql` o `scratchpad`; `semi_simple_dict` solo se admite con `source=qsql`. Para `simple_table`, `table_schema` es un mapping ordenado `{columna: tipo_q}`; para alias no-tabla es `null`. Ante cualquier error, `response` es `null` y no se incluye clasificación.

Los alias son `atomic`, `simple_list`, `simple_dict`, `semi_simple_dict`, `simple_table` y `other`. `output_format` sigue top-level; `csv_separator` también es top-level cuando el formato es CSV. El detalle anterior de normalizar `response.value` en ckite y entregar valores semánticos a ckidl queda sustituido por la decisión source-aware posterior.

## 2026-10-19 — Transporte raw separado de la presentación

`KX_RAW=1` es un bypass de `ckidl`: `ckite` envía la consulta original y devuelve el body HTTP de ejecución sin wrapper. El selector de presentación es `KX_OUT_FORMAT`, con `pretty`, `csv`, `json` y `yaml`; por defecto, `pretty`.

`raw` no forma parte de los formatos de `ckidl`. La política actual de `ckite` para fallos previos a obtener un body de ejecución se mantiene fuera de este componente.

## 2026-10-19 — La consulta MVP se envuelve en su última expresión

Se admiten instrucciones q previas seguidas por una última expresión q válida como argumento de una función. `ckite` es responsable de construir la consulta envuelta y ejecutarla una sola vez. `ckidl` no implementa un parser general de q; solo adapta el literal de tabla Scratchpad documentado abajo.

## 2026-10-19 — Matriz inicial de formatos por alias (sustituida)

La matriz inicial permitía `pretty` en `atomic`, `simple_list` y `simple_dict`; `csv` en `simple_table`; y `json`/`yaml` en `simple_table` y `semi_simple_dict`. Queda sustituida por la matriz vigente del README: `pretty` en `atomic`, `simple_list`, `simple_dict` y `simple_table`; `json`/`yaml` en `simple_list`, `simple_dict` y `semi_simple_dict`; `csv` solo en `simple_table`. `atomic`, `simple_list`, `simple_dict` y `simple_table` se admiten en QSQL y Scratchpad; `semi_simple_dict` solo en QSQL; `other` se rechaza en ambos.

Un alias no admitido por el formato se rechaza; no se intenta una conversión heurística.

## 2026-10-19 — structuredText (decisión sustituida por `returnFormat=text`)

Una prueba de una tabla directa con Scratchpad `returnFormat=structuredText` devolvió `data` como string JSON con `count` y `columns`; conservó filas y nombres, pero informó `longs` para `col_1` y `general` para la columna de strings `col_2`, no `C`. Además, los valores de `col_2` contenían la literal q con comillas (p. ej. `"row 1"`). No se inferirá `table_schema` de `structuredText`: el wrapper q debe comunicar explícitamente los tipos nativos. Se propuso entonces adaptar `structuredText` en ckite y decodificar literales q `C`, pero esa decisión quedó sustituida por el uso de `returnFormat=text`; la semántica de `columns[].order` ya no forma parte del contrato actual.

## 2026-10-19 — Adaptación source-aware de `query_result` (passthrough de aliases no-tabla supersedido por 2026-11-03)

`ckite` usa `returnFormat=text` en Scratchpad, extrae el triple y preserva `query_result` sin normalizar: QSQL entrega el valor decodificado de su payload; Scratchpad entrega texto q. `ckidl` adapta `simple_table` según `source`/`table_schema`, aceptando para Scratchpad el literal q flip-dictionary probado offline y validado live para schema `j/C`. No es un parser general de q. Scratchpad `simple_list`/`simple_dict` conservan q text en el envelope; JSON/YAML lo serializan como string. La presentación `pretty` de `simple_list` queda precisada por la decisión posterior.

Esta decisión sustituye la normalización de `response.value` en ckite y el manejo de `structuredText` descritos arriba.

## 2026-10-19 — Matriz de aliases y formatos validada

La primera prueba obtuvo HTTP 400 QSQL `Unexpected error (1h)` (`rc=10/ac=10`) y HTTP 403 de Scratchpad en `kxicontroller/config` antes del POST. Q local reprodujo dos errores del helper (`within` sobre escalar y asignación al built-in `cols`), corregidos offline. Una prueba posterior con el helper global corrigido aún dio HTTP 400 QSQL en `ckidl_*_classify`; Scratchpad ejecutó, pero `data` no era la lista triple esperada.

Con helpers namespaced `.ckidl_<suffix>.*`, la tabla literal QSQL validó el triple: envelope `success`, alias `simple_table`, filas `col_1` 0/1 y `col_2` `row 1`/`row 2`, schema `j/C`. Los intentos anteriores y el primer wire Scratchpad fallaron según se registra arriba; luego se acordó `returnFormat=text`, extraer el triple en ckite y conservar `query_result` q sin normalizar.

La matriz read-only posterior, en QSQL y Scratchpad, validó los formatos compatibles por alias. `other` se rechazó en ambas fuentes; `semi_simple_dict` se renderizó en QSQL y se rechazó en Scratchpad. Las filas/CSV de la tabla Scratchpad `j/C` fueron correctas; en ese momento las listas/dicts Scratchpad conservaron q text en `pretty` y JSON/YAML lo serializó como string. La presentación `simple_list/pretty` queda precisada por la decisión posterior.

## 2026-10-19 — Renderer puro y salida propiedad de ckite

La API pública es `ckidl.render(envelope) -> str`; no lee entorno ni escribe stdout/ficheros. `ckite` escribe `pretty` en stdout y `csv`, `json` o `yaml` también en stdout por defecto; `--output PATH` permite guardar estos tres últimos formatos en fichero. `KX_RAW=1` evita el wrapper y el renderer; no se combina con `--output`.

Para CSV, ckite lee `KX_CSV_SEPARATOR` (coma por defecto, un carácter) y lo pasa top-level como `csv_separator`. `ckidl` valida el separador como protección de la API pública.

`ckidl` lanza `RenderError` con `code` y `message` para alias `other`, tipos de tabla no admitidos y formatos incompatibles. `ckite` convierte esa excepción en error común con `stage=presentation`, `success=false`, `response=null`, `error.kind=presentation` y mensaje prefijado `PRESENTATION:`; stdout queda vacío, el envelope va a stderr y el código de salida es 1. No llama al renderer ante errores de transporte/API.

La tabla simple se presenta como filas `list[dict[str, scalar]]`; `table_schema` determina orden y conversión por tipo nativo. El prototipo offline mapea `x` a `byte:<valor>`, `h/i/j` a enteros, `e/f` a decimales y `c/s/C` a strings; este mapping Python queda provisional hasta validarlo con respuestas reales. En el momento de esta decisión, atomics, listas y diccionarios eran passthrough; la excepción posterior de `simple_list/pretty` está definida abajo.

Las representaciones de `m/d/p/z/n/u/v/t` en tablas y los sentinels q de null/infinito siguen pendientes. No se añade Pandas ni una CLI independiente para `ckidl`; PyYAML cubre YAML y el paquete expone solo la librería importable `ckidl`.

## 2026-10-21 — Validar el código q de aliases no-tabla en `table_schema` (sustituida parcialmente por D-33)

El envelope recibido desde ckite mantiene el mapping `{columna: tipo_q}` para `simple_table`; para aliases no-tabla salvo `simple_dict`, `table_schema` contiene el código entero de `type`. `ckidl` exige ese entero (no lo usa para transformar atomics, listas o diccionarios, salvo `simple_list/pretty` como se decide después), evitando confundir un código válido con `null` o un shape inválido. El renderer conserva sin cambios la adaptación de `simple_table`. Esta decisión sustituye el contrato anterior que exigía `table_schema=null` para alias no-tabla.

## 2026-10-21 — Presentar `simple_list` tipado en `pretty` (matriz/formatos ampliados por 2026-11-03)

`atomic` mantiene su presentación simple actual. Para `simple_list`, `ckidl` usa el código q positivo de `table_schema` y muestra un elemento por línea. Convierte `h/i/j` a enteros, `e/f` a decimales, `m` al primer día del mes, `d` a fecha ISO, `p/z` a datetime ISO (nanosegundos para timestamp y milisegundos para datetime), `n` a duración q `dDHH:MM:SS.nnnnnnnnn` y `u/v/t` a `HH:MM`, `HH:MM:SS` y `HH:MM:SS.mmm`. Los símbolos se presentan como strings individuales; el vector char (`c`) como un string en una línea. Byte y otros códigos no se admiten en esta salida. Null/infinito detectables en tipos numéricos/temporales falla cerrado.

QSQL consume los valores JSON decodificados; Scratchpad parsea únicamente literales q del tipo declarado, sin implementar un parser general. JSON/YAML no cambian: el valor QSQL conserva su forma y el q text Scratchpad sigue serializado como string. La cobertura es offline; los formatos temporales reales de KX quedan pendientes de validación.

## 2026-10-21 — Validar el mapping de tipos de `simple_dict` (passthrough supersedido por 2026-11-03)

Para `simple_dict`, `table_schema` es un mapping de strings a códigos enteros q: un código por entrada, negativo para átomos y positivo para listas. `ckidl` valida el mapping como parte del envelope, pero no transforma `response.value`; las conversiones de `simple_table` y de `simple_list/pretty` y el código entero de los demás aliases no cambian. Esto sustituye parcialmente la decisión anterior de exigir un único código entero para todo alias no-tabla.

## 2026-11-03 — Normalizar por fuente antes de renderizar

`ckite` sigue conservando `response.value` tal como lo entrega cada transporte y comunica alias/schema. `ckidl` lo normaliza internamente, usando `source` y `table_schema`, antes de producir cualquier formato. Así QSQL y Scratchpad llegan a la misma representación: escalar `atomic`, lista (o string para vector char) `simple_list`, objeto `simple_dict`, y filas ordenadas para `simple_table`. No se cambia el envelope ni se añade un parser general de q.

La matriz para los aliases comunes es: `pretty/json/csv` en `atomic`, `simple_list`, `simple_dict` y `simple_table`; `yaml` se conserva en `simple_list` y `simple_dict`; `semi_simple_dict` sigue limitado a `json/yaml` QSQL; `other` se rechaza. JSON mantiene las formas de valor estándar; fechas/horas son strings estables, nulls detectables son `null` e infinitos strings `+Infinity`/`-Infinity`, evitando JSON no estándar. Los anchos q no forman parte del valor JSON.

`pretty` muestra la lista con un elemento por línea, el diccionario con una entrada por línea (las listas anidadas en cada valor quedan inline y separadas por coma) y la tabla alineada con encabezado. CSV proyecta un átomo en `value`, una lista en una columna `value`, un diccionario en `key,value` (listas de valores como JSON compacto en una celda) y tablas en columnas con el orden del schema. CSV es textual; JSON es el formato estructurado para round-trip.

El parser Scratchpad es type-directed y limitado a las formas q implementadas; un shape desconocido o incompatible falla cerrado. Byte continúa excluido de `simple_list/pretty`, pero JSON/CSV lo representan como entero; en `pretty` de atomics, tabla y valores escalares de diccionario conserva `byte:<n>`. Esto sustituye el passthrough de q text para listas/diccionarios Scratchpad de la decisión source-aware de 2026-10-19 y amplía la presentación tipada de `simple_list/pretty` de 2026-10-21; el mapping por entrada de `simple_dict` de 2026-10-21 no cambia.

La normalización y la paridad entre fuentes se prueban offline; esta decisión no requiere nuevas llamadas KX. No se afirman como validados live los nuevos shapes ni los nuevos formatos.

## 2026-11-03 — Validar live la matriz representativa

Se ejecutaron 24 consultas read-only mediante el CLI `cki`, sin `KX_RAW`. Se cubrieron QSQL y Scratchpad para `atomic` (`1+1`), `simple_list` (`til 3`), `simple_dict` con un long y una lista long, y `simple_table` de tipos `j/C`, cada uno en `pretty`, JSON y CSV. Las 24 llamadas terminaron bien; las salidas por fuente coincidieron byte por byte, JSON decodificó a las formas esperadas y CSV se pudo leer con su encabezado esperado.

Esta matriz valida formas representativas, no todos los tipos de q: temporales, sentinels, GUID/boolean, byte y otras celdas de tabla siguen pendientes de validación live.

## 2026-11-12 — Distribución conjunta con cki

`ckidl.py` mantiene su API y sus límites, pero se instala desde el `pyproject.toml` raíz de `cki`; se elimina la instalación editable de `cki-data-layer` como repositorio independiente. PyYAML pasa a ser dependencia de la distribución conjunta.

## 2026-11-25 — Separador Markdown para `simple_table/pretty`

La fila divisoria de `simple_table/pretty` usa `|` entre sus grupos de guiones en lugar de `+`, conservando los anchos y la alineación actuales. Así la tabla se puede pegar como tabla Markdown; los formatos JSON y CSV no cambian.

## 2026-12-12 — Renderizar envelopes fallidos para `pretty`

`ckidl.render_error(envelope) -> str` es una operación pura que exige un envelope fallido con `error.message` textual no vacío y devuelve ese mensaje junto con `error.backtrace.text`, si está disponible. No escribe en streams ni altera el envelope. `ckite` decide el canal y el formato: en `pretty` escribe ese texto por stderr; en `json`, `yaml` y `csv` conserva el envelope de error como JSON. El código de salida permanece en `1`. Esta decisión actualiza la política de stderr de la decisión «Renderer puro y salida propiedad de ckite»; el contrato de transporte/estructura de `error.backtrace` está en `cki-endpoint-resolution`.

## 2026-12-17 — Tablas sin filas y definiciones de funciones

- Una tabla sin filas es `simple_table` aunque tenga columnas `()`, que `meta` informa con tipo `" "`. Es lo que deja un filtro sin resultados sobre una columna de strings. Con filas, ese tipo sigue siendo `other`.
- Los valores de tipo 100 o superior tienen alias propio, `function`, y se devuelven como texto. Incluye primitivas, proyecciones y `::`, que se muestra como `::`. Las lambdas usan `string` porque `.Q.s1` corta a 2000 caracteres sin avisar.
- Scratchpad también corta la línea a ese ancho. Se descartó trocear la definición: complica el contrato del triple solo para este caso. Falla cerrado.
- Las tablas con clave siguen siendo un error.
- Serializar Scratchpad como JSON con `.j.j`, para compartir camino con QSQL y retirar el parser de literales q, queda por valorar.
