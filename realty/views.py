from django.db.models import Q
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.helpers import forced_singular_serializer
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import (
    generics,
    permissions,
    status,
    views,
    viewsets,
)
from rest_framework.exceptions import ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from config import constants
from realty import models as realty_models
from realty import titles
from realty.filters import (
    TRADE_TYPE_RENT_VALUES,
    TRADE_TYPE_SALE_VALUES,
    CatalogPriceFilter,
    LatestRealtyFilter,
    RealtyFilter,
    StableOrderingFilter,
)
from realty.pagination import (
    LatestRealtyPagination,
    LimitRealtyPagination,
    MyRealtyPagination,
    PaginatedResponseSerializer,
)
from realty.permissions import IsRealtyOwner
from realty.serializers import serializers_common as common_serializers
from realty.serializers import serializers_realty as realty_serializers
from realty.serializers import serializers_rent as rent_serializers
from realty.serializers import serializers_sale as sale_serializers
from realty_addresses import models as realty_addresses_models
from realty_displays.models import DisplayFullInfo, DisplayInSearch
from realty_displays.utils import increment_counter
from realty_specificities.models import CommercialCharacteristics
from realty_values import models as realty_values_models

from .models import Realty
from .serializers.serializers_realty import RealtyBaseSerializer


class BaseViewSet(viewsets.ModelViewSet):
    """Базовый вьюсет."""

    http_method_names = ['post']

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)

    def get_permissions(self):
        if self.request.method in ['GET', 'HEAD', 'OPTIONS']:
            permission_classes = [permissions.AllowAny]
        else:
            permission_classes = [permissions.IsAuthenticated, IsRealtyOwner]
        return [permission() for permission in permission_classes]


@extend_schema(tags=['Недвижимость | Продажа'])
@extend_schema_view(
    create=extend_schema(
        summary='Создание объявления о продаже недвижимости.',
        description='Создаёт новое объявление о продаже недвижимости. '
        'Требуется авторизация. Все обязательные поля должны быть заполнены.\n\n'
        'Без фото объявление не создаётся: в photos_upload от 1 до 5 фото, '
        'иначе 400. Последнее фото правкой тоже не убрать.',
    ),
    partial_update=extend_schema(
        summary='Частичное изменение объявления о продаже недвижимости.',
        description='Обновляет отдельные поля объявления о продаже. '
        'Доступно только владельцу объявления, иначе 403.\n\n'
        'В адресе стоит id записи о продаже — поле sale.id из карточки, '
        'а не id объявления. По id объявления будет 404. Статус меняется '
        'другим адресом: PATCH /api/realty/{id}/status/, и там как раз '
        'id объявления.',
    ),
)
class SaleViewSet(BaseViewSet):
    """Продажа."""

    queryset = realty_models.Sale.objects.all()
    http_method_names = ['post', 'patch']

    def get_serializer_class(self):
        return sale_serializers.SaleCreateSerializer


@extend_schema(tags=['Недвижимость | Аренда'])
@extend_schema_view(
    create=extend_schema(
        summary='Создание объявления об аренде недвижимости.',
        description='Создаёт новое объявление об аренде недвижимости. '
        'Требуется авторизация. Все обязательные поля должны быть заполнены.\n\n'
        'Без фото объявление не создаётся: в realty.photos_upload от 1 до 5 '
        'фото, иначе 400. Последнее фото правкой тоже не убрать.\n\n'
        'У коммерческой аренды обязательны lease_type и utilities_included: '
        'без них придёт 400. У жилой аренды этих полей наоборот не бывает — '
        'если прислать в них значение, тоже будет 400; null в них для жилой '
        'допустим и означает «поле не заполнено». Значение utilities_included '
        'false означает «не включены» и считается заполненным; пропуск поля и '
        'null — нет.',
    ),
    partial_update=extend_schema(
        summary='Частичное изменение объявления об аренде недвижимости.',
        description='Обновляет отдельные поля объявления об аренде. '
        'Доступно только владельцу объявления, иначе 403.\n\n'
        'В адресе стоит id записи об аренде — поле rent.id из карточки, '
        'а не id объявления. По id объявления будет 404. Статус меняется '
        'другим адресом: PATCH /api/realty/{id}/status/, и там как раз '
        'id объявления.\n\n'
        'У коммерческой аренды lease_type и utilities_included нельзя '
        'обнулить: null в любом из них даст 400.',
    ),
)
class RentViewSet(BaseViewSet):
    """Аренда."""

    queryset = realty_models.Rent.objects.all()
    http_method_names = ['post', 'patch']

    def get_serializer_class(self):
        return rent_serializers.RentCreateSerializer


@extend_schema(
    tags=['Недвижимость | Основные'],
    summary='Получение списка последних 3 объявлений',
    description='Возвращает последние 3 активных объявления. Доступна фильтрация по '
    'trade_type.',
)
class LastRealtyListView(generics.ListAPIView):
    """Последние 3 объявления."""

    filter_backends = (DjangoFilterBackend,)
    filterset_class = LatestRealtyFilter
    pagination_class = LatestRealtyPagination

    # Пагинация отдаёт 3 объявления по умолчанию, но фронт может запросить другое
    # количество через limit — поэтому список здесь не режется жёстко до трёх
    queryset = (
        realty_models.Realty.objects.all()
        .filter(
            realty_status__status=constants.ADVERTISMENT_STATUS,
            is_deleted=False,
            owner__is_deleted=False,
        )
        .order_by('-published_at', '-id')
    )

    def get_serializer_class(self):
        """Как в общей выдаче: анониму — карточка без данных владельца."""
        if self.request.user and self.request.user.is_authenticated:
            return realty_serializers.ShortRealtySerializer
        return realty_serializers.RealtyPublicSerializer

    def filter_queryset(self, queryset):
        trade_type = self.request.query_params.get('trade_type')
        if trade_type is not None and not trade_type.strip():
            raise ValidationError(
                {
                    'trade_type': (
                        'Значение не может быть пустым. '
                        'Допустимые значения: sale, rent.'
                    )
                }
            )
        return super().filter_queryset(queryset)


...


COMMERCIAL_ONLY_PARAMS = (
    'commercial_type',
    'building_type',
    'entrance',
    'heating',
    'finishing',
    'lease_type',
    'utilities_included',
)


def search_page_title(query_params):
    """Заголовок страницы поиска коммерческой недвижимости по фильтрам запроса.
    Типы помещения можно передать через запятую: office,warehouse.

    Поиск коммерческий, если это сказано через is_commercial=true или если
    передан фильтр, который бывает только у коммерции: выдача тогда тоже
    коммерческая, и заголовок должен ей соответствовать."""
    is_commercial = query_params.get('is_commercial', '').strip().lower()
    if is_commercial in ('false', '0'):
        return None
    if is_commercial not in ('true', '1') and not any(
        query_params.get(param) for param in COMMERCIAL_ONLY_PARAMS
    ):
        return None

    trade_type = query_params.get('trade_type', '').strip().lower()
    if trade_type in TRADE_TYPE_SALE_VALUES:
        trade_type = 'sale'
    elif trade_type in TRADE_TYPE_RENT_VALUES:
        trade_type = 'rent'

    commercial_types = [
        value.strip()
        for value in query_params.get('commercial_type', '').split(',')
        if value.strip()
    ]
    return titles.page_title(trade_type, commercial_types)


@extend_schema(
    tags=['Недвижимость | Основные'],
    summary='Получение списка всех объявлений. Доступна фильтрация. '
    'Есть пагинация по 10 объектов.',
    description='Выделенная на карте область передаётся четырьмя параметрами '
    'lat_min, lat_max, lon_min, lon_max (широта и долгота в градусах, граница '
    'входит в область). Тогда в списке остаются только объявления внутри '
    'области, вместе с остальными фильтрами. Области задаются только целиком: '
    'если передана часть границ или минимум больше максимума — 400. Те же '
    'параметры понимают /api/realty/count/ и точки на карте '
    '/api/realty-addresses/map-points/.\n\n'
    'Несколько значений одного фильтра передаются одной строкой через запятую: '
    'commercial_type=office,warehouse. Формат commercial_type[]=… не '
    'поддерживается и даёт 400.\n\n'
    'page_title — заголовок страницы для поиска коммерции: при '
    'is_commercial=true или коммерческом фильтре (commercial_type, '
    'building_type и т.п.). У поиска жилья — null.',
)
class RealtyListView(generics.ListAPIView):
    """Список объявлений."""

    filter_backends = (DjangoFilterBackend,)
    pagination_class = LimitRealtyPagination
    filterset_class = RealtyFilter

    def get_serializer_class(self):
        """Анонимам — публичный сериализатор без данных владельца/адреса,
        авторизованным — полный ShortRealtySerializer."""
        if self.request.user and self.request.user.is_authenticated:
            return realty_serializers.ShortRealtySerializer
        return realty_serializers.RealtyPublicSerializer

    def get_queryset(self):
        return (
            realty_models.Realty.objects.filter(
                realty_status__status=constants.ADVERTISMENT_STATUS,
                is_deleted=False,
                owner__is_deleted=False,
            )
            .select_related('commercial_characteristics')
            .order_by('-published_at', '-id')
        )

    def list(self, request, *args, **kwargs):
        """Запуск увеличения счетчика показа в поиске с защитой от накрутки."""

        response = super().list(request, *args, **kwargs)
        realty_ids = [realty_data['id'] for realty_data in response.data['results']]
        realties = realty_models.Realty.objects.filter(id__in=realty_ids)

        for realty_data in response.data['results']:
            realty = realties.get(id=realty_data['id'])

            increment_counter(
                request,
                realty,
                DisplayInSearch,
                constants.COUNTER_VIEW_IN_SEARCH_MIN_TIME_INTERVAL,
                'DisplayInSearch_time',
            )

        response.data['page_title'] = search_page_title(request.query_params)
        return response


def visible_realty(user):
    """Что пользователю вообще можно показать по прямой ссылке.

    Чужое объявление видно, только пока оно опубликовано: снятое с публикации,
    отклонённое, в архиве и на модерации — личное дело владельца. Своё видно
    всегда, модератору видно всё."""
    queryset = realty_models.Realty.objects.filter(
        is_deleted=False,
        owner__is_deleted=False,
    )
    if user and user.is_authenticated:
        if user.is_staff:
            return queryset
        return queryset.filter(
            Q(realty_status__status=constants.ADVERTISMENT_STATUS) | Q(owner=user)
        )
    return queryset.filter(realty_status__status=constants.ADVERTISMENT_STATUS)


@extend_schema(
    tags=['Недвижимость | Основные'],
    summary='Получение объявления по его id',
    description='Опубликованное объявление доступно всем. Снятое с публикации, '
    'отклонённое, в архиве или на модерации видит только его владелец, '
    'остальным — 404.\n\n'
    'У коммерческого объявления заполнены три готовые строки: title — название '
    'объекта («Офис, 60,5 м²»), page_title — заголовок страницы («Купить '
    'офисное помещение в Москве») и short_description — краткое описание '
    '(«Снять торговое помещение, 87,9 м², Ленинский пр-кт, д. 1»). У жилого '
    'все три равны null.',
)
class RealtyDetailView(generics.RetrieveAPIView):
    """Объявление по id."""

    serializer_class = realty_serializers.RealtyBaseSerializer

    def get_queryset(self):
        return visible_realty(self.request.user)

    def retrieve(self, request, *args, **kwargs):
        """Увеличение счетчика полных просмотров"""

        realty = self.get_object()

        if realty.realty_status.status != constants.ADVERTISMENT_STATUS:
            return super().retrieve(request, *args, **kwargs)

        increment_counter(
            request,
            realty,
            DisplayFullInfo,
            constants.COUNTER_FULL_VIEW_MIN_TIME_INTERVAL,
            'DisplayFullInfo_time',
            timezone.now().date(),
        )

        return super().retrieve(request, *args, **kwargs)


@extend_schema(
    tags=['Недвижимость | Основные'],
    summary='Количество найденных объявлений по фильтрам',
    description='Возвращает количество объявлений по переданным фильтрам.',
    responses=forced_singular_serializer(common_serializers.CountRealtySerializer),
)
class RealtyCountView(generics.ListAPIView):
    """Количество объявлений после фильтров."""

    queryset = realty_models.Realty.objects.all().filter(
        realty_status__status=constants.ADVERTISMENT_STATUS,
        is_deleted=False,
        owner__is_deleted=False,
    )
    serializer_class = common_serializers.CountRealtySerializer
    filter_backends = (DjangoFilterBackend,)
    filterset_class = RealtyFilter

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        count = queryset.count()
        return Response({'count': count})


@extend_schema(
    tags=['Недвижимость | Владелец'],
    summary='Получение информации о владельце объявления',
    description='Возвращает данные владельца: id, имя, телефон, QR-код телефона. '
    'Доступно только авторизованным пользователям и только по объявлению, '
    'которое им видно: опубликованному или своему. Иначе 404.',
)
class RealtyOwnerDataView(generics.RetrieveAPIView):
    """Данные владельца объявления."""

    serializer_class = common_serializers.RealtyOwnerDataSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return visible_realty(self.request.user)


@extend_schema(
    tags=['Недвижимость | Владелец'],
    summary='Получение контактов владельца объявления',
    description='Возвращает контактные данные владельца: телефон и способ связи. '
    'Доступно только авторизованным пользователям и только по объявлению, '
    'которое им видно: опубликованному или своему. Иначе 404.',
)
class RealtyOwnerContactsView(generics.RetrieveAPIView):
    """Контакты владельца объявления."""

    serializer_class = common_serializers.RealtyOwnerContactsSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return visible_realty(self.request.user)


@extend_schema(
    tags=['Недвижимость | Основные'],
    summary='Показ всех объявлений пользователя в ЛК',
    description='Возвращает список объявлений текущего пользователя с пагинацией, '
    'счётчиками просмотров и статусами.',
    parameters=[
        OpenApiParameter(
            name='page_size',
            type=int,
            description=f'Количество объявлений на странице '
            f'(по умолчанию {constants.MY_REALTY_PAGESIZE_DEFAULT}, '
            f'максимум {constants.MY_REALTY_PAGESIZE_MAX})',
            required=False,
        ),
        OpenApiParameter(
            name='page',
            type=int,
            description='Номер страницы',
            required=False,
        ),
    ],
    responses={200: PaginatedResponseSerializer},
)
class RealtyLKListView(generics.ListAPIView):
    """
    <p> Возвращает список объявлений с пагинацией, по умолчанию - 10 объявлений на
    странице.<br>
    <h3> Структура ответа: </h3>
    <ul>
    <li> <b>count:</b> общее количество объявлений
    <li> <b>page_size:</b> количество объявлений на странице
    <li> <b>pages_total:</b> общее количество страниц
    <li> <b>current_page:</b> номер текущей страницы
    <li> <b>next:</b> ссылка на следующую страницу
    <li> <b>previous:</b> ссылка на предыдущую страницу
    <li> <b>results:</b> массив объявлений </p>"""

    serializer_class = common_serializers.RealtyLKSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = MyRealtyPagination

    def get_queryset(self):
        return realty_models.Realty.objects.filter(
            owner_id=self.request.user,
            is_deleted=False,
            owner__is_deleted=False,
        ).order_by('-published_at', '-id')

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(
                page, many=True, context={'request': request}
            )
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(
            queryset, many=True, context={'request': request}
        )
        return Response(serializer.data)


...


@extend_schema(
    tags=['Недвижимость | Управление'],
    summary='Изменение статуса объявления',
    description='Изменяет статус объявления. Доступно только владельцу объявления. '
    'Допустимые переходы: Активно → В архиве, На модерации → В архиве, '
    'В архиве → На модерации.',
)
class ChangeStatusUpdateAPIView(generics.UpdateAPIView):
    """Смена статуса объявления."""

    queryset = realty_models.Realty.objects.all()
    serializer_class = common_serializers.RealtyStatusUpdateSerializer
    permission_classes = [permissions.IsAuthenticated, IsRealtyOwner]

    def perform_update(self, serializer):
        serializer.save()


TRADE_TYPE_CHOICES = [('sale', 'Продажа'), ('rent', 'Аренда')]


def choice_options(choices):
    """Значения из списка для фильтров: код уходит в запрос, подпись — на экран."""
    return [{'value': code, 'label': label} for code, label in choices]


def boolean_options(yes, no):
    """Значения булева фильтра: клиенту не нужно придумывать подписи самому."""
    return [{'value': True, 'label': yes}, {'value': False, 'label': no}]


@extend_schema(
    tags=['Недвижимость | Основные'],
    summary='Получение данных для фильтров',
    description='Возвращает все возможные значения для фильтров: типы недвижимости, '
    'статусы, метро, районы и т.д. В разделе commercial — значения для поиска '
    'коммерческой недвижимости: value передаётся в фильтр (можно несколько через '
    'запятую), label показывается пользователю. У has_furniture и '
    'utilities_included value булев: true или false.\n\n'
    'trade_type — тип сделки (продажа или аренда), value передаётся в параметр '
    'trade_type поиска. Общий для жилой и коммерческой недвижимости.\n\n'
    'Цена, площадь и этаж задаются диапазоном, перечислять тут нечего: '
    'price_min/price_max, area_min/area_max, floor_min/floor_max, а для этажа '
    'ещё not_first_floor и not_last_floor (true). Работают и для жилой, и для '
    'коммерческой недвижимости.\n\n'
    'Сброс фильтров — только на клиенте: форма возвращается к значениям по '
    'умолчанию, а список не меняется, пока пользователь не нажмёт «Применить». '
    'Тогда клиент заново запрашивает поиск без сброшенных параметров. Отдельного '
    'запроса для сброса нет.',
)
class RealtyFilterOptionsView(views.APIView):
    """
    API для получения всех возможных значений фильтров.
    """

    def get(self, request, *args, **kwargs):
        participants = realty_values_models.TradeParticipant.objects.all()
        commercial = CommercialCharacteristics

        data = {
            'trade_type': choice_options(TRADE_TYPE_CHOICES),
            'realty_type': [
                {'id': rt.id, 'type': rt.type, 'is_commercial': rt.is_commercial}
                for rt in realty_values_models.RealtyType.objects.all()
            ],
            'commercial': {
                'commercial_type': choice_options(Realty.COMMERCIAL_TYPE_CHOICES),
                'building_type': choice_options(commercial.BUILDING_TYPE_CHOICES),
                'entrance': choice_options(commercial.ENTRANCE_CHOICES),
                'heating': choice_options(commercial.HEATING_CHOICES),
                'finishing': choice_options(commercial.FINISHING_CHOICES),
                'lease_type': choice_options(realty_models.Rent.LEASE_TYPE_CHOICES),
                'has_furniture': boolean_options('С мебелью', 'Без мебели'),
                'utilities_included': boolean_options('Включены', 'Не включены'),
            },
            'address': {
                'street': {
                    'zone': [
                        {'id': bt.id, 'name': bt.name}
                        for bt in realty_addresses_models.Zone.objects.all()
                    ],
                    'district': [
                        {'id': bt.id, 'name': bt.name}
                        for bt in realty_addresses_models.District.objects.all()
                    ],
                    'city': [
                        {'id': bt.id, 'name': bt.name}
                        for bt in realty_addresses_models.City.objects.all()
                    ],
                },
                'metro': [
                    {
                        'id': bt.id,
                        'name': bt.name,
                        'name_full': bt.name_full,
                        'color': bt.line.color,
                    }
                    for bt in realty_addresses_models.Metro.objects.all()
                ],
            },
            'about_building': {
                'type': [
                    {'id': bt.id, 'type': bt.type}
                    for bt in realty_values_models.BuildingType.objects.all()
                ]
            },
            'about_apartment': {
                'rooms_number': [
                    {
                        'id': apt.id,
                        'number_of_rooms': apt.number_of_rooms,
                    }
                    for apt in realty_values_models.RoomsNumber.objects.all()
                ]
            },
            'common_characteristics': {
                'repair_types': [
                    {'id': rt.id, 'type': rt.type}
                    for rt in realty_values_models.RepairType.objects.all()
                ],
                'bathroom_types': [
                    {'id': bt.id, 'type': bt.type}
                    for bt in realty_values_models.BathroomType.objects.all()
                ],
            },
            'owner_type': {
                'trade_participant': [
                    {
                        'id': apt.id,
                        'participant': apt.participant,
                    }
                    for apt in participants
                ]
            },
            'communication_method': [
                {
                    'id': apt.id,
                    'method': apt.method,
                }
                for apt in realty_values_models.CommunicationMethod.objects.all()
            ],
            'realty_status': {
                'realty_adv_status': [
                    {
                        'id': apt.id,
                        'status': apt.status,
                    }
                    for apt in realty_values_models.RealtyAdvStatus.objects.all()
                ]
            },
            'sales_parameters': {
                'housing_type': [
                    {'id': apt.id, 'type': apt.type}
                    for apt in realty_values_models.HousingType.objects.all()
                ],
                'sale_type': [
                    {'id': apt.id, 'type': apt.type}
                    for apt in realty_values_models.SaleType.objects.all()
                ],
            },
            'rent': {
                'lease_payments': {
                    'counters_payment': {
                        'trade_participant': [
                            {
                                'id': apt.id,
                                'participant': apt.participant,
                            }
                            for apt in participants
                        ]
                    },
                    'communal_payment': {
                        'trade_participant': [
                            {
                                'id': apt.id,
                                'participant': apt.participant,
                            }
                            for apt in participants
                        ]
                    },
                }
            },
        }
        return Response(data)


@extend_schema(
    tags=['Недвижимость | Управление'],
    summary='Удаление объявления (soft delete)',
    description='Мягкое удаление объявления. Объявление становится недоступным для '
    'просмотра, '
    'но остаётся в базе данных. Доступно только владельцу объявления.',
)
class RealtyDeleteView(generics.DestroyAPIView):
    queryset = realty_models.Realty.objects.all()
    permission_classes = [permissions.IsAuthenticated]

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.owner != request.user:
            return Response(
                {'detail': 'У вас нет прав на удаление этого объявления.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        if instance.is_deleted:
            return Response(
                {'detail': 'Объявление уже удалено.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        instance.is_deleted = True
        instance.deleted_at = timezone.now()
        instance.save()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    tags=['Недвижимость | Основные'],
    summary='Получение нескольких объявлений по списку ID',
    description='Возвращает массив объявлений в том же порядке, что и запрошенные ID. '
    'Оптимизация для функции сравнения.',
    parameters=[
        OpenApiParameter(
            name='ids',
            description='Список ID через запятую (например, ids=1,2,3). '
            f'Не больше {constants.BATCH_IDS_MAX} штук за запрос.',
            required=True,
            type=str,
        ),
    ],
    responses={200: realty_serializers.RealtyBaseSerializer(many=True)},
)
class RealtyBatchView(GenericAPIView):
    """
    Получение нескольких объявлений по списку ID.
    GET /realty/batch/?ids=1,2,3
    Возвращает массив объектов в том же порядке, что и запрошенные ID.
    """

    serializer_class = RealtyBaseSerializer
    queryset = Realty.objects.all()

    def get(self, request):
        ids_param = request.query_params.get('ids')

        if not ids_param:
            return Response(
                {'error': 'Parameter "ids" is required'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            parsed_ids = [int(item.strip()) for item in ids_param.split(',')]
        except ValueError:
            return Response(
                {'error': 'Invalid ID format. Use comma-separated numbers'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        id_list = list(dict.fromkeys(parsed_ids))

        if len(id_list) > constants.BATCH_IDS_MAX:
            return Response(
                {'error': f'Too many ids, {constants.BATCH_IDS_MAX} max'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        realties = Realty.objects.filter(
            id__in=id_list,
            is_deleted=False,
            owner__is_deleted=False,
        )

        realty_dict = {realty.id: realty for realty in realties}

        result = [
            realty_dict[realty_id] for realty_id in id_list if realty_id in realty_dict
        ]

        serializer = self.get_serializer(result, many=True)
        return Response(serializer.data)


# ========== КАТАЛОГИ НЕДВИЖИМОСТИ (4 типа) ==========
class BaseCatalogView(generics.ListAPIView):
    """Базовый класс для каталогов с предустановленными фильтрами."""

    permission_classes = [AllowAny]
    serializer_class = RealtyBaseSerializer
    filter_backends = [DjangoFilterBackend, StableOrderingFilter]
    filterset_class = CatalogPriceFilter
    ordering_fields = ['price', 'published_at']
    ordering = ['-published_at']

    def get_queryset(self):
        return Realty.objects.filter(
            is_deleted=False,
            realty_status=1,
            **self.get_extra_filters(),
        )

    def get_extra_filters(self):
        """Метод для переопределения фильтров в дочерних классах."""
        return {}


@extend_schema(
    tags=['Недвижимость | Каталоги'],
    summary='Каталог: продажа жилой недвижимости',
    description='Возвращает список квартир, домов и другой жилой недвижимости на '
    'продажу',
    parameters=[
        OpenApiParameter(
            name='price_min', description='Мин. цена', required=False, type=int
        ),
        OpenApiParameter(
            name='price_max', description='Макс. цена', required=False, type=int
        ),
        OpenApiParameter(
            name='ordering',
            description='Сортировка (price, -price, published_at)',
            required=False,
            type=str,
        ),
    ],
)
class CatalogSaleResidentialView(BaseCatalogView):
    """Каталог: продажа жилой недвижимости"""

    def get_extra_filters(self):
        return {
            'sale_profile__isnull': False,
            'realty_type__is_commercial': False,
        }


@extend_schema(
    tags=['Недвижимость | Каталоги'],
    summary='Каталог: продажа коммерческой недвижимости',
    description='Возвращает список коммерческой недвижимости на продажу (офисы, склады,'
    ' '
    'помещения)',
    parameters=[
        OpenApiParameter(
            name='price_min', description='Мин. цена', required=False, type=int
        ),
        OpenApiParameter(
            name='price_max', description='Макс. цена', required=False, type=int
        ),
        OpenApiParameter(
            name='ordering',
            description='Сортировка (price, -price, published_at)',
            required=False,
            type=str,
        ),
    ],
)
class CatalogSaleCommercialView(BaseCatalogView):
    """Каталог: продажа коммерческой недвижимости"""

    def get_extra_filters(self):
        return {
            'sale_profile__isnull': False,
            'realty_type__is_commercial': True,
        }


@extend_schema(
    tags=['Недвижимость | Каталоги'],
    summary='Каталог: аренда жилой недвижимости',
    description='Возвращает список квартир, домов и другой жилой недвижимости в аренду',
    parameters=[
        OpenApiParameter(
            name='price_min', description='Мин. цена', required=False, type=int
        ),
        OpenApiParameter(
            name='price_max', description='Макс. цена', required=False, type=int
        ),
        OpenApiParameter(
            name='ordering',
            description='Сортировка (price, -price, published_at)',
            required=False,
            type=str,
        ),
    ],
)
class CatalogRentResidentialView(BaseCatalogView):
    """Каталог: аренда жилой недвижимости"""

    def get_extra_filters(self):
        return {
            'rent_profile__isnull': False,
            'realty_type__is_commercial': False,
        }


@extend_schema(
    tags=['Недвижимость | Каталоги'],
    summary='Каталог: аренда коммерческой недвижимости',
    description='Возвращает список коммерческой недвижимости в аренду (офисы, склады, '
    'помещения)',
    parameters=[
        OpenApiParameter(
            name='price_min', description='Мин. цена', required=False, type=int
        ),
        OpenApiParameter(
            name='price_max', description='Макс. цена', required=False, type=int
        ),
        OpenApiParameter(
            name='ordering',
            description='Сортировка (price, -price, published_at)',
            required=False,
            type=str,
        ),
    ],
)
class CatalogRentCommercialView(BaseCatalogView):
    """Каталог: аренда коммерческой недвижимости"""

    def get_extra_filters(self):
        return {
            'rent_profile__isnull': False,
            'realty_type__is_commercial': True,
        }
