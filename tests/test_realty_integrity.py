"""Целостность данных: создание идёт одной транзакцией, координаты
проверяются, удалённое объявление в избранное не попадает, а команда ревизии
находит и чинит записи, которые через API появиться не могли."""

import base64
import os
from io import BytesIO, StringIO
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import TestCase
from PIL import Image
from rest_framework import status
from rest_framework.test import APIClient

from config.constants import STATUS_ACTIVE_ID
from realty.models import Realty
from realty.serializers.serializers_realty import (
    PHOTO_NOT_OWN,
    PHOTO_REPEATED,
    PHOTO_TOO_LARGE,
    PHOTO_UNREADABLE,
    PHOTO_WRONG_FORMAT,
    PHOTO_WRONG_ITEM,
    PHOTOS_NOT_A_LIST,
    PHOTOS_REQUIRED,
    PHOTOS_TOO_MANY,
)
from realty_addresses.models import Address, City, District, Street, Zone
from realty_photos.models import RealtyPhoto
from realty_values.models import (
    CommunicationMethod,
    RealtyAdvStatus,
    RealtyType,
    RoomsNumber,
    TradeParticipant,
)
from tests.factories import (
    PHOTO,
    TemporaryMediaMixin,
    create_realty,
    create_user,
)

SALES_URL = '/api/realty/sales/'
RENTS_URL = '/api/realty/rents/'
STATUS_URL = '/api/realty/{}/status/'
LATEST_URL = '/api/realty/latest/'
FAVORITES_URL = '/api/favorites/'


class RealtyCreateIntegrityTest(TemporaryMediaMixin, TestCase):
    """Если создание сорвалось, в базе не остаётся объявления без сделки."""

    @classmethod
    def setUpTestData(cls):
        cls.user = create_user('integrityseller')
        cls.flat, _ = RealtyType.objects.get_or_create(
            type='Квартира', defaults={'is_commercial': False}
        )
        cls.rooms, _ = RoomsNumber.objects.get_or_create(number_of_rooms='2')
        cls.owner_type, _ = TradeParticipant.objects.get_or_create(
            participant='Собственник'
        )
        cls.method, _ = CommunicationMethod.objects.get_or_create(method='Звонок')
        cls.city = City.objects.create(name='Москва')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def payload(self, **overrides):
        payload = {
            'realty_type': self.flat.id,
            'address': {
                'house_number': '1',
                'latitude': 55.75,
                'longitude': 37.6,
                'street': {'name': 'Тверская', 'city': self.city.id},
            },
            'about_apartment': {
                'area': 60,
                'floor': 1,
                'floors_number': 5,
                'number_of_rooms': self.rooms.id,
            },
            'description': 'Квартира',
            'price': 100000,
            'owner_type': self.owner_type.id,
            'communication_method': self.method.id,
            'photos_upload': [PHOTO],
        }
        payload.update(overrides)
        return payload

    def test_sale_creates_realty_with_trade(self):
        """Удачное создание даёт объявление вместе с продажей"""
        response = self.client.post(SALES_URL, self.payload(), format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

        realty = Realty.objects.get(id=response.data['id'])
        self.assertTrue(hasattr(realty, 'sale_profile'))

    def test_failed_sale_leaves_nothing_behind(self):
        """Если продажа не записалась, объявление не остаётся в базе.
        Так и появилось объявление без типа сделки: раньше транзакции не было."""
        before = Realty.objects.count()
        with patch(
            'realty.models.Sale.objects.create',
            side_effect=RuntimeError('база недоступна'),
        ):
            with self.assertRaises(RuntimeError):
                self.client.post(SALES_URL, self.payload(), format='json')

        self.assertEqual(Realty.objects.count(), before)

    def test_failed_rent_leaves_nothing_behind(self):
        """То же для аренды"""
        before = Realty.objects.count()
        with patch(
            'realty.models.Rent.objects.create',
            side_effect=RuntimeError('база недоступна'),
        ):
            with self.assertRaises(RuntimeError):
                self.client.post(RENTS_URL, {'realty': self.payload()}, format='json')

        self.assertEqual(Realty.objects.count(), before)

    def test_broken_nested_block_is_rejected(self):
        """Негодные условия сдачи — 400 и ничего не создано"""
        before = Realty.objects.count()
        payload = {
            'realty': self.payload(),
            'lease_payments': {'deposit': 'не число'},
        }
        response = self.client.post(RENTS_URL, payload, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Realty.objects.count(), before)

    # --- Публикатор ---

    def test_create_without_photos_is_rejected(self):
        """Объявление без фото — 400 с пояснением: и без поля, и с пустым"""
        without_field = self.payload()
        without_field.pop('photos_upload')
        for payload in (without_field, self.payload(photos_upload=[])):
            with self.subTest(photos=payload.get('photos_upload', 'нет поля')):
                response = self.client.post(SALES_URL, payload, format='json')

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.data['photos_upload'][0], PHOTOS_REQUIRED)

    def test_tenant_cannot_be_a_publisher(self):
        """Публикатором может быть только собственник или агент (ФТ-1.6.2)"""
        tenant, _ = TradeParticipant.objects.get_or_create(participant='Арендатор')
        before = Realty.objects.count()

        response = self.client.post(
            SALES_URL, self.payload(owner_type=tenant.id), format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('owner_type', response.json())
        self.assertEqual(Realty.objects.count(), before)

    def test_agent_can_be_a_publisher(self):
        """Агент объявление разместить может"""
        agent, _ = TradeParticipant.objects.get_or_create(participant='Агент')

        response = self.client.post(
            SALES_URL, self.payload(owner_type=agent.id), format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

    def test_coordinates_outside_the_globe_are_rejected(self):
        """Координаты вне допустимого диапазона — 400"""
        payload = self.payload()
        payload['address']['latitude'] = 155.0
        response = self.client.post(SALES_URL, payload, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('latitude', response.json().get('address', {}))


class FavoriteDeletedRealtyTest(TestCase):
    """Удалённое объявление в избранное не кладётся."""

    @classmethod
    def setUpTestData(cls):
        cls.user = create_user('favintegrity')
        owner = create_user('favintegrityowner')
        cls.realty = create_realty(owner, trade_type='sale')
        cls.deleted = create_realty(owner, trade_type='sale')
        Realty.objects.filter(pk=cls.deleted.pk).update(is_deleted=True)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def add(self, realty):
        return self.client.post(FAVORITES_URL, {'realty_id': realty.id}, format='json')

    def test_deleted_realty_is_not_added(self):
        """Удалённое объявление — 404"""
        self.assertEqual(self.add(self.deleted).status_code, status.HTTP_404_NOT_FOUND)

    def test_available_realty_is_added(self):
        """Обычное объявление добавляется как раньше"""
        self.assertEqual(self.add(self.realty).status_code, status.HTTP_201_CREATED)


class AuditRealtyCommandTest(TestCase):
    """Команда ревизии находит битые записи и чинит однозначные случаи."""

    @classmethod
    def setUpTestData(cls):
        owner = create_user('auditowner')
        cls.good = create_realty(owner, trade_type='sale')
        cls.without_trade = create_realty(owner)
        cls.wrong_type = create_realty(owner, trade_type='sale')
        Realty.objects.filter(pk=cls.wrong_type.pk).update(commercial_type='office')

    def run_command(self, *args):
        out = StringIO()
        call_command('audit_realty', *args, stdout=out)
        return out.getvalue()

    def test_report_finds_broken_realty(self):
        """Отчёт показывает объявление без сделки и лишний коммерческий тип"""
        output = self.run_command()
        self.assertIn(f'#{self.without_trade.id}', output)
        self.assertIn(f'#{self.wrong_type.id}', output)
        self.assertNotIn(f'#{self.good.id}', output)

    def test_report_finds_published_without_photos(self):
        """Опубликованное объявление без фото попадает в отчёт"""
        active, _ = RealtyAdvStatus.objects.get_or_create(
            id=STATUS_ACTIVE_ID, defaults={'status': 'Активно'}
        )
        Realty.objects.filter(pk=self.good.pk).update(realty_status=active)

        output = self.run_command()

        self.assertIn(
            f'Опубликованное объявление без фото: 1\n  #{self.good.id}', output
        )

    def test_report_changes_nothing(self):
        """Без --fix данные не трогаются"""
        self.run_command()
        self.without_trade.refresh_from_db()
        self.assertFalse(self.without_trade.is_deleted)

    def test_fix_repairs_broken_realty(self):
        """С --fix лишний тип снимается, объявление без сделки прячется"""
        self.run_command('--fix')

        self.wrong_type.refresh_from_db()
        self.without_trade.refresh_from_db()
        self.good.refresh_from_db()

        self.assertIsNone(self.wrong_type.commercial_type)
        self.assertTrue(self.without_trade.is_deleted)
        self.assertFalse(self.good.is_deleted)


class AuditDuplicatesTest(TestCase):
    """Команда ревизии находит и сливает дубли улиц и адресов."""

    @classmethod
    def setUpTestData(cls):
        owner = create_user('dupowner')
        cls.city = City.objects.create(name='Москва')
        cls.first, cls.second = (
            Street.objects.create(name='Арбат', city=cls.city) for _ in range(2)
        )
        cls.other = Street.objects.create(name='Арбат', city=cls.city, zone=None)
        cls.different = Street.objects.create(name='Тверская', city=cls.city)
        cls.realties = [create_realty(owner), create_realty(owner)]
        # Два одинаковых дома, каждый на своей копии улицы
        for realty, street in zip(cls.realties, (cls.first, cls.second), strict=True):
            Address.objects.filter(pk=realty.address_id).update(
                street=street, house_number='5', latitude=55.75, longitude=37.6
            )

    def run_command(self, *args):
        out = StringIO()
        call_command('audit_realty', *args, stdout=out)
        return out.getvalue()

    def test_report_counts_duplicates(self):
        """Отчёт считает лишние копии и ничего не меняет"""
        output = self.run_command()

        self.assertIn('Дубли улиц: 2 лишних', output)
        self.assertIn('«Арбат» × 3', output)
        self.assertEqual(Street.objects.filter(name='Арбат').count(), 3)

    def test_fix_merges_streets_and_then_addresses(self):
        """С --fix остаётся одна улица и один адрес, объявления на месте"""
        self.run_command('--fix')

        self.assertEqual(
            list(Street.objects.filter(name='Арбат').values_list('id', flat=True)),
            [self.first.id],
        )
        self.assertTrue(Street.objects.filter(pk=self.different.pk).exists())
        addresses = {
            Realty.objects.get(pk=realty.pk).address_id for realty in self.realties
        }
        self.assertEqual(len(addresses), 1)
        self.assertEqual(
            Address.objects.get(pk=addresses.pop()).street_id, self.first.id
        )

    def test_fix_is_repeatable(self):
        """Второй прогон уже ничего не находит"""
        self.run_command('--fix')
        output = self.run_command()

        self.assertIn('Дубли улиц: нет', output)
        self.assertIn('Дубли адресов: нет', output)


class StreetDirectoryTest(TestCase):
    """Правка адреса не трогает справочник улиц: на улицу ссылаются и соседи."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = create_user('streetowner')
        cls.city = City.objects.create(name='Москва')
        cls.zone = Zone.objects.create(name='Пресненский')
        cls.district = District.objects.create(name='ЦАО')
        cls.street = Street.objects.create(
            name='Тверская', city=cls.city, zone=cls.zone, district=cls.district
        )
        cls.realty = create_realty(cls.owner, trade_type='sale')
        cls.neighbour = create_realty(cls.owner, trade_type='sale')
        for realty in (cls.realty, cls.neighbour):
            realty.address.street = cls.street
            realty.address.save()

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    def patch_street(self, **street):
        return self.client.patch(
            f'{SALES_URL}{self.realty.sale_profile.id}/',
            {'address': {'street': street}},
            format='json',
        )

    def test_existing_street_is_not_renamed(self):
        """Смена улицы в объявлении не переименовывает улицу у соседей"""
        response = self.patch_street(name='Ленина')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

        self.street.refresh_from_db()
        self.neighbour.refresh_from_db()

        self.assertEqual(self.street.name, 'Тверская')
        self.assertEqual(self.neighbour.address.street.name, 'Тверская')

    def test_zone_and_district_survive_partial_update(self):
        """Район и округ не обнуляются, если их не передали"""
        self.patch_street(name='Ленина')

        self.realty.refresh_from_db()
        street = self.realty.address.street

        self.assertEqual(street.name, 'Ленина')
        self.assertEqual(street.zone_id, self.zone.id)
        self.assertEqual(street.district_id, self.district.id)

    def test_existing_street_is_reused(self):
        """Если такая улица уже есть, новая не заводится"""
        Street.objects.create(
            name='Ленина', city=self.city, zone=self.zone, district=self.district
        )
        before = Street.objects.count()

        self.patch_street(name='Ленина')

        self.assertEqual(Street.objects.count(), before)

    def test_duplicate_streets_do_not_break_update(self):
        """Дубли в справочнике улиц не роняют правку адреса в 500"""
        for _ in range(2):
            Street.objects.create(
                name='Ленина', city=self.city, zone=self.zone, district=self.district
            )

        response = self.patch_street(name='Ленина')

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.realty.refresh_from_db()
        self.assertEqual(self.realty.address.street.name, 'Ленина')


class RealtyPhotosRequiredTest(TemporaryMediaMixin, TestCase):
    """Без фото объявление не подаётся и не подаётся заново."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = create_user('photoowner')
        cls.archived, _ = RealtyAdvStatus.objects.get_or_create(status='В архиве')
        cls.moderation, _ = RealtyAdvStatus.objects.get_or_create(status='На модерации')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    def sale_url(self, realty):
        return f'{SALES_URL}{realty.sale_profile.id}/'

    def with_photo(self, realty):
        RealtyPhoto.objects.create(
            realty=realty, image=ContentFile(b'x', name='a.png'), sorter=1
        )
        return realty.realty_photos.get()

    def test_last_photo_cannot_be_removed(self):
        """Правка не может убрать последнее фото"""
        realty = create_realty(self.owner, trade_type='sale')
        self.with_photo(realty)

        response = self.client.patch(
            self.sale_url(realty), {'photos_upload': []}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(realty.realty_photos.count(), 1)

    def test_photo_can_be_replaced(self):
        """Старое фото можно заменить новым"""
        realty = create_realty(self.owner, trade_type='sale')
        self.with_photo(realty)

        response = self.client.patch(
            self.sale_url(realty), {'photos_upload': [PHOTO]}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(realty.realty_photos.count(), 1)

    def test_edit_without_photo_fields_is_allowed(self):
        """Правка без полей фото у старого объявления без фото проходит"""
        realty = create_realty(self.owner, trade_type='sale')

        response = self.client.patch(
            self.sale_url(realty), {'description': 'Новое'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_resubmit_without_photos_is_rejected(self):
        """Из архива на модерацию без фото не подать"""
        realty = create_realty(self.owner, realty_status=self.archived)

        response = self.client.patch(
            STATUS_URL.format(realty.id),
            {'realty_status': self.moderation.id},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_resubmit_with_photo_is_allowed(self):
        """С фото объявление из архива подаётся заново"""
        realty = create_realty(self.owner, realty_status=self.archived)
        self.with_photo(realty)

        response = self.client.patch(
            STATUS_URL.format(realty.id),
            {'realty_status': self.moderation.id},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)


def picture_bytes(image_format):
    """Настоящая картинка 1×1 в нужном формате."""
    buffer = BytesIO()
    Image.new('RGB', (1, 1)).save(buffer, image_format)
    return buffer.getvalue()


def base64_photo(raw, mime='image/png'):
    return f'data:{mime};base64,{base64.b64encode(raw).decode()}'


class PhotoErrorsTest(TemporaryMediaMixin, TestCase):
    """Ошибки фото понятны пользователю и не роняют сервер."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = create_user('photoerrors')
        cls.sale = create_realty(cls.owner, trade_type='sale')
        cls.rent = create_realty(cls.owner, trade_type='rent')
        cls.stranger_realty = create_realty(create_user('photostranger'))

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    def photo_of(self, realty):
        return RealtyPhoto.objects.create(
            realty=realty, image=ContentFile(b'x', name='a.png'), sorter=1
        )

    def patch_sale(self, photos):
        return self.client.patch(
            f'{SALES_URL}{self.sale.sale_profile.id}/',
            {'photos_upload': photos},
            format='json',
        )

    def patch_rent(self, photos):
        return self.client.patch(
            f'{RENTS_URL}{self.rent.rent_profile.id}/',
            {'realty': {'photos_upload': photos}},
            format='json',
        )

    def assert_photo_error(self, response, message):
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(message, str(response.data))

    def test_too_many_photos(self):
        """Шесть фото — 400 с понятным лимитом"""
        self.assert_photo_error(
            self.patch_sale([PHOTO] * 6), PHOTOS_TOO_MANY.format(max=5)
        )

    def test_repeated_photo(self):
        """Одно фото дважды — 400"""
        photo = self.photo_of(self.sale)
        self.assert_photo_error(self.patch_sale([photo.id, photo.id]), PHOTO_REPEATED)

    def test_foreign_photo_in_sale_and_rent(self):
        """Чужое фото не подставить ни в продажу, ни в аренду"""
        foreign = self.photo_of(self.stranger_realty)
        message = PHOTO_NOT_OWN.format(photo_id=foreign.id)
        for name, send in (('sale', self.patch_sale), ('rent', self.patch_rent)):
            with self.subTest(trade=name):
                self.assert_photo_error(send([foreign.id]), message)
        self.assertEqual(foreign.realty_id, self.stranger_realty.id)

    def test_own_photo_in_rent_is_kept(self):
        """Своё фото в аренде проходит проверку"""
        own = self.photo_of(self.rent)
        response = self.patch_rent([own.id, PHOTO])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.rent.realty_photos.count(), 2)

    def test_wrong_shapes(self):
        """Не список, не фото и битая строка — 400 по-русски, а не 500"""
        for photos, message in (
            ('data:image/png;base64,AAAA', PHOTOS_NOT_A_LIST),
            ([{'id': 1}], PHOTO_WRONG_ITEM),
            ([True], PHOTO_WRONG_ITEM),
            (['data:image/png'], PHOTO_UNREADABLE),
            (['data:image/png;base64,A'], PHOTO_UNREADABLE),
        ):
            with self.subTest(photos=photos):
                self.assert_photo_error(self.patch_sale(photos), message)

    def test_not_a_picture_is_rejected(self):
        """Пустая строка, мусор и не-картинка не сохраняются как фото"""
        for photos, message in (
            (['data:image/png;base64,'], PHOTO_UNREADABLE),
            (['data:image/png;base64,!!!!'], PHOTO_UNREADABLE),
            ([base64_photo(b'hello, world')], PHOTO_WRONG_FORMAT),
            ([base64_photo(picture_bytes('GIF'))], PHOTO_WRONG_FORMAT),
        ):
            with self.subTest(photos=photos[0][:40]):
                self.assert_photo_error(self.patch_sale(photos), message)
        self.assertFalse(self.sale.realty_photos.exists())

    def test_extension_comes_from_content(self):
        """Расширение файла — по содержимому, а не по заголовку строки"""
        disguised = base64_photo(picture_bytes('PNG'), mime='image/svg+xml')

        response = self.patch_sale([disguised])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(self.sale.realty_photos.get().image.name.endswith('.png'))

    def test_phone_jpeg_with_extra_frames_is_accepted(self):
        """JPEG с дополнительными кадрами (MPO) — обычное фото с телефона"""
        buffer = BytesIO()
        Image.new('RGB', (2, 2)).save(
            buffer, 'MPO', save_all=True, append_images=[Image.new('RGB', (2, 2))]
        )

        response = self.patch_sale([base64_photo(buffer.getvalue(), 'image/jpeg')])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(self.sale.realty_photos.get().image.name.endswith('.jpg'))

    def test_photo_over_size_limit_is_rejected(self):
        """Фото больше лимита — 400 с понятным текстом, объявление не меняется"""
        noise = Image.frombytes('RGB', (700, 600), os.urandom(700 * 600 * 3))
        buffer = BytesIO()
        noise.save(buffer, 'PNG')
        self.assertGreater(len(buffer.getvalue()), 1024 * 1024)

        with patch('config.constants.MAX_PHOTO_SIZE', 1024 * 1024):
            response = self.patch_sale([base64_photo(buffer.getvalue())])

        self.assert_photo_error(response, PHOTO_TOO_LARGE.format(max=1))
        self.assertFalse(self.sale.realty_photos.exists())

    def test_photo_exactly_at_size_limit_is_accepted(self):
        """Фото ровно по лимиту проходит"""
        raw = picture_bytes('PNG')

        with patch('config.constants.MAX_PHOTO_SIZE', len(raw)):
            response = self.patch_sale([base64_photo(raw)])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_base64_with_line_breaks_is_accepted(self):
        """Переносы строк внутри base64 не мешают"""
        head, body = PHOTO.split(',', 1)
        wrapped = (
            head + ',' + '\n'.join(body[i : i + 20] for i in range(0, len(body), 20))
        )

        response = self.patch_sale([wrapped])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_broken_photo_in_old_field(self):
        """Старое поле uploaded_photos на битой строке — 400, а не 500"""
        response = self.client.patch(
            f'{SALES_URL}{self.sale.sale_profile.id}/',
            {'uploaded_photos': ['data:image/png']},
            format='json',
        )

        self.assert_photo_error(response, PHOTO_UNREADABLE)


class LatestRealtyPrivacyTest(TestCase):
    """«Последние» показывают данные владельца только авторизованным."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = create_user('latestowner', first_name='Иван')
        active, _ = RealtyAdvStatus.objects.get_or_create(
            id=STATUS_ACTIVE_ID, defaults={'status': 'Активно'}
        )
        cls.realty = create_realty(cls.owner, trade_type='sale', realty_status=active)

    def card(self, client):
        response = client.get(LATEST_URL, {'trade_type': 'sale'})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return next(
            item for item in response.data['results'] if item['id'] == self.realty.id
        )

    def test_anonymous_does_not_see_owner(self):
        """Аноним не видит имени и id владельца"""
        card = self.card(APIClient())

        self.assertNotIn('owner_name', card)
        self.assertNotIn('owner_id', card)
        self.assertIn('commission', card)

    def test_authenticated_sees_owner(self):
        """Авторизованный видит, как и раньше"""
        client = APIClient()
        client.force_authenticate(user=create_user('latestviewer'))

        self.assertEqual(self.card(client)['owner_name'], 'Иван')


class PublishedAtOnCreateTest(TestCase):
    """Объявление, заведённое сразу активным, получает дату публикации."""

    def test_created_active_gets_published_at(self):
        """Без даты оно не попало бы в «новые» и не ушло бы в архив по сроку"""
        active, _ = RealtyAdvStatus.objects.get_or_create(
            id=STATUS_ACTIVE_ID, defaults={'status': 'Активно'}
        )
        realty = create_realty(create_user('activeowner'), realty_status=active)

        self.assertIsNotNone(realty.published_at)


class FavoriteBadRequestTest(TestCase):
    """Нечисловой realty_id — 400, а не падение сервера."""

    @classmethod
    def setUpTestData(cls):
        cls.user = create_user('favbadrequest')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_non_numeric_realty_id(self):
        """realty_id: "abc" — 400"""
        response = self.client.post(FAVORITES_URL, {'realty_id': 'abc'}, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('realty_id', response.json())
