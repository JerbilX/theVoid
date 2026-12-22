# Roadmap de `theVoid`

## Visión General

Permitir que los jugadores gestionen ambientes de rol dentro del servidor de Discord de forma simple y con **cero fricción**: crear salas bajo demanda, invitar a otros jugadores, controlar visibilidad según el rango en la guild, separar con claridad áreas `[IC]` y `[OOC]`, organizar sesiones independientes con logs ordenados y dar a cada nuevo jugador un espacio propio para su personaje y su diario.

El objetivo final es que el bot administre la estructura del servidor **a favor del roleo y su organización**, reduciendo la fricción tanto en el registro como en eventos sociales o `[IC]`.

---

## Principios de Producto

1. **Cero fricción para el jugador:** opciones simples, flujos cortos y mensajes claros para registro, eventos y creación de escenas.
2. **Separación intuitiva `[IC]` vs `[OOC]`:** canales temáticos `[IC]` para guiar la charla y resguardo total del contenido `[OOC]`.
3. **Control por rango y acceso nominal:** la visibilidad de áreas refleja el rango en la guild (roles de Discord) y las salas privadas permiten invitar jugadores por nombre.
4. **Sesiones limpias y trazables:** cada sesión tiene su propio espacio/log para no mezclar días o escenas distintas en un mismo canal.
5. **Seguridad *Least-Privilege*:** el bot nunca requiere `Administrator`; opera con permisos explícitos y protocolo anti-lockout.

---

## Hitos (Milestones)

### `v0.1.0` — Fundación: Control Plane CLI y Skill
- **Estado:** Completado (`2026-12-21`).
- **Alcance:**
  - Gobernanza inicial: ADRs `0001`–`0003`, checklist del Discord Developer Portal (`docs/DISCORD_BOT_SETUP.md`) y `CHANGELOG.md`.
  - Núcleo CLI `theVoid` (Python `>=3.11`, stdlib-only, Discord REST API v10) con `status`, `invite-url`, `doctor`, `bot-profile`, `channel` y `access`.
  - Bootstrap multi-server (`init`), extracción selectiva `[IC]` (`sync`) y sincronización del mirror (`mirror-sync`).
  - Skill global `skill/theVoid/SKILL.md` y registro en el ecosistema.
- **Resultado:** base operativa segura y verificada para administrar servidores desde la Sala de Control antes de exponer comandos a jugadores.

### `v0.2.0` — Interacción en Vivo y Salas de Rol Bajo Demanda
- **Estado:** Pendiente de diseño (`ADR-0004`).
- **Alcance:**
  - Definición arquitectónica del runtime de **Slash Commands** (HTTP Interactions Endpoint vs. proceso Gateway ligero, scope `applications.commands`).
  - Comandos de jugador para crear canales de rol automáticamente dentro de una categoría (`/create` o `/new`) e invitar jugadores por nombre (`/invite`).
  - Plantillas de canales `[IC]` temáticos para guiar la conversación y reforzar la separación intuitiva `[IC]` / `[OOC]`.
- **Resultado:** los jugadores crean y comparten sus propios ambientes de rol sin intervención manual de un administrador.

### `v0.3.0` — Rango de Guild, Visibilidad y Mensajería Guiada
- **Estado:** Pendiente de desglose.
- **Alcance:**
  - Gestión de visibilidad de áreas y canales vinculada directamente al rango en la guild reflejado en los roles de Discord.
  - Administración desde el bot de los mensajes visibles para cada jugador (bienvenida, guías de área, avisos contextuales).
  - Flujos simplificados de registro para eventos sociales y `[IC]` con opciones mínimas.
- **Resultado:** cada jugador ve únicamente lo que corresponde a su rango y recibe instrucciones claras sin ruido.

### `v0.4.0` — Espacio de Personaje y Diario Personal
- **Estado:** Pendiente de desglose.
- **Alcance:**
  - Asignación automática de un entorno propio para cada nuevo jugador donde mostrar y describir su personaje.
  - Diario de personaje integrado con control de visibilidad para compartirlo opcionalmente.
- **Resultado:** onboarding completo de rol centrado en la identidad y evolución de cada personaje.

### `v0.5.0` — Sesiones Separadas y Logs Históricos
- **Estado:** Pendiente de desglose.
- **Alcance:**
  - Creación y cierre cómodo de sesiones independientes (por fecha, día o escena) evitando mezclar sesiones distintas en un mismo canal (ej. Lunes vs. Miércoles).
  - Logs `[IC]` separados y archivados por sesión en el mirror para consulta histórica limpia.
- **Resultado:** archivo ordenado de campañas y escenas sin saturar los canales activos.

### `v0.6.0` — Gestión de Eventos y Anuncios a la Comunidad
- **Estado:** Pendiente de desglose (diferido para análisis una vez completado el runtime de `v0.2.0`).
- **Alcance:**
  - Soporte de **Discord Scheduled Events nativos**, permitiendo crear eventos tanto **manualmente desde Discord** como mediante **Slash Commands**.
  - Listener de eventos en el Gateway para detectar nuevos eventos creados (independientemente del origen) y **publicar automáticamente un anuncio en un canal dedicado de eventos** invitando a la comunidad a unirse.
  - Revisión de gobernanza *Least-Privilege* (`ADR-0001`): evaluar la incorporación de los permisos mínimos necesarios (`CREATE_EVENTS` / `MANAGE_EVENTS`) y la actualización de `doctor` / `invite-url`.
- **Resultado:** mayor visibilidad y participación comunitaria en los eventos del servidor sin duplicar publicaciones manuales.

---

## Nota de Impacto sobre `v0.1.0`

El diseño actual de `v0.1.0` (CLI REST v10, *Least-Privilege*, `[IC]`/`[OOC]`, `access grant/revoke`) sigue siendo **100% compatible** como capa base de administración. Al avanzar hacia `v0.2.0` se deberá evaluar:

1. **Scope OAuth2 (`applications.commands`):** agregarlo al diseñar `ADR-0004` (o anticiparlo en `docs/DISCORD_BOT_SETUP.md` / `invite-url` si se quiere evitar una re-autorización posterior).
2. **Runtime para Slash Commands:** el CLI actual no mantiene WebSockets ni servidor HTTP; `v0.2.0` incorporará la decisión entre Interactions Endpoint HTTP (serverless/webhook) o daemon ligero en infraestructura propia.
