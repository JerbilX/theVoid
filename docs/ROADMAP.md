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
- **Estado:** Completado (`2026-12-27`, promovido a `main` junto con `v0.3.0` en el tag `v0.3.0`).
- **Alcance:**
  - Definición arquitectónica del runtime de **Slash Commands** (`ADR-0004`, daemon Gateway ligero, `enabled_commands` fail-closed, scope `applications.commands`).
  - Comandos de jugador para crear canales de rol automáticamente dentro de una categoría (`/create`) e invitar jugadores por nombre (`/invite`).
  - Plantillas de canales `[IC]` temáticos para guiar la conversación y reforzar la separación intuitiva `[IC]` / `[OOC]`.
  - Dockerfile portable y documentación de despliegue del daemon (`docs/DAEMON_SETUP.md`).
- **Resultado:** los jugadores crean y comparten sus propios ambientes de rol sin intervención manual de un administrador.

### `v0.3.0` — Reestructuración Base, Rangos de Guild y Mensajería Guiada
- **Estado:** Completado (`2026-12-27`, promovido a `main` en el tag `v0.3.0`).
- **Alcance:**
  - Corrección de `theVoid doctor` para resolver el miembro del bot mediante `bot_user_id`.
  - Contrato arquitectónico `ADR-0005`: separación de administración (`Admin` único del dueño + bot sin `Administrator`) vs. rangos IC, visibilidad explícita por rango, mensajería guiada y resguardo de configuraciones no secretas en un repo privado externo (`theVoid-config`, cero secretos en git).
  - Gestión de roles de rango y matriz de visibilidad en categorías y canales (con `-VIEW` explícito a `@everyone` y auto-inyección del overwrite del bot).
  - Operaciones de reestructuración de canales sin pérdida de historial (renombrar, mover, solo lectura, copiar contenido y eliminar canales no usados).
  - Mensajes guiados actualizables (`en`/`es`) y limpieza explícita/segura por ID de mensajes.
  - *(Nota: el viejo ítem de "registro simple para eventos sociales e `[IC]`" queda **consolidado/movido a `v0.6.0`** para evitar duplicar flujos con Scheduled Events y RSVP directo.)*
- **Resultado:** cada servidor puede ordenarse de forma segura y trazable, cada jugador ve solo lo que corresponde a su rango y recibe instrucciones claras sin ruido.

### `v0.4.0` — Espacio de Personaje y Diario Personal
- **Estado:** Pendiente de desglose *(revisar tras `v0.3.0` su convivencia con `#character-profiles` en `OOC`)*.
- **Alcance:**
  - Asignación automática de un entorno propio para cada nuevo jugador donde mostrar y describir su personaje.
  - Diario de personaje integrado con control de visibilidad para compartirlo opcionalmente.
- **Resultado:** onboarding completo de rol centrado en la identidad y evolución de cada personaje.

### `v0.5.0` — Sesiones Separadas y Logs Históricos
- **Estado:** Pendiente de desglose *(se apoya en la taxonomía `[IC]`/`[OOC]` definida en `v0.3.0`)*.
- **Alcance:**
  - Creación y cierre cómodo de sesiones independientes (por fecha, día o escena) evitando mezclar sesiones distintas en un mismo canal (ej. Lunes vs. Miércoles).
  - Logs `[IC]` separados y archivados por sesión en el mirror para consulta histórica limpia.
- **Resultado:** archivo ordenado de campañas y escenas sin saturar los canales activos.

### `v0.6.0` — Gestión de Eventos, Anuncios Automáticos y RSVP Directo
- **Estado:** Pendiente de desglose *(consolida el antiguo ítem de registro simple de `v0.3.0`)*.
- **Alcance:**
  - Soporte de **Discord Scheduled Events nativos**, permitiendo crear eventos tanto **manualmente desde Discord** como mediante **Slash Commands**.
  - Listener de eventos en el Gateway para detectar nuevos eventos creados (independientemente del origen) y **publicar automáticamente un anuncio en el canal dedicado `#events`** (solo lectura) con **RSVP directo** para marcar asistencia sin abrir la pestaña de Eventos de Discord.
  - Revisión de gobernanza *Least-Privilege* (`ADR-0001`): evaluar la incorporación de los permisos mínimos necesarios (`CREATE_EVENTS` / `MANAGE_EVENTS`) y la actualización de `doctor` / `invite-url`.
- **Resultado:** un único flujo de eventos con mayor visibilidad y participación comunitaria sin duplicar publicaciones manuales.

---

## Nota de Impacto sobre `v0.1.0`

El diseño actual de `v0.1.0` (CLI REST v10, *Least-Privilege*, `[IC]`/`[OOC]`, `access grant/revoke`) sigue siendo **100% compatible** como capa base de administración. Al avanzar hacia `v0.2.0` se deberá evaluar:

1. **Scope OAuth2 (`applications.commands`):** agregarlo al diseñar `ADR-0004` (o anticiparlo en `docs/DISCORD_BOT_SETUP.md` / `invite-url` si se quiere evitar una re-autorización posterior).
2. **Runtime para Slash Commands:** el CLI actual no mantiene WebSockets ni servidor HTTP; `v0.2.0` incorporará la decisión entre Interactions Endpoint HTTP (serverless/webhook) o daemon ligero en infraestructura propia.
