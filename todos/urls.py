from django.urls import path

from . import views

urlpatterns = [
    # UI Web endpoints
    path("", views.index_view, name="index"),
    path("todos/create/", views.create_todo_view, name="create_todo"),
    path("todos/<int:todo_id>/toggle/", views.toggle_todo_view, name="toggle_todo"),
    path("todos/<int:todo_id>/update/", views.update_todo_view, name="update_todo"),
    path("todos/<int:todo_id>/delete/", views.delete_todo_view, name="delete_todo"),
    path("todos/<int:todo_id>/image/", views.todo_image, name="todo_image"),

    # Autenticación y cuenta (registro solo por invitación desde el admin)
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("cuenta/", views.account_view, name="account"),
    path("cuenta/password/", views.account_password_view, name="account_password"),
    path("cuenta/email/", views.account_email_view, name="account_email"),
    path("cuenta/exportar/", views.account_export_view, name="account_export"),
    path("cuenta/eliminar/", views.account_delete_view, name="account_delete"),

    # Legal y salud
    path("privacidad/", views.privacy_view, name="privacy"),
    path("terminos/", views.terms_view, name="terms"),
    path("healthz/", views.healthz_view, name="healthz"),

    # REST API endpoints (compatibilidad sin prefijo de versión)
    path("api/todos/", views.api_todos, name="api_todos"),
    path("api/todos/stats/", views.api_stats, name="api_stats"),
    path("api/todos/<int:todo_id>/", views.api_todo_detail, name="api_todo_detail"),
    path("api/todos/<int:todo_id>/toggle/", views.api_toggle_todo, name="api_toggle_todo"),

    # REST API v1 endpoints
    path("api/v1/todos/", views.api_todos, name="api_v1_todos"),
    path("api/v1/todos/stats/", views.api_stats, name="api_v1_stats"),
    path("api/v1/todos/<int:todo_id>/", views.api_todo_detail, name="api_v1_todo_detail"),
    path("api/v1/todos/<int:todo_id>/toggle/", views.api_toggle_todo, name="api_v1_toggle_todo"),
]
