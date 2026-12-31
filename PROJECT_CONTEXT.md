# TaskPilot - Contexto del Proyecto

Aplicación web personal de gestión de tareas con autenticación, prioridades, categorías, fechas límite, imágenes adjuntas, estadísticas y API REST. Cada tarea pertenece a un único usuario y los datos nunca cruzan entre cuentas.

- **Producción:** https://jzamora.pythonanywhere.com
- **Repositorio:** https://github.com/jgregoza/todo_django_mongodb (rama `main`)
- **Versión:** 1.3.0 (`APP_VERSION` en `config/settings.py`, expuesta por `config/context_processors.py`)
- **Desplegado:** el SHA que indique `~/taskpilot-data/last_deployed_sha` en el servidor · Python 3.10 · Django 5.2 LTS

## Stack

Django 5.2 (MVT), SQLite vía ORM, Pillow (validación de imágenes), python-dotenv, plantillas Django con Tailwind/Lucide por CDN. La interfaz usa Tailwind con `darkMode: 'class'` y assets propios (`todos/static/todos/app.css` y `app.js`). Hosting: PythonAnywhere (WSGI). Desarrollo: `coverage` y `ruff` (`requirements-dev.txt`).

## Mapa del repositorio

- `config/`: `settings.py`, `urls.py`, `wsgi.py`, `asgi.py`, `context_processors.py`.
- `todos/`: `models.py`, `selectors.py` (lecturas, orden `-created_at,-id` para paginación estable), `services.py` (mutaciones y cuenta), `ratelimit.py` (límite de intentos de login), `views.py`, `forms.py`, `validators.py`, `urls.py`, `admin.py`, `tests.py`, `migrations/`, `static/todos/` (CSS, JS, favicon SVG/ICO y apple-touch-icon).
- `templates/`: interfaz web (`index.html`, `login.html`, `account.html`), páginas legales (`legal/`), páginas de error 400/403/404/500 y `partials/` (tema, mensajes, `site_meta.html` con favicon y metadatos).
- `scripts/download_backup.py`: descarga semanal de respaldos externos (BD e imágenes) desde la Files API de PythonAnywhere.
- `deploy_task.py`, `pythonanywhere_wsgi.py`, `seed_data.py` (solo desarrollo), `README.md`, `LICENSE` (MIT), `.env.example`.

## Datos y seguridad

- `TodoTask`: `user` (FK obligatoria, CASCADE), `title`, `description`, `priority` (`baja|media|alta`), `category` (texto), `completed`, `due_date`, `image`, timestamps.
- `Category`: registro privado por usuario, con `UniqueConstraint(user, normalized_name)` y nombre normalizado no vacío. Nombres normalizados con `casefold()` y espacios colapsados, máximo 50 caracteres; vacío se convierte en `General`. Siempre se resuelve contra el usuario autenticado (`services.resolve_category`).
- **Cuentas (desde 1.3.0):**
  - Registro solo por invitación: `/register/` ya no existe; las cuentas se crean desde `/admin/`.
  - `/cuenta/` (login obligatorio): datos del usuario, cambio de contraseña con validadores de Django y `update_session_auth_hash` (invalida las demás sesiones), correo editable (validado y único, opcional), exportación JSON de todas las tareas propias y eliminación de cuenta.
  - Eliminar cuenta exige contraseña actual y escribir el nombre de usuario. En una transacción borra usuario, tareas, categorías; al confirmar elimina imágenes huérfanas del almacenamiento y todas las sesiones del usuario (BD y caché `cached_db`), cierra la sesión y redirige al login.
  - La exportación incluye solo tareas propias (título, descripción, prioridad, categoría, estado, fecha límite, imagen y timestamps), con `Content-Disposition: attachment` y `Cache-Control: no-store`.
  - No existe calendario ni feed iCalendar: se retiró por completo en 1.3.0 (modelo `CalendarFeedToken`, vistas, rutas, admin, modal y tests). La migración `0006_delete_calendarfeedtoken` elimina la tabla `todos_calendarfeedtoken` (solo contenía tokens regenerables).
- **Límite de intentos de login:** `todos/ratelimit.py` sobre `LocMemCache`. 10 fallos/5 min por IP y 5 fallos/15 min por usuario; un login correcto limpia los contadores; solo se cuentan fallos. Responde 429 con `Retry-After`. La caché es por proceso: con el worker único del plan gratuito es fiable; con varios workers cada proceso llevaría su cuenta.
- Aislamiento estricto: los recursos ajenos responden 404. La API responde 401 JSON, sin redirecciones HTML.
- CSRF obligatorio en formularios y en las mutaciones de la API; logout solo por POST.
- Imágenes privadas mediante `todo_image` (propietario o staff). Validación con Pillow, límite de 5 MB y formatos JPEG/PNG/WEBP/GIF.
- Producción: `DEBUG=False`, `SECRET_KEY` obligatoria, `ALLOWED_HOSTS` sin comodines, HTTPS, HSTS y cookies seguras.
- Sesiones: caducan por inactividad (`SESSION_COOKIE_AGE`, 8 h por defecto, configurable en `.env`) y al cerrar el navegador (`SESSION_EXPIRE_AT_BROWSER_CLOSE`). `SESSION_SAVE_EVERY_REQUEST` renueva la caducidad en cada petición, así una sesión activa no se corta. Backend `cached_db`: caché en memoria con la BD como respaldo. Tests: `SessionExpiryTests` y `Product130Tests` en `todos/tests.py`.
- Caché: `LocMemCache` declarada en `CACHES` con `TIMEOUT` configurable (`CACHE_TIMEOUT`, 300 s por defecto). `clearsessions` purga las sesiones caducadas de la BD **todos los días**, haya o no despliegue (ver sección de despliegue).
- API: `/api/v1/todos/`, `/api/v1/todos/<id>/`, `/api/v1/todos/<id>/toggle/`, `/api/v1/todos/stats/` (compatibilidad en `/api/todos/`).
- **Legal (desde 1.3.0):** `/privacidad/` y `/terminos/` públicas, enlazadas desde login, cuenta, pie del índice y entre sí. `CONTACT_EMAIL` (variable de entorno opcional) se muestra como contacto si está definida; si no, se indica el correo del administrador. Cubren responsable, datos tratados, cookies técnicas (`sessionid`, `csrftoken`, sin banner), conservación, derechos, seguridad, uso aceptable y baja.
- **Salud (desde 1.3.0):** `/healthz/` (GET/HEAD) ejecuta `SELECT 1`; devuelve `200 {"status": "ok"}` o `503 {"status": "error"}` sin datos sensibles y con `Cache-Control: no-store`.

## Interfaz y experiencia de usuario

- **Versión:** `APP_VERSION` (`config/settings.py`) es la fuente única; el context processor `app_meta` la expone junto a `CONTACT_EMAIL`. Se muestra en la cabecera/pie del índice, en login, en `/cuenta/`, en las páginas legales y en el pie del login. No se muestra en las páginas de error.
- **Tema:** modo claro/oscuro con `darkMode: 'class'`. La preferencia se guarda en `localStorage['taskpilot-theme']` (`dark`/`light`); sin preferencia se respeta `prefers-color-scheme`. `templates/partials/theme_init.html` aplica la clase antes de pintar (sin destello) y el toggle sol/luna está en la cabecera o fijo arriba a la derecha. Cubre índice, listado AJAX, modales, lightbox, login, cuenta, páginas legales y errores 400/403/404/500.
- **Marca y metadatos:** `templates/partials/site_meta.html` incluye favicon SVG e ICO, apple-touch-icon y `theme-color` claro/oscuro en todas las plantillas (incluidas las de error). `/favicon.ico` redirige de forma permanente a `/static/todos/favicon.ico`. Índice y login tienen `description`; el índice añade Open Graph básico (`og:title`, `og:description`, `og:type`).
- **Notificaciones:** partial `templates/partials/app_messages.html`. Éxito/info se cierran a los 5 s, aviso a los 7 s y error a los 10 s; todas tienen botón "Cerrar notificación", pausan el temporizador con hover o foco y usan `role="status"`/`role="alert"` con `aria-live`. La variante se decide con `message.level_tag`, no con `message.tags`.
- **Movimiento:** duraciones de 160-240 ms con easing suave; se animan opacidad/transform y colores, nunca altura o anchura de listas. Modales 220 ms de entrada y 160 ms de salida; lista 220 ms. `prefers-reduced-motion` desactiva animaciones y transiciones.
- **Accesibilidad:** foco visible en enlaces y botones, `aria-label`/`aria-pressed` en el toggle, etiqueta en el cierre de toasts y contraste adaptado en ambos temas.
- **Caché de assets:** `app.css` y `app.js` se enlazan con `?v={{ APP_VERSION }}` para invalidar la caché tras cada despliegue.

## Comandos

Desarrollo:

```bash
python manage.py migrate
python manage.py runserver
```

Verificación obligatoria antes de commit:

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
ruff check .
git diff --check
```

## QA de interfaz

- Matriz manual claro/oscuro: índice con y sin tareas, filtros, paginación, modales de alta/edición, lightbox, login, `/cuenta/`, páginas legales, 400/403/404/500, toasts, 360 px y 1280 px.
- Tema: recarga en oscuro sin destello; con `localStorage` limpio se respeta el sistema; el cambio del tema del sistema se refleja si no hay preferencia guardada.
- Mensajes: éxito/info 5 s, aviso 7 s, error 10 s; pausa con hover/foco, cierre con X y teclado; varios toasts se apilan sin solaparse.
- Movimiento reducido: modales y toasts sin animación; consola del navegador sin errores.
- Cuenta: cambiar contraseña (se mantiene la sesión actual y se cierran las demás), guardar/limpiar correo, exportar JSON, eliminar cuenta con confirmación; tras eliminar, el login muestra el mensaje de despedida.
- Regresión: filtros AJAX, paginación, CRUD, API, auth, `/healthz/`, legales, favicon, 404 en `/register/` y `/calendar/…`, y `makemigrations --check` en "No changes detected".

## CI

`.github/workflows/ci.yml` ejecuta en cada push o PR a `main`: `check`, `makemigrations --check`, `test` y `ruff`. No usa secretos: `DEBUG=True` (para evitar redirecciones HTTPS en tests), `SECRET_KEY` dummy y `DATA_DIR` temporal.

## Despliegue automático (plan gratuito, sin SSH)

El plan gratuito de PythonAnywhere no incluye SSH, por lo que el despliegue
se orquesta con un **marcador** y una **tarea programada diaria** (09:00 UTC):

1. `CI` (existente) termina en verde sobre `main`.
2. `.github/workflows/deploy.yml` escribe el SHA aprobado en
   `~/taskpilot-data/last_ci_ok_sha` mediante la Files API (POST multipart).
3. La tarea programada
   `/home/jzamora/.virtualenvs/taskpilot-env/bin/python /home/jzamora/taskpilot/deploy_task.py`
   ejecuta el despliegue:
   - lee el marcador y verifica que el SHA siga en la historia de `main`;
   - si `HEAD` ya está en ese SHA, ejecuta `clearsessions` y termina sin
     desplegar (salvo `--force`);
   - `git fetch` + `git merge --ff-only <sha>` (nunca retrocede ni diverge);
   - `pip install -r requirements.txt` solo si cambió `requirements.txt`;
   - respaldo SQLite con rotación (3 copias) + `PRAGMA integrity_check` y
     respaldo de `media/` en `media_<UTC>.tar.gz` verificado, con rotación
     (3 copias), ambos en `~/backups/`;
   - `migrate --noinput`, `collectstatic --noinput` y `clearsessions`;
   - recarga la web app por la API con `$API_TOKEN`;
   - escribe `last_deployed_sha` y un log.

Notas operativas:

- `clearsessions` corre tanto en un despliegue real como en las pasadas diarias
  sin cambios (pero nunca en `--check`/`--dry-run`): las sesiones caducadas se
  purgan a diario.
- Un cambio en `deploy_task.py` empieza a aplicarse en la **pasada siguiente** a
  su despliegue: el proceso que hace el `merge` ya tenía cargada la versión
  anterior del script. Por eso el respaldo de `media/` añadido en 1.3.0 se
  ejecutará por primera vez en la pasada posterior al despliegue de 1.3.0.
- La migración `0006_delete_calendarfeedtoken` de 1.3.0 se aplica en el
  despliegue normal tras el respaldo previo; solo borra tokens de calendario
  regenerables. Un rollback de código recrea la tabla vacía.
- Si la tarea falla con `can't open file .../deploy_task.py`, el clon se quedó
  sin el script: bootstrap con `cd /home/jzamora/taskpilot && git pull --ff-only`
  en la consola y se ejecuta una vez.
- Incidente 24-nov: la tarea devolvía `return code 127` porque
  `taskpilot-env/bin/python3.10` apuntaba a
  `/home/jzamora/.virtualenvs/todo-env/bin/python3.10` (inexistente) y
  `pyvenv.cfg` conservaba `home` de ese venv. Se reparó sin recrear el entorno:
  `ln -sfn /usr/bin/python3.10 ~/.virtualenvs/taskpilot-env/bin/python3.10` y
  `home = /usr/bin` en `pyvenv.cfg`. Verificación: `python -V` → 3.10.5,
  imports de Django/Pillow y ejecución manual de `deploy_task.py`. No usar
  `/usr/bin/python3` (3.9).

Credenciales: secret `PA_API_TOKEN` y variable `PA_USERNAME` en GitHub. En el
servidor no se almacena ningún secreto (`$API_TOKEN` está pre-poblado en
consolas y tareas).

Límites del plan gratuito relevantes: una tarea diaria (hasta 24 h de retraso),
100 CPU-s/día, 512 MiB de disco (la rotación de backups es obligatoria) y la
web app caduca mensualmente y debe renovarse.

Despliegue manual inmediato:
`/home/jzamora/.virtualenvs/taskpilot-env/bin/python ~/taskpilot/deploy_task.py`
en la consola Bash (o con `--force` para re-ejecutar). Rollback: `git revert` en
`main` (pasa por CI y por el flujo normal); evita `git checkout`, que deja el
clon en *detached HEAD* y bloquea el `merge --ff-only` de la tarea.

Opciones del script: `--check`, `--dry-run`, `--sha <sha>`, `--force`. Las dos
primeras solo informan: no escriben marcadores ni limpian sesiones.

## Despliegue en PythonAnywhere

| Componente | Ruta |
|---|---|
| Código | `/home/jzamora/taskpilot` |
| Datos, BD y media | `/home/jzamora/taskpilot-data/` |
| Estáticos | `/home/jzamora/taskpilot/staticfiles` |
| Virtualenv | `/home/jzamora/.virtualenvs/taskpilot-env` |
| WSGI | `/var/www/jzamora_pythonanywhere_com_wsgi.py` |
| Logs | `/var/log/jzamora.pythonanywhere.com.*.log` |
| Backups | `/home/jzamora/backups/` |

Runbook:

1. Crear y verificar el respaldo de la BD y de `media/` (ver sección Respaldos).
2. `cd /home/jzamora/taskpilot && git pull --ff-only`
3. `source /home/jzamora/.virtualenvs/taskpilot-env/bin/activate`
4. `pip install -r requirements.txt` solo si cambiaron las dependencias.
5. `python manage.py migrate`
6. `python manage.py collectstatic --noinput`
7. Web → **Reload** (o `touch /var/www/jzamora_pythonanywhere_com_wsgi.py`).
8. Smoke: `/healthz/`, `/login/`, `/`, `/cuenta/`, `/privacidad/`, `/terminos/`, `/favicon.ico`, 404, filtros y consola sin errores.

- El clon de producción es **shallow** y quedó en `main` con tracking a `origin/main`. Si `pull` se queja de la profundidad: `git fetch --unshallow`.
- `check --deploy` solo debe mostrar `security.W005` y `security.W021` (intencionales por el subdominio compartido de PythonAnywhere). Para reproducirlo en local: `DEBUG=False` y `ALLOWED_HOSTS=jzamora.pythonanywhere.com`.
- Rollback: `git revert` en `main` y dejar que el flujo normal despliegue. No restaurar la BD como parte de un rollback de código.

## Monitorización

Configurar un monitor externo gratuito (UptimeRobot, Better Stack u otro)
contra `https://jzamora.pythonanywhere.com/healthz/` cada 5 minutos, con alerta
por correo. El endpoint comprueba la base de datos con `SELECT 1`, no exige
sesión, no devuelve datos sensibles y responde `503` si la BD falla. Revisar
también el log de la tarea diaria en `~/taskpilot-data/deploy.log` si el monitor
detecta caídas recurrentes.

## Respaldos

El despliegue diario crea en `/home/jzamora/backups/` (rotación de 3 copias de
cada tipo) un `db_<UTC>.sqlite3` con `PRAGMA integrity_check` y, si hay
imágenes, un `media_<UTC>.tar.gz` cuya lectura se verifica. Los respaldos se
hacen antes de migrar; un fallo en el respaldo o en la verificación de media
aborta el despliegue.

Comprobación manual en el servidor:

```bash
BK=/home/jzamora/backups/db_$(date -u +%Y%m%dT%H%M%SZ).sqlite3
sqlite3 /home/jzamora/taskpilot-data/db.sqlite3 ".backup '$BK'"
sqlite3 "$BK" "PRAGMA integrity_check;"
sqlite3 "$BK" "SELECT (SELECT COUNT(*) FROM auth_user), (SELECT COUNT(*) FROM todos_todotask);"
ls -lh /home/jzamora/backups/
tar -tzf /home/jzamora/backups/media_<UTC>.tar.gz | head
```

Respaldo externo semanal (copia fuera de PythonAnywhere): en el equipo local,
con `PA_API_TOKEN` y `PA_USERNAME` en el entorno, ejecutar
`python scripts/download_backup.py --dest "<carpeta de OneDrive/Drive o disco>"`.
El script lista `~/backups/`, descarga el último `db_*.sqlite3` y el último
`media_*.tar.gz`, valida la integridad SQLite y el contenido del tar.gz, y rota
las copias locales (8 por defecto). `--dry-run` muestra qué descargaría sin
bajar nada. Programarlo semanalmente (Programador de tareas de Windows, cron,
etc.) y no commitear los archivos (la carpeta `backups/` está en `.gitignore`).

Simulacro de restauración recomendado (trimestral, sobre una carpeta temporal):

1. Descargar el último respaldo con `scripts/download_backup.py`.
2. Verificar `PRAGMA integrity_check` en la copia local y comparar número de
   usuarios/tareas con el servidor.
3. Extraer `media_*.tar.gz` en una carpeta temporal y comprobar que las
   imágenes referenciadas por la BD existen.
4. Documentar fecha, resultado y quién lo hizo.

Restaurar en producción: verificar integridad, respaldar el estado actual,
detener escrituras (mantenimiento o copia previa), reemplazar `db.sqlite3` y
`media/` por los de la misma fecha, recargar y comprobar `/healthz/`, login,
tareas e imágenes.

## Cómo pedir cambios

Sesión nueva por solicitud, con este brief:

```text
Objetivo: <1-2 frases>
Criterios de aceptación: <bullets>
Zonas probables: <archivos>
Restricciones: sin dependencias / sin docs / sin tocar modelos...
Verificación: check, makemigrations --check, test, ruff, git diff --check
```

Reglas con varias herramientas (Antigravity u otros agentes): un solo dueño del repositorio a la vez, commit antes de cambiar de herramienta, nada de agentes en paralelo sobre la misma rama y despliegue disparado por push a `main` (CI + tarea diaria). La consola de PythonAnywhere se usa solo para el bootstrap inicial o si el flujo automático se bloquea.

## Historial de versiones

- `1.0.0`: CRUD de tareas, autenticación, prioridades, categorías, fechas límite e imágenes privadas.
- `1.1.0`: feed iCalendar (RFC 5545) y rotación de token (commit `67d5b95`); retirado por completo en 1.3.0.
- `1.2.0`: modo oscuro, notificaciones con auto-cierre, versión visible y transiciones suaves.
- `1.3.0`: retirada completa de Calendario (modelo, selectores, servicios, vistas, rutas, admin, modal y tests; migración `0006_delete_calendarfeedtoken`), página `/cuenta/` (contraseña, correo, exportación JSON, eliminación con limpieza de imágenes y sesiones), límite de intentos de login, registro solo por invitación (sin `/register/`), páginas legales `/privacidad/` y `/terminos/` con `CONTACT_EMAIL`, favicon/metadatos/Open Graph, `/healthz/`, respaldo diario de `media/` en `deploy_task.py`, script de respaldo externo `scripts/download_backup.py`, `README.md` y `LICENSE` MIT.

## Convenciones

- Sin dependencias ni frameworks nuevos.
- Sin `@csrf_exempt` ni relajar autenticación o CSRF.
- Migraciones reversibles y nunca destructivas.
- Tests junto al cambio; ruff con línea de 100 (`E501` ignorado).
- `seed_data.py` es solo para desarrollo.
