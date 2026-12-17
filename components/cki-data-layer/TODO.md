# Pendientes

- [ ] Confirmar las formas reales de Scratchpad para GUID, sentinels, temporales y claves no-symbol; ampliar el parser limitado solo cuando haya fixtures que lo requieran.
- [ ] fix: los floats pierden precisión sin avisar en ambos modos y todos los formatos: `123456789.123` sale `123456800.0` y `1%3`, `0.3333333`. Decidir cómo obtener la precisión completa (p. ej. `\P 0` o serializar en q) sin alterar la sesión.
- [ ] fix: `-0w` en QSQL sale como `null`; Scratchpad devuelve `-Infinity`.
- [ ] fix: los resultados grandes fallan en Scratchpad (`til 10000`, tabla de 3000 filas, string de 10000 caracteres); comprobar si el texto llega truncado y definir un transporte alternativo o un error claro.
- [ ] fix: null e infinito temporales. En QSQL fallan como átomo; en ambos modos fallan dentro de listas y tablas (`2024.01.01 0Nd`).
- [ ] fix: byte. QSQL lo recibe como hexadecimal sin prefijo (`1f`) y falla siempre; Scratchpad solo admite el átomo y la lista de un elemento.
- [ ] fix: en Scratchpad fallan strings no ASCII, listas char de un elemento, símbolos con espacios, `` `long$() ``, listas con atributo (`` `s#1 2 3 ``) y `()!()`.
- [ ] fix: los diccionarios con claves temporales fallan en ambos modos.
- [ ] feature: representar tablas con clave (incluye `meta` y `select ... by`), que hoy se clasifican como `semi_simple_dict` y fallan en ambos modos.
- [ ] feature: representar `semi_simple_dict` en Scratchpad y en `pretty`/CSV, y `other` (listas mixtas, anidadas o de strings, `()`, tablas con columnas anidadas o mixtas).
- [ ] Decidir si `yaml` debe admitir `atomic` y `simple_table`, los únicos alias comunes que lo rechazan.
- [ ] Añadir a la suite live la matriz de tipos y formas q usada el 2026-12-17 a medida que se corrijan estos casos.
- [ ] fix: en Scratchpad, ver una función cuyo texto supera unos 2000 caracteres falla con `delimitadores desbalanceados`, porque el servidor corta la línea. Dar un error claro o decidir otro transporte junto con el resto de resultados grandes.
