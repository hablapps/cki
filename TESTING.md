# Pruebas de cki

Proceso canónico de pruebas del monorepo. Los README de los componentes enlazan aquí.

El conjunto de tests debe ser siempre exhaustivo: ningún cambio se da por terminado si una opción, un valor o una combinación afectada queda sin cubrir, o si falla algún test.

## 1. Suite offline (en cada cambio)

Desde la raíz, sin red ni credenciales:

```bash
python3 -m unittest discover
python3 test_ckidl.py
```

`.githooks/pre-commit` ejecuta ambas. Se activa en cada clon con `git config core.hooksPath .githooks`. No sustituye a CI en los merges remotos.

| Fichero | Cubre |
|---|---|
| `test_ckiopts.py` | todas las opciones: valores, precedencia, efecto, incompatibilidades y guardas |
| `test_cki.py` | paso de `cki` a autenticación y ejecución |
| `test_ckia.py` | login y tokens |
| `test_configure.py` | creación del fichero de perfiles |
| `test_ckite.py` | transporte, ejecución y errores |
| `test_ckibt.py` | backtraces |
| `test_ckipr.py` | prints de la query |
| `test_ckidl.py` | renderer |

## 2. Validación live (antes de cada PR)

`test_cki_live.py` comprueba cada opción contra KX, por argumento y por variable, en `cki` y en `ckite`, y en ambos modos cuando aplica. Solo ejecuta expresiones de lectura.

El entorno se elige en este orden:

1. **KX Insights local**, si responde en `http://localhost:8089`. Se usa directamente, sin pedir permiso:

   ```bash
   python3 test_cki_live.py
   ```

   Requiere definir `local` en el [fichero de perfiles](README.md#perfiles) (`"local": {"host": "http://localhost:8089", "realm": "insights"}`). `ckite` solo acepta hosts HTTPS, así que este entorno HTTP requiere además un parche local que no forma parte de este repositorio.

2. **DEV**, solo si no hay entorno local y con autorización previa para esa validación:

   ```bash
   python3 test_cki_live.py --profile dev --authorized-dev
   ```

**PROD no se usa nunca** para pruebas; el script no lo acepta.

Si no hay una sesión válida, el script se detiene antes de ejecutar ninguna query e indica el comando de login. La autenticación la hace siempre el usuario; un agente debe pedírsela y esperar.

`--only OPCIÓN` (repetible) limita las comprobaciones mientras se desarrolla. Antes del PR se ejecuta completo.

## 3. Añadir una opción

Todos los pasos son obligatorios. La suite offline falla si falta la definición, los casos de test, el caso live o la documentación.

1. **Definirla** en `OPTIONS` de `ckiopts.py`: argumento, CLIs que lo exponen, variable, valor por defecto y validación. Ningún CLI lee variables ni declara argumentos por su cuenta.
   - Si es configuración que `ckite` necesita, añádela a `FORWARDED`.
   - Si solo tiene sentido en una ejecución (como `--output`), no le des variable y pásala como argumento.
   - Si es incompatible con otras, añade la regla a `resolve()`.
2. **Casos de valores**: entrada en `CASES` de `test_ckiopts.py` con el valor por defecto, al menos dos valores válidos (uno distinto del valor por defecto) y todos los tipos de valor no válido. Con ella se prueban solos el valor por defecto, la variable vacía, la precedencia y el fallo antes de autenticarse.
3. **Efecto**: test en `EffectTests` que compruebe qué cambia realmente en KX, stdout o disco. Usa `self.check`, que lo repite por argumento y por variable en cada CLI. Comprobar que el valor se ha parseado no basta.
4. **Combinaciones**: un caso en `test_incompatible_combinations` por cada regla nueva, y uno en `test_variables_that_do_not_apply_are_ignored` si la opción no aplica a algún modo.
5. **Live**: función y entrada en `CASES` de `test_cki_live.py`, con expresiones de lectura.
6. **Documentar**: fila en la tabla de opciones de `README.md` y, si hay una decisión de diseño, entrada en `DECISIONS.md`.
7. Ejecutar la suite offline y la validación live completas.

Las guardas no pueden detectar la falta de los pasos 3 y 4: hay que revisarlos a mano.

## 4. Cambiar una opción o corregir un bug

- Un bug se corrige junto con un test que falle sin la corrección.
- Si un test existente falla, es una regresión salvo que el cambio de comportamiento se haya acordado. En ese caso se actualiza el test y se registra la decisión en `DECISIONS.md`.
- No se borra ni se relaja un test para que pase la suite.
