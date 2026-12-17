# cki-data-layer

Librería pura `ckidl` para normalizar y presentar los envelopes producidos por `ckite`, tanto resultados exitosos como errores. Se distribuye como módulo del monorepo [`cki`](../../README.md), no como paquete independiente. No hace I/O, no autentica, no ejecuta q ni llama a KX; recibe un envelope y devuelve texto.

## Contrato de entrada

`response.value` conserva el shape del transporte: QSQL entrega valores JSON y Scratchpad texto q. `ckidl` los convierte internamente a valores Python comunes antes de presentar el resultado. `table_schema` conserva los tipos q necesarios para esa conversión:

- `simple_table`: mapping ordenado `{columna: tipo_q}`.
- `simple_dict`: mapping `{entrada: código_q_del_valor}`; negativo para átomo, positivo para lista.
- `atomic` y `simple_list`: código entero de `type`; negativo para átomo y positivo para lista.
- `semi_simple_dict`: `99`, solo en QSQL.
- `function`: código entero de `type`, 100 o superior; `value` es el texto de la definición.

En `simple_table`, el tipo `" "` (columna `()`) solo se admite si la tabla no tiene filas.

El envelope no se reescribe: la normalización de resultados exitosos es interna a `render(envelope) -> str`. Para un envelope fallido, `render_error(envelope) -> str` devuelve el mensaje y, cuando existe, el texto de `error.backtrace`.

## Formatos actuales

| `alias_type` | Formatos | Fuentes |
|---|---|---|
| `atomic` | `pretty`, `json`, `csv` | QSQL, Scratchpad |
| `simple_list` | `pretty`, `json`, `yaml`, `csv` | QSQL, Scratchpad |
| `simple_dict` | `pretty`, `json`, `yaml`, `csv` | QSQL, Scratchpad |
| `simple_table` | `pretty`, `json`, `csv` | QSQL, Scratchpad |
| `semi_simple_dict` | `json`, `yaml` | QSQL |
| `function` | `pretty`, `json`, `csv` | QSQL, Scratchpad |
| `other` | rechazado | ninguna |

Un alias/formato incompatible falla con `RenderError`; el CLI lo comunica por stderr y termina con código 1. `render_error` no escribe en stderr: `ckite` usa su texto para errores `pretty`; para `json`, `yaml` y `csv`, `ckite` conserva el envelope JSON completo en stderr. `KX_RAW=1` evita el wrapper y el renderer.

## Representación

Las formas JSON comunes son: un escalar para `atomic`, una lista (o string para vector char) para `simple_list`, un objeto para `simple_dict` y una lista de objetos ordenados para `simple_table`. QSQL y Scratchpad producen el mismo texto final para el mismo valor tipado.

- `pretty`: átomo en una línea; elemento de lista por línea (vector char como un string); diccionario con una entrada por línea, por ejemplo `a: 1` y `b: 2, 3`; tabla alineada con encabezado y filas, con `|` entre columnas en la línea separadora para seguir la sintaxis de tablas Markdown.
- `json`: serializa las formas anteriores; tablas quedan como lista de objetos. Fechas/datetime son ISO, meses son el primer día del mes y duración mantiene el formato q. Los null/infinito numéricos y temporales detectables se representan como `null` o strings `"+Infinity"`/`"-Infinity"`, para que el JSON siga siendo válido. Los anchos de tipo q no se conservan: JSON representa los valores, no todo el sistema de tipos de q.
- `csv`: átomo como columna `value`; lista como una columna `value`, una fila por elemento; diccionario como `key,value` (una lista dentro de un valor se codifica como JSON compacto en esa celda); tabla con una columna CSV por columna q. El separador es `KX_CSV_SEPARATOR` (coma por defecto). CSV es una proyección textual; usa JSON si se necesita conservar la estructura anidada.
- `yaml` mantiene compatibilidad para `simple_list`, `simple_dict` y `semi_simple_dict` QSQL; Scratchpad se normaliza antes de serializar.

Una tabla sin filas muestra solo la cabecera en `pretty` y CSV, y `[]` en JSON. Una función (`cki '.Q.dd'`) muestra su definición: tal cual en `pretty`, como string en JSON y en la columna `value` en CSV. En Scratchpad, las definiciones de más de unos 2000 caracteres fallan porque el servidor corta la línea; en QSQL llegan completas.

En `simple_list/pretty`, byte (`x`) se rechaza; JSON/CSV lo representan como entero. En atomics, tablas y diccionarios, byte se convierte a entero para JSON/CSV y se marca `byte:<n>` en `pretty`.

## Límite del parser Scratchpad

El parser de q es type-directed y limitado a los literales q necesarios para los aliases compatibles; no es un parser general. Usa `table_schema`, valida claves/cantidades/tipos y falla cerrado ante una forma no reconocida. Incluye escalares/listas numéricas, strings, símbolos y temporales; `simple_dict` admite valores escalares o listas simples. No se infieren tipos por muestras.

## Uso y pruebas

Desde la raíz del monorepo, instala la distribución completa con `python3 -m pip install .` y ejecuta `python3 test_ckidl.py` para comprobar este renderer.

```python
from ckidl import RenderError, render, render_error

text = render(envelope)
error_text = render_error(error_envelope)
```

`render_error` exige `success=false` y `error.message` como texto no vacío. Si `error.backtrace.text` está presente, lo muestra debajo de `Backtrace:`; no altera el envelope ni interpreta los marcos. El contrato de `error.backtrace` y el transporte de Scratchpad/QSQL se documentan en [`cki-endpoint-resolution`](../cki-endpoint-resolution/README.md).

`ckite` escribe el texto de resultados a stdout o al fichero solicitado; los errores `pretty` van a stderr. PyYAML se instala como dependencia de `cki` y se usa solo para YAML.

## Documentos

- [Decisiones](DECISIONS.md)
- [Pendientes](TODO.md)
