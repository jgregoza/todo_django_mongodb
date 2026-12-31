"""Límite de intentos fallidos de inicio de sesión con la caché de Django.

Solo se cuentan los intentos fallidos: un login correcto limpia los contadores
del usuario y de la IP. Con la caché local de un único worker de PythonAnywhere
el control es fiable; si algún día hay varios procesos, cada uno llevaría su
propia cuenta.
"""

from django.core.cache import cache

LOGIN_IP_LIMIT = 10
LOGIN_IP_WINDOW = 5 * 60
LOGIN_USER_LIMIT = 5
LOGIN_USER_WINDOW = 15 * 60

_KEY_PREFIX = "ratelimit:login"


def _client_ip(request):
    """IP del cliente según el servidor (sin confiar en cabeceras reenviables)."""
    return request.META.get("REMOTE_ADDR") or "desconocida"


def _ip_key(request):
    return f"{_KEY_PREFIX}:ip:{_client_ip(request)}"


def _user_key(username):
    return f"{_KEY_PREFIX}:user:{(username or '').strip().casefold()}"


def _record(key, window):
    if cache.add(key, 1, timeout=window):
        return
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window)


def _limit_reached(key, limit):
    return (cache.get(key) or 0) >= limit


def login_throttle_seconds(request, username):
    """Devuelve los segundos de bloqueo si se superó el límite; 0 si puede continuar."""
    if _limit_reached(_ip_key(request), LOGIN_IP_LIMIT):
        return LOGIN_IP_WINDOW
    if username and _limit_reached(_user_key(username), LOGIN_USER_LIMIT):
        return LOGIN_USER_WINDOW
    return 0


def record_login_failure(request, username):
    """Suma un intento fallido para la IP y, si existe, para el usuario."""
    _record(_ip_key(request), LOGIN_IP_WINDOW)
    if username:
        _record(_user_key(username), LOGIN_USER_WINDOW)


def clear_login_failures(request, username):
    """Limpia los contadores tras un inicio de sesión correcto."""
    cache.delete(_ip_key(request))
    if username:
        cache.delete(_user_key(username))
