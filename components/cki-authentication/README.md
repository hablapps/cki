# cki-authentication

- **Responsable:** no asignado.
- **Estado:** v1 implementada en `ckia` (Python 3, biblioteca estándar).

## Alcance

Autentica usuarios de KX Insights y mantiene tokens por perfil. No ejecuta consultas; el CLI [`cki`](../../README.md) obtiene el token y prepara `KX_HOST`/`KX_TOKEN` para [transporte y ejecución](../cki-endpoint-resolution/README.md).

- Los perfiles (host, realm y `client_id`, `insights-app` por defecto) se leen del [fichero de perfiles](../../README.md#perfiles), fuera del repositorio. `KX_PROFILE` selecciona el perfil; sin valor o con `default` se usa el perfil por defecto del fichero. Si el fichero falta o no es válido, `ckia` falla con código `1`.
- Authorization Code manual OOB, scopes `openid profile email`; el usuario abre la URL y pega el código. No se implementa PKCE.
- Cada perfil conserva una identidad; `login` reemplaza sus tokens sin comparar el `ID_TOKEN` anterior. El ID token se guarda, pero no se valida ni se entrega al consumidor.
- `login` guarda/reemplaza los tokens del perfil. `token` devuelve el access token vigente o lo renueva sin interacción; la expiración se respeta exactamente, sin margen local.
- Cada token se guarda con el servidor que lo emitió (`issuer`). Si no coincide con el perfil actual, o falta, `token` responde `LOGIN_REQUIRED` sin enviar nada.
- `LOGIN_REQUIRED` indica también que falta el refresh token, ha caducado o Keycloak responde `invalid_grant`. Los fallos de red y otros errores OAuth se informan aparte; no implican que otro login vaya a resolverlos. La rotación del refresh token se guarda junto con el access token.

## Uso

Desde la raíz del repositorio:

```bash
./ckia login
./ckia token
KX_PROFILE=prod ./ckia login
KX_PROFILE=prod ./ckia token
```

`login` imprime la URL de autorización por stderr y solicita `AUTH_CODE` sin mostrarlo. En éxito no imprime credenciales. `token` escribe únicamente este JSON en stdout y no interactúa:

```json
{"host":"https://kx.dev.example.com","access_token":"<token>","expires_at":1234567890.0}
```

`expires_at` es un timestamp Unix en segundos. Los códigos de salida son `0` para éxito, `1` para fallo de autenticación/operación (`LOGIN_REQUIRED` se indica por stderr) y `2` para uso incorrecto. Los errores no imprimen cuerpos del proveedor ni tokens. El wrapper debe analizar el JSON y pasar `host`/`access_token` como `KX_HOST`/`KX_TOKEN`; no debe usar `eval`.

## Almacén

Por defecto se usa `$XDG_CONFIG_HOME/cki-authentication/credentials.json` o `~/.config/cki-authentication/credentials.json`. `CKIA_CREDENTIALS` permite reemplazar la ruta completa del archivo.

El JSON es un objeto con una clave por perfil; `default` se almacena con el nombre del perfil al que equivale. Cada perfil contiene `issuer`, `access_token`, `refresh_token`, `id_token`, `expires_at` y, cuando Keycloak informa `refresh_expires_in`, `refresh_expires_at`. Los dos valores de expiración son timestamps Unix en segundos. El almacén se actualiza atómicamente; el archivo tiene permisos `0600` y el directorio del componente se crea con permisos `0700`. El refresh token y el ID token nunca se entregan a los consumidores.

## Límites

- No soporta cuentas de servicio, PKCE, logout, apertura automática del navegador ni reautenticación interactiva desde `token`.
- La adaptación WSL/PAC y certificados queda fuera del componente. `urllib` respeta `HTTP_PROXY`/`HTTPS_PROXY` (también en minúsculas); `KX_PROXY_URL` y `KXI_PROXY_URL` deben traducirse a esas variables en el entorno que lanza `ckia` y el wrapper.
- No hay bloqueo entre procesos: llamadas `token` concurrentes pueden competir al rotar el refresh token; un broker se evaluará si hace falta concurrencia.

## Pruebas

Desde la raíz del repositorio, `python3 -m unittest discover -v` ejecuta la suite offline con `unittest`; no contacta Keycloak ni necesita credenciales. Cubre perfiles/OOB, permisos y escritura atómica, expiración exacta, renovación/rotación, salida JSON/códigos, fallos sin TTY y ausencia de tokens en errores.

## Documentos

- [Decisiones](DECISIONS.md)
- [Pendientes](TODO.md)
