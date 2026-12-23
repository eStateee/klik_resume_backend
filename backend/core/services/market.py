"""
Заказы KLiKмаркета: какие заказы видны, счётчики групп, приём из бота, выдача.

Правило видимости живёт только здесь (visible_orders / comment_is_visible) и
используется и в счётчиках групп, и в списке заказов — иначе «выдано 5/8»
разойдётся с тем, что сотрудник видит внутри группы.
"""

import logging
from collections import defaultdict
from datetime import datetime, time

from django.db import transaction
from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from core.models import (
    Manager,
    MarketComment,
    MarketOrder,
    MarketOrderItem,
    MarketWave,
    Student,
    TutorProfile,
)

logger = logging.getLogger("core")

# Результат приёма заказа от бота
ORDER_CREATED = "created"
ORDER_UPDATED = "updated"
ORDER_IGNORED = "ignored"


# ---------------------------------------------------------------------------
# Волны и видимость
# ---------------------------------------------------------------------------


def day_start(day):
    """Начало календарного дня в часовом поясе проекта."""
    return timezone.make_aware(datetime.combine(day, time.min))


def current_wave_start():
    """
    Момент начала текущей волны или None, если ни одна волна ещё не началась.
    Текущая волна — последняя, чья дата начала уже наступила.
    """
    starts_on = (
        MarketWave.objects.filter(starts_on__lte=timezone.localdate())
        .order_by("-starts_on")
        .values_list("starts_on", flat=True)
        .first()
    )
    return day_start(starts_on) if starts_on else None


def visible_orders(wave_start):
    """
    Заказы, которые видит сотрудник. Неотменённый заказ виден, если он:
    - ещё не выдан (в том числе из прошлых волн);
    - или оформлен в текущей волне;
    - или выдан во время текущей волны — иначе старый заказ исчезал бы сразу
      после отметки, и счётчик падал бы вместо роста.

    Пока волн нет (wave_start=None), видны все неотменённые заказы.
    """
    orders = MarketOrder.objects.filter(is_cancelled=False)
    if wave_start is None:
        return orders
    return orders.filter(
        Q(is_issued=False)
        | Q(ordered_at__gte=wave_start)
        | Q(issued_at__gte=wave_start)
    )


def comment_is_visible(comment, orders, wave_start):
    """
    Комментарий прошлой волны виден, пока у ребёнка виден хотя бы один заказ,
    оформленный до начала текущей волны. orders — видимые заказы ребёнка.
    """
    if wave_start is None or comment.updated_at >= wave_start:
        return True
    return any(order.ordered_at < wave_start for order in orders)


# ---------------------------------------------------------------------------
# Чтение
# ---------------------------------------------------------------------------


def annotate_group_order_counts(groups):
    """
    Добавляет к queryset групп orders_total_count и orders_issued_count.

    Считаются дети, а не заказы: ребёнок «выдан», когда выданы все его видимые
    заказы. Подзапросы, а не join, чтобы не размножить строки под
    Count(distinct) остальных счётчиков и не делать запрос на каждую группу.
    """
    orders = visible_orders(current_wave_start()).filter(
        student_crm_id=OuterRef("student_crm_id")
    )
    with_orders = Student.objects.filter(Exists(orders), group=OuterRef("pk"))
    fully_issued = with_orders.filter(~Exists(orders.filter(is_issued=False)))

    def count_children(students):
        return Coalesce(
            Subquery(
                students.order_by()
                .values("group")
                .annotate(cnt=Count("pk"))
                .values("cnt"),
                output_field=IntegerField(),
            ),
            0,
        )

    return groups.annotate(
        orders_total_count=count_children(with_orders),
        orders_issued_count=count_children(fully_issued),
    )


def group_order_rows(group):
    """
    Дети группы, у которых есть видимые заказы: по одному элементу на ребёнка,
    по ФИО, заказы внутри — по дате. Число запросов не зависит от числа детей.
    """
    wave_start = current_wave_start()
    crm_ids = group.students.order_by().values("student_crm_id")

    orders_by_student = defaultdict(list)
    orders = (
        visible_orders(wave_start)
        .filter(student_crm_id__in=crm_ids)
        .order_by("ordered_at", "id")
        .prefetch_related("items")
    )
    for order in orders:
        orders_by_student[order.student_crm_id].append(order)

    comments = {
        comment.student_crm_id: comment
        for comment in MarketComment.objects.filter(student_crm_id__in=crm_ids)
    }

    rows = []
    for student in group.students.order_by("student_name", "pk"):
        student_orders = orders_by_student.get(student.student_crm_id)
        if not student_orders:
            continue
        comment = comments.get(student.student_crm_id)
        show_comment = comment is not None and comment_is_visible(
            comment, student_orders, wave_start
        )
        rows.append(
            {
                "student": student.pk,
                "student_crm_id": student.student_crm_id,
                "student_name": student.student_name,
                "total_sum": sum(order.total_sum for order in student_orders),
                "is_issued": all(order.is_issued for order in student_orders),
                "comment": comment.text if show_comment else "",
                "orders": student_orders,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# Запись
# ---------------------------------------------------------------------------


def staff_signature(user):
    """Имя и роль сотрудника текстом — переживают удаление его учётной записи."""
    if isinstance(user, Manager):
        return user.name, "Старший менеджер" if user.is_senior else "Менеджер"
    if isinstance(user, TutorProfile):
        return user.tutor_name, "Старший тьютор" if user.is_senior else "Тьютор"
    return str(user), "Администратор"


def set_order_issued(order, is_issued, user):
    """
    Отмечает или снимает выдачу. Повторная отметка ничего не меняет, поэтому
    дата и автор первой выдачи не сдвигаются. Заказ должен быть заблокирован
    вызывающим кодом (select_for_update).
    """
    if order.is_issued == is_issued:
        return order

    order.is_issued = is_issued
    if is_issued:
        order.issued_at = timezone.now()
        order.issued_by_name, order.issued_by_role = staff_signature(user)
    else:
        order.issued_at = None
        order.issued_by_name = order.issued_by_role = ""

    # Только поля выдачи: состав и ревизию меняет исключительно бот
    order.save(
        update_fields=[
            "is_issued", "issued_at", "issued_by_name", "issued_by_role", "updated_at",
        ]
    )
    return order


def save_comment(student_crm_id, text, user):
    """Записывает единственный комментарий ребёнка; пустой текст стирает его."""
    author_name, author_role = staff_signature(user)
    comment, _ = MarketComment.objects.update_or_create(
        student_crm_id=student_crm_id,
        defaults={"text": text, "author_name": author_name, "author_role": author_role},
    )
    return comment


@transaction.atomic
def upsert_order(external_id, data):
    """
    Принимает заказ от бота целиком. Возвращает (заказ, результат).

    Ревизия не новее сохранённой ничего не меняет: так и повторная отправка,
    и запоздавший старый запрос безопасны. Статус выдачи не трогаем никогда.

    Параллельные запросы с одним external_id: проигравший INSERT ждёт на
    уникальном индексе, get_or_create ловит IntegrityError и перечитывает
    строку уже с блокировкой, после чего ревизии сравниваются как обычно.
    """
    fields = {key: value for key, value in data.items() if key != "items"}
    items = data["items"]
    fields["total_sum"] = sum(item["quantity"] * item["price"] for item in items)

    order, created = MarketOrder.objects.select_for_update().get_or_create(
        external_id=external_id, defaults=fields
    )
    if not created:
        if fields["revision"] <= order.revision:
            logger.info(
                "upsert_order: заказ %s, ревизия %s не новее сохранённой %s — пропущена",
                external_id, fields["revision"], order.revision,
            )
            return order, ORDER_IGNORED

        for name, value in fields.items():
            setattr(order, name, value)
        order.save(update_fields=[*fields, "updated_at"])
        order.items.all().delete()

    MarketOrderItem.objects.bulk_create(
        MarketOrderItem(order=order, **item) for item in items
    )
    return order, ORDER_CREATED if created else ORDER_UPDATED
