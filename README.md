# cki

CLI monorepo para autenticar contra KX Insights, ejecutar QSQL/Scratchpad y presentar respuestas. El wrapper, autenticación, transporte y renderer se entregan en un solo repositorio/distribución; sus límites y suites siguen separados por módulo.

## Requisitos e instalación

- Python 3.9 o posterior.
- PyYAML 6 o posterior (dependencia instalada por el paquete; se usa para la salida YAML).

Desde la raíz del repositorio:

```bash
python3 -m pip install .
```

También se puede instalar con `pipx install .` en equipos que tengan `pipx`. Para ejecutar desde el checkout sin instalar el comando, `./cki ...` usa el `python3` disponible en el entorno actual.

### Perfiles

Antes del primer uso hay que crear el fichero de perfiles, que vive fuera del repositorio. La ruta por defecto es `~/.config/cki/profiles.json` (respeta `XDG_CONFIG_HOME`); `CKI_PROFILES` indica otra.

```bash
python3 configure.py
```

El script pide el nombre y el host de cada perfil y crea el fichero, con realm `insights` y cliente `insights-app`; el primer perfil queda como predeterminado. Si el fichero ya existe, no lo modifica. También se puede crear a mano a partir de [`profiles.example.json`](profiles.example.json):

- `default`: perfil que se usa si no se indica ninguno. Obligatorio.
- `profiles`: un objeto por perfil, con `host` (origen HTTPS; HTTP solo en localhost), `realm` (solo el nombre, sin `/realms/`) y, opcionalmente, `client_id` (`insights-app` por defecto). Los nombres van en minúsculas; `default` está reservado.

No contiene secretos: los tokens se guardan aparte. Si cambia el host o el realm de un perfil, hay que repetir el login.

## Componentes

- `cki.py` (`cki`): CLI agregadora; conecta autenticación y ejecución mediante sus contratos CLI.
- `ckia.py` (`ckia`): login y renovación de tokens. Los hosts, realms y clientes se leen del [fichero de perfiles](#perfiles).
- `ckite.py` (`ckite`): transporte y ejecución remota de QSQL/Scratchpad; consume `KX_HOST` y `KX_TOKEN`.
- `ckiopts.py`: definición única de las opciones que comparten los CLIs; no es un ejecutable.
- `ckipr.py`: delimita y extrae los prints de una query a partir de los logs de su pod; lo importa `ckite`.
- `ckidl.py` (`ckidl`): renderer importado por `ckite`; se instala junto con el resto, sin instalación editable de otro repo.

El transporte sigue soportando hosts KX `>=1.18`; las limitaciones funcionales están en la documentación de cada componente:

- [Autenticación](components/cki-authentication/README.md)
- [Transporte y ejecución](components/cki-endpoint-resolution/README.md)
- [Lectura y representación](components/cki-data-layer/README.md)
- [Decisiones de composición](DECISIONS.md)

## Uso

```bash
cki '1+1'                                      # Scratchpad; perfil por defecto del fichero
cki --profile prod '1+1'
cki --mode qsql --instance hdb --assembly demo-asm '1+1'
cki --mode qsql --instance hdb --assembly demo-asm --file consulta.q
cki available daps | jq
ckia login                                     # Login manual, si hace falta
```

También se aceptan consultas por archivo posicional, `KX_QUERY` o stdin. `cki` nunca imprime ni registra el token. La autenticación guarda credenciales localmente, fuera del repositorio.

### Opciones

Un argumento prevalece siempre sobre su variable, y esta sobre el valor por defecto. Una variable vacía equivale a no definida. Los valores no válidos y las combinaciones incompatibles son errores de uso (código 2) y `cki` los detecta antes de autenticarse. Una variable que no aplica a la ejecución se ignora; un argumento de salida que no aplica es un error. Todas se definen en [`ckiopts.py`](ckiopts.py).

| Opción | Valores | Por defecto | Arg `cki` | Arg `ckite` | Variable |
|---|---|---|---|---|---|
| modo | `scratchpad`, `qsql` | `scratchpad`; `qsql` en `cki available daps` | `--mode` | – | `KX_MODE` |
| perfil | los definidos en el fichero de perfiles, o `default` | el `default` del fichero | `--profile` | – | `KX_PROFILE` (`cki` y `ckia`) |
| assembly | texto | obligatoria en consultas QSQL | `--assembly` | – | `KX_ASSEMBLY` |
| instancia | texto (`hdb`, `idb`, `rdb`...) | obligatoria en consultas QSQL | `--instance` | – | `KX_INSTANCE` |
| timeout de servidor | segundos > 0 | `55` | `--timeout` | `--timeout` | `KX_TIMEOUT` |
| timeout de cliente | segundos > 0 | timeout de servidor + 5 | `--client-timeout` | `--client-timeout` | `KX_CLIENT_TIMEOUT` |
| formato | `pretty`, `csv`, `json`, `yaml` | `pretty` | `--format` | `--format` | `KX_OUT_FORMAT` |
| separador CSV | un carácter, salvo CR, LF y `"`; solo con `csv` | `,` | `--csv-separator` | – | `KX_CSV_SEPARATOR` |
| respuesta sin procesar | `1`, `0` | `0` | `--raw` / `--no-raw` | – | `KX_RAW` |
| backtrace en errores | `1`, `0` | `1` | `--backtrace` / `--no-backtrace` | – | `KX_BACKTRACE` |
| prints de la query (`show`, `-1`, `0N!`, `-2`), por stderr | `0` los desactiva; cualquier otro valor, no. Sin efecto con raw | activos | – | – | `PRINTS` |
| fichero QSQL | ruta; solo `qsql`, `pretty` y sin raw | – | `--file` | `--file` | – |
| query posicional como fichero QSQL | `1`, `0` | `0` | – | – | `Q_FILE` |
| fichero de salida | ruta; solo `csv`, `json`, `yaml` | stdout | `--output` | `--output` | – |
| query | texto q o ruta de fichero | stdin | posicional | posicional (solo texto) | `KX_QUERY` (solo `cki`) |
| host | origen HTTPS | lo fija `cki` según el perfil | – | – | `KX_HOST` |
| token | access token | lo obtiene `cki` de `ckia` | – | – | `KX_TOKEN` |
| fichero de perfiles | ruta | `~/.config/cki/profiles.json` | – | – | `CKI_PROFILES` (`cki` y `ckia`) |
| almacén de credenciales | ruta | `~/.config/cki-authentication/credentials.json` | – | – | `CKIA_CREDENTIALS` (`ckia`) |

`ckite` se puede invocar directamente con `KX_HOST` y `KX_TOKEN` si el equipo usa otro proveedor de autenticación. Para adaptar el login integrado, revisar [`ckia.py`](ckia.py) y la [documentación de autenticación](components/cki-authentication/README.md); no incluir credenciales en el repo.

## Pruebas

```bash
python3 -m unittest discover
python3 test_ckidl.py
```

Son pruebas offline y no necesitan credenciales. El proceso completo, incluidas la validación contra KX y los tests obligatorios para cada opción nueva, está en [TESTING.md](TESTING.md).

## Licencia

Copyright 2026 Kevin Oscar Arce Vera. Distribuido bajo la licencia [Apache 2.0](LICENSE).

Proyecto independiente, sin afiliación con KX. Las marcas mencionadas pertenecen a sus titulares.
