"""
Capa de servicios (mutaciones de dominio y transacciones) para TaskPilot.
"""

import logging
from datetime import datetime

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import (
    Category,
    TodoTask,
    clean_category_name,
    normalize_category_name,
)
from .selectors import (
    _user_todos,
    get_categories,
    get_stats,
    get_todo,
    list_todos,
    list_todos_queryset,
    paginate_queryset,
)
from .validators import parse_bool, validate_task_image

logger = logging.getLogger("todos")

__all__ = [
    "_user_todos",
    "list_todos_queryset",
    "list_todos",
    "paginate_queryset",
    "get_todo",
    "get_categories",
    "get_stats",
    "resolve_category",
    "create_todo",
    "update_todo",
    "toggle_todo",
    "delete_todo",
    "update_user_email",
    "export_user_data",
    "delete_user_account",
]


def resolve_category(user, name):
    """
    Devuelve el nombre canónico de una categoría del usuario.

    La búsqueda y creación siempre se limitan al usuario autenticado, por lo que
    nunca se reutiliza una categoría ajena. La restricción única de base de datos
    evita duplicados ante solicitudes simultáneas.
    """
    cleaned = clean_category_name(name)
    normalized = normalize_category_name(cleaned)

    try:
        # El savepoint mantiene usable la transacción externa si otra solicitud
        # crea la misma categoría al mismo tiempo.
        with transaction.atomic():
            return Category.objects.create(user=user, name=cleaned).name
    except IntegrityError:
        return Category.objects.get(
            user=user, normalized_name=normalized
        ).name


def _delete_file_safely(storage, name):
    """Elimina un archivo sin convertir un fallo de limpieza en un fallo de negocio."""
    if not name:
        return

    try:
        storage.delete(name)
    except Exception:
        logger.exception("No se pudo limpiar el archivo de imagen: %s", name)


def create_todo(
    title,
    description="",
    priority="media",
    category="General",
    due_date=None,
    image=None,
    user=None,
):
    """Crea una tarea y limpia una imagen nueva si la transacción falla."""
    if not user or not user.is_authenticated:
        raise ValueError("Se requiere un usuario autenticado para crear tareas.")

    title_clean = (title or "").strip()
    if not title_clean:
        raise ValueError("El título de la tarea es obligatorio.")
    if len(title_clean) > 200:
        raise ValueError("El título no puede superar 200 caracteres.")

    parsed_due = None
    if due_date:
        if isinstance(due_date, str):
            try:
                parsed_due = datetime.strptime(due_date.strip(), "%Y-%m-%d").date()
            except ValueError:
                parsed_due = None
        elif hasattr(due_date, "strftime"):
            parsed_due = due_date

    category_clean = clean_category_name(category)

    if image:
        validate_task_image(image)

    todo = None

    try:
        with transaction.atomic(durable=True):
            todo = TodoTask(
                user=user,
                title=title_clean,
                description=description.strip() if description else "",
                priority=priority if priority in ("baja", "media", "alta") else "media",
                category=resolve_category(user, category_clean),
                due_date=parsed_due,
                image=image if image else None,
            )
            todo.save()
            result = todo.to_dict()
    except Exception:
        if (
            todo
            and todo.image
            and todo.image.name
            and getattr(todo.image, "_committed", False)
        ):
            _delete_file_safely(todo.image.storage, todo.image.name)
        raise

    logger.info("Tarea creada: ID %s por usuario %s", todo.id, user.username)
    return result


def update_todo(
    todo_id,
    title=None,
    description=None,
    priority=None,
    category=None,
    completed=None,
    due_date=None,
    image=None,
    clear_image=False,
    user=None,
):
    """Actualiza una tarea; elimina imágenes anteriores solo después del commit."""
    todo = None
    new_image_name = None
    new_image_storage = None

    try:
        category_clean = (
            clean_category_name(category)
            if category is not None and category.strip()
            else None
        )

        with transaction.atomic(durable=True):
            todo = _user_todos(user).get(id=todo_id)
            old_image_name = todo.image.name if todo.image else None
            old_image_storage = todo.image.storage if todo.image else None

            if title is not None:
                title_clean = title.strip()
                if not title_clean:
                    raise ValueError("El título de la tarea no puede estar vacío.")
                if len(title_clean) > 200:
                    raise ValueError("El título no puede superar 200 caracteres.")
                todo.title = title_clean

            if description is not None:
                todo.description = description.strip()

            if priority is not None and priority in ("baja", "media", "alta"):
                todo.priority = priority

            if category_clean is not None:
                todo.category = resolve_category(user, category_clean)

            if completed is not None:
                todo.completed = parse_bool(completed)

            if due_date is not None:
                if isinstance(due_date, str) and due_date.strip():
                    try:
                        todo.due_date = datetime.strptime(
                            due_date.strip(), "%Y-%m-%d"
                        ).date()
                    except ValueError:
                        pass
                elif not due_date:
                    todo.due_date = None

            if clear_image:
                todo.image = None
            elif image:
                validate_task_image(image)
                todo.image = image

            todo.save()

            if image and todo.image:
                new_image_name = todo.image.name
                new_image_storage = todo.image.storage

            if (
                old_image_name
                and old_image_storage
                and (clear_image or (image and old_image_name != new_image_name))
            ):
                transaction.on_commit(
                    lambda storage=old_image_storage, name=old_image_name:
                        _delete_file_safely(storage, name)
                )

            result = todo.to_dict()

    except (TodoTask.DoesNotExist, ValueError, TypeError) as exc:
        logger.warning(
            "Fallo al actualizar tarea ID %s por usuario %s: %s",
            todo_id,
            getattr(user, "username", "anónimo"),
            exc,
        )
        return None
    except Exception:
        if new_image_name and new_image_storage:
            _delete_file_safely(new_image_storage, new_image_name)
        elif (
            todo
            and image
            and todo.image
            and todo.image.name
            and getattr(todo.image, "_committed", False)
        ):
            _delete_file_safely(todo.image.storage, todo.image.name)
        raise

    logger.info("Tarea actualizada: ID %s por usuario %s", todo.id, user.username)
    return result


def toggle_todo(todo_id, user=None):
    """Invierte el estado de completado de una tarea del usuario."""
    try:
        with transaction.atomic(durable=True):
            todo = _user_todos(user).get(id=todo_id)
            todo.completed = not todo.completed
            todo.save(update_fields=["completed", "updated_at"])
            result = todo.to_dict()
    except (TodoTask.DoesNotExist, ValueError, TypeError):
        return None

    logger.info(
        "Tarea alternada: ID %s a completed=%s", todo.id, todo.completed
    )
    return result


def delete_todo(todo_id, user=None):
    """Elimina una tarea y su imagen solo después de confirmar la transacción."""
    try:
        with transaction.atomic(durable=True):
            todo = _user_todos(user).get(id=todo_id)
            image_name = todo.image.name if todo.image else None
            image_storage = todo.image.storage if todo.image else None

            todo.delete()

            if image_name and image_storage:
                transaction.on_commit(
                    lambda storage=image_storage, name=image_name:
                        _delete_file_safely(storage, name)
                )

    except (TodoTask.DoesNotExist, ValueError, TypeError):
        return False

    logger.info(
        "Tarea eliminada: ID %s por usuario %s",
        todo_id,
        getattr(user, "username", "anónimo"),
    )
    return True


def _delete_image_if_unused(storage, name):
    """Elimina una imagen solo si ninguna otra tarea sigue apuntando a ella."""
    if not name or TodoTask.objects.filter(image=name).exists():
        return
    _delete_file_safely(storage, name)


def _delete_user_sessions(user_id):
    """Borra las sesiones del usuario eliminado, incluida su copia en caché."""
    from django.conf import settings

    try:
        from django.contrib.sessions.models import Session
    except Exception:  # pragma: no cover - sesiones desinstaladas
        return

    session_cache = None
    if settings.SESSION_ENGINE.endswith("cached_db"):
        from django.contrib.sessions.backends.cached_db import KEY_PREFIX
        from django.core.cache import caches

        session_cache = caches[settings.SESSION_CACHE_ALIAS]
        cache_prefix = KEY_PREFIX

    for session in Session.objects.all().iterator():
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if data.get("_auth_user_id") == str(user_id):
            if session_cache is not None:
                session_cache.delete(f"{cache_prefix}{session.session_key}")
            session.delete()


def update_user_email(user, email):
    """Actualiza el correo del usuario validando formato y unicidad."""
    if not user or not user.is_authenticated:
        raise ValueError("Se requiere un usuario autenticado.")

    cleaned = (email or "").strip().lower()
    if cleaned:
        try:
            validate_email(cleaned)
        except ValidationError as exc:
            raise ValueError("Introduce un correo electrónico válido.") from exc
        if (
            User.objects.filter(email__iexact=cleaned)
            .exclude(pk=user.pk)
            .exists()
        ):
            raise ValueError("Ese correo electrónico ya está en uso.")

    user.email = cleaned
    user.save(update_fields=["email"])
    logger.info("Correo actualizado para el usuario %s", user.username)
    return cleaned


def export_user_data(user):
    """Devuelve un diccionario exportable con todos los datos del usuario."""
    if not user or not user.is_authenticated:
        raise ValueError("Se requiere un usuario autenticado para exportar sus datos.")

    tasks = _user_todos(user).order_by("created_at", "id")
    return {
        "app": "TaskPilot",
        "exported_at": timezone.now().isoformat(),
        "username": user.username,
        "email": user.email or "",
        "date_joined": user.date_joined.isoformat() if user.date_joined else None,
        "tasks": [
            {
                "id": task.id,
                "title": task.title,
                "description": task.description or "",
                "priority": task.priority,
                "category": task.category or "General",
                "completed": task.completed,
                "due_date": task.due_date.isoformat() if task.due_date else None,
                "image": task.image.name if task.image else None,
                "created_at": task.created_at.isoformat() if task.created_at else None,
                "updated_at": task.updated_at.isoformat() if task.updated_at else None,
            }
            for task in tasks
        ],
    }


def delete_user_account(user, password, confirmation):
    """Elimina la cuenta y todos los datos del usuario tras confirmar identidad."""
    if not user or not user.is_authenticated:
        raise ValueError("Se requiere un usuario autenticado.")
    if not user.check_password(password or ""):
        raise ValueError("La contraseña actual no es correcta.")
    if (confirmation or "").strip() != user.username:
        raise ValueError("Escribe tu nombre de usuario exactamente para confirmar.")

    user_id = user.pk
    username = user.username
    images = [
        (task.image.storage, task.image.name)
        for task in _user_todos(user).only("image")
        if task.image and task.image.name
    ]

    with transaction.atomic(durable=True):
        User.objects.filter(pk=user_id).delete()
        transaction.on_commit(lambda: _delete_user_sessions(user_id))
        for storage, name in images:
            transaction.on_commit(
                lambda storage=storage, name=name: _delete_image_if_unused(storage, name)
            )

    logger.info("Cuenta eliminada: %s", username)
    return True
