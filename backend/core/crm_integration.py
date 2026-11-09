import requests
from typing import Optional, Dict, Any
from datetime import datetime, date
from django.conf import settings
from core.models import TutorProfile
from django.core.cache import cache
import logging

logger = logging.getLogger("app_resume")


BASE_HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/58.0.3029.110 Safari/537.36",
    "Accept-Encoding": "gzip, deflate, br",
    "Accept": "application/json, text/plain, */*",
}


def login_to_alfa_crm() -> Optional[str]:
    """
    Авторизация в CRM и получение токена.
    """
    # Попробуем получить токен из Redis через кэш Django
    cached_token = cache.get("crm_auth_token")
    if cached_token:
        return cached_token

    if not settings.CRM_API_URL or not settings.CRM_EMAIL or not settings.CRM_API_KEY:
        return None

    data = {"email": settings.CRM_EMAIL, "api_key": settings.CRM_API_KEY}
    # Remove the "https://" prefix and any trailing slashes to construct the proper URL
    base_url = settings.CRM_API_URL.rstrip("/")
    url = f"{base_url}/v2api/auth/login"

    try:
        response = requests.post(url, headers=BASE_HEADERS, json=data, timeout=30)

        if response.status_code == 200:
            token_data = response.json()
            token = token_data.get("token")

            # Сохраняем токен в Redis на 1 час (3600 секунд)
            if token:
                cache.set("crm_auth_token", token, timeout=3600)
            return token
        else:
            return None
    except requests.exceptions.Timeout:
        logger.error("CRM login request timed out")
        return None
    except requests.exceptions.ConnectionError:
        logger.error("CRM login connection error")
        return None
    except Exception as e:
        logger.error(f"Error during CRM login: {str(e)}")
        return None


def make_authenticated_request(url: str, headers: dict, data: dict = None, params: dict = None):
    """
    Выполняет аутентифицированный запрос к CRM с автоматическим обновлением токена при необходимости
    """
    headers = {**headers}

    try:
        response = requests.post(url, headers=headers, json=data, params=params, timeout=30)
    except requests.exceptions.Timeout:
        logger.error("CRM request timed out")
        raise
    except requests.exceptions.ConnectionError:
        logger.error("CRM request connection error")
        raise

    # Если получили ошибку 401, пробуем обновить токен и повторить запрос
    if response.status_code == 401:
        logger.warning("Received 401 error, refreshing token...")
        clear_crm_auth_token()  # Очищаем просроченный токен
        new_token = login_to_alfa_crm()  # Получаем новый токен
        if not new_token:
            logger.error("Failed to refresh token after 401 error")
            return response  # Возвращаем оригинальный ответ с ошибкой 401

        # Обновляем заголовки с новым токеном
        headers["X-ALFACRM-TOKEN"] = new_token
        try:
            response = requests.post(url, headers=headers, json=data, params=params, timeout=30)  # Повторяем запрос
        except requests.exceptions.Timeout:
            logger.error("CRM request timed out on retry")
            raise
        except requests.exceptions.ConnectionError:
            logger.error("CRM request connection error on retry")
            raise

    return response


def clear_crm_auth_token():
    """
    Удаляет токен аутентификации CRM из Redis
    """
    cache.delete("crm_auth_token")


def get_tutor_data_from_crm(phone: str, branch: str = None) -> Optional[Dict[str, Any]]:
    """
    Get tutor data from external CRM system using the old get_teacher logic
    """
    logger.info(f"Получение данных преподавателя по телефону: {phone}, филиал: {branch}")

    if not branch or not settings.CRM_API_KEY:
        logger.error("Отсутствует филиал или API ключ CRM")
        return None

    # Get token for authentication
    token = login_to_alfa_crm()
    if not token:
        logger.error("Не удалось получить токен аутентификации")
        return None

    # Use the branch from tutor profile to construct the URL
    url = f"{settings.CRM_API_URL}/v2api/{branch}/teacher/index"
    data = {"phone": phone}  # Using ID instead of phone as in the original example

    headers = {**BASE_HEADERS, "X-ALFACRM-TOKEN": token}

    try:
        logger.debug(f"Отправка запроса к CRM: {url}")
        response = make_authenticated_request(url, headers, data)
        response.raise_for_status()
        result = response.json()

        items = result.get("items", [])
        if items:
            logger.info(f"Получены данные преподавателя для телефона {phone}")
            return items[0]
        else:
            logger.info(f"Преподаватель с телефоном {phone} не найден")
        return None
    except requests.HTTPError as e:
        logger.error(f"HTTP ошибка при получении данных преподавателя: {str(e)}")
        return None
    except requests.RequestException as e:
        logger.error(f"Ошибка запроса при получении данных преподавателя: {str(e)}")
        return None
    except Exception as e:
        logger.error(f"Неизвестная ошибка при получении данных преподавателя: {str(e)}")
        return None


def get_client_data_from_crm(student_crm_id: str, branch: str = None) -> Optional[Dict[str, Any]]:
    """
    Get client data from external CRM system using the old find_client_by_id logic
    """
    logger.info(f"Получение данных клиента по ID: {student_crm_id}, филиал: {branch}")

    if not branch or not settings.CRM_API_KEY:
        logger.error("Отсутствует филиал или API ключ CRM")
        return None

    # Get token for authentication
    token = login_to_alfa_crm()
    if not token:
        logger.error("Не удалось получить токен аутентификации")
        return None

    # Use the branch from tutor profile to construct the URL
    url = f"{settings.CRM_API_URL}/v2api/{branch}/customer/index"
    # Using the logic from find_client_by_id function
    data = {"id": student_crm_id, "is_study": 2, "page": 0}  # 1 - clients, 0 - leads, 2 - all

    headers = {**BASE_HEADERS, "X-ALFACRM-TOKEN": token}

    try:
        logger.debug(f"Отправка запроса к CRM: {url}")
        response = make_authenticated_request(url, headers, data)
        response.raise_for_status()
        result = response.json()

        # Check if response has items
        clients = result.get("items", [])

        if not clients:
            logger.info(f"Клиент с ID {student_crm_id} не найден")
            return None

        if len(clients) > 1:
            logger.warning(f"Найдено несколько клиентов с ID {student_crm_id}, возвращаем первого")
            # Return the first client if multiple found
            pass

        logger.info(f"Получены данные клиента для ID {student_crm_id}")
        return clients[0]
    except requests.HTTPError as e:
        logger.error(f"HTTP ошибка при получении данных клиента: {str(e)}")
        return None
    except requests.RequestException as e:
        logger.error(f"Ошибка запроса при получении данных клиента: {str(e)}")
        return None
    except Exception as e:
        logger.error(f"Неизвестная ошибка при получении данных клиента: {str(e)}")
        return None


def get_tutor_groups_from_crm(tutor_crm_id: str, branch: str = None) -> Optional[Dict[str, Any]]:
    """
    Get tutor groups from external CRM system using the old get_teacher_groups logic
    """
    logger.info(f"Получение групп преподавателя с ID: {tutor_crm_id}, филиал: {branch}")

    if not branch or not settings.CRM_API_KEY:
        logger.error("Отсутствует филиал или API ключ CRM")
        return None

    # Get token for authentication
    token = login_to_alfa_crm()
    if not token:
        logger.error("Не удалось получить токен аутентификации")
        return None

    url = f"{settings.CRM_API_URL}/v2api/{branch}/group/index"
    data = {"teacher_id": tutor_crm_id}

    headers = {**BASE_HEADERS, "X-ALFACRM-TOKEN": token}

    try:
        logger.debug(f"Отправка запроса к CRM: {url}")
        response = make_authenticated_request(url, headers, data)
        response.raise_for_status()
        result = response.json()

        all_groups = result.get("items", [])
        if all_groups:
            teacher_id_int = int(tutor_crm_id) if tutor_crm_id.isdigit() else tutor_crm_id
            filtered_groups = []
            for group in all_groups:
                # Check if the teacher is in this group by looking at the teachers list
                teachers = group.get("teachers", [])
                if any(teacher.get("id") == teacher_id_int for teacher in teachers):
                    filtered_groups.append(group)

            logger.info(f"Найдено {len(filtered_groups)} групп для преподавателя {tutor_crm_id}")
            return filtered_groups
        else:
            logger.info(f"Группы для преподавателя {tutor_crm_id} не найдены")
        return None
    except requests.HTTPError as e:
        logger.error(f"HTTP ошибка при получении групп преподавателя: {str(e)}")
        return None
    except requests.RequestException as e:
        logger.error(f"Ошибка запроса при получении групп преподавателя: {str(e)}")
        return None
    except Exception as e:
        logger.error(f"Неизвестная ошибка при получении групп преподавателя: {str(e)}")
        return None


def get_group_clients_from_crm(group_id: str, branch: str = None) -> Optional[Dict[str, Any]]:
    """
    Get clients in a group from external CRM system using optimized bulk request with pagination
    """
    logger.info(f"Получение клиентов группы с ID: {group_id}, филиал: {branch}")

    if not branch or not settings.CRM_API_KEY:
        logger.error("Отсутствует филиал или API ключ CRM")
        return None

    token = login_to_alfa_crm()
    if not token:
        logger.error("Не удалось получить токен аутентификации")
        return None

    headers = {**BASE_HEADERS, "X-ALFACRM-TOKEN": token}

    try:
        # Шаг 1: Получаем ID всех клиентов в группе с пагинацией
        # cgi/index принимает group_id ТОЛЬКО как query-параметр, не в теле запроса
        cgi_url = f"{settings.CRM_API_URL}/v2api/{branch}/cgi/index"
        customer_ids = []
        page = 0
        today = date.today()

        while True:
            logger.debug(f"Запрос cgi/index: страница {page}, группа {group_id}")
            cgi_response = make_authenticated_request(
                cgi_url, headers, data=None,
                params={"group_id": group_id, "page": page}
            )
            cgi_response.raise_for_status()
            cgi_result = cgi_response.json()

            items = cgi_result.get("items", [])
            if not items:
                break

            for item in items:
                e_date_str = item.get("e_date")
                if e_date_str:
                    e_date_parsed = None
                    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
                        try:
                            e_date_parsed = datetime.strptime(e_date_str, fmt).date()
                            break
                        except ValueError:
                            continue
                    if e_date_parsed and e_date_parsed < today:
                        logger.debug(
                            f"Пропуск клиента {item['customer_id']} в группе {group_id}: "
                            f"e_date={e_date_str} просрочена"
                        )
                        continue
                customer_ids.append(item["customer_id"])

            total = cgi_result.get("total", 0)
            page += 1
            # Остановиться, если получили все записи
            if total > 0 and len(customer_ids) >= total:
                break

        if not customer_ids:
            logger.info(f"Нет клиентов в группе {group_id}")
            return []

        # Шаг 2: Получаем данные всех клиентов с пагинацией (лимит API = 200)
        customers_url = f"{settings.CRM_API_URL}/v2api/{branch}/customer/index"
        clients_dict = {}
        CHUNK_SIZE = 200

        # Запрашиваем по 200 клиентов за раз, чтобы не превысить лимит API
        for i in range(0, len(customer_ids), CHUNK_SIZE):
            chunk = customer_ids[i:i + CHUNK_SIZE]
            customers_data = {"id": chunk, "is_study": 2, "page": 0, "limit": CHUNK_SIZE}

            logger.debug(f"Запрос customer/index: {len(chunk)} клиентов (chunk {i // CHUNK_SIZE + 1})")
            customers_response = make_authenticated_request(customers_url, headers, data=customers_data)
            customers_response.raise_for_status()
            customers_result = customers_response.json()

            for item in customers_result.get("items", []):
                clients_dict[item["id"]] = item

        clients_in_group = []
        for cid in customer_ids:
            client_data = clients_dict.get(cid)
            if client_data:
                client_name = client_data.get("name", "Неизвестный клиент")
                study_start_date = client_data.get("custom_datano")
                branch_ids = client_data.get("branch_ids", [])
            else:
                client_name = "Клиент не найден"
                study_start_date = None
                branch_ids = []

            clients_in_group.append({
                "customer_id": cid,
                "client_name": client_name,
                "custom_datano": study_start_date,
                "branch_ids": branch_ids
            })

        logger.info(f"Получено {len(clients_in_group)} клиентов для группы {group_id}")
        return clients_in_group

    except requests.HTTPError as e:
        logger.error(f"HTTP ошибка при получении клиентов группы: {str(e)}")
        return None
    except requests.RequestException as e:
        logger.error(f"Ошибка запроса при получении клиентов группы: {str(e)}")
        return None
    except Exception as e:
        logger.error(f"Неизвестная ошибка при получении клиентов группы: {str(e)}")
        return None


def get_all_groups() -> Optional[Dict[str, Any]]:
    """
    Get all groups from external CRM system
    """
    logger.info("Получение всех групп из CRM")

    if not settings.CRM_API_KEY:
        logger.error("Отсутствует API ключ CRM")
        return None

    # Get token for authentication
    token = login_to_alfa_crm()
    if not token:
        logger.error("Не удалось получить токен аутентификации")
        return None

    all_items = []
    branches = [1, 2, 3, 4]

    headers = {**BASE_HEADERS, "X-ALFACRM-TOKEN": token}

    for branch in branches:
        page = 0
        branch_items = []

        while True:
            url = f"{settings.CRM_API_URL}/v2api/{branch}/group/index"
            data = {"page": page, "limit": 50}

            try:
                logger.debug(f"Отправка запроса к CRM: {url}")
                response = make_authenticated_request(url, headers, data)
                response.raise_for_status()
                result = response.json()

                items = result.get("items", [])
                if not items:
                    logger.info(f"Нет больше данных для филиала {branch}, страница {page}")
                    break

                branch_items.extend(items)
                total = result.get("total", 0)
                page += 1
                logger.debug(f"Получено {len(items)} групп для филиала {branch}, страница {page}. Итого по филиалу: {len(branch_items)}/{total}")

                # Остановиться, если получили все записи по текущему филиалу
                if total > 0 and len(branch_items) >= total:
                    logger.info(f"Получены все {total} групп для филиала {branch}")
                    break

            except requests.HTTPError as e:
                logger.error(f"HTTP ошибка при получении групп для филиала {branch}: {str(e)}")
                break
            except requests.RequestException as e:
                logger.error(f"Ошибка запроса при получении групп для филиала {branch}: {str(e)}")
                break
            except Exception as e:
                logger.error(f"Неизвестная ошибка при получении групп для филиала {branch}: {str(e)}")
                break

        all_items.extend(branch_items)

    logger.info(f"Всего получено {len(all_items)} групп из всех филиалов")
    return all_items


def get_all_tutors_from_crm(branches: list = None) -> Optional[list]:
    """
    Get all tutors from external CRM system for given branches.
    """
    logger.info("Получение всех тьюторов из CRM")

    if not settings.CRM_API_KEY:
        logger.error("Отсутствует API ключ CRM")
        return None

    # Get token for authentication
    token = login_to_alfa_crm()
    if not token:
        logger.error("Не удалось получить токен аутентификации")
        return None

    if branches:
        branch_ids = [b.branch_crm_id if hasattr(b, 'branch_crm_id') else b for b in branches]
    else:
        branch_ids = [1, 2, 3, 4]

    all_tutors = []
    headers = {**BASE_HEADERS, "X-ALFACRM-TOKEN": token}

    for branch in branch_ids:
        page = 0
        branch_items = []

        while True:
            url = f"{settings.CRM_API_URL}/v2api/{branch}/teacher/index"
            data = {"page": page, "limit": 50}

            try:
                logger.debug(f"Отправка запроса к CRM: {url} (page {page})")
                response = make_authenticated_request(url, headers, data)
                response.raise_for_status()
                result = response.json()

                items = result.get("items", [])
                if not items:
                    logger.info(f"Нет больше данных для филиала {branch}, страница {page}")
                    break

                # Прикрепляем ID филиала, из которого мы получили этого тьютора
                for item in items:
                    item['fetched_branch_crm_id'] = branch
                
                branch_items.extend(items)
                total = result.get("total", 0)
                page += 1
                
                if total > 0 and len(branch_items) >= total:
                    logger.info(f"Получены все {total} тьюторов для филиала {branch}")
                    break

            except requests.HTTPError as e:
                logger.error(f"HTTP ошибка при получении тьюторов для филиала {branch}: {str(e)}")
                break
            except requests.RequestException as e:
                logger.error(f"Ошибка запроса при получении тьюторов для филиала {branch}: {str(e)}")
                break
            except Exception as e:
                logger.error(f"Неизвестная ошибка при получении тьюторов для филиала {branch}: {str(e)}")
                break

        all_tutors.extend(branch_items)

    logger.info(f"Всего получено {len(all_tutors)} тьюторов из всех филиалов")
    return all_tutors


def get_all_locations_from_crm(branches: list = None) -> Optional[list]:
    """
    Получает все локации из CRM для указанных филиалов.
    Эндпоинт: POST /v2api/{branch}/location/index с пустым телом запроса.
    Формат ответа CRM:
        {"total": N, "count": N, "page": 0,
         "items": [{"id": 1, "branch_id": 1, "name": "...", "is_active": 1, "weight": 0}, ...]}
    """
    logger.info("Получение всех локаций из CRM")

    if not settings.CRM_API_KEY:
        logger.error("Отсутствует API ключ CRM")
        return None

    token = login_to_alfa_crm()
    if not token:
        logger.error("Не удалось получить токен аутентификации")
        return None

    if branches:
        branch_ids = [b.branch_crm_id if hasattr(b, 'branch_crm_id') else b for b in branches]
    else:
        branch_ids = [1, 2, 3, 4]

    all_locations = []
    headers = {**BASE_HEADERS, "X-ALFACRM-TOKEN": token}

    for branch in branch_ids:
        url = f"{settings.CRM_API_URL}/v2api/{branch}/location/index"

        try:
            logger.debug(f"Отправка запроса к CRM: {url}")
            response = make_authenticated_request(url, headers, data={})
            response.raise_for_status()
            result = response.json()

            items = result.get("items", [])
            for item in items:
                item['fetched_branch_crm_id'] = branch

            all_locations.extend(items)
            logger.info(f"Получено {len(items)} локаций для филиала {branch}")

        except requests.HTTPError as e:
            logger.error(f"HTTP ошибка при получении локаций для филиала {branch}: {str(e)}")
        except requests.RequestException as e:
            logger.error(f"Ошибка запроса при получении локаций для филиала {branch}: {str(e)}")
        except Exception as e:
            logger.error(f"Неизвестная ошибка при получении локаций для филиала {branch}: {str(e)}")

    logger.info(f"Всего получено {len(all_locations)} локаций из всех филиалов")
    return all_locations
