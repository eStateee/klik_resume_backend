from django.conf import settings
from django.utils.crypto import constant_time_compare
from rest_framework.permissions import BasePermission

class IsTutor(BasePermission):
    def has_permission(self, request, view):
        return bool(request.auth and request.auth.get('role') == 'tutor')

class IsManager(BasePermission):
    def has_permission(self, request, view):
        return bool(request.auth and request.auth.get('role') == 'manager')

class IsSeniorTutorOrManager(BasePermission):
    def has_permission(self, request, view):
        if not request.auth:
            return False
        role = request.auth.get('role')
        is_senior = request.auth.get('is_senior')
        
        if role == 'manager':
            return True
        if role == 'tutor' and is_senior:
            return True
        return False


class HasServiceToken(BasePermission):
    """
    Доступ для веб-сервиса бота: заголовок X-Service-Token должен совпасть с
    BOT_SERVICE_TOKEN. Если токен на платформе не задан, запрос отклоняется
    всегда — иначе пустой заголовок «совпал» бы с пустой настройкой.
    """

    message = "Неверный или отсутствующий сервисный токен."

    def has_permission(self, request, view):
        expected = settings.BOT_SERVICE_TOKEN
        if not expected:
            return False
        return constant_time_compare(request.headers.get('X-Service-Token', ''), expected)
