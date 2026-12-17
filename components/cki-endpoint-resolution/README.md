# cki-endpoint-resolution

Componente CLI de transporte y ejecución remota de QSQL y expresiones q vía KX Scratchpad, integrado en el monorepo [`cki`](../../README.md).

## Alcance

- Descubrir el contexto QE y el DAP para ejecutar QSQL en un host KX remoto, o listar los DAPs publicados por metadata.
- Enviar una expresión q al Scratchpad Manager sin resolver assembly/DAP.
- Ejecutar una query q clasificada, preparar un envelope canónico y renderizarlo mediante la librería `ckidl` (`KX_OUT_FORMAT=pretty|csv|json|yaml`, default `pretty`), o evitar wrapper/render con `KX_RAW=1` y devolver el body API raw; el catálogo DAP sigue siendo JSON.
- Ejecutar como QSQL el contenido UTF-8 de un fichero con `--file PATH` o `Q_FILE=1` (ruta como argumento posicional), sin wrapper de clasificación ni renderer del resultado.
- Seleccionar QSQL o Scratchpad con `KX_MODE=qsql|scratchpad` (default: `scratchpad`).
- Usar un token proporcionado externamente; no implementa login ni persiste credenciales.

Las opciones, sus valores y su precedencia están en la [tabla de opciones](../../README.md#opciones).

## Limitaciones actuales

- Ambos modos requieren un host `>=1.18`. QSQL requiere además `queryEnvironmentsEnabled=true`; Scratchpad hace una llamada directa a su endpoint y no comprueba esa bandera.
- `KX_ASSEMBLY` e `KX_INSTANCE` solo son necesarios para ejecutar QSQL; `available daps` solo requiere `KX_HOST` y `KX_TOKEN`. `KX_ASSEMBLY` debe ser el nombre base; se admite metadata con ese nombre o con el sufijo `-qe`.
- `available daps` devuelve un array JSON con `assembly`, `instance` y `dap` para cada fila de `payload.dap` que tenga esos tres valores como strings no vacíos. Es un listado de metadata, no una comprobación del estado runtime o de si el DAP está libre.
- Para ejecutar QSQL, el DAP debe tener el formato `<assembly de metadata>-dap-<KX_INSTANCE>-<ordinal>:<port>`, donde la assembly es `KX_ASSEMBLY` o `KX_ASSEMBLY-qe`. Solo se selecciona un DAP con ordinal `0`, y se envía al servicio el valor completo recibido, incluido el puerto. No se comprueba si está libre ni si comparte memoria.
- Scratchpad es un MVP para expresiones q: usa `context="."`; la ruta procesada y raw usan `returnFormat="text"`. ckite extrae el triple y conserva `query_result` como texto q, sin normalizarlo. ckidl convierte por tipo las respuestas Scratchpad a la misma representación que QSQL antes de renderizar atomics, listas, diccionarios y tablas. Una matriz read-only DEV de 24 ejecuciones por CLI comprobó paridad entre modos en los cuatro aliases comunes y `pretty`/JSON/CSV con valores representativos; temporales, sentinels y otros tipos q aún no se validan live.
- El modo Scratchpad requiere que `KX_TOKEN` sea un JWT con `preferred_username`: ese claim se reenvía como cabecera `username`, como hace la extensión KX. El CLI no valida la firma ni realiza autenticación.
- No ejecuta q local ni normaliza tipos en ckite: conserva en `table_schema` el código q `type` para `atomic`, `simple_list`, `semi_simple_dict`, `function` y `other`; para `simple_dict` mapea cada entrada al tipo de su valor. `ckidl` normaliza la respuesta por source/alias/schema antes de `pretty`, JSON, CSV o YAML; `table_schema` define el orden y los tipos.
- `--timeout` / `KX_TIMEOUT` configura el límite de ejecución en servidor para QSQL y Scratchpad (default actual: 55 s). QSQL recibe `opts.timeout` en milisegundos; Scratchpad recibe la cabecera HTTP `timeout` en segundos.

- `--client-timeout` / `KX_CLIENT_TIMEOUT` limita cada petición HTTP; si no se configura, vale `timeout del servidor + 5 s` (60 s por defecto). Es por petición, no un deadline global. Si vence durante un POST de ejecución antes que el timeout del servidor, el cliente deja de esperar pero no cancela la ejecución.
- Los timeouts de cliente se informan por stderr como `TIMEOUT: <duración> at <destino>` (`<KX_HOST>::<KX_ASSEMBLY>-<KX_INSTANCE>` al ejecutar QSQL, `<KX_HOST>::available-daps` al listar y `<KX_HOST>::scratchpad` en Scratchpad). Si el cliente vence antes del servidor durante un POST de ejecución, añade `; SERVER could still be running for at most <SERVER_TIMEOUT-CLIENT_TIMEOUT>s`.
- Requiere que el host permita la API correspondiente.

## Uso

### QSQL

Exporta `KX_HOST` y proporciona un token válido para ese host desde el componente de autenticación. Para consultar el catálogo DAP no hacen falta `KX_ASSEMBLY` ni `KX_INSTANCE`; ejecuta con `KX_MODE=qsql`:

```bash
export KX_HOST=https://kx.dev.example.com
export KX_TOKEN='<token obtenido externamente>'
KX_MODE=qsql python3 ckite.py available daps
```

La salida es un array JSON, por ejemplo:

```json
[{"assembly":"demo-asm-qe","instance":"hdb","dap":"demo-asm-qe-dap-hdb-0:5080"}]
```

Para ejecutar una consulta, configura también la assembly e instancia:

```bash
export KX_ASSEMBLY=demo-asm
export KX_INSTANCE=hdb
export KX_MODE=qsql
python3 ckite.py '1+1'

# stdout en éxito: Loaded (una línea), sin mostrar el body de QSQL
python3 ckite.py --file consulta.q
Q_FILE=1 python3 ckite.py consulta.q

# Timeout QSQL de servidor: 180 s; timeout HTTP de cliente por defecto: 185 s
python3 ckite.py --timeout 180 'select from trade'
```

`--file PATH` es el selector canónico. `Q_FILE=1` es equivalente y toma la ruta del único argumento posicional; no lee stdin como ruta. El fichero debe existir, ser regular, UTF-8 y contener texto no vacío. En esta ruta QSQL recibe el texto leído sin wrapper ni transformación; se evita el contrato de triple clasificado y, en éxito (`header.rc=0`), no se muestra el body, solo `Loaded` y newline. Errores de uso/compatibilidad devuelven 2; los errores operativos conservan el envelope interno y el código 1, pero en `pretty` se muestran como texto en stderr. Solo se admite `KX_MODE=qsql`, `KX_OUT_FORMAT=pretty` (o su default), y no se admiten `KX_RAW=1`, `--output` ni `available daps`. Si se indican `--file` y `Q_FILE=1`, prevalece `--file`.

### Scratchpad

Solo necesita `KX_HOST` y `KX_TOKEN`; no requiere `KX_ASSEMBLY` ni `KX_INSTANCE`. Scratchpad es el modo predeterminado cuando `KX_MODE` no está definida, está vacía o solo contiene espacios; se puede seleccionar explícitamente con `KX_MODE=scratchpad`. Para ejecutar QSQL hay que seleccionar `KX_MODE=qsql`:

```bash
export KX_HOST=https://kx.dev.example.com
export KX_TOKEN='<JWT obtenido externamente>'
unset KX_MODE

python3 ckite.py '1+1'  # Scratchpad por defecto
KX_MODE=scratchpad python3 ckite.py '1+1'
KX_MODE=qsql python3 ckite.py '1+1'

# El mismo timeout de servidor (segundos) aplica al Scratchpad
KX_MODE=scratchpad python3 ckite.py --timeout 180 '1+1'
```

`KX_TIMEOUT` / `--timeout` define el timeout de servidor en segundos para ambos modos: QSQL convierte el valor a milisegundos en `opts.timeout`; Scratchpad lo envía en la cabecera HTTP `timeout` expresado en segundos. `KX_CLIENT_TIMEOUT` / `--client-timeout` limita cada petición HTTP; por defecto añade 5 s al timeout de servidor.

También acepta consultas por stdin (Scratchpad por defecto; añade `KX_MODE=qsql` para QSQL):

```bash
cat consulta.q | python3 ckite.py
KX_MODE=qsql python3 ckite.py < consulta.q
```

`ckidl.py` y `ckibt.py` están incluidos en el mismo repositorio y distribución; instala el proyecto desde la raíz con `python3 -m pip install .` para obtener también PyYAML.

`--format` / `KX_OUT_FORMAT` selecciona `pretty`, `csv`, `json` o `yaml`; si falta, está vacío o contiene espacios, se usa `pretty`. Valores no admitidos son errores de uso (código 2) antes de HTTP. `ckite` declara helpers únicos bajo `.ckidl_<suffix>.*`, envuelve solo la última expresión q y ejecuta una vez; solo admite una última expresión válida como argumento de función. El escáner reconoce comillas y delimitadores para localizar el último `;` de nivel superior, pero no es un parser q general.

Tras éxito de KX, el envelope interno pasado a `ckidl.render(envelope)` es:

```json
{"source":"scratchpad","output_format":"pretty","stage":"execution","success":true,"response":{"value":"2","alias_type":"atomic","table_schema":-7},"source_extra_info":{},"error":null}
```

QSQL conserva `payload[0]` como `response.value`; Scratchpad extrae `data` como texto q sin normalizarlo. `alias_type` es texto. Para `simple_table`, `table_schema` es el mapping ordenado `{columna: tipo_q}`; para `simple_dict`, mapea cada entrada al código de tipo q de su valor; los demás aliases no-tabla conservan el código entero de `type`. ckite convierte a entero los códigos Scratchpad (`-7h`) y falla cerrado ante esquemas q no reconocidos. ckidl normaliza source-aware antes de renderizar: `pretty` muestra listas por línea, entradas de diccionario por línea y tablas alineadas; JSON emite escalares/listas/objetos/filas en la misma forma para ambas fuentes; CSV proyecta atomics, listas y diccionarios en columnas `value` o `key,value`, y tablas en sus columnas tipadas. Los literales Scratchpad desconocidos fallan cerrado. `semi_simple_dict` sigue limitado a QSQL JSON/YAML. En éxito, stdout contiene solo el texto renderizado, no el envelope.

`KX_CSV_SEPARATOR` configura el delimitador CSV (default `,`, exactamente un carácter; CR, LF y comillas no se admiten) y se pasa al renderer solo para CSV. `--output PATH` escribe CSV/JSON/YAML en un fichero tras renderizar con éxito; por defecto se usa stdout. El fichero se reemplaza atómicamente solo después de renderizar, para conservar el anterior si falla el render/escritura. `--output` no se admite con `pretty`, `KX_RAW=1` ni `available daps`.

## Prints

Lo que la query imprime en el servidor (`show`, `-1`, `0N!`, `-2`) se muestra tal cual por stderr, antes del resultado o del error. Está siempre activo, también con `--file`; solo `PRINTS=0` lo desactiva, y cualquier otro valor equivale a dejarlo activo. stdout sigue conteniendo solo el resultado. En los errores con `json`, `yaml` o `csv`, el envelope es la última línea de stderr.

```bash
python3 ckite.py 'show `hola; 1+1'             # stderr: `hola   stdout: 2
PRINTS=0 python3 ckite.py 'show `hola; 1+1'    # sin prints ni consulta de logs
```

KX escribe esas líneas en los logs del pod sin `corr` ni hora. Por eso ckite imprime un marcador único antes y otro después de la query y lee el tramo intermedio con `GET /observe/v1/logs?pod=<pod>&level=INFO`. Los marcadores quedan en los logs del pod, pero cki no los muestra nunca. En Scratchpad hace falta además una segunda ejecución en la misma sesión para conocer el pod.

La lectura es best-effort: si falla o los marcadores no aparecen en 1 s, se muestra el resultado sin prints y sin aviso. Como máximo lo retrasa unos 5 s por petición. Limitaciones:

- El orden entre stdout (`show`, `-1`, `0N!`) y stderr (`-2`) no está garantizado.
- El servicio de logs omite las líneas vacías e interpreta las que son JSON, que pueden salir vacías o no salir.
- Un DAP es compartido: los prints de otro proceso del mismo pod durante la ejecución pueden mezclarse.
- `KX_RAW=1` envía la query intacta y no muestra prints.
- Sin respuesta de Scratchpad (por ejemplo, timeout de cliente) no se recuperan prints.

## Errores y backtrace

El envelope interno de error mantiene `source`, `stage`, `success=false`, `response=null`, `source_extra_info` y `error={kind,message}`. En los fallos de ejecución, cki puede añadir `error.backtrace={origin,frames,text}`; `origin` es `scratchpad_stacktrace` o `observe_logs`, `frames` contiene los marcos limpios `{name,code,caret}` y `text` es su representación legible. Si no se obtiene un backtrace, la clave se omite. En Scratchpad se conserva además el `source_extra_info.stacktrace` original, del que solo se retiran los marcadores de [prints](#prints).

Scratchpad obtiene los marcos del `stacktrace` de la respuesta API. QSQL consulta `GET /observe/v1/logs?corr=<header.logCorr>` con el mismo `KX_TOKEN`; el valor procede de `header.logCorr`, no de `header.corr`. La consulta de logs es best-effort: si el campo `logCorr` falta, la API de observabilidad falla o no hay backtrace, se conserva el error original sin `error.backtrace`. q solo muestra ±1 línea alrededor del error en cada marco; el marco más externo se sustituye por la query original completa (también con `--file`), y los marcos internos se muestran como los imprime q. Todos los intentos (hasta 3, con 0,2 s entre ellos) comparten un presupuesto total de 5 s, así que la consulta de logs retrasa el error original como máximo ese tiempo. `KX_BACKTRACE=0` desactiva la extracción y, por tanto, también la llamada de observabilidad; `1` o la variable ausente la mantienen activa, y otro valor es un error de uso. La disponibilidad, los permisos y la latencia de `/observe/v1/logs` dependen de cada despliegue; solo se ha comprobado en KX Insights local 1.19.8.

El backtrace solo se añade cuando la ejecución KX falló y existe una respuesta de ejecución. Si KX confirmó éxito pero falla después la clasificación o presentación, `attach_backtrace` lo omite: ese error posterior no tiene un backtrace de ejecución que adjuntar. Los fallos del endpoint de logs nunca reemplazan el error original.

En la ruta procesada de queries, con `KX_OUT_FORMAT=pretty`, ckite envía a `ckidl.render_error(envelope)` el envelope fallido y escribe por stderr el mensaje y, cuando existe, `Backtrace:` seguido del texto limpio. Con `json`, `yaml` o `csv`, stderr sigue recibiendo el envelope completo como JSON compacto (no se serializa el error en el formato solicitado). El código de salida operativo continúa siendo 1. Los errores de uso devuelven 2. Si ckidl rechaza el alias/formato de una respuesta exitosa, ckite produce `stage=presentation`, `error.kind=presentation` y prefijo `PRESENTATION:`; el output file no se abre antes de un render correcto. `stage` distingue `setup`, `discovery`, `execution` y `presentation`; los tipos operativos actuales son `api`, `http`, `timeout`, `transport`, `configuration` y `presentation`. `available daps` permanece fuera de `KX_OUT_FORMAT`: en éxito devuelve el array JSON filtrado y sus errores de discovery conservan el envelope JSON.

`KX_RAW=1` prevalece sobre `KX_OUT_FORMAT`: envía la query original, omite wrapper y ckidl, usa Scratchpad `returnFormat=text` y escribe el body HTTP de ejecución byte por byte a stdout. No valida las variables de formato ni separador. Es incompatible con `--output` y `--format`; si el fallo ocurre antes de obtener un body de ejecución, conserva el envelope de error común sin `output_format`.

```bash
KX_OUT_FORMAT=pretty python3 ckite.py '1+1'                         # stdout: 2
KX_OUT_FORMAT=csv KX_CSV_SEPARATOR=';' python3 ckite.py --output result.csv '([] c1: 1 2; c2: `a`b)'
KX_OUT_FORMAT=json python3 ckite.py '1 2'
KX_RAW=1 python3 ckite.py '1+1'                                    # body API raw
KX_MODE=qsql KX_OUT_FORMAT=csv python3 ckite.py 'select from trade'
```

`available daps` sigue devolviendo directamente, por ejemplo:

```json
[{"assembly":"demo-asm-qe","instance":"hdb","dap":"demo-asm-qe-dap-hdb-0:5080"}]
```

## Pruebas

El proceso de pruebas offline y live está en [TESTING.md](../../TESTING.md).

La referencia de rutas es la extensión VS Code `kx.kdb`; las versiones antiguas que muestra la extensión no forman parte del soporte de este componente. Las combinaciones de temporales, sentinels y otros tipos de tabla no están validadas contra un servidor real.

## Documentos

- [Decisiones](DECISIONS.md)
- [Pendientes](TODO.md)
