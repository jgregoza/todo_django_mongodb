import json
import os
import shutil
import tarfile
import tempfile
from datetime import timedelta
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.template.loader import render_to_string
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from . import selectors, services, views
from .forms import TaskForm
from .models import Category, TodoTask
from .validators import parse_bool, validate_task_image


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class F1SecurityTests(TestCase):
    """Pruebas mínimas de F1 (autenticación, propiedad, CSRF e imágenes privadas)."""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.media_override = override_settings(MEDIA_ROOT=self.media_dir)
        self.media_override.enable()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(self.media_override.disable)

        self.user_a = User.objects.create_user("alice", password="Passw0rd!123")
        self.user_b = User.objects.create_user("bob", password="Passw0rd!123")
        self.staff = User.objects.create_user(
            "staff", password="Passw0rd!123", is_staff=True
        )

        self.todo_a = TodoTask.objects.create(
            user=self.user_a,
            title="Tarea de Alice",
            description="Solo Alice",
            priority="alta",
            category="Test",
        )
        self.todo_b = TodoTask.objects.create(
            user=self.user_b,
            title="Tarea de Bob",
            description="Solo Bob",
            priority="media",
            category="Test",
        )
        self.image_todo_a = TodoTask.objects.create(
            user=self.user_a,
            title="Tarea con imagen de Alice",
            image=SimpleUploadedFile(
                "alice.png", self._png_bytes(), content_type="image/png"
            ),
        )

    @staticmethod
    def _png_bytes():
        buffer = BytesIO()
        Image.new("RGB", (2, 2), "red").save(buffer, format="PNG")
        return buffer.getvalue()

    @staticmethod
    def _csrf_token(client, path):
        client.get(path)
        return client.cookies["csrftoken"].value

    def test_web_anonymous_redirects_to_login(self):
        response = self.client.get(reverse("index"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")))

    def test_api_anonymous_get_returns_401_json(self):
        response = self.client.get(reverse("api_todos"))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertNotIn("Location", response)
        self.assertIn("error", response.json())

    def test_api_anonymous_post_with_csrf_returns_401(self):
        client = Client(enforce_csrf_checks=True)
        token = self._csrf_token(client, reverse("login"))
        before = TodoTask.objects.count()

        response = client.post(
            reverse("api_todos"),
            data=json.dumps({"title": "No debe crearse"}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(TodoTask.objects.count(), before)

    def test_api_authenticated_only_returns_own_tasks(self):
        self.client.force_login(self.user_a)
        response = self.client.get(reverse("api_todos"))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["count"], 2)
        ids = {todo["id"] for todo in payload["todos"]}
        self.assertEqual(ids, {self.todo_a.id, self.image_todo_a.id})
        self.assertNotIn(self.todo_b.id, ids)

    def test_api_cannot_access_or_modify_other_users_task(self):
        self.client.force_login(self.user_b)

        response = self.client.get(
            reverse("api_todo_detail", args=[self.todo_a.id])
        )
        self.assertEqual(response.status_code, 404)

        response = self.client.delete(
            reverse("api_todo_detail", args=[self.todo_a.id])
        )
        self.assertEqual(response.status_code, 404)
        self.assertTrue(TodoTask.objects.filter(id=self.todo_a.id).exists())

        response = self.client.post(
            reverse("api_toggle_todo", args=[self.todo_a.id])
        )
        self.assertEqual(response.status_code, 404)

    def test_web_cannot_modify_other_users_task(self):
        self.client.force_login(self.user_b)

        for url in (
            reverse("toggle_todo", args=[self.todo_a.id]),
            reverse("update_todo", args=[self.todo_a.id]),
            reverse("delete_todo", args=[self.todo_a.id]),
        ):
            response = self.client.post(url, {"title": "Intento ajeno"})
            self.assertEqual(response.status_code, 404)

        self.assertTrue(TodoTask.objects.filter(id=self.todo_a.id).exists())
        self.todo_a.refresh_from_db()
        self.assertFalse(self.todo_a.completed)

    def test_web_post_without_csrf_is_forbidden(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user_a)
        response = client.post(
            reverse("create_todo"),
            {"title": "Sin CSRF", "priority": "media", "category": "Test"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TodoTask.objects.filter(title="Sin CSRF").exists())

    def test_api_post_without_csrf_is_forbidden(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user_a)
        response = client.post(
            reverse("api_todos"),
            data=json.dumps({"title": "Sin CSRF API"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TodoTask.objects.filter(title="Sin CSRF API").exists())

    def test_logout_get_is_not_allowed(self):
        self.client.force_login(self.user_a)
        response = self.client.get(reverse("logout"))
        self.assertEqual(response.status_code, 405)

    def test_logout_post_with_csrf_logs_out(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user_a)
        token = self._csrf_token(client, reverse("index"))

        response = client.post(reverse("logout"), HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 302)
        self.assertNotIn("_auth_user_id", client.session)

    def test_owner_can_view_private_image(self):
        self.client.force_login(self.user_a)
        response = self.client.get(
            reverse("todo_image", args=[self.image_todo_a.id])
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")

    def test_other_user_gets_404_for_private_image(self):
        self.client.force_login(self.user_b)
        response = self.client.get(
            reverse("todo_image", args=[self.image_todo_a.id])
        )
        self.assertEqual(response.status_code, 404)

    def test_anonymous_gets_login_redirect_for_private_image(self):
        response = self.client.get(
            reverse("todo_image", args=[self.image_todo_a.id])
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")))

    def test_staff_can_view_private_image(self):
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("todo_image", args=[self.image_todo_a.id])
        )
        self.assertEqual(response.status_code, 200)

    def test_api_views_are_not_csrf_exempt(self):
        for name in ("api_todos", "api_todo_detail", "api_toggle_todo", "api_stats"):
            self.assertFalse(getattr(getattr(views, name), "csrf_exempt", False))

    def test_user_field_is_mandatory(self):
        field = TodoTask._meta.get_field("user")
        self.assertFalse(field.null)
        self.assertFalse(field.blank)

    def test_services_filter_strictly_by_user(self):
        self.assertEqual(
            {todo["id"] for todo in services.list_todos(self.user_a)},
            {self.todo_a.id, self.image_todo_a.id},
        )
        self.assertIsNone(services.get_todo(self.todo_b.id, user=self.user_a))
        self.assertEqual(services.get_stats(user=self.user_a)["total"], 2)


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class F3RobustnessTests(TestCase):
    """Pruebas de robustez F3: validación de imágenes, uploads, booleanos, transacciones y errores."""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.media_override = override_settings(MEDIA_ROOT=self.media_dir)
        self.media_override.enable()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(self.media_override.disable)

        self.user = User.objects.create_user("charlie", password="Passw0rd!123")
        self.client.force_login(self.user)

    @staticmethod
    def _create_image(format="PNG", size=(10, 10), color="blue"):
        buffer = BytesIO()
        Image.new("RGB", size, color).save(buffer, format=format)
        return buffer.getvalue()

    def test_valid_image_upload_succeeds(self):
        image_bytes = self._create_image("JPEG")
        uploaded = SimpleUploadedFile("photo.jpg", image_bytes, content_type="image/jpeg")

        todo = services.create_todo(
            title="Tarea con JPEG válido",
            image=uploaded,
            user=self.user,
        )
        self.assertIsNotNone(todo["image_url"])
        task = TodoTask.objects.get(id=todo["id"])
        self.assertTrue(task.image)
        self.assertTrue(os.path.exists(task.image.path))

    def test_fake_image_file_is_rejected(self):
        fake_file = SimpleUploadedFile(
            "exploit.png",
            b"<?php echo 'malicioso'; ?>",
            content_type="image/png",
        )
        with self.assertRaises(ValidationError):
            services.create_todo(
                title="Intento de script",
                image=fake_file,
                user=self.user,
            )

    def test_oversized_image_is_rejected(self):
        fake_big_image = SimpleUploadedFile(
            "large.png",
            b"0" * (6 * 1024 * 1024),  # 6 MB
            content_type="image/png",
        )
        with self.assertRaises(ValidationError):
            validate_task_image(fake_big_image)

    def test_boolean_parser_prevents_false_evaluating_to_true(self):
        self.assertFalse(parse_bool("false"))
        self.assertFalse(parse_bool("0"))
        self.assertFalse(parse_bool(False))
        self.assertFalse(parse_bool(""))
        self.assertTrue(parse_bool("true"))
        self.assertTrue(parse_bool("1"))
        self.assertTrue(parse_bool(True))

    def test_api_put_boolean_parsing(self):
        todo = services.create_todo(title="Tarea para toggle", user=self.user)
        # Activar completado
        services.update_todo(todo["id"], completed=True, user=self.user)
        task = TodoTask.objects.get(id=todo["id"])
        self.assertTrue(task.completed)

        # Actualizar con string "false"
        response = self.client.put(
            reverse("api_todo_detail", args=[todo["id"]]),
            data=json.dumps({"completed": "false"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        task.refresh_from_db()
        self.assertFalse(task.completed)

    def test_orphan_image_cleaned_up_on_replacement(self):
        img1 = SimpleUploadedFile(
            "first.png", self._create_image("PNG"), content_type="image/png"
        )
        todo = services.create_todo(
            title="Tarea con imagen inicial", image=img1, user=self.user
        )
        task = TodoTask.objects.get(id=todo["id"])
        old_path = task.image.path
        self.assertTrue(os.path.exists(old_path))

        img2 = SimpleUploadedFile(
            "second.png",
            self._create_image("PNG", color="green"),
            content_type="image/png",
        )

        # El callback se ejecuta al simular la confirmaci?n de la transacci?n.
        with self.captureOnCommitCallbacks(execute=True):
            services.update_todo(todo["id"], image=img2, user=self.user)

        task.refresh_from_db()
        new_path = task.image.path

        self.assertNotEqual(old_path, new_path)
        self.assertFalse(os.path.exists(old_path))
        self.assertTrue(os.path.exists(new_path))

    def test_orphan_image_cleaned_up_on_deletion(self):
        img = SimpleUploadedFile(
            "to_delete.png", self._create_image("PNG"), content_type="image/png"
        )
        todo = services.create_todo(
            title="Tarea a eliminar", image=img, user=self.user
        )
        task = TodoTask.objects.get(id=todo["id"])
        path = task.image.path
        self.assertTrue(os.path.exists(path))

        with self.captureOnCommitCallbacks(execute=True):
            result = services.delete_todo(todo["id"], user=self.user)

        self.assertTrue(result)
        self.assertFalse(os.path.exists(path))

    def test_old_image_is_preserved_when_outer_transaction_rolls_back(self):
        img1 = SimpleUploadedFile(
            "rollback_original.png",
            self._create_image("PNG"),
            content_type="image/png",
        )
        todo = services.create_todo(
            title="Tarea para rollback", image=img1, user=self.user
        )
        task = TodoTask.objects.get(id=todo["id"])
        old_path = task.image.path
        old_name = task.image.name
        self.assertTrue(os.path.exists(old_path))

        img2 = SimpleUploadedFile(
            "rollback_new.png",
            self._create_image("PNG", color="green"),
            content_type="image/png",
        )

        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaises(RuntimeError):
                with transaction.atomic():
                    services.update_todo(todo["id"], image=img2, user=self.user)
                    raise RuntimeError("Simulaci?n de rollback externo")

        task.refresh_from_db()

        self.assertEqual(task.image.name, old_name)
        self.assertTrue(os.path.exists(old_path))
        self.assertEqual(len(callbacks), 0)

    def test_create_rejects_unauthenticated_user(self):
        with self.assertRaises(ValueError):
            services.create_todo(title="Sin usuario", user=None)

    def test_create_rejects_title_over_200_characters(self):
        with self.assertRaises(ValueError):
            services.create_todo(title="X" * 201, user=self.user)

    def test_create_handles_invalid_due_date(self):
        result = services.create_todo(
            title="Fecha inválida",
            due_date="fecha-invalida",
            user=self.user,
        )
        task = TodoTask.objects.get(id=result["id"])
        self.assertIsNone(task.due_date)

    def test_update_returns_none_for_missing_task(self):
        self.assertIsNone(
            services.update_todo(999999, title="No existe", user=self.user)
        )

    def test_update_returns_none_for_invalid_title(self):
        todo = services.create_todo(title="Título válido", user=self.user)
        result = services.update_todo(todo["id"], title="   ", user=self.user)
        self.assertIsNone(result)

    def test_update_ignores_invalid_due_date(self):
        todo = services.create_todo(title="Fecha", user=self.user)
        result = services.update_todo(
            todo["id"], due_date="fecha-invalida", user=self.user
        )
        self.assertIsNotNone(result)
        task = TodoTask.objects.get(id=todo["id"])
        self.assertIsNone(task.due_date)

    def test_toggle_returns_none_for_missing_task(self):
        self.assertIsNone(services.toggle_todo(999999, user=self.user))

    def test_delete_returns_false_for_missing_task(self):
        self.assertFalse(services.delete_todo(999999, user=self.user))

    def test_update_clear_image_removes_image_after_commit(self):
        uploaded = SimpleUploadedFile(
            "clear.png", self._create_image("PNG"), content_type="image/png"
        )
        todo = services.create_todo(
            title="Limpiar imagen", image=uploaded, user=self.user
        )
        task = TodoTask.objects.get(id=todo["id"])
        old_path = task.image.path

        with self.captureOnCommitCallbacks(execute=True):
            result = services.update_todo(
                todo["id"], clear_image=True, user=self.user
            )

        self.assertIsNotNone(result)
        task.refresh_from_db()
        self.assertFalse(task.image)
        self.assertFalse(os.path.exists(old_path))
    def test_empty_or_whitespace_title_rejected(self):
        with self.assertRaises(ValueError):
            services.create_todo(title="   ", user=self.user)

        response = self.client.post(
            reverse("api_todos"),
            data=json.dumps({"title": "   "}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.json())

    def test_title_longer_than_200_chars_rejected(self):
        long_title = "A" * 201
        with self.assertRaises(ValueError):
            services.create_todo(title=long_title, user=self.user)

        response = self.client.post(
            reverse("api_todos"),
            data=json.dumps({"title": long_title}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_invalid_json_body_returns_400(self):
        response = self.client.post(
            reverse("api_todos"),
            data="Esto no es JSON válido {{{",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.json())

    def test_error_templates_exist_and_render(self):
        for template_name in ("400.html", "403.html", "404.html", "500.html"):
            rendered = render_to_string(template_name)
            self.assertIn("TaskPilot", rendered)
            self.assertIn("<!DOCTYPE html>", rendered)


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class F4QualityTests(TestCase):
    """Pruebas de calidad F4: API v1 versionada, selectores, paginación y suite completa."""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.media_override = override_settings(MEDIA_ROOT=self.media_dir)
        self.media_override.enable()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(self.media_override.disable)

        self.user = User.objects.create_user("daniela", password="Passw0rd!123")
        self.client.force_login(self.user)

        # Crear 15 tareas para pruebas de paginación
        self.tasks = []
        for i in range(15):
            self.tasks.append(
                TodoTask.objects.create(
                    user=self.user,
                    title=f"Tarea {i+1:02d}",
                    priority="alta" if i % 2 == 0 else "baja",
                    category="Trabajo" if i % 3 == 0 else "Personal",
                )
            )

    def test_api_v1_endpoints_availability(self):
        # GET /api/v1/todos/
        response = self.client.get(reverse("api_v1_todos"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["count"], 15)

        # GET /api/v1/todos/stats/
        stats_response = self.client.get(reverse("api_v1_stats"))
        self.assertEqual(stats_response.status_code, 200)
        self.assertEqual(stats_response.json()["total"], 15)

        # GET /api/v1/todos/<id>/
        detail_response = self.client.get(
            reverse("api_v1_todo_detail", args=[self.tasks[0].id])
        )
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(detail_response.json()["id"], self.tasks[0].id)

    def test_api_pagination_structure(self):
        # Solicitar página 1 con 5 elementos
        response = self.client.get(
            reverse("api_v1_todos"),
            {"page": 1, "per_page": 5},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["todos"]), 5)
        self.assertEqual(data["count"], 15)
        self.assertEqual(data["page"], 1)
        self.assertEqual(data["total_pages"], 3)
        self.assertTrue(data["has_next"])
        self.assertFalse(data["has_previous"])

        # Solicitar página 3
        response_page3 = self.client.get(
            reverse("api_v1_todos"),
            {"page": 3, "per_page": 5},
        )
        data3 = response_page3.json()
        self.assertEqual(data3["page"], 3)
        self.assertFalse(data3["has_next"])
        self.assertTrue(data3["has_previous"])

    def test_selectors_layer_isolation(self):
        from . import selectors

        qs = selectors.list_todos_queryset(user=self.user, priority="alta")
        self.assertTrue(qs.count() > 0)
        for t in qs:
            self.assertEqual(t.priority, "alta")

        stats = selectors.get_stats(user=self.user)
        self.assertEqual(stats["total"], 15)

        categories = selectors.get_categories(user=self.user)
        self.assertIn("Trabajo", categories)
        self.assertIn("Personal", categories)

    def test_web_index_pagination_context(self):
        response = self.client.get(reverse("index"), {"page": 1})
        self.assertEqual(response.status_code, 200)
        self.assertIn("page_obj", response.context)
        self.assertEqual(len(response.context["todos"]), 12)  # 12 por página por defecto
        self.assertTrue(response.context["page_obj"].has_next())

    def test_web_crud_views_coverage(self):
        # 1. Crear tarea vía formulario web
        res = self.client.post(
            reverse("create_todo"),
            {
                "title": "Nueva Tarea Web",
                "description": "Detalle",
                "priority": "alta",
                "category": "Trabajo",
                "due_date": "2026-12-31",
            },
        )
        self.assertEqual(res.status_code, 302)
        created = TodoTask.objects.get(title="Nueva Tarea Web")

        # 2. Alternar estado vía web (POST regular y AJAX)
        res = self.client.post(reverse("toggle_todo", args=[created.id]))
        self.assertEqual(res.status_code, 302)
        created.refresh_from_db()
        self.assertTrue(created.completed)

        res_ajax = self.client.post(
            reverse("toggle_todo", args=[created.id]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_ajax.status_code, 200)
        self.assertTrue(res_ajax.json()["success"])

        # 3. Actualizar tarea vía formulario web
        res = self.client.post(
            reverse("update_todo", args=[created.id]),
            {
                "title": "Tarea Web Editada",
                "priority": "baja",
                "category": "Personal",
                "due_date": "",
            },
        )
        self.assertEqual(res.status_code, 302)
        created.refresh_from_db()
        self.assertEqual(created.title, "Tarea Web Editada")

        # 4. Eliminar vía AJAX y web
        res_del_ajax = self.client.post(
            reverse("delete_todo", args=[created.id]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_del_ajax.status_code, 200)
        self.assertFalse(TodoTask.objects.filter(id=created.id).exists())

    def test_auth_views_login(self):
        # Cliente sin autenticar
        anon_client = Client()

        # GET login; el registro público quedó retirado (solo invitaciones desde el admin)
        self.assertEqual(anon_client.get(reverse("login")).status_code, 200)
        self.assertEqual(anon_client.get("/register/").status_code, 404)

        # Login inválido
        res_fail = anon_client.post(
            reverse("login"),
            {"username": "noexiste", "password": "wrong"},
        )
        self.assertEqual(res_fail.status_code, 200)

        # Login exitoso
        res_login = anon_client.post(
            reverse("login"),
            {"username": "daniela", "password": "Passw0rd!123"},
        )
        self.assertEqual(res_login.status_code, 302)

    def test_filter_and_search_queries(self):
        # Filtro status=completed
        res = self.client.get(reverse("index"), {"status": "completed"})
        self.assertEqual(res.status_code, 200)

        # Filtro status=pending
        res = self.client.get(reverse("index"), {"status": "pending"})
        self.assertEqual(res.status_code, 200)

        # Filtro de búsqueda y categoría
        res = self.client.get(reverse("index"), {"q": "Tarea 01", "category": "Trabajo"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.context["todos"]), 1)

    def test_admin_badges_and_preview(self):
        from django.contrib.admin.sites import AdminSite

        from .admin import TodoTaskAdmin

        admin_instance = TodoTaskAdmin(TodoTask, AdminSite())
        task = self.tasks[0]

        badge = admin_instance.priority_badge(task)
        self.assertIn("span", badge)

        preview_none = admin_instance.image_preview(task)
        self.assertEqual(preview_none, "-")

    def test_views_edge_cases_and_auth_redirects(self):
        # 1. Redirección de usuario ya autenticado en login; /register/ ya no existe
        self.assertEqual(self.client.get(reverse("login")).status_code, 302)
        self.assertEqual(self.client.get("/register/").status_code, 404)

        # 2. Update con título vacío
        res_empty = self.client.post(
            reverse("update_todo", args=[self.tasks[0].id]),
            {"title": "   "},
        )
        self.assertEqual(res_empty.status_code, 302)

        # 3. Update con clear_image
        res_clear = self.client.post(
            reverse("update_todo", args=[self.tasks[0].id]),
            {"title": "Con imagen limpia", "clear_image": "on"},
        )
        self.assertEqual(res_clear.status_code, 302)

        # 4. Toggle y Delete AJAX de tarea inexistente (404 JSON)
        res_toggle_404 = self.client.post(
            reverse("toggle_todo", args=[99999]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_toggle_404.status_code, 404)

        res_del_404 = self.client.post(
            reverse("delete_todo", args=[99999]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_del_404.status_code, 404)

        # 5. El registro público por POST tampoco existe
        anon = Client()
        res_reg = anon.post(
            "/register/",
            {
                "username": "nuevo_usuario",
                "password1": "Secr3tP@ssw0rd!99",
                "password2": "Secr3tP@ssw0rd!99",
            },
        )
        self.assertEqual(res_reg.status_code, 404)
        self.assertFalse(User.objects.filter(username="nuevo_usuario").exists())


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class FilterPartialUpdateTests(TestCase):
    """Pruebas de la actualización dinámica de filtros mediante fragmento HTML."""

    def setUp(self):
        self.user = User.objects.create_user("filters", password="Passw0rd!123")
        self.client.force_login(self.user)
        for i in range(15):
            TodoTask.objects.create(
                user=self.user,
                title=f"Tarea {i + 1:02d}",
                priority="alta" if i % 2 == 0 else "baja",
                category="Trabajo" if i % 3 == 0 else "Personal",
            )

    def test_ajax_request_returns_only_task_list_fragment(self):
        response = self.client.get(
            reverse("index"),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "todos/_task_list.html")
        content = response.content.decode()
        self.assertNotIn("<!DOCTYPE html>", content)
        self.assertNotIn("<title>", content)
        self.assertIn("Tarea 15", content)

    def test_ajax_request_applies_combined_filters(self):
        response = self.client.get(
            reverse("index"),
            {
                "priority": "alta",
                "category": "Trabajo",
                "q": "Tarea",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        titles = {todo["title"] for todo in response.context["todos"]}
        self.assertEqual(titles, {"Tarea 01", "Tarea 07", "Tarea 13"})

    def test_ajax_pagination_links_keep_active_filters(self):
        response = self.client.get(
            reverse("index"),
            {"status": "pending", "q": "Tarea"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["todos"]), 12)
        content = response.content.decode()
        self.assertIn("status=pending", content)
        self.assertIn("q=Tarea", content)
        self.assertIn('data-page="2"', content)

    def test_ajax_search_returns_matching_task(self):
        response = self.client.get(
            reverse("index"),
            {"q": "Tarea 07"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {todo["title"] for todo in response.context["todos"]},
            {"Tarea 07"},
        )

    def test_ajax_second_page_keeps_combined_filters(self):
        for i in range(15):
            TodoTask.objects.create(
                user=self.user,
                title=f"Extra {i + 1:02d}",
                priority="alta",
                category="Trabajo",
            )

        response = self.client.get(
            reverse("index"),
            {
                "priority": "alta",
                "category": "Trabajo",
                "page": 2,
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].number, 2)
        self.assertEqual(len(response.context["todos"]), 6)
        content = response.content.decode()
        self.assertIn("priority=alta", content)
        self.assertIn("category=Trabajo", content)
        self.assertIn("page=1", content)

    def test_full_page_exposes_category_combo_with_user_categories_only(self):
        services.create_todo(title="Con categoría", category="Trabajo", user=self.user)
        other = User.objects.create_user("otro_usuario", password="Passw0rd!123")
        services.create_todo(
            title="Tarea ajena", category="SoloOtro", user=other
        )

        response = self.client.get(reverse("index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="category-options"')
        self.assertContains(response, 'list="category-options"')
        self.assertContains(response, "Trabajo")
        self.assertNotContains(response, "SoloOtro")


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class CategoryTests(TestCase):
    """Categorías privadas por usuario, normalización y validaciones."""

    def setUp(self):
        self.alice = User.objects.create_user("alice_cat", password="Passw0rd!123")
        self.bob = User.objects.create_user("bob_cat", password="Passw0rd!123")

    def test_new_category_is_created_automatically(self):
        todo = services.create_todo(
            title="Tarea nueva", category="Proyectos 2027", user=self.alice
        )

        category = Category.objects.get(user=self.alice)
        self.assertEqual(category.name, "Proyectos 2027")
        self.assertEqual(category.normalized_name, "proyectos 2027")
        self.assertEqual(todo["category"], "Proyectos 2027")

    def test_existing_category_is_reused_ignoring_case_and_spaces(self):
        services.create_todo(title="Primera", category="Trabajo", user=self.alice)
        second = services.create_todo(
            title="Segunda", category="   trabajo   ", user=self.alice
        )

        self.assertEqual(Category.objects.filter(user=self.alice).count(), 1)
        self.assertEqual(second["category"], "Trabajo")
        self.assertEqual(selectors.get_categories(self.alice), ["Trabajo"])

    def test_category_names_collapse_internal_whitespace(self):
        services.create_todo(
            title="Con espacios", category="  Mi   Categoría  ", user=self.alice
        )

        category = Category.objects.get(user=self.alice)
        self.assertEqual(category.name, "Mi Categoría")
        self.assertEqual(category.normalized_name, "mi categoría")

    def test_duplicate_constraint_is_enforced_by_database(self):
        Category.objects.create(user=self.alice, name="Repetida")

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Category.objects.create(user=self.alice, name="  repetida ")

        self.assertEqual(Category.objects.filter(user=self.alice).count(), 1)

    def test_categories_are_isolated_between_users(self):
        services.create_todo(title="Alice", category="Privada", user=self.alice)
        services.create_todo(title="Bob", category="SoloBob", user=self.bob)

        self.assertEqual(selectors.get_categories(self.alice), ["Privada"])
        self.assertEqual(selectors.get_categories(self.bob), ["SoloBob"])
        self.assertEqual(Category.objects.filter(user=self.alice).count(), 1)
        self.assertEqual(Category.objects.filter(user=self.bob).count(), 1)

    def test_foreign_category_name_creates_current_users_own_category(self):
        services.create_todo(title="De Bob", category="SoloBob", user=self.bob)
        bob_category = Category.objects.get(user=self.bob, name="SoloBob")

        todo = services.create_todo(
            title="De Alice", category="solobob", user=self.alice
        )

        alice_category = Category.objects.get(user=self.alice, name="solobob")
        self.assertNotEqual(alice_category.id, bob_category.id)
        self.assertEqual(todo["category"], "solobob")
        self.assertEqual(selectors.get_categories(self.alice), ["solobob"])
        self.assertEqual(selectors.get_categories(self.bob), ["SoloBob"])

    def test_empty_category_defaults_to_general(self):
        todo = services.create_todo(
            title="Sin categoría", category="   ", user=self.alice
        )

        self.assertEqual(todo["category"], "General")
        self.assertTrue(
            Category.objects.filter(
                user=self.alice, normalized_name="general"
            ).exists()
        )

    def test_overlong_category_is_rejected_on_create(self):
        with self.assertRaises(ValueError):
            services.create_todo(
                title="Categoría inválida", category="x" * 51, user=self.alice
            )

        self.assertFalse(TodoTask.objects.filter(user=self.alice).exists())

    def test_overlong_category_is_rejected_on_update(self):
        todo = services.create_todo(
            title="Original", category="Original", user=self.alice
        )

        result = services.update_todo(
            todo["id"], category="y" * 51, user=self.alice
        )

        self.assertIsNone(result)
        task = TodoTask.objects.get(id=todo["id"])
        self.assertEqual(task.category, "Original")

    def test_update_reuses_existing_category_without_duplicates(self):
        services.create_todo(title="Uno", category="Trabajo", user=self.alice)
        todo = services.create_todo(
            title="Dos", category="Personal", user=self.alice
        )

        updated = services.update_todo(
            todo["id"], category="  trabajo  ", user=self.alice
        )

        self.assertEqual(updated["category"], "Trabajo")
        self.assertEqual(Category.objects.filter(user=self.alice).count(), 2)

    def test_form_validates_category_length(self):
        form = TaskForm(
            data={
                "title": "Tarea",
                "priority": "media",
                "category": "z" * 51,
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("category", form.errors)

    def test_form_defaults_empty_category_to_general(self):
        form = TaskForm(
            data={
                "title": "Tarea",
                "priority": "media",
                "category": "   ",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["category"], "General")

    def test_web_form_uses_existing_category(self):
        services.create_todo(title="Previa", category="Trabajo", user=self.alice)
        self.client.force_login(self.alice)

        response = self.client.post(
            reverse("create_todo"),
            {
                "title": "Creada desde web",
                "priority": "media",
                "category": "trabajo",
            },
        )

        self.assertEqual(response.status_code, 302)
        task = TodoTask.objects.get(title="Creada desde web")
        self.assertEqual(task.category, "Trabajo")
        self.assertEqual(Category.objects.filter(user=self.alice).count(), 1)

    def test_api_creates_category_and_rejects_invalid_names(self):
        self.client.force_login(self.alice)

        response = self.client.post(
            reverse("api_v1_todos"),
            data=json.dumps({"title": "Desde API", "category": "Nueva API"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["category"], "Nueva API")
        self.assertTrue(
            Category.objects.filter(
                user=self.alice, normalized_name="nueva api"
            ).exists()
        )

        invalid = self.client.post(
            reverse("api_v1_todos"),
            data=json.dumps({"title": "Inválida", "category": "q" * 51}),
            content_type="application/json",
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertFalse(TodoTask.objects.filter(title="Inválida").exists())

    def test_existing_tasks_keep_their_category(self):
        legacy = TodoTask.objects.create(
            user=self.alice, title="Legacy", category="Categoría antigua"
        )
        TodoTask.objects.create(
            user=self.alice, title="Otra", category="Otra categoría"
        )

        updated = services.update_todo(
            legacy.id, title="Legacy actualizada", user=self.alice
        )

        self.assertEqual(updated["category"], "Categoría antigua")
        legacy.refresh_from_db()
        self.assertEqual(legacy.title, "Legacy actualizada")
        self.assertIn("Categoría antigua", selectors.get_categories(self.alice))


@override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"])
class NavigationAndFilterSafetyTests(TestCase):
    """Página 404 real y tolerancia a parámetros de filtros inválidos."""

    def setUp(self):
        self.user = User.objects.create_user("nav_user", password="Passw0rd!123")
        for i in range(3):
            TodoTask.objects.create(
                user=self.user,
                title=f"Tarea {i + 1}",
                priority="media",
                category="General",
            )

    def _assert_404_page(self, response):
        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "404.html")
        self.assertContains(response, "Página no encontrada", status_code=404)
        self.assertContains(response, reverse("index"), status_code=404)
        self.assertNotIn("Location", response)

    def test_unknown_route_returns_404_for_anonymous_user(self):
        self._assert_404_page(self.client.get("/ruta-que-no-existe/"))

    def test_unknown_route_returns_404_for_authenticated_user(self):
        self.client.force_login(self.user)
        self._assert_404_page(self.client.get("/otra-ruta-inexistente/"))

    def test_invalid_filter_parameters_do_not_break_index(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("index"),
            {
                "status": "inventado",
                "priority": "urgente",
                "category": "c" * 200,
                "q": "<script>alert(1)</script>",
                "page": "no-es-un-numero",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].number, 1)

    def test_out_of_range_pages_are_clamped(self):
        self.client.force_login(self.user)

        for page in ("999999", "-5", "0"):
            response = self.client.get(reverse("index"), {"page": page})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["page_obj"].number, 1)

    def test_api_invalid_pagination_parameters_are_safe(self):
        self.client.force_login(self.user)

        for per_page in ("0", "-10", "abc", "1000000"):
            response = self.client.get(
                reverse("api_v1_todos"),
                {"page": 1, "per_page": per_page},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["count"], 3)

    def test_valid_routes_still_work(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("index")).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("api_v1_todos")).status_code, 200
        )
        self.assertEqual(
            self.client.get(reverse("api_v1_stats")).status_code, 200
        )

        anonymous = Client()
        self.assertEqual(anonymous.get(reverse("login")).status_code, 200)
        self.assertEqual(anonymous.get("/register/").status_code, 404)


class CategoryMigrationTests(TransactionTestCase):
    """La migración registra categorías sin alterar las tareas existentes."""

    migrate_from = [("todos", "0003_todotask_user_required")]
    migrate_to = [("todos", "0004_category")]

    def setUp(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps

        UserModel = old_apps.get_model("auth", "User")
        OldTodoTask = old_apps.get_model("todos", "TodoTask")

        self.user = UserModel.objects.create(username="legacy_user")
        self.task_ids = [
            OldTodoTask.objects.create(
                user_id=self.user.id, title="Uno", category="Trabajo"
            ).id,
            OldTodoTask.objects.create(
                user_id=self.user.id, title="Dos", category=" trabajo "
            ).id,
            OldTodoTask.objects.create(
                user_id=self.user.id, title="Tres", category="Personal"
            ).id,
        ]

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_migration_preserves_tasks_and_seeds_categories(self):
        apps = MigrationExecutor(connection).loader.project_state(
            self.migrate_to
        ).apps
        TodoTaskModel = apps.get_model("todos", "TodoTask")
        CategoryModel = apps.get_model("todos", "Category")

        self.assertEqual(
            list(
                TodoTaskModel.objects.filter(id__in=self.task_ids)
                .order_by("id")
                .values_list("category", flat=True)
            ),
            ["Trabajo", " trabajo ", "Personal"],
        )
        self.assertEqual(
            CategoryModel.objects.filter(user_id=self.user.id).count(), 2
        )

    def test_migration_reversal_keeps_task_data(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        apps = executor.loader.project_state(self.migrate_from).apps
        TodoTaskModel = apps.get_model("todos", "TodoTask")

        self.assertEqual(
            TodoTaskModel.objects.filter(id__in=self.task_ids).count(), 3
        )
        self.assertEqual(
            list(
                TodoTaskModel.objects.filter(id__in=self.task_ids)
                .order_by("id")
                .values_list("category", flat=True)
            ),
            ["Trabajo", " trabajo ", "Personal"],
        )


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    SESSION_ENGINE="django.contrib.sessions.backends.db",
)
class SessionExpiryTests(TestCase):
    """La sesión caduca por inactividad y no sobrevive al cierre del navegador."""

    def setUp(self):
        self.user = User.objects.create_user("carol", password="Passw0rd!123")

    def test_expired_session_redirects_to_login(self):
        self.client.force_login(self.user)
        session_key = self.client.session.session_key
        Session.objects.filter(session_key=session_key).update(
            expire_date=timezone.now() - timedelta(seconds=1)
        )

        response = self.client.get(reverse("index"))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")))

    def test_active_request_renews_session_expiry(self):
        self.client.force_login(self.user)
        session_key = self.client.session.session_key
        Session.objects.filter(session_key=session_key).update(
            expire_date=timezone.now() + timedelta(minutes=1)
        )

        self.client.get(reverse("index"))

        expire_date = Session.objects.get(session_key=session_key).expire_date
        self.assertGreater(expire_date, timezone.now() + timedelta(hours=7))

    def test_session_cookie_does_not_persist_after_browser_close(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("index"))

        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertFalse(cookie["max-age"])
        self.assertFalse(cookie["expires"])


class UIThemeAndMessagesTests(TestCase):
    """Pruebas de la capa de UI: versión, tema oscuro y notificaciones."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("ui_user", password="Passw0rd!123")

    def test_app_version_is_exposed_to_templates(self):
        self.assertEqual(settings.APP_VERSION, "1.3.0")
        self.client.force_login(self.user)

        response = self.client.get(reverse("index"))

        self.assertContains(response, f"v{settings.APP_VERSION}")
        self.assertNotContains(response, "Django 5 • PythonAnywhere Ready")
        self.assertEqual(response.context["APP_VERSION"], settings.APP_VERSION)

    def test_auth_pages_include_theme_toggle_and_version(self):
        login_response = self.client.get(reverse("login"))
        self.assertContains(login_response, "data-theme-toggle")
        self.assertContains(login_response, f"v{settings.APP_VERSION}")

        self.client.force_login(self.user)
        account_response = self.client.get(reverse("account"))
        self.assertContains(account_response, "data-theme-toggle")
        self.assertContains(account_response, f"v{settings.APP_VERSION}")

    def test_success_message_autohides_after_five_seconds(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("create_todo"),
            {"title": "Tarea UI", "priority": "media", "category": "General"},
            follow=True,
        )

        self.assertContains(response, "Tarea creada exitosamente.")
        self.assertContains(response, 'data-autohide="5000"')
        self.assertContains(response, "Cerrar notificación")

    def test_error_message_autohides_after_ten_seconds(self):
        response = self.client.post(
            reverse("login"),
            {"username": "ui_user", "password": "incorrecta"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Usuario o contraseña incorrectos.")
        self.assertContains(response, 'data-autohide="10000"')
        self.assertContains(response, 'role="alert"')


class LoginRateLimitTests(TestCase):
    """Límite de intentos fallidos de inicio de sesión (usuario e IP)."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("rate_user", password="Passw0rd!123")

    def tearDown(self):
        cache.clear()

    def test_user_is_blocked_after_five_failures(self):
        for _ in range(5):
            response = self.client.post(
                reverse("login"),
                {"username": "rate_user", "password": "incorrecta"},
            )
            self.assertEqual(response.status_code, 200)

        blocked = self.client.post(
            reverse("login"),
            {"username": "rate_user", "password": "Passw0rd!123"},
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked["Retry-After"]), 0)
        self.assertContains(
            blocked, "Demasiados intentos de inicio de sesión", status_code=429
        )
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_ip_is_blocked_after_ten_failures_across_usernames(self):
        for index in range(10):
            response = self.client.post(
                reverse("login"),
                {"username": f"fantasma_{index}", "password": "incorrecta"},
            )
            self.assertEqual(response.status_code, 200)

        blocked = self.client.post(
            reverse("login"),
            {"username": "rate_user", "password": "Passw0rd!123"},
        )
        self.assertEqual(blocked.status_code, 429)

    def test_successful_login_clears_failure_counters(self):
        for _ in range(4):
            self.client.post(
                reverse("login"),
                {"username": "rate_user", "password": "incorrecta"},
            )
        success = self.client.post(
            reverse("login"),
            {"username": "rate_user", "password": "Passw0rd!123"},
        )
        self.assertEqual(success.status_code, 302)

        fresh = Client()
        for _ in range(4):
            response = fresh.post(
                reverse("login"),
                {"username": "rate_user", "password": "incorrecta"},
            )
            self.assertEqual(response.status_code, 200)


class Product130Tests(TestCase):
    """Cuenta, páginas legales, salud, metadatos y retirada de calendario/registro."""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp(prefix="taskpilot_test_")
        self.settings_override = override_settings(
            MEDIA_ROOT=self.media_dir,
            PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        cache.clear()
        self.user = User.objects.create_user(
            "cuenta_user", password="Passw0rd!123", email="viejo@example.com"
        )
        self.other = User.objects.create_user("otro_user", password="Passw0rd!123")

    def tearDown(self):
        cache.clear()

    def _upload_image(self, name="foto.png"):
        buffer = BytesIO()
        Image.new("RGB", (16, 16), color="red").save(buffer, format="PNG")
        return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")

    def test_removed_calendar_and_register_routes_return_404(self):
        self.client.force_login(self.user)
        for url in (
            "/register/",
            "/calendar/token/regenerate/",
            "/calendar/cualquier-token.ics",
        ):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post("/calendar/token/regenerate/").status_code, 404)
        self.assertEqual(self.client.post("/register/").status_code, 404)

    def test_healthz_ok_and_no_store(self):
        response = self.client.get(reverse("healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(self.client.head(reverse("healthz")).status_code, 200)
        self.assertEqual(self.client.post(reverse("healthz")).status_code, 405)

    def test_legal_pages_render_with_optional_contact_email(self):
        for name, title in (
            ("privacy", "Política de Privacidad"),
            ("terms", "Términos y Condiciones"),
        ):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, title)
            self.assertContains(response, reverse("privacy"))
            self.assertContains(response, reverse("terms"))
            self.assertContains(response, f"v{settings.APP_VERSION}")

        with override_settings(CONTACT_EMAIL="soporte@example.com"):
            response = self.client.get(reverse("privacy"))
            self.assertContains(response, "mailto:soporte@example.com")

    def test_favicon_and_metadata_present(self):
        favicon = self.client.get("/favicon.ico")
        self.assertIn(favicon.status_code, (301, 302))
        self.assertTrue(favicon["Location"].endswith("/static/todos/favicon.ico"))

        login_page = self.client.get(reverse("login"))
        self.assertContains(login_page, 'rel="icon"')
        self.assertContains(login_page, 'name="theme-color"')

    def test_account_requires_authentication(self):
        for name in ("account", "account_export"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.url.startswith(reverse("login")))
        for name in (
            "account_password",
            "account_email",
            "account_delete",
        ):
            response = self.client.post(reverse(name))
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.url.startswith(reverse("login")))

    def test_password_change_keeps_current_session_and_closes_others(self):
        other_client = Client()
        other_client.force_login(self.user)
        self.assertEqual(other_client.get(reverse("index")).status_code, 200)

        self.client.force_login(self.user)
        wrong = self.client.post(
            reverse("account_password"),
            {
                "old_password": "incorrecta",
                "new_password1": "NuevaClave!456",
                "new_password2": "NuevaClave!456",
            },
            follow=True,
        )
        self.assertContains(wrong, "contraseña actual")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Passw0rd!123"))

        changed = self.client.post(
            reverse("account_password"),
            {
                "old_password": "Passw0rd!123",
                "new_password1": "NuevaClave!456",
                "new_password2": "NuevaClave!456",
            },
            follow=True,
        )
        self.assertEqual(changed.status_code, 200)
        self.assertContains(changed, "Contraseña actualizada correctamente.")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NuevaClave!456"))
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)

        other_after = other_client.get(reverse("index"))
        self.assertEqual(other_after.status_code, 302)
        self.assertTrue(other_after.url.startswith(reverse("login")))

    def test_email_update_validates_format_and_uniqueness(self):
        self.client.force_login(self.user)

        invalid = self.client.post(
            reverse("account_email"), {"email": "no-es-correo"}, follow=True
        )
        self.assertContains(invalid, "Introduce un correo electrónico válido.")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "viejo@example.com")

        self.other.email = "ocupado@example.com"
        self.other.save(update_fields=["email"])
        duplicate = self.client.post(
            reverse("account_email"), {"email": "OCUPADO@example.com"}, follow=True
        )
        self.assertContains(duplicate, "Ese correo electrónico ya está en uso.")

        valid = self.client.post(
            reverse("account_email"), {"email": " Nuevo@Example.com "}, follow=True
        )
        self.assertContains(valid, "Correo electrónico actualizado.")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "nuevo@example.com")

        cleared = self.client.post(
            reverse("account_email"), {"email": ""}, follow=True
        )
        self.assertContains(cleared, "Correo electrónico actualizado.")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "")

    def test_export_includes_only_own_tasks_as_json_attachment(self):
        todo = TodoTask.objects.create(
            user=self.user,
            title="Tarea propia",
            description="Detalle",
            priority="alta",
            category="Trabajo",
        )
        TodoTask.objects.create(user=self.other, title="Tarea ajena")
        self.client.force_login(self.user)

        response = self.client.get(reverse("account_export"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"], "application/json; charset=utf-8"
        )
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "no-store")
        payload = json.loads(response.content.decode("utf-8"))
        self.assertEqual(payload["username"], "cuenta_user")
        self.assertEqual([task["id"] for task in payload["tasks"]], [todo.id])
        self.assertEqual(payload["tasks"][0]["title"], "Tarea propia")

    def test_delete_account_requires_password_and_username(self):
        self.client.force_login(self.user)

        wrong_password = self.client.post(
            reverse("account_delete"),
            {"password": "incorrecta", "confirm_username": "cuenta_user"},
            follow=True,
        )
        self.assertContains(wrong_password, "La contraseña actual no es correcta.")
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

        wrong_name = self.client.post(
            reverse("account_delete"),
            {"password": "Passw0rd!123", "confirm_username": "otro"},
            follow=True,
        )
        self.assertContains(wrong_name, "Escribe tu nombre de usuario exactamente")
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_delete_account_removes_tasks_images_and_sessions(self):
        task = TodoTask.objects.create(
            user=self.user,
            title="Con imagen",
            priority="media",
            category="General",
            image=self._upload_image(),
        )
        image_path = task.image.path
        self.assertTrue(os.path.exists(image_path))
        other_task = TodoTask.objects.create(user=self.other, title="No tocar")

        session_client = Client()
        session_client.force_login(self.user)
        other_session_key = session_client.session.session_key
        self.client.force_login(self.user)
        current_session_key = self.client.session.session_key
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("account_delete"),
                {"password": "Passw0rd!123", "confirm_username": "cuenta_user"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("login"))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(TodoTask.objects.filter(pk=task.pk).exists())
        self.assertFalse(os.path.exists(image_path))
        self.assertTrue(TodoTask.objects.filter(pk=other_task.pk).exists())
        self.assertFalse(
            Session.objects.filter(session_key=other_session_key).exists()
        )
        self.assertFalse(
            Session.objects.filter(session_key=current_session_key).exists()
        )
        expired = session_client.get(reverse("index"))
        self.assertEqual(expired.status_code, 302)
        self.assertTrue(expired.url.startswith(reverse("login")))
        self.assertEqual(
            self.client.get(reverse("account")).status_code, 302
        )


class MediaBackupTests(TestCase):
    """El respaldo de imágenes del despliegue empaqueta, verifica y rota."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="taskpilot_backup_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.media = os.path.join(self.tmp, "media")
        self.backups = os.path.join(self.tmp, "backups")
        os.makedirs(os.path.join(self.media, "task_images"))
        with open(os.path.join(self.media, "task_images", "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("hola")
        os.makedirs(self.backups)

    def test_backup_media_creates_verified_archive_and_rotates(self):
        import logging
        from pathlib import Path

        import deploy_task

        logger = logging.getLogger("test.deploy")
        logger.addHandler(logging.NullHandler())

        archive = deploy_task.backup_media(
            Path(self.media), Path(self.backups), logger
        )
        self.assertIsNotNone(archive)
        self.assertTrue(archive.exists())
        self.assertTrue(archive.name.startswith("media_"))
        self.assertTrue(archive.name.endswith(".tar.gz"))
        with tarfile.open(archive, "r:gz") as bundle:
            names = bundle.getnames()
        self.assertIn("media/task_images/a.txt", names)

        for index in range(5):
            dummy = Path(self.backups) / f"media_2026010{index}T000000Z.tar.gz"
            dummy.write_bytes(b"x")
        deploy_task.rotate_media_backups(
            Path(self.backups), deploy_task.BACKUPS_TO_KEEP, logger
        )
        remaining = sorted(p.name for p in Path(self.backups).glob("media_*.tar.gz"))
        self.assertEqual(len(remaining), deploy_task.BACKUPS_TO_KEEP)
        self.assertIn(archive.name, remaining)

    def test_backup_media_skips_empty_or_missing_directory(self):
        import logging
        from pathlib import Path

        import deploy_task

        logger = logging.getLogger("test.deploy.empty")
        logger.addHandler(logging.NullHandler())
        empty_media = Path(self.tmp) / "empty"
        empty_media.mkdir()
        self.assertIsNone(
            deploy_task.backup_media(empty_media, Path(self.backups), logger)
        )
        self.assertIsNone(
            deploy_task.backup_media(
                Path(self.tmp) / "missing", Path(self.backups), logger
            )
        )


class ExternalBackupHelpersTests(TestCase):
    """Utilidades del script local de respaldo externo."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="taskpilot_external_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dir = Path(self.tmp)

    def test_parse_names_and_select_latest(self):
        from scripts.download_backup import parse_backup_names, select_latest

        names = parse_backup_names(
            [
                {"name": "db_20260101T000000Z.sqlite3", "type": "file"},
                {"name": "db_20261230T090000Z.sqlite3", "type": "file"},
                {"name": "media_20261230T090000Z.tar.gz", "type": "file"},
                {"name": "last_ci_ok_sha", "type": "file"},
            ]
        )
        self.assertEqual(
            select_latest(names),
            ("db_20261230T090000Z.sqlite3", "media_20261230T090000Z.tar.gz"),
        )
        self.assertEqual(select_latest(["last_ci_ok_sha"]), (None, None))

    def test_validators_accept_valid_files_and_reject_corrupt_ones(self):
        import sqlite3

        from scripts.download_backup import (
            BackupError,
            validate_media_backup,
            validate_sqlite_backup,
        )

        db_path = self.dir / "db_ok.sqlite3"
        connection = sqlite3.connect(db_path)
        connection.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        connection.commit()
        connection.close()
        validate_sqlite_backup(db_path)

        corrupt_db = self.dir / "db_bad.sqlite3"
        corrupt_db.write_bytes(b"esto no es sqlite")
        with self.assertRaises(BackupError):
            validate_sqlite_backup(corrupt_db)

        good_tar = self.dir / "media_ok.tar.gz"
        with tarfile.open(good_tar, "w:gz") as archive:
            source = self.dir / "foto.txt"
            source.write_text("hola", encoding="utf-8")
            archive.add(source, arcname="media/foto.txt")
        validate_media_backup(good_tar)

        bad_tar = self.dir / "media_bad.tar.gz"
        bad_tar.write_bytes(b"no es un tar")
        with self.assertRaises(BackupError):
            validate_media_backup(bad_tar)

    def test_rotate_local_keeps_newest_per_type(self):
        from scripts.download_backup import rotate_local

        for index in range(5):
            (self.dir / f"db_2026010{index}T000000Z.sqlite3").write_bytes(b"x")
            (self.dir / f"media_2026010{index}T000000Z.tar.gz").write_bytes(b"x")
        removed = rotate_local(self.dir, keep=3)
        self.assertEqual(len(removed), 4)
        self.assertEqual(len(list(self.dir.glob("db_*.sqlite3"))), 3)
        self.assertEqual(len(list(self.dir.glob("media_*.tar.gz"))), 3)
        self.assertTrue((self.dir / "db_20260104T000000Z.sqlite3").exists())
