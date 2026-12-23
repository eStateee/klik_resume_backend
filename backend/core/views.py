import logging

from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from rest_framework import viewsets, status
from rest_framework.exceptions import ValidationError
# Вариант из DRF: нечисловой id даёт 404, а не 500
from rest_framework.generics import get_object_or_404
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q, Subquery, OuterRef
from django.db.models.functions import Coalesce
from django.http import FileResponse, HttpResponseRedirect
from drf_spectacular.utils import extend_schema, OpenApiParameter
from drf_spectacular.types import OpenApiTypes

from .serializers import CustomTokenObtainPairSerializer, CustomTokenRefreshSerializer
from .models import Group, Student, Resume, ParentReview, News, Category, Module, Manager, TutorProfile, Branch, Location, Employee, MarketOrder
from .serializers import (
    GroupSerializer, StudentSerializer, ResumeSerializer, ResumeUpdateSerializer,
    ParentReviewSerializer, NewsSerializer, CategorySerializer,
    CategoryListSerializer, ModuleSerializer, ModuleListSerializer,
    BranchSerializer, LocationSerializer, EmployeeSerializer,
    GroupOrdersSerializer, MarketOrderSerializer, MarketOrderIssueSerializer,
    MarketCommentSerializer, MarketCommentResponseSerializer,
    IntegrationOrderSerializer, IntegrationOrderResultSerializer,
    accessible_module_ids, annotate_student_flags, generate_presigned_url,
    is_privileged_viewer, market_students, resolve_viewer, visible_groups
)
from .permissions import HasServiceToken, IsTutor, IsManager, IsSeniorTutorOrManager
from .pagination import StandardResultsSetPagination
from .throttling import LoginRateThrottle, ParentReviewCreateThrottle, PublicResumeThrottle, IntegrationThrottle
from .services import market

logger = logging.getLogger("core")


class PasswordlessLoginView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    # Вход беспарольный, поэтому перебор номеров телефона ограничиваем по IP
    throttle_classes = [LoginRateThrottle]


@extend_schema(
    summary="Обновление access-токена",
    description=(
        "Выдаёт новый access-токен по refresh-токену. Владелец токена ищется "
        "по клейму `role` в таблице Manager или TutorProfile. Клеймы "
        "(`is_senior`, `branch_id`, `location_id`) перечитываются из БД, "
        "поэтому изменения прав применяются сразу после обновления токена. "
        "Деактивированный или удалённый пользователь получает 401."
    ),
)
class CustomTokenRefreshView(TokenRefreshView):
    serializer_class = CustomTokenRefreshSerializer


class ProfileDetailView(APIView):
    """
    Информация о текущем пользователе (зависит от роли — Manager или TutorProfile).
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        
        if isinstance(user, Manager):
            return Response({
                "id": user.id,
                "role": "manager",
                "name": user.name,
                "phone": user.phone,
                "is_senior": user.is_senior,
                "telegram": user.telegram,
                "location_id": user.location_id,
                "branch_id": user.location.branch_id if user.location else None
            })
        elif isinstance(user, TutorProfile):
            return Response({
                "id": user.id,
                "role": "tutor",
                "tutor_name": user.tutor_name,
                "phone_number": user.phone_number,
                "is_senior": user.is_senior,
                "branch_id": user.branch_id,
                "avatar_url": user.avatar_url,
                "dob": user.dob,
                "note": user.note
            })
        
        return Response({"detail": "Unknown profile type"}, status=status.HTTP_400_BAD_REQUEST)


class GroupViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = GroupSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = visible_groups(self.request)
        # Подзапрос: кол-во студентов, у которых есть резюме и ВСЕ они проверены.
        # Условие resumes__isnull=False обязательно: без него студент с
        # is_added=True и без резюме тоже попадал в «проверенные», хотя
        # StudentSerializer.is_verified для него возвращает False.
        verified_subq = (
            Student.objects.filter(
                group=OuterRef('pk'),
                is_added=True,
                resumes__isnull=False,
            )
            .exclude(resumes__is_verified=False)
            .order_by()
            .values('group')
            .annotate(cnt=Count('id', distinct=True))
            .values('cnt')
        )

        return qs.annotate(
            total_students=Count('students', distinct=True),
            resumes_written_count=Count('students', filter=Q(students__is_added=True), distinct=True),
            resumes_verified_count=Coalesce(Subquery(verified_subq), 0),
        ).order_by('name')

    def paginate_queryset(self, queryset):
        # Счётчики заказов — одним запросом и только для групп этой страницы
        page = super().paginate_queryset(queryset)
        market.attach_group_order_counts(page)
        return page

    def retrieve(self, request, *args, **kwargs):
        group = self.get_object()
        market.attach_group_order_counts([group])
        return Response(self.get_serializer(group).data)

    @extend_schema(
        summary="Получить список групп",
        description=(
            "Возвращает список групп с поддержкой пагинации.\n\n"
            "`orders_total_count` — сколько детей группы имеют заказы KLiKмаркета, "
            "`orders_issued_count` — скольким из них выданы все заказы. "
            "Состав тот же, что в `GET /api/groups/{id}/orders/`.\n\n"
            "**Правила доступа:**\n"
            "- **Старший тьютор / Старший менеджер:** видит ВСЕ группы.\n"
            "- **Менеджер:** видит группы только своего филиала.\n"
            "- **Тьютор:** видит только свои группы."
        )
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="Получить список студентов группы",
        description="Возвращает список всех студентов, привязанных к указанной группе.",
        responses={200: StudentSerializer(many=True)},
    )
    @action(detail=True, methods=['get'])
    def clients(self, request, pk=None):
        group = self.get_object()
        students = annotate_student_flags(group.students.select_related('group__location'))
        serializer = StudentSerializer(students, many=True, context=self.get_serializer_context())
        return Response(serializer.data)

    @extend_schema(
        summary="Получить заказы KLiKмаркета детей группы",
        description=(
            "Один элемент на ребёнка, по ФИО; заказы внутри — по дате. Дети без "
            "заказов не возвращаются, пагинации нет.\n\n"
            "**Какие заказы видны:** неотменённые, если заказ ещё не выдан, "
            "оформлен в текущей волне маркета или выдан во время текущей волны. "
            "Пока волн нет — все неотменённые.\n\n"
            "**Правила доступа** — те же, что у групп; чужая группа — 404."
        ),
        responses={200: GroupOrdersSerializer(many=True)},
    )
    @action(detail=True, methods=['get'], pagination_class=None)
    def orders(self, request, pk=None):
        rows = market.group_order_rows(self.get_object())
        return Response(GroupOrdersSerializer(rows, many=True).data)


class StudentViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = StudentSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        auth = self.request.auth
        if not auth:
            return Student.objects.none()
            
        role = auth.get('role')
        user_id = auth.get('user_id')
        branch_id = auth.get('branch_id')
        is_senior = auth.get('is_senior')
        
        qs = annotate_student_flags(Student.objects.select_related('group__location'))

        if is_senior:
            return qs
        elif role == 'tutor':
            return qs.filter(group__tutor_id=user_id)
        elif role == 'manager':
            return qs.filter(branch_id=branch_id)

        return qs.none()

    @extend_schema(
        summary="Получить список студентов",
        description=(
            "Возвращает список студентов с поддержкой пагинации.\n\n"
            "**Правила доступа:**\n"
            "- **Старший тьютор / Старший менеджер:** видит ВСЕХ студентов.\n"
            "- **Менеджер:** видит студентов только своего филиала.\n"
            "- **Тьютор:** видит только студентов своих групп."
        )
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated, IsSeniorTutorOrManager])
    def all(self, request):
        qs = self.get_queryset()
        serializer = self.get_serializer(qs, many=True)
        return Response(serializer.data)

    @extend_schema(
        summary="Записать комментарий к заказам ребёнка",
        description=(
            "Один комментарий на ребёнка, до 1000 символов; пустая строка стирает "
            "его. `id` — поле `student` из `GET /api/groups/{id}/orders/`.\n\n"
            "**Правила доступа:** старшие — любой ученик; менеджер — ученики и "
            "группы своего филиала; тьютор — ученики своих групп. Чужой — 404."
        ),
        request=MarketCommentSerializer,
        responses={200: MarketCommentResponseSerializer},
    )
    @action(detail=True, methods=['patch'], url_path='order-comment', parser_classes=[JSONParser])
    def order_comment(self, request, pk=None):
        student = get_object_or_404(market_students(request), pk=pk)
        serializer = MarketCommentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        comment = market.save_comment(
            student.student_crm_id, serializer.validated_data['comment'], request.user
        )
        return Response({"student": student.pk, "comment": comment.text})


class MarketOrderViewSet(viewsets.GenericViewSet):
    """PATCH /api/orders/{id}/ — отметить или снять выдачу заказа KLiKмаркета."""
    # Отменённый заказ для сотрудника не существует — на него вернётся 404
    queryset = MarketOrder.objects.filter(is_cancelled=False)
    serializer_class = MarketOrderSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    lookup_value_regex = r'\d+'

    def get_queryset(self):
        return super().get_queryset().filter(
            student_crm_id__in=market_students(self.request).order_by().values('student_crm_id')
        )

    @extend_schema(
        summary="Отметить или снять выдачу заказа",
        description=(
            "Принимает только `is_issued`; остальные поля игнорируются. Дату выдачи "
            "и сотрудника платформа записывает сама, при снятии отметки они "
            "очищаются. Повторная отметка дату не сдвигает.\n\n"
            "**Правила доступа:** старшие — любой заказ; менеджер — ученики и "
            "группы своего филиала; тьютор — ученики своих групп. Чужой или "
            "отменённый заказ — 404."
        ),
        request=MarketOrderIssueSerializer,
        responses={200: MarketOrderSerializer},
    )
    def partial_update(self, request, pk=None):
        serializer = MarketOrderIssueSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            # Блокировка: одновременная отметка не сдвинет issued_at,
            # а пришедшая от бота отмена не потеряется
            order = get_object_or_404(self.get_queryset().select_for_update(), pk=pk)
            market.set_order_issued(order, serializer.validated_data['is_issued'], request.user)
        return Response(self.get_serializer(order).data)


class IntegrationOrderView(APIView):
    """
    PUT /api/integration/orders/{external_id}/ — приём заказа от веб-сервиса бота.
    Закрыт сервисным токеном, а не JWT: у бота нет учётной записи сотрудника.
    """
    authentication_classes = []
    permission_classes = [HasServiceToken]
    throttle_classes = [IntegrationThrottle]
    parser_classes = [JSONParser]

    @extend_schema(
        summary="Принять заказ KLiKмаркета от бота",
        description=(
            "Служебный эндпоинт: бот всегда присылает заказ целиком, состав "
            "заменяется полностью, статус выдачи сохраняется. Ревизия не новее "
            "сохранённой ничего не меняет (`result` = `ignored`).\n\n"
            "Требует заголовок `X-Service-Token` (`BOT_SERVICE_TOKEN`), JWT не нужен; "
            "неверный или не заданный на платформе токен — 403. Частота ограничена "
            "(`THROTTLE_INTEGRATION`). Ученика с таким CRM ID может ещё не быть: "
            "заказ появится в группе после синхронизации."
        ),
        parameters=[
            OpenApiParameter(
                name="X-Service-Token",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.HEADER,
                required=True,
                description="Общий секрет платформы и бота",
            ),
        ],
        request=IntegrationOrderSerializer,
        responses={
            200: IntegrationOrderResultSerializer,
            201: IntegrationOrderResultSerializer,
            400: OpenApiTypes.OBJECT,
            403: OpenApiTypes.OBJECT,
        },
    )
    def put(self, request, external_id):
        serializer = IntegrationOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order, result = market.upsert_order(external_id, serializer.validated_data)
        return Response(
            {"external_id": order.external_id, "revision": order.revision, "result": result},
            status=status.HTTP_201_CREATED if result == market.ORDER_CREATED else status.HTTP_200_OK,
        )


class ResumeViewSet(viewsets.ModelViewSet):
    serializer_class = ResumeSerializer
    pagination_class = StandardResultsSetPagination

    def get_serializer_class(self):
        if self.action in ('update', 'partial_update'):
            return ResumeUpdateSerializer
        return ResumeSerializer

    def get_permissions(self):
        if self.action == 'latest_verified':
            # Публичный эндпоинт для мини-приложения бота (см. latest_verified)
            return [AllowAny()]
        if self.action in ['destroy', 'verify']:
            return [IsAuthenticated(), IsSeniorTutorOrManager()]
        return [IsAuthenticated()]

    def get_queryset(self):
        auth = self.request.auth
        if not auth:
            return Resume.objects.none()
            
        role = auth.get('role')
        user_id = auth.get('user_id')
        branch_id = auth.get('branch_id')
        is_senior = auth.get('is_senior')
        
        if is_senior:
            return Resume.objects.all()
        elif role == 'tutor':
            return Resume.objects.filter(student__group__tutor_id=user_id)
        elif role == 'manager':
            return Resume.objects.filter(student__branch_id=branch_id)
            
        return Resume.objects.none()

    @extend_schema(
        summary="Получить список резюме",
        description=(
            "Возвращает список резюме с поддержкой пагинации.\n\n"
            "**Правила доступа:**\n"
            "- **Старший тьютор / Старший менеджер:** видит ВСЕ резюме.\n"
            "- **Менеджер:** видит резюме только студентов своего филиала.\n"
            "- **Тьютор:** видит резюме только студентов своих групп."
        )
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="Получить список резюме студента",
        description="Возвращает список всех резюме конкретного студента по его CRM ID (`student_crm_id`).",
        parameters=[
            OpenApiParameter(
                name="student_crm_id",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.PATH,
                description="CRM ID студента",
            ),
        ],
        responses={200: ResumeSerializer(many=True)},
    )
    @action(detail=False, methods=['get'], url_path=r'client/(?P<student_crm_id>[^/.]+)')
    def client(self, request, student_crm_id=None):
        if not student_crm_id:
            return Response(
                {"detail": "student_crm_id parameter is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        qs = self.get_queryset().filter(student__student_crm_id=student_crm_id)
        serializer = self.get_serializer(qs, many=True)
        return Response(serializer.data)

    @extend_schema(
        summary="Последнее одобренное резюме студента (публично)",
        description=(
            "Возвращает текст последнего (по дате создания) проверенного резюме "
            "студента по его CRM ID. Используется мини-приложением Telegram-бота, "
            "поэтому доступен **без авторизации**; частота запросов ограничена "
            "(`THROTTLE_RESUME_PUBLIC`).\n\n"
            "Непроверенные резюме не возвращаются никогда. Если проверенного "
            "резюме нет — 404."
        ),
        parameters=[
            OpenApiParameter(
                name="student_crm_id",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=True,
                description="CRM ID студента",
            ),
        ],
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
    )
    @action(
        detail=False,
        methods=['get'],
        url_path='latest-verified',
        permission_classes=[AllowAny],
        authentication_classes=[],
        throttle_classes=[PublicResumeThrottle],
    )
    def latest_verified(self, request):
        student_crm_id = request.query_params.get('student_crm_id', '').strip()
        if not student_crm_id:
            return Response(
                {"detail": "Параметр student_crm_id обязателен."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        resume = (
            Resume.objects
            .filter(student__student_crm_id=student_crm_id, is_verified=True)
            .order_by('-created_at', '-id')
            .first()
        )
        if resume is None:
            return Response(
                {"detail": "Проверенное резюме не найдено."},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response({
            "content": resume.content,
            "created_at": resume.created_at,
            "updated_at": resume.updated_at,
        })

    @action(detail=True, methods=['post'])
    def verify(self, request, pk=None):
        resume = self.get_object()
        resume.is_verified = True
        resume.save(update_fields=['is_verified'])
        return Response({"status": "verified"})


class ParentReviewViewSet(viewsets.ModelViewSet):
    serializer_class = ParentReviewSerializer
    pagination_class = StandardResultsSetPagination
    
    def get_permissions(self):
        if self.action == 'create':
            # Отзыв оставляет родитель — без входа в систему
            return []
        return [IsAuthenticated()]

    def get_throttles(self):
        if self.action == 'create':
            return [ParentReviewCreateThrottle()]
        return super().get_throttles()

    def get_queryset(self):
        qs = ParentReview.objects.none()
        auth = self.request.auth
        
        if auth:
            role = auth.get('role')
            user_id = auth.get('user_id')
            branch_id = auth.get('branch_id')
            is_senior = auth.get('is_senior')
            
            if is_senior:
                qs = ParentReview.objects.all()
            elif role == 'tutor':
                qs = ParentReview.objects.filter(student__group__tutor_id=user_id)
            elif role == 'manager':
                qs = ParentReview.objects.filter(student__branch_id=branch_id)
                
        student_crm_id = self.kwargs.get('student_crm_id')
        if student_crm_id:
            qs = qs.filter(student__student_crm_id=student_crm_id)
            
        return qs

    @extend_schema(
        summary="Получить список отзывов родителей",
        description=(
            "Возвращает список отзывов с поддержкой пагинации.\n\n"
            "**Правила доступа:**\n"
            "- **Старший тьютор / Старший менеджер:** видит ВСЕ отзывы.\n"
            "- **Менеджер:** видит отзывы только студентов своего филиала.\n"
            "- **Тьютор:** видит отзывы только студентов своих групп."
        )
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)


class NewsViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = News.objects.all()  # Ordering in Meta
    serializer_class = NewsSerializer
    permission_classes = [IsAuthenticated]


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Category.objects.filter(is_active=True)
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.action == 'list':
            return CategoryListSerializer
        return CategorySerializer

    @extend_schema(
        summary="Получить список категорий",
        description="Возвращает категории вместе с подкатегориями, БЕЗ модулей и уроков.",
        responses={200: CategoryListSerializer(many=True)},
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="Получить категорию по ID",
        description="Возвращает категорию вместе с подкатегориями, модулями и уроками.",
        responses={200: CategorySerializer},
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)


class ModuleViewSet(viewsets.ReadOnlyModelViewSet):
    """
    GET /api/modules/          — все активные модули, без уроков и без разделения по ролям.
    GET /api/modules/<id>/     — модуль вместе с уроками.
    GET /api/modules/tutor/    — модули, доступные владельцу access-токена.
    """
    queryset = Module.objects.filter(is_active=True)
    serializer_class = ModuleSerializer
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        # В списке уроки не отдаём — только сами модули
        if self.action == 'list':
            return ModuleListSerializer
        return ModuleSerializer

    @extend_schema(
        summary="Получить список модулей",
        description=(
            "Возвращает ВСЕ активные модули без разделения по ролям.\n\n"
            "Уроки в этом эндпоинте **не отдаются** — только сами модули. "
            "Чтобы получить уроки, используйте `GET /api/modules/{id}/` "
            "или `GET /api/modules/tutor/`.\n\n"
            "Поле `is_accessible` показывает, есть ли доступ к модулю у текущего "
            "пользователя: у менеджера и старшего тьютора — всегда `true`, "
            "у обычного тьютора — по наличию активного `TutorModule` либо если "
            "у модуля стоит флаг `is_public` (доступен всем без выдачи доступа)."
        ),
        responses={200: ModuleListSerializer(many=True)},
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="Получить модуль по ID",
        description=(
            "Возвращает модуль вместе с уроками. Доступен всем авторизованным "
            "пользователям без разделения по ролям.\n\n"
            "Уроки отдаются, только если `is_accessible` = `true`, иначе `lessons` пуст."
        ),
        responses={200: ModuleSerializer},
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @extend_schema(
        summary="Получить доступные модули текущего пользователя",
        description=(
            "Пользователь определяется по access-токену, параметры не передаются.\n\n"
            "**Правила выдачи:**\n"
            "- **Менеджер / Старший тьютор:** все активные модули (полный доступ).\n"
            "- **Обычный тьютор:** модули с активным (непросроченным) "
            "доступом `TutorModule`, а также все модули с флагом `is_public=true` "
            "(доступны без выдачи доступа); остальные в ответ не попадают.\n\n"
            "Модули возвращаются вместе с уроками.\n\n"
            "Если доступных модулей нет, возвращается пустой список `[]`."
        ),
        responses={200: ModuleSerializer(many=True)},
    )
    @action(detail=False, methods=['get'], url_path='tutor')
    def my(self, request):
        role, user_id, is_senior = resolve_viewer(request)

        qs = Module.objects.filter(is_active=True).prefetch_related("lessons")
        if not is_privileged_viewer(role, is_senior):
            qs = qs.filter(Q(is_public=True) | Q(id__in=accessible_module_ids(user_id)))

        serializer = self.get_serializer(qs, many=True)
        return Response(serializer.data)


class BranchViewSet(viewsets.ReadOnlyModelViewSet):
    """GET /api/branches/ — список всех филиалов"""
    queryset = Branch.objects.all()
    serializer_class = BranchSerializer
    permission_classes = [IsAuthenticated]


class LocationViewSet(viewsets.ReadOnlyModelViewSet):
    """
    GET /api/locations/ — все локации.
    GET /api/locations/?branch_id=<id> — локации конкретного филиала.
    """
    queryset = Location.objects.filter(is_active=True)
    serializer_class = LocationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = Location.objects.filter(is_active=True)

        branch_id = self.request.query_params.get("branch_id")
        if branch_id is None:
            return qs

        # Без проверки нечисловой branch_id доходил до ORM и давал 500
        try:
            branch_id = int(branch_id)
        except (TypeError, ValueError):
            raise ValidationError({"branch_id": "Должен быть целым числом."})

        return qs.filter(branch_id=branch_id)

    @extend_schema(
        summary="Получить весь список локаций или список локаций конкретного филиала",
        description=(
            "Возвращает список всех локаций. "
            "Если передан `branch_id` — возвращаются только локации этого филиала."
        ),
        parameters=[
            OpenApiParameter(
                name="branch_id",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                required=False,
                description="ID филиала для фильтрации локаций.",
            )
        ],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="Получить локацию по ID",
        parameters=[
            OpenApiParameter(
                name="id",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
                description="ID локации (location_id)",
            )
        ],
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)


class EmployeeViewSet(viewsets.ReadOnlyModelViewSet):
    """
    GET /api/employees/ — список всех сотрудников
    GET /api/employees/{id}/ — получение сотрудника по ID
    """
    queryset = Employee.objects.select_related("branch", "location").all()
    serializer_class = EmployeeSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    @extend_schema(
        summary="Получить список всех сотрудников",
        description="Возвращает список всех сотрудников.",
        responses={200: EmployeeSerializer(many=True)},
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="Получить сотрудника по ID",
        description="Возвращает детальную информацию о сотруднике по ID.",
        parameters=[
            OpenApiParameter(
                name="id",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
                description="ID сотрудника",
            )
        ],
        responses={200: EmployeeSerializer},
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @extend_schema(
        summary="Получить фотографию сотрудника",
        description=(
            "Отдаёт фотографию сотрудника. Ссылка постоянная и не требует "
            "авторизации — её можно подставлять прямо в `<img src>` и кэшировать; "
            "именно этот адрес возвращается в поле `photo_url`.\n\n"
            "Если файл лежит в S3, ответ — редирект на файл в хранилище, "
            "иначе файл отдаётся напрямую."
        ),
        responses={(200, "image/*"): OpenApiTypes.BINARY},
    )
    @action(
        detail=True,
        methods=["get"],
        url_path="photo",
        # Ссылка публичная и постоянная: фото сотрудника не закрытые данные.
        # authentication_classes=[] — просроченный токен в заголовке не должен
        # ломать загрузку картинки; throttle_classes=[] — на странице со
        # списком сотрудников таких запросов сразу десятки.
        permission_classes=[AllowAny],
        authentication_classes=[],
        throttle_classes=[],
    )
    def photo(self, request, pk=None):
        employee = self.get_object()
        if not employee.photo or not employee.photo.name:
            return Response(
                {"detail": "У сотрудника нет фотографии."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if getattr(settings, "AWS_ACCESS_KEY_ID", None) and getattr(
            settings, "AWS_SECRET_ACCESS_KEY", None
        ):
            try:
                # Подпись живёт час, а max-age редиректа заметно меньше —
                # браузер не закэширует ссылку дольше её срока действия.
                s3_url = generate_presigned_url(employee.photo, expires_in=3600)
                if s3_url:
                    response = HttpResponseRedirect(s3_url)
                    response["Cache-Control"] = "public, max-age=1800"
                    return response
            except Exception as exc:
                logger.error(
                    "Ошибка получения photo S3 URL для Employee id=%s: %s",
                    employee.pk,
                    exc,
                )

        try:
            response = FileResponse(employee.photo.open("rb"))
        except OSError as exc:  # включает FileNotFoundError
            logger.error(
                "Файл фотографии недоступен для Employee id=%s: %s", employee.pk, exc
            )
            return Response(
                {"detail": "Файл фотографии не найден."},
                status=status.HTTP_404_NOT_FOUND,
            )

        response["Cache-Control"] = "public, max-age=1800"
        return response
