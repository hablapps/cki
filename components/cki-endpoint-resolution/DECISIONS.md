# Decisiones de diseño

Histórico de decisiones de diseño y sus motivos para el componente de transporte/ejecución. El estado y las instrucciones de uso están en [README.md](README.md); las acciones pendientes, en [TODO.md](TODO.md).

## Decisiones

### D-01 — Separar transporte de autenticación e interpretación

El componente recibe un token válido y un host; no implementa login ni persiste credenciales. La interpretación de las respuestas Q queda en otro componente porque transportes distintos —QSQL, Scratchpad y q local— pueden tener envoltorios y contratos diferentes. Mantener aquí la respuesta raw evita perder información mientras esos contratos se delimitan.

### D-02 — El contexto QE se descubre en el host

La versión del host determina qué rutas y contrato son compatibles, pero no activa QE por sí sola. Para versiones `>=1.13`, `GET /api/config` determina `queryEnvironmentsEnabled`. El modo remoto inicial requiere que la bandera sea `true`; no se cae silenciosamente a rutas estándar porque eso podría consultar otro contexto de datos.

La versión mínima y la ruta QSQL descritas aquí quedan sustituidas por D-07; la exigencia de QE habilitado y el fallo cerrado se mantienen.

### D-03 — `KX_ASSEMBLY` es una entrada lógica y `KX_INSTANCE` filtra metadata

Los nombres observados en metadata difieren entre los catálogos estándar y QE (`demo-asm` y `demo-asm-qe`). Por eso se permite el nombre exacto configurado o ese mismo nombre seguido de `-qe`, mediante una expresión anclada. Es una convención local observada, no una regla universal de KX. Si no hay coincidencia, se falla explícitamente para evitar seleccionar otra assembly por prefijo.

`KX_INSTANCE` se compara con `payload.dap[].instance`: en las respuestas observadas, `tier` era `null` y `instance` contenía `hdb`, `idb` o `rdb`.

### D-04 — Selección determinista del DAP `-0`

Hasta conocer la semántica de memoria y disponibilidad de varios DAP, se elige el candidato cuyo nombre, antes del puerto, termina en `-0`. Esto mantiene un destino determinista; no presupone que los demás DAP compartan memoria.

El puerto se ignora solo al comprobar el ordinal. La petición conserva el valor completo de metadata —por ejemplo, `demo-asm-dap-hdb-0:5080`— en `scope.dap`, porque ese es el identificador que proporciona el servicio.

Si la selección produce cero o más de un candidato `-0`, se informa de la ambigüedad en vez de escoger arbitrariamente.

La comprobación anterior por sufijo, que trataba el puerto como opaco, queda sustituida por la validación completa de D-08. D-04 sigue definiendo la selección determinista del ordinal `0`.

### D-05 — Mantener `scope.affinity="soft"`

Se usa el único valor observado en las peticiones modernas. No se cambia a otro valor hasta confirmar su semántica y los valores admitidos.

### D-06 — Separar timeout de ejecución QSQL y espera HTTP

`--timeout` / `KX_TIMEOUT` configura el límite de ejecución QSQL en el servidor, en segundos (default: 60), enviado en el cuerpo como `opts.timeout` en milisegundos. `--client-timeout` / `KX_CLIENT_TIMEOUT` limita la espera local por cada petición HTTP; si no se configura, vale el timeout de servidor + 5 s. Ambos límites son independientes y el timeout HTTP no es un deadline global del comando.

Si el timeout de cliente vence después de enviar QSQL, deja de esperar pero no cancela la ejecución remota; el servidor puede seguir ejecutándola hasta que venza `opts.timeout`. El margen de 5 s es un valor inicial para recibir la respuesta del límite de servidor, no una garantía: si la latencia o la cola superan el margen, el cliente puede vencer antes que el servidor. Las llamadas de descubrimiento solo están cubiertas por el timeout de cliente. No se reintenta automáticamente tras un fallo de transporte ambiguo, porque QSQL podría seguir ejecutándose.

La extensión KX.kdb 1.20.1 usa `opts.timeout = segundos * 1000` en su ruta QSQL de Data Sources. En una prueba contra un servidor real con un único DAP, una query con timeout de servidor de 1 s terminó con error antes de vencer el límite HTTP, e inmediatamente después `1+1` respondió con `header.rc=0`. Concluimos que el timeout de servidor interrumpe la ejecución y libera ese DAP. Las pruebas con 30 y 60 s terminaron normalmente antes de sus límites; no se conservó el status ni el cuerpo exacto del error de timeout.

Los timeouts de cliente y servidor se normalizan a `TIMEOUT <duración> at <KX_HOST>::<KX_ASSEMBLY>-<KX_INSTANCE>` en stderr; el mensaje no distingue qué lado venció. Si vence el cliente durante el POST QSQL y `client_timeout < server_timeout`, se añade una segunda línea indentada con `server_timeout - client_timeout`. No se añade para descubrimiento ni cuando el cliente vence a la vez o después del servidor. El margen restante es nominal: el timeout de socket y el inicio del timeout QSQL no comparten necesariamente el mismo instante. El HTTP 400 QSQL con `header.ai` `Request timed out, timeout=...` se clasifica como timeout de servidor. Otros errores HTTP conservan el diagnóstico raw.

La documentación OpenAPI local consultada no especifica `opts.timeout`; esta decisión se apoya en el comportamiento de la extensión instalada y en esa prueba. El default inicial de 60 s queda sustituido por D-11; la separación entre timeout de servidor y cliente se mantiene.

### D-07 — Soportar solo hosts `>=1.18`

El mínimo soportado es `1.18`; las versiones anteriores quedan fuera de alcance y no se mantienen rutas de compatibilidad. Para todos los hosts admitidos, el QSQL remoto usa `servicegateway/qe/kxi/qsql`. La condición `queryEnvironmentsEnabled=true` sigue siendo obligatoria.

Las observaciones sobre rutas de `1.13`/`1.14` proceden de la extensión, no de pruebas reales, y no justifican compatibilidad en este componente. Los servidores con los que se ha trabajado son posteriores a `1.18`; por tanto, `1.18` es el límite declarado, no una versión con smoke test real confirmado.

Como referencia externa se consultó `kx.kdb` `v1.21.0`, en particular [`InsightsConnection.defineEndpoints`](https://github.com/KxSystems/kx-vscode/blob/v1.21.0/src/classes/insightsConnection.ts#L358-L431), que usa la ruta QE moderna desde `1.14`. Se conservan solo las rutas relevantes al mínimo soportado; la extensión no es garantía contractual del servidor.

### D-08 — Validar el formato completo del nombre DAP

Para la assembly e instancia seleccionadas, el valor DAP debe ajustarse a `<assembly de metadata>-dap-<KX_INSTANCE>-<ordinal>:<port>`, con ordinal y puerto numéricos. La assembly de metadata puede ser exactamente `KX_ASSEMBLY` o `KX_ASSEMBLY-qe`. Se selecciona únicamente el ordinal `0`, y se envía a QSQL el identificador completo de metadata, incluido el puerto.

Esta regla se confirmó con metadata real. Un nombre DAP malformado para la assembly/instancia objetivo se trata como desalineamiento de API y produce error explícito; no se intenta inferir ni reparar el nombre.

### D-09 — Ejecutar regresiones antes de cada commit local

El hook versionado `.githooks/pre-commit` ejecuta `python3 -m unittest discover -v` en cualquier rama. Se activa por clon con `git config core.hooksPath .githooks`. Es una barrera local voluntaria: puede omitirse y no protege merges remotos; la integración con CI queda pendiente.

### D-10 — Ejecutar Scratchpad por su endpoint propio

En modo Scratchpad se envía q directamente a `scratchpadmanager/scratchpad/display`; no se reutiliza QSQL ni se incluye `scope`, assembly o DAP. Para mantener el límite declarado por este componente, valida host `>=1.18` mediante `kxicontroller/config`, pero no hace descubrimiento de metadata ni consulta `api/config`. Solo necesita `KX_HOST` y `KX_TOKEN`.

El request MVP sigue el contrato que usa KX VS Code 1.20.1: `expression`, `language="q"`, `context="."`, `sampleFn="first"`, `sampleSize=10000`, `requestID` UUID y `returnFormat="text"`. También envía `json: true` y `username`, derivado del claim JWT `preferred_username`, como hace la extensión. El CLI no valida la firma ni implementa autenticación: el token Bearer sigue siendo responsabilidad del proveedor externo y del servidor.

El modo devuelve la respuesta raw y no llama a cancelación. Inicialmente no enviaba timeout de servidor; esa limitación quedó sustituida por D-11. Los smoke tests manuales de `1+1` se completaron correctamente. `holahola:1+3;` devolvió `4` y la llamada siguiente `holahola*2` devolvió `8` con el mismo `sessionID`, confirmando que las variables persisten entre llamadas CLI dentro de esa sesión. Fuentes de referencia: [InsightsConnection v1.20.1](https://github.com/KxSystems/kx-vscode/blob/v1.20.1/src/classes/insightsConnection.ts) y [queryUtils v1.20.1](https://github.com/KxSystems/kx-vscode/blob/v1.20.1/src/utils/queryUtils.ts).

### D-11 — Aplicar `--timeout` al Scratchpad

KX VS Code 1.20.1 pasa el timeout a `getHeaders(timeout)`, que lo copia como cabecera HTTP `timeout`. Aunque el comentario de `getHeaders` dice milisegundos, la configuración `kdb.defaultTimeout` está definida en segundos y la extensión pasa ese valor sin conversión; por eso Scratchpad recibe segundos. El CLI usa la misma unidad en `--timeout` / `KX_TIMEOUT`; QSQL sigue convirtiendo segundos a milisegundos en `opts.timeout`. La versión anterior multiplicaba también el header de Scratchpad por 1000, por lo que `--timeout 1` enviaba `1000` y dejaba la ejecución activa mucho más tiempo del pedido. `kx.kdb` soporta el timeout de Scratchpad. Tras corregir la unidad, se verificó contra un servidor real que el timeout enviado por este CLI se aplica.

El default compartido del servidor es 55 s (sustituye los 60 s iniciales de D-06); la reducción fue deliberada y afecta tanto a QSQL como a Scratchpad. La motivación específica no quedó registrada. Si no se configura `--client-timeout` / `KX_CLIENT_TIMEOUT`, el cliente espera `timeout de servidor + 5 s` por cada petición (60 s por defecto). Si vence antes durante el POST de ejecución, avisa que el servidor puede continuar hasta alcanzar su timeout. No se manda cancelación.

### D-12 — Seleccionar modo por entorno con precedencia CLI

`KX_MODE` acepta los modos implementados `qsql` y `scratchpad`; si se omite, el modo es `qsql`. El único selector CLI es `--scratchpad`, que prevalece sobre `KX_MODE` para elegir Scratchpad; QSQL se selecciona dejando la variable sin definir o con `KX_MODE=qsql`. Se rechazan valores no soportados; el modo q local se añadirá cuando exista su implementación. La selección de modo predeterminado queda sustituida por D-16; el selector CLI queda retirado por D-18.

### D-13 — Exit status confirma éxito de ejecución

El CLI solo devuelve `0` cuando la respuesta HTTP exitosa confirma el éxito de la operación: QSQL requiere `header.rc` numérico igual a `0`; Scratchpad requiere `error` booleano `false`. Una respuesta raw con error de ejecución o sin un marcador de éxito válido se conserva en stdout, se avisa por stderr y devuelve `1`; los errores HTTP, de transporte y timeout también devuelven `1`. Los errores de uso/argumentos devuelven `2`. Así el código de salida sirve para automatización sin reemplazar ni normalizar los payloads de cada API. El canal stdout descrito para respuestas fallidas queda sustituido por D-14; los marcadores de éxito y códigos se mantienen.

### D-14 — Enviar las respuestas de error por stderr

En caso de éxito confirmado, el body raw de la API se escribe en stdout y el CLI devuelve `0`. Si KX responde con un error de ejecución, un error HTTP o un body sin marcador de éxito verificable, stdout queda vacío; stderr recibe el diagnóstico del servicio (`header.ai` / `errorMsg` cuando existe) y el body raw completo en bloques separados, y el CLI devuelve `1`. Los errores de transporte o timeout sin respuesta solo tienen diagnóstico en stderr. Se conservan los payloads y metadatos propios de cada API hasta que se implemente el envelope común pendiente.

El formato raw separado de los errores queda sustituido por D-15. Se mantienen el canal stderr y el código `1` en los fallos operativos.

### D-15 — Envolver resultados en un JSON común con fuente explícita

El modo común para QSQL y Scratchpad usa un envelope exterior con `source` (`qsql` o `scratchpad`), `stage` (`setup`, `discovery` o `execution`), `success`, `response`, `source_extra_info` y `error`. La selección vigente entre formato y bypass raw se define en D-20. En éxito, `response` contiene solo el `payload` de QSQL o el `data` de Scratchpad como valor JSON; no se conservan bytes ni whitespace originales. `source_extra_info` separa metadatos seleccionados del resultado: QSQL expone `auditID`, `corr`, `logCorr`, `rcvTS`, `http` y `api`; Scratchpad expone `sessionID` y `memory.limit`, `memory.used`, `memory.heap`. Los campos se incluyen con valor `null` si faltan.

En fallo operativo, `response` es `null` y `error` contiene `{kind,message}`; D-37 añade opcionalmente `backtrace`. Los tipos son `api`, `http`, `timeout`, `transport` y `configuration`; los mensajes usan el prefijo en mayúsculas del tipo, con status y endpoint para HTTP. `query failed` y `q failed` se normalizan a `API: query failed`; otros diagnósticos API se muestran como `API: (unexpected) <mensaje>`, y un `kind=api` sin diagnóstico usa `API: respuesta inválida`. Los errores HTTP combinan status, endpoint y diagnóstico API; los timeouts omiten `Request timed out...`, pero conservan la advertencia de posible ejecución en servidor cuando aplica.

`source_extra_info` conserva los metadatos base disponibles y añade `rc`/`ac` para QSQL o `stacktrace` para Scratchpad; los errores sin body producen los campos de metadatos con valor `null`. No se adjunta el body de error completo. Los valores de éxito se escriben como envelope JSON en stdout con `success=true` y código `0`; los fallos escriben el envelope en stderr con `success=false` y código `1`; los errores de uso/argumentos permanecen fuera del envelope y devuelven `2`. La representación vigente de los fallos en stderr queda precisada por D-37: `pretty` muestra texto, y `json`/`yaml`/`csv` mantienen el envelope JSON.

`stage` distingue preparación local, discovery y ejecución para que una respuesta de metadata de QSQL no se confunda con su payload. `error` es `null` en éxito. No se añade versión del envelope hasta que un consumidor requiera compatibilidad entre esquemas.

### D-16 — Usar Scratchpad como modo predeterminado

Si `KX_MODE` no está definida, está vacía o solo contiene espacios, el CLI ejecuta Scratchpad. QSQL requiere `KX_MODE=qsql`. La opción `--scratchpad` queda eliminada por D-18.

### D-17 — Listar DAPs desde metadata QE

`available daps` consulta el mismo endpoint de metadata QE que QSQL y requiere `KX_MODE=qsql`, `KX_HOST`, `KX_TOKEN` y `queryEnvironmentsEnabled=true`, pero no `KX_ASSEMBLY` ni `KX_INSTANCE`. Devuelve directamente en stdout un array JSON con `assembly`, `instance` y `dap`, filtrando filas que no contengan esos tres strings no vacíos. El listado refleja el catálogo publicado por metadata; no confirma salud, estado runtime ni disponibilidad para ejecutar consultas. Los errores de discovery conservan el envelope común en stderr.

### D-18 — Seleccionar el modo exclusivamente mediante `KX_MODE`

Se elimina la opción CLI `--scratchpad`. `KX_MODE=qsql|scratchpad` es el único selector; si no está definida, está vacía o contiene solo espacios, se mantiene Scratchpad por defecto según D-16. Así se elimina el override CLI unilateral; para ejecutar QSQL, el llamante debe establecer `KX_MODE=qsql`.

### D-19 — Elegir salida común o raw con `KX_OUT` (sustituida por D-20)

`KX_OUT=common` es el default y mantiene el envelope de D-15. Con `KX_OUT=raw`, el CLI escribe en stdout los bytes exactos del body del endpoint de ejecución, también si la API devuelve un error HTTP o un marcador de error; no construye el envelope. El código de salida conserva D-13: `0` solo si el marcador de éxito es válido, y `1` para errores API/HTTP. Si el fallo ocurre antes de recibir un body de ejecución, se mantiene el envelope de error común. `available daps` conserva su array JSON filtrado según D-17.

### D-20 — Separar el bypass raw del selector de formato (sustituida por D-21)

`KX_RAW=1` exacto selecciona el bypass raw y prevalece sobre `KX_OUT`; conserva el body de ejecución byte por byte y, si aún no existe body de ejecución, el fallback de error común sin `output_format`. Cualquier otro valor de `KX_RAW` usa la ruta procesada. En esa ruta, `KX_OUT` se normaliza con trim y minúsculas, acepta `pretty`, `csv`, `json` o `yaml`, y usa `pretty` si falta o queda vacío; valores restantes son errores de uso antes de HTTP. El envelope procesado añade top-level `output_format` en éxitos y errores, sin cambiar los campos existentes ni convertir el payload en este componente de transporte. `available daps` queda fuera de ambos selectores y conserva su array JSON filtrado de D-17.

### D-21 — Usar `KX_OUT_FORMAT` como selector de presentación

`KX_OUT_FORMAT` sustituye a `KX_OUT` para seleccionar `pretty`, `csv`, `json` o `yaml`; acepta espacios exteriores y diferencias de mayúsculas, y usa `pretty` si falta o queda vacío. Los valores restantes producen un error de uso antes de HTTP. `KX_RAW=1` mantiene el bypass raw y prevalece sobre el formato; el envelope procesado sigue incluyendo `output_format`. `available daps` continúa fuera de ambos selectores.

### D-22 — Renderizar el envelope canónico con ckidl

En la ruta procesada, ckite envuelve solo la última expresión q válida como argumento de `ckidl_check_format` y la ejecuta una vez. Adapta las respuestas QSQL/Scratchpad y entrega a `ckidl.render(envelope)` el resultado normalizado: `response={value,alias_type,table_schema}`, junto con `source`, `output_format`, `stage`, `success`, `source_extra_info` y `error`; para CSV añade `csv_separator`. En tablas simples, ckite convierte columnas structuredText en filas ordenadas y decodifica la literal q de celdas Scratchpad tipo `C`; exige `order` explícito secuencial y todas las celdas, sin inferir muestras parciales. No castea otros valores. ckidl aplica las conversiones de presentación de tabla y valida la matriz source/alias; `semi_simple_dict` solo se admite en QSQL. Los tipos de tabla sin conversor producen `RenderError` durante presentación.

`ckidl` se importa en el mismo proceso, devuelve `str` y no hace I/O. ckite escribe stdout por defecto o `--output PATH` para CSV/JSON/YAML, solo después de renderizar. `KX_CSV_SEPARATOR` (coma por defecto) se valida antes de HTTP y se pasa solo para CSV. `RenderError` produce envelope con `stage=presentation`, `kind=presentation`, stdout vacío y código 1. `KX_RAW=1` evita wrapper, renderer y fichero; envía la query original y devuelve el body HTTP de ejecución. El wrapper usa nombres helper únicos para no pisar globals persistentes de Scratchpad; esos nombres quedan en la sesión y podrán limpiarse si el crecimiento resulta relevante.

### D-23 — Escribir la presentación a fichero atómicamente

`ckite --output PATH` se limita a CSV/JSON/YAML y abre el destino solo después de un render correcto. Para no truncar una salida existente si falla la escritura/reemplazo, escribe primero un temporal en el mismo directorio y luego usa `os.replace`. Los fallos se comunican como error de presentación por stderr y código 1.

### D-24 — No inferir el wire del triple sin respuesta capturada

Dos pruebas intentaron validar el triple envuelto sin modificar datos. En la primera, QSQL devolvió HTTP 400 (`Unexpected error (1h)`) y Scratchpad HTTP 403 al consultar `kxicontroller/config`. Tras corregir el clasificador q offline y aplanar el wrapper, la segunda obtuvo HTTP 400 QSQL (`rc=10`, `ac=10`, error en `ckidl_*_classify`) y éxito de ejecución Scratchpad, pero el `data` JSON decodificado no era una lista de tres elementos; no se capturó el body wire. El adaptador falla cerrado ante ese shape, sin heurísticas. El decoder no se cambia hasta capturar la respuesta exacta.

### D-25 — Declarar helpers del wrapper en namespace propio

El QSQL live anterior falló mencionando la función global `ckidl_<suffix>_classify`. La misma expresión con helpers bajo `.ckidl_<suffix>.*` se ejecuta en q local y devuelve el triple esperado; el wrapper usa un namespace único por llamada para evitar resolución/clobbering de globals persistentes. La matriz live posterior confirmó que el wrapper namespaced funciona en QSQL. Complementa y sustituye el nombre global no cualificado descrito en D-22.

### D-26 — QSQL namespaced triple validado; Scratchpad pendiente en ese momento (supersedida por D-30)

En la última prueba, con una tabla read-only, el wrapper bajo `.ckidl_<suffix>.*` completó QSQL y ckite adaptó el resultado a `simple_table`, filas esperadas y `table_schema` `col_1:j`, `col_2:C`. En Scratchpad la API confirmó ejecución exitosa, pero ckite rechazó `data`: su JSON decodificado no tenía la forma de lista triple esperada. No se capturó el body raw. El triple QSQL queda validado; el wire Scratchpad sigue pendiente y no se ajustará por conjetura.

### D-27 — Usar texto q en Scratchpad y conservar query_result intacto

La respuesta `structuredText` del triple heterogéneo se aplana a una columna `general` cuyos valores son representaciones q en texto y cuyo `order` observado es `[1,0,2]`; no conserva un triple JSON tipado. La ruta procesada de Scratchpad usa `returnFormat="text"`. ckite aísla tres expresiones q de nivel superior, valida `alias_type`, decodifica el diccionario de schema de formato conocido y entrega `query_result` como texto q sin normalizar. Si no puede aislar las tres partes o el schema no cumple el formato reconocido, falla cerrado. ckidl interpreta el valor usando `source`, alias y schema. Esto sustituye en D-22 la conversión ckite de structuredText a filas y el decode de celdas `C`; la matriz live posterior validó este path para tabla `j/C`.

### D-28 — Conservar q text para aliases no-tabla de Scratchpad (passthrough de presentación supersedido por D-34)

Para Scratchpad con `returnFormat="text"`, ckite conserva `query_result` como texto q y no lo parsea. La decisión inicial de que ckidl mostrara literalmente también `simple_list/pretty` queda sustituida por D-32; para JSON/YAML la lista y el diccionario siguen serializándose como string, y `simple_dict/pretty` conserva el q text. La adaptación source-aware de `simple_table` en ckidl parsea el q flip-dictionary según `table_schema` y falla cerrado en formas no reconocidas; está implementada y validada offline y en la matriz live de D-30. ckite extrae el triple/transporte y no interpreta semánticamente el valor.

### D-29 — Smoke parcial de simple_table en ambos modos (supersedida por D-30)

Un smoke previo ejecutó la misma tabla read-only en QSQL y Scratchpad, salida `pretty`, schema `j`/`s`. Queda sustituido por la matriz de aliases y formatos compatibles descrita en D-30.

### D-30 — Validar live la matriz de aliases y formatos con `cki`

Se usó el CLI `cki` sin `KX_RAW` y con consultas q literales read-only. Se cubrieron los formatos compatibles: QSQL `atomic/pretty`, `simple_list` y `simple_dict` en `pretty/json/yaml`, `semi_simple_dict` en `json/yaml`, `simple_table` en `pretty/csv`; Scratchpad `atomic/pretty`, listas/dicts en `pretty/json/yaml`, y `simple_table` en `pretty/csv`. `other` se rechazó en ambas fuentes y `semi_simple_dict` se rechazó en Scratchpad. QSQL y Scratchpad devolvieron la tabla esperada con schema `j/C`; Scratchpad conservó q text para listas/dicts en el envelope y JSON/YAML lo serializó como string. El `pretty` literal de `simple_list` observado entonces queda sustituido por D-32. Los formatos incompatibles y `--output PATH` se cubren offline, no en esta matriz live.

### D-31 — Conservar el código q en `table_schema` para aliases no-tabla (sustituida parcialmente por D-33)

El wrapper devuelve `type v` como tercer elemento de la clasificación para aliases no-tabla, salvo `simple_dict`; el caso `simple_table` conserva exactamente su mapping ordenado `{columna: tipo_q}`. ckite valida los códigos recibidos por QSQL como enteros y convierte el literal short Scratchpad (p. ej. `-7h`) al entero JSON `-7`. `ckidl` usa el código para `simple_list/pretty` según D-32; ckite no infiere ni transforma el tipo desde el payload. Esta decisión sustituye el contrato previo de `table_schema=null` para alias no-tabla.

### D-33 — Exponer el tipo de cada entrada de `simple_dict` (schema vigente; passthrough supersedido por D-34)

Para `simple_dict`, el wrapper devuelve en `table_schema` un mapping `{entrada: type valor}`; los códigos son negativos para átomos y positivos para listas. Normaliza las claves del diccionario a símbolos q para producir claves string en QSQL y el envelope. En Scratchpad ckite parsea claves-símbolo sin whitespace y el vector de códigos short; otras formas de clave fallan cerrado. `atomic`, `simple_list`, `semi_simple_dict` y `other` siguen pasando el código `type v`; `simple_table` conserva exactamente su mapping columna→tipo. `ckidl` valida el mapping pero deja `response.value` sin transformar.

### D-32 — Delegar `simple_list/pretty` tipado en ckidl (matriz ampliada por D-34)

ckite conserva `query_result` intacto y pasa el código q positivo en `table_schema`; no añade lógica de presentación. ckidl muestra `simple_list` con un elemento por línea, usa el código para formatear enteros, decimales, meses/fechas, datetime, duración, hora y strings, y falla cerrado para byte, tipos no cubiertos y null/infinito detectables en valores numéricos/temporales. En Scratchpad el parser q es type-directed y limitado a esas formas; `atomic` no añade conversión y JSON/YAML conservan el contrato previo. Implementación y pruebas son offline.

### D-34 — Normalizar la representación común en ckidl

ckite sigue transportando/extrayendo el triple y conserva `query_result` con el shape de la fuente; `table_schema` y la frontera ckite→ckidl no cambian (incluido el mapping por entrada de `simple_dict` de D-33). ckidl convierte por `source`, `alias_type` y schema a escalares, listas, objetos o filas comunes antes de renderizar. No se convierte el envelope ni se añade un parser general de q.

Para `atomic`, `simple_list`, `simple_dict` y `simple_table`, `pretty`, JSON y CSV están habilitados en QSQL y Scratchpad. JSON conserva las formas estructuradas estándar; CSV usa `value` para átomos/listas, `key,value` para diccionarios (listas como JSON compacto dentro de una celda) y el schema ordenado para tablas. `pretty` muestra listas por línea, entradas de diccionario por línea con valores-lista inline y tablas alineadas. `semi_simple_dict` sigue limitado a JSON/YAML QSQL; YAML previo para listas/diccionarios se conserva. Los códigos q no cambian; temporalidades usan strings normalizados y los sentinels detectables se serializan de forma JSON válida.

Esta decisión sustituye el passthrough Scratchpad de listas/diccionarios en JSON/YAML y `simple_dict/pretty` de D-28, y amplía la salida previa de `simple_list/pretty` de D-32. Los resultados nuevos se han validado offline con fixtures pareados y el CLI mocked; no se hacen afirmaciones live en esta decisión.

### D-35 — Validar live una matriz representativa

Se ejecutó el CLI `cki` sin `KX_RAW` y con expresiones read-only. Se hicieron 24 ejecuciones: QSQL y Scratchpad para `atomic` (`1+1`), `simple_list` (`til 3`), `simple_dict` (long escalar y lista long) y `simple_table` (`j/C`), cada alias en `pretty`, JSON y CSV. Todas terminaron correctamente; las salidas entre fuentes coincidieron, JSON se decodificó a las formas esperadas y CSV se parseó con sus encabezados. La matriz no cubre temporales, sentinels ni todos los tipos/celdas q.

### D-36 — Ejecutar fichero como QSQL sin clasificación

`--file PATH` es el selector explícito para leer texto UTF-8 y enviarlo sin wrapper de clasificación ni renderer de resultados al endpoint QSQL. `Q_FILE=1` es su alias de entorno y toma el path del único argumento posicional. Se preserva el comportamiento normal de query/stdin y `KX_RAW`; el modo de fichero falla cerrado si Scratchpad está activo, si se solicita raw/salida a fichero/formato no pretty o si se combina con `available daps`. Un `header.rc=0` produce exactamente `Loaded` seguido de LF en stdout y omite el payload; los errores mantienen el código 1 y el envelope interno, con la presentación stderr definida por D-37. El CLI agregador reenvía `--file` al componente endpoint en lugar de tratar el contenido como Scratchpad. Las pruebas offline verifican lectura, conservación de bytes decodificados y clasificación de errores. Contra un servidor real pasaron tres smokes read-only: `cki` global Scratchpad `1+1` produjo `2\n`, QSQL en `demo-asm/hdb` produjo `2\n`, y el modo fichero del worktree con contenido `1+1` produjo `Loaded\n`; todos terminaron con código 0 y stderr vacío.

### D-37 — Integrar backtrace limpio y renderizar errores `pretty`

`ckibt` convierte y limpia los stacktraces de Scratchpad y los logs DAP con un mapeo de offsets a la query original. `ckite` añade `error.backtrace={origin,frames,text}` solo a fallos de ejecución con respuesta API: Scratchpad usa `stacktrace`, QSQL consulta `/observe/v1/logs` filtrando por `header.logCorr`; `source_extra_info.stacktrace` permanece en crudo. La obtención es best-effort y `KX_BACKTRACE=0` la desactiva. Si la ejecución KX terminó con éxito y el fallo posterior es de clasificación o presentación, `attach_backtrace` no adjunta un backtrace.

En la ruta procesada de queries, con `KX_OUT_FORMAT=pretty`, `ckidl.render_error(envelope)` presenta el mensaje y, cuando existe, el texto del backtrace por stderr. `json`, `yaml` y `csv` conservan el envelope JSON en stderr. No cambian el código de salida `1`, los envelopes internos ni la salida raw de `KX_RAW=1`. Cuatro smokes read-only en KX Insights local 1.19.8, perfil `local`, comprobaron fallos en Scratchpad y QSQL para ambos formatos: `pretty` mostró el texto y JSON conservó el envelope con `scratchpad_stacktrace`/`observe_logs` y marcos limpios. La disponibilidad de `/observe/v1/logs`, los permisos, la latencia y el rol `insights.query.backtrace` quedan pendientes de validar en otros despliegues.

## 2026-11-12 — Empaquetar transporte y renderer juntos

`ckite.py` y `ckidl.py` se instalan desde el `pyproject.toml` raíz de `cki`; se elimina la dependencia de instalar `cki-data-layer` desde un repositorio hermano. El contrato de `ckite` → `ckidl` no cambia.

### D-38 — Acotar la espera de logs de backtrace con un presupuesto total

La revisión formal detectó que tres peticiones de hasta 4 s más las esperas podían retrasar unos 12 s la salida de un error QSQL si `/observe/v1/logs` responde lento o vacío. `fetch_backtrace_log` comparte ahora un presupuesto de 5 s (`BACKTRACE_LOG_BUDGET`) entre todos los intentos y esperas: cada petición recibe como mucho el tiempo restante y no se inicia otra una vez agotado. El valor se revisará cuando se mida la latencia real de publicación de logs en otros despliegues (pendiente en `TODO.md`).

### D-39 — Completar el marco externo con la query original

Una captura live (KX Insights local 1.19.8) de queries QSQL multilínea sin wrapper mostró que q solo imprime una ventana de ±1 línea alrededor del error en cada marco, y que `.kxi.qsql` evalúa la query como `{\n<query>\n}`. Si la ventana empieza en la primera línea, la cabecera `[N]` la lleva (`[11] {`); si no, la cabecera queda vacía y el código sigue en las líneas siguientes. El parser anterior descartaba todo el backtrace ante una cabecera vacía y perdía las líneas posteriores al `^`, así que `--file` con ficheros multilínea no tenía backtrace.

`ckibt` parsea ahora cada marco como cabecera más líneas siguientes y sustituye el marco más externo por la query original completa: busca la ventana dentro de `{\n<query enviada>\n}` y traduce el caret con el `QueryMap`. Solo se aplica al marco más externo, porque los internos también son trozos de la query y se dejan tal como los muestra q. `--file` pasa un `QueryMap` identidad (`ckite.identity_query_map`). Con el wrapper la query viaja en una sola línea y la ventana ya es completa. Además, como el wrapper solo cambia `\r`/`\n` por espacios sin mover posiciones, un marco interno que aparece una única vez y entero dentro de un tramo del usuario recupera su texto original multilínea. Los fixtures `qsql_multiline_raw`, `qsql_multiline_lambda_raw` y `qsql_multiline_lambda_wrapped` cubren estos casos.

### D-40 — Opciones definidas en `ckiopts`

`ckite` toma sus opciones de `ckiopts.py` y añade `--format`, que prevalece sobre `KX_OUT_FORMAT`. `--file` junto con `Q_FILE=1` deja de rechazarse (sustituye esa parte de D-36), y `KX_RAW`, `KX_BACKTRACE` y `Q_FILE` solo admiten `1` o `0` (sustituye la lectura de `KX_RAW` y `KX_BACKTRACE` de D-20 y D-37). Los motivos están en el [DECISIONS.md raíz](../../DECISIONS.md), entrada del 2026-12-17.

### D-41 — Mostrar los prints de la query por defecto

cki muestra lo que la query imprime en el servidor, tal cual y sin separadores. Está siempre activo y solo `PRINTS=0` lo desactiva; cualquier otro valor lo mantiene.

- **Marcadores en vez de `corr`.** KX publica esas líneas sin `corr` ni hora, así que no se pueden filtrar como el backtrace. Se delimitan con un marcador único por ejecución, impreso en stdout y en stderr porque llegan al log por separado.
- **Final con error.** Una query fallida no imprime el marcador final. En QSQL el corte es el log `ERROR` con el `logCorr` de la query; en Scratchpad, el marcador que imprime la segunda ejecución, necesaria de todos modos para obtener el pod con `.z.h`.
- **Por stderr**, para no alterar las salidas `json`, `yaml` y `csv` de stdout.
- **Sin marcadores visibles.** El `QueryMap` deja el backtrace con la query original, y `ckipr.strip_marks` los retira del `stacktrace` de Scratchpad, que deja de ser idéntico al recibido (matiza D-37).
- **Solo variable.** `PRINTS` se define en `ckiopts.py` sin argumento, y a diferencia de los demás interruptores (D-40) ningún valor es un error.
- **Sin aviso si fallan los logs**, para no repetirlo en cada query de un entorno sin permisos.

Se descartó redirigir stdout dentro de q (`\1`): en un DAP afectaría a los logs del proceso compartido. Validado en KX Insights local 1.19.8 en Scratchpad, QSQL y `--file`, con éxito y con error. El sobrecoste medido allí fue de unos 0,1-0,6 s por query. Otros despliegues están pendientes.
