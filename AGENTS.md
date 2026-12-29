# AGENTS.md — 30_river-flood-alerts

## Sobre el proyecto

Avisos por Telegram para zona inundable (receta R-59): cada dato nuevo de las escalas del río de Prefectura Naval (con RíoAlert de respaldo, porque Prefectura bloquea las IP de afuera del país), las alertas del SMN que cubren el punto configurado (feed CAP, punto en polígono) y la lluvia fuerte de Open-Meteo. Es un solo script en Python con la librería estándar (`river_alerts.py`), sin servidor ni claves de APIs.

- **Cómo corre:** GitHub Actions (`.github/workflows/check.yml`), repo público, así que los minutos no tienen tope. El cron de GitHub saltea la mayoría de las corridas cortas, por eso cada corrida chequea cada 30 minutos durante unas 5,5 horas y lanza la siguiente; un cron cada 3 horas solo reinicia la cadena si se corta. Cancelar la corrida activa frena la cadena. El estado (lecturas y avisos ya mandados) vive en el caché de Actions, sin commits.
- **Configuración:** secretos del repo `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `ALERT_LAT`, `ALERT_LON`; variables `RIVER_PORTS`, `LEVEL_ALERT`, `RISE_ALERT_CM`, `RAIN_ALERT_MM`. El token es el del bot de Jarvis: solo `sendMessage`, nunca long polling ni webhook.
- **Cómo se prueba:** `python3 -m unittest discover -s tests`. Prueba en vivo sin mandar nada: `python3 river_alerts.py --dry-run --state /tmp/estado.json` (sin `ALERT_LAT` no revisa el SMN ni la lluvia).
- **Privacidad:** el repo es público. Las coordenadas y el chat de Telegram van solo en los secretos, nunca en el código, el README, este archivo ni `TASKS.md`. Código, README y commits en inglés.

## Entorno compartido

Antes de proponer herramientas, dependencias o servicios, leé `../_plantilla/ENTORNO.md` (reglas, servicios y sus límites) y `../_plantilla/EQUIPO.md` (hardware y versiones instaladas). Antes de construir algo, buscá en `../_plantilla/RECETAS.md` si ya está resuelto en otro proyecto, y si resolvés algo reutilizable, sumalo ahí. Si no están en esa ruta, avisale a Javier.

Reglas que valen siempre: Python primero; el equipo tiene 4 GB de RAM; solo servicios gratuitos ya listados en `ENTORNO.md`; ningún valor de clave en archivos versionados; automatizar lo repetitivo (sugerirlo primero en Python, regla 6 de `ENTORNO.md`).

## Protocolo de gestión de tareas

Estas reglas valen para cualquier asistente de IA que trabaje en este proyecto.

1. **Al empezar:** leé `TASKS.md` antes de proponer o modificar algo.
2. **Al terminar cualquier cambio** (función nueva, bug resuelto, bloqueo descubierto): actualizá `TASKS.md` y sumalo al mismo commit que el código. El repositorio tiene un hook que rechaza commits que no incluyen `TASKS.md`.
3. **Formato:** `TASKS.md` es una tabla Markdown que lee un script externo. No cambies las columnas ni su orden. No uses el carácter `|` ni saltos de línea dentro de una celda.
4. **ID:** correlativo (`T-001`, `T-002`...). Nunca se reutiliza ni se renumera.
5. **Responsable:**
   - `IA`: tarea técnica que un asistente puede resolver sin intervención humana.
   - `Javier`: decisiones de arquitectura, credenciales, accesos, compras, pagos o cualquier cosa que requiera acción humana. En Detalle escribí los pasos concretos que tiene que hacer.
6. **Estado:** `pendiente`, `en curso` o `bloqueado`. Si está bloqueado, decí en Detalle qué lo bloquea (con el ID si es otra tarea).
7. **Prioridad:** `alta`, `media` o `baja`.
8. **Fecha:** solo Javier pone fechas. Si no te dio una, dejá `-`. No inventes plazos.
9. **Al completar una tarea:** mové la fila a la tabla "Hechas" con la fecha real de cierre. Dejá solo las últimas 20.
10. **No inventes tareas.** Solo registrá lo que surge del código, de un TODO, de un error real o de un pedido de Javier. Si algo es dudoso, cargalo con responsable `Javier` y detalle "confirmar si corresponde".
11. **Al cerrar la sesión:** resumí en tres líneas qué se hizo, qué queda pendiente y qué depende de Javier.
