# TaskPilot

Aplicación web personal para organizar tareas: prioridades, categorías, fechas límite,
imágenes adjuntas, búsqueda, filtros, estadísticas y API REST. Cada cuenta ve únicamente
sus propios datos.

- **Producción:** <https://jzamora.pythonanywhere.com>
- **Versión:** 1.3.0
- **Documentación técnica y operativa:** [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md)
- **Licencia:** [MIT](LICENSE)

## Funcionalidades

- **Tareas:** crear, editar, completar, eliminar, buscar, filtrar por estado/prioridad/categoría
  y paginar. Cada tarea admite título, descripción, prioridad (`baja`, `media`, `alta`),
  categoría, fecha límite e imagen privada validada con Pillow (máx. 5 MB).
- **Cuenta:** acceso por invitación (las cuentas se crean desde el admin de Django), cambio de
  contraseña, correo electrónico editable, exportación de todas las tareas en JSON y eliminación
  completa de la cuenta (tareas, imágenes y sesiones).
- **Seguridad:** sesiones con caducidad por inactividad, CSRF en todos los formularios, imágenes
  servidas solo a su propietario, límite de intentos fallidos de login (10/5 min por IP y
  5/15 min por usuario) y contraseñas con hash.
- **Interfaz:** modo claro/oscuro persistente, notificaciones con auto-cierre, diseño adaptable,
  icono de aplicación y metadatos para compartir.
- **Legal:** páginas de Privacidad y Términos adaptadas a una aplicación personal pequeña.
- **Operación:** endpoint `/healthz/` para monitorización externa, respaldos diarios de la base
  de datos y de las imágenes en el servidor, y script para descargar copias externas.
- **API REST:** `/api/v1/todos/`, `/api/v1/todos/<id>/`, `/api/v1/todos/<id>/toggle/` y
  `/api/v1/todos/stats/` (con compatibilidad en `/api/todos/`). Requiere sesión.

> La integración con calendarios (iCalendar) se retiró en la versión 1.3.0.

## Stack

- Python 3.10+ y Django 5.2 LTS
- SQLite (base de datos en `DATA_DIR`)
- Pillow para validación de imágenes
- python-dotenv para variables de entorno
- Tailwind CSS y Lucide por CDN, con assets propios en `todos/static/todos/`
- Tests con el runner de Django y lint con Ruff (`requirements-dev.txt`)

## Arranque local

```bash
python -m venv .venv
.venv\Scripts\activate          # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env          # Linux/macOS: cp .env.example .env
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Abre <http://127.0.0.1:8000/>. Para crear una cuenta de prueba entra en `/admin/` y crea el
usuario; el registro público está desactivado.

## Variables de entorno

Todas son opcionales en desarrollo salvo `SECRET_KEY` cuando `DEBUG=False`.

| Variable | Uso | Valor por defecto |
|---|---|---|
| `SECRET_KEY` | Clave secreta de Django | Obligatoria en producción |
| `DEBUG` | Modo depuración | `True` en desarrollo |
| `ALLOWED_HOSTS` | Hosts permitidos, separados por coma | `localhost,127.0.0.1` |
| `CSRF_TRUSTED_ORIGINS` | Orígenes de confianza para CSRF | — |
| `DATA_DIR` | Carpeta para `db.sqlite3` y `media/` | Raíz del proyecto |
| `STATIC_ROOT` | Salida de `collectstatic` | `staticfiles/` |
| `CONTACT_EMAIL` | Correo de contacto en Privacidad y Términos | Vacío |
| `SESSION_COOKIE_AGE` | Caducidad de sesión inactiva (segundos) | `28800` (8 h) |
| `CACHE_TIMEOUT` | Timeout de la caché en memoria (segundos) | `300` |

Consulta [.env.example](.env.example) para ver los valores de ejemplo.

## Tests y verificación

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
ruff check .
git diff --check
```

## Despliegue y operación

El flujo de producción es: push a `main` → CI (`check`, migraciones, tests y Ruff) → Deploy
(publica el SHA aprobado) → tarea programada diaria de PythonAnywhere a las 09:00 UTC, que
ejecuta `deploy_task.py`. El script respalda la base de datos y las imágenes antes de migrar,
instala dependencias solo si cambian, ejecuta `migrate`, `collectstatic`, `clearsessions` y
recarga la web app.

- **Monitorización:** configura un monitor externo (UptimeRobot, Better Stack, etc.) sobre
  `https://jzamora.pythonanywhere.com/healthz/`, que responde `200 {"status":"ok"}` si la base
  de datos responde y `503` si no.
- **Respaldo externo:** ejecuta semanalmente `python scripts/download_backup.py` en tu equipo
  con `PA_API_TOKEN` y `PA_USERNAME` en el entorno. Descarga el último respaldo de la base de
  datos y de las imágenes, verifica su integridad y rota copias locales.
- **Detalles completos** (rutas del servidor, runbook, restauración, límites del plan gratuito
  e historial de versiones): [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md).
