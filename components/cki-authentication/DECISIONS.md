# Decisiones — cki-authentication

Histórico de decisiones de diseño. El estado actual y alcance están en [README.md](README.md); las acciones pendientes, en [TODO.md](TODO.md).

## 2026-09-29 — Límite del componente

`cki-authentication` solo resuelve autenticación y ciclo de vida de tokens. La ejecución de QSQL sigue en `cki-endpoint-resolution`; la composición inicial se hará con un wrapper. Así se conserva la separación entre autenticación y transporte.

## 2026-09-29 — Autenticación de usuario KX

V1 usa el cliente `insights-app`, el flujo de código de autorización manual estilo OOB y los scopes `openid profile email`. Solo se cubren identidades de usuario; no cuentas de servicio.

PKCE queda fuera de v1 para mantener paridad con el flujo KX actual. Se registra como limitación de seguridad y se revisará antes de ampliar el uso del componente.

## 2026-09-29 — Perfiles y selección de identidad

`KX_PROFILE` selecciona el perfil. `dev` y `prod` son perfiles propios; `default` es alias de `dev`. Cada perfil configura host y realm; el `client_id` de v1 es común.

Se conserva una sola identidad por perfil. Un login nuevo sustituye el conjunto de tokens existente sin comparar el `ID_TOKEN` con la identidad previa.

## 2026-09-29 — Almacén JSON independiente

Los tokens se guardan fuera del repositorio, en un JSON separado por perfil bajo `$XDG_CONFIG_HOME/cki-authentication/credentials.json` (por defecto `~/.config/cki-authentication/credentials.json`). La decisión evita compartir el estado de renovación con la caché de KXI; el fichero debe ser accesible solo por el usuario.

Se persiste también el `ID_TOKEN`, como parte del resultado OIDC recibido. V1 no lo valida ni lo usa para autorizar llamadas API; nunca se entrega al wrapper. Solo el access token se entrega para las peticiones KX.

## 2026-09-29 — Login explícito y renovación sin interacción

`login` recibe manualmente el `AUTH_CODE` y guarda la respuesta de tokens. `token` opera sin interacción: devuelve el access token vigente o renueva con el refresh token. Si la renovación no es posible, informa que se requiere `login`; no abre el flujo interactivo automáticamente. La clasificación amplia de los fallos de renovación queda sustituida por la decisión de 2026-10-17 sobre `LOGIN_REQUIRED`.

El cliente no añade margen de expiración: usa los tiempos devueltos por Keycloak. Un TTL de pocos segundos puede hacer inviable una petición, pero el cliente no debe modificar la política del proveedor.

## 2026-09-29 — Handoff JSON y wrapper

El comando `token` devuelve JSON con host, access token y expiración; no devuelve refresh token ni ID token. El wrapper traduce el resultado a `KX_HOST` y `KX_TOKEN` para `cki-endpoint-resolution`. El repositorio donde residirá el wrapper se decidirá después.

## 2026-09-29 — Integración de entorno y logout fuera de v1

La adaptación WSL/PAC, certificados, navegador de Windows y apertura del navegador queda fuera del núcleo. V1 tampoco implementa logout/revocación. La conveniencia de un broker local y de un flujo de logout se evaluará por separado.

## 2026-10-17 — CLI, contrato JSON y almacén implementados

La herramienta ejecutable se llama `ckia`. `login` hace el flujo OOB manual y no emite credenciales; `token` escribe únicamente JSON `{host, access_token, expires_at}`. El éxito devuelve `0`, los fallos de operación `1` y el uso incorrecto `2`; `LOGIN_REQUIRED` se identifica por stderr. Los consumidores deben analizar JSON, no evaluar salida de shell.

El almacén usa `$XDG_CONFIG_HOME/cki-authentication/credentials.json` o `~/.config/cki-authentication/credentials.json`; `CKIA_CREDENTIALS` sobrescribe el archivo completo. Las claves del JSON son `dev` y `prod`; `default` es alias de `dev`. Se guardan access, refresh e ID tokens y expiraciones absolutas Unix. En el instante exacto de expiración se considera caducado, sin margen local. Las escrituras usan un temporal en el mismo directorio, `os.replace` y modo `0600`; el directorio creado para el almacén usa `0700`. El refresh token nuevo sustituye al anterior cuando el proveedor lo rota; si omite el campo, se conserva el anterior.

No se añade bloqueo entre procesos en v1: dos renovaciones concurrentes pueden competir al rotar el refresh token. Se evaluará un broker si varios consumidores necesitan renovar simultáneamente.

## 2026-10-17 — `LOGIN_REQUIRED` distingue credenciales caducadas de fallos operativos

Esta decisión sustituye la regla amplia de informar `LOGIN_REQUIRED` ante cualquier fallo de renovación. El código se devuelve cuando falta el refresh token, su expiración declarada ya ocurrió o Keycloak responde `invalid_grant`. Los errores de red y otros errores OAuth se informan como fallos operativos, sin recomendar otro login: una reautenticación no resolvería necesariamente un problema temporal o de configuración.

## 2026-10-17 — Handoff CLI validado y pruebas de futuras features

La cadena `ckia token` → JSON → `KX_HOST`/`KX_TOKEN` → Scratchpad de `cki-endpoint-resolution` se validó contra un servidor real con `1+1` mediante un wrapper temporal; se eliminó tras la prueba. `urllib` respeta `HTTP_PROXY`/`HTTPS_PROXY`, así que el caller exporta las variables estándar; no se añade proxy por defecto ni soporte PAC/alias dentro de `ckia`. El contrato CLI JSON basta para la integración inicial; la ubicación del wrapper permanente sigue pendiente.

La suite offline de v1 cubre sus contratos actuales. No se crean pruebas especulativas para features aún no implementadas: se añadirán junto con cada una, cubriendo state/challenge para PKCE, TTY/no-TTY para reautenticación, revocación y borrado local para logout, concurrencia/rotación para broker, y entorno/argumentos/códigos de salida para el wrapper permanente.

## 2026-10-19 — Ruta OIDC sin prefijo `/auth`

El endpoint de autorización en `/realms/insights` muestra el código OOB, mientras que con `/auth/realms/insights` no se llega a esa página. Se usa `/realms/insights` para autorización y canje de tokens, que comparten la misma base OIDC. El login y el canje de tokens se comprobaron con esta ruta.

## 2026-11-12 — Consumidor permanente dentro de cki monorepo

`cki` queda integrado en un monorepo con autenticación, transporte y renderer en una distribución. `ckia` conserva su contrato CLI y sus límites; el repositorio de autenticación anterior queda como referencia no sincronizada. Esta decisión resuelve el pendiente de elegir el wrapper permanente.

## 2026-12-17 — Perfiles en un fichero externo y tokens ligados a su servidor

Los perfiles dejan de estar en el código y se leen de `~/.config/cki/profiles.json` o de la ruta de `CKI_PROFILES`. Sustituye la definición fija de `dev`, `prod` y `default` = `dev` de 2026-09-29 y 2026-10-17: los nombres y el perfil por defecto los decide el fichero. Se usa JSON porque `tomllib` requiere Python 3.11 y YAML haría que la autenticación dependiera de PyYAML. Sin fichero se falla con instrucciones, sin hosts de respaldo en el código.

Como el host de un perfil ya se puede editar, cada registro guarda su `issuer` y `token` exige `LOGIN_REQUIRED` si no coincide, para no enviar tokens a otro servidor. Los registros anteriores no tienen `issuer` y requieren un login más. Por el mismo motivo solo se admite HTTP en localhost.
