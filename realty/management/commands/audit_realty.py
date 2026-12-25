"""Ревизия объявлений: ищет записи, которые не могли появиться через API.

Без флагов только печатает отчёт. С флагом --fix чинит то, что чинится
однозначно: снимает коммерческий тип у жилых объявлений, помечает удалёнными
объявления без сделки и сливает дубли в справочниках улиц и адресов.
Остальное показывается в отчёте и правится руками."""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count, Min, Q

from config.constants import PUBLISHER_PARTICIPANTS, STATUS_ACTIVE_ID
from realty.models import Realty
from realty_addresses.models import Address, Street
from realty_addresses.serializers import ADDRESS_FIELDS, STREET_FIELDS

MOSCOW_LATITUDE = (54.2, 56.9)
MOSCOW_LONGITUDE = (35.1, 39.1)


def duplicate_groups(model, fields):
    """Группы одинаковых записей справочника: значения полей и id той,
    что останется (самой ранней). NULL в SQL группируется с NULL."""
    return list(
        model.objects.values(*fields)
        .annotate(copies=Count('id'), keep_id=Min('id'))
        .filter(copies__gt=1)
    )


def merge_duplicates(model, groups, fields):
    """Переводит все ссылки с лишних копий на оставшуюся и удаляет копии.
    Возвращает, сколько записей удалено."""
    removed = 0
    relations = [rel for rel in model._meta.related_objects if rel.one_to_many]
    for group in groups:
        values = {field: group[field] for field in fields}
        extras = model.objects.filter(**values).exclude(id=group['keep_id'])
        extra_ids = list(extras.values_list('id', flat=True))
        for rel in relations:
            rel.related_model.objects.filter(
                **{f'{rel.field.name}__in': extra_ids}
            ).update(**{rel.field.name: group['keep_id']})
        removed += model.objects.filter(id__in=extra_ids).delete()[0]
    return removed


def describe(realty):
    return f'#{realty.id} «{realty.realty_type.type}», владелец {realty.owner_id}'


class Command(BaseCommand):
    help = 'Ищет противоречивые объявления. С --fix исправляет однозначные случаи.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--fix',
            action='store_true',
            help='Исправить то, что чинится однозначно',
        )

    def handle(self, *args, **options):
        fix = options['fix']
        base = Realty.objects.select_related(
            'realty_type', 'address', 'owner_type'
        ).filter(is_deleted=False)

        without_trade = base.filter(
            sale_profile__isnull=True, rent_profile__isnull=True
        )
        commercial_type_on_residential = (
            base.filter(realty_type__is_commercial=False)
            .exclude(commercial_type__isnull=True)
            .exclude(commercial_type='')
        )
        characteristics_on_residential = base.filter(
            realty_type__is_commercial=False, commercial_characteristics__isnull=False
        )
        commercial_without_characteristics = base.filter(
            realty_type__is_commercial=True, commercial_characteristics__isnull=True
        )
        published_without_photos = base.filter(
            realty_status_id=STATUS_ACTIVE_ID, realty_photos__isnull=True
        )
        strange_coordinates = base.exclude(
            address__latitude__range=MOSCOW_LATITUDE,
            address__longitude__range=MOSCOW_LONGITUDE,
        )
        strange_owner_type = base.exclude(
            Q(owner_type__participant__in=PUBLISHER_PARTICIPANTS)
        )
        blank_payment_participant = base.filter(
            Q(rent_profile__lease_payments__counters_payment__participant='')
            | Q(rent_profile__lease_payments__communal_payment__participant='')
        )
        commercial_rent_without_terms = base.filter(
            realty_type__is_commercial=True, rent_profile__isnull=False
        ).filter(
            Q(rent_profile__lease_type__isnull=True)
            | Q(rent_profile__lease_type='')
            | Q(rent_profile__utilities_included__isnull=True)
        )
        residential_rent_with_terms = base.filter(
            realty_type__is_commercial=False, rent_profile__isnull=False
        ).filter(
            Q(rent_profile__lease_type__isnull=False, rent_profile__lease_type__gt='')
            | Q(rent_profile__utilities_included__isnull=False)
        )

        self.report('Без продажи и без аренды', without_trade)
        self.report('Опубликованное объявление без фото', published_without_photos)
        self.report(
            'Коммерческий тип у жилого объявления', commercial_type_on_residential
        )
        self.report(
            'Характеристики помещения у жилого объявления',
            characteristics_on_residential,
        )
        self.report(
            'Коммерческое объявление без характеристик помещения',
            commercial_without_characteristics,
        )
        self.report('Координаты вне Москвы', strange_coordinates)
        self.report('Публикатор не «Собственник» и не «Агент»', strange_owner_type)
        self.report('Платежи аренды с пустым участником', blank_payment_participant)
        self.report(
            'Коммерческая аренда без типа аренды или коммунальных платежей',
            commercial_rent_without_terms,
        )
        self.report(
            'Жилая аренда с условиями коммерческой аренды',
            residential_rent_with_terms,
        )

        street_groups = duplicate_groups(Street, STREET_FIELDS)
        address_fields = (*ADDRESS_FIELDS, 'street')
        self.report_duplicates('Дубли улиц', street_groups, lambda g: f'«{g["name"]}»')
        self.report_duplicates(
            'Дубли адресов',
            duplicate_groups(Address, address_fields),
            lambda g: f'дом {g["house_number"]}, улица #{g["street"]}',
        )

        if not fix:
            self.stdout.write(
                self.style.HTTP_INFO(
                    '\nЭто только отчёт. Запустите с --fix, чтобы снять лишний '
                    'коммерческий тип, пометить удалёнными объявления без сделки '
                    'и слить дубли улиц и адресов.'
                )
            )
            return

        with transaction.atomic():
            cleared = commercial_type_on_residential.update(commercial_type=None)
            hidden = without_trade.update(is_deleted=True)
            # Улицы первыми: после их слияния появляются новые дубли адресов
            streets = merge_duplicates(Street, street_groups, STREET_FIELDS)
            addresses = merge_duplicates(
                Address, duplicate_groups(Address, address_fields), address_fields
            )

        self.stdout.write(
            self.style.SUCCESS(
                f'\nСнят коммерческий тип: {cleared}. '
                f'Помечено удалёнными объявлений без сделки: {hidden}. '
                f'Удалено дублей улиц: {streets}, адресов: {addresses}.'
            )
        )
        self.stdout.write(
            self.style.HTTP_INFO(
                'Остальное из отчёта правится руками: данные могут быть настоящими.'
            )
        )

    def report_duplicates(self, title, groups, label):
        """Печатает, сколько лишних копий в справочнике и какие именно."""
        extra = sum(group['copies'] - 1 for group in groups)
        if not extra:
            self.stdout.write(self.style.SUCCESS(f'{title}: нет'))
            return
        self.stdout.write(self.style.WARNING(f'{title}: {extra} лишних'))
        for group in groups[:20]:
            self.stdout.write(f'  {label(group)} × {group["copies"]}')
        if len(groups) > 20:
            self.stdout.write(f'  … и ещё {len(groups) - 20}')

    def report(self, title, queryset):
        """Печатает заголовок, количество и первые объявления списка."""
        found = list(queryset[:20])
        total = queryset.count()
        if not total:
            self.stdout.write(self.style.SUCCESS(f'{title}: нет'))
            return

        self.stdout.write(self.style.WARNING(f'{title}: {total}'))
        for realty in found:
            self.stdout.write(f'  {describe(realty)}')
        if total > len(found):
            self.stdout.write(f'  … и ещё {total - len(found)}')
