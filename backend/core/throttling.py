from rest_framework.throttling import AnonRateThrottle


class LoginRateThrottle(AnonRateThrottle):
    """
    Ограничение частоты попыток входа с одного адреса.

    Вход в проекте беспарольный — знание номера телефона даёт полный доступ
    к аккаунту, поэтому перебор номеров нужно ограничивать. Лимит задаётся
    настройкой DEFAULT_THROTTLE_RATES['login'] (переменная THROTTLE_LOGIN).
    """

    scope = "login"


class ParentReviewCreateThrottle(AnonRateThrottle):
    """
    Ограничение частоты отправки отзывов родителями.

    Эндпоинт создания отзыва публичный (родитель заполняет форму без входа),
    поэтому без лимита он открыт для спама. Лимит задаётся настройкой
    DEFAULT_THROTTLE_RATES['review'] (переменная THROTTLE_REVIEW).
    """

    scope = "review"


class PublicResumeThrottle(AnonRateThrottle):
    """
    Ограничение частоты запросов к публичному эндпоинту последнего
    одобренного резюме.

    Эндпоинт вызывает веб-сервис Telegram-бота при открытии карточки ребёнка
    в мини-приложении, поэтому все запросы приходят с одного IP — лимит должен
    быть заметно выше, чем у отзывов. Лимит задаётся настройкой
    DEFAULT_THROTTLE_RATES['resume_public'] (переменная THROTTLE_RESUME_PUBLIC).
    """

    scope = "resume_public"


class IntegrationThrottle(AnonRateThrottle):
    """
    Ограничение частоты запросов сервисной интеграции (приём заказов из бота).

    Все запросы приходят с одного IP — сервера бота, а досылка очереди идёт
    пачкой, поэтому лимит высокий. Задаётся настройкой
    DEFAULT_THROTTLE_RATES['integration'] (переменная THROTTLE_INTEGRATION).
    """

    scope = "integration"
