"""Общие хелперы для тестов: собирают объекты со всеми обязательными связями."""

import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.test import override_settings

from realty.models import Realty, Rent, Sale
from realty_addresses.models import Address
from realty_specificities.models import AboutApartment, SalesParameters
from realty_values.models import (
    CommunicationMethod,
    HousingType,
    RealtyAdvStatus,
    RealtyType,
    RoomsNumber,
    SaleType,
    TradeParticipant,
)

User = get_user_model()

PHOTO = (
    'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4'
    'nGM4ceIEAAS0AlkWLoFAAAAAAElFTkSuQmCC'
)


class TemporaryMediaMixin:
    """Фото из тестов пишутся во временную папку, а не в media проекта."""

    @classmethod
    def setUpClass(cls):
        cls._media_root = tempfile.mkdtemp()
        cls._media_override = override_settings(MEDIA_ROOT=cls._media_root)
        cls._media_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._media_override.disable()
        shutil.rmtree(cls._media_root, ignore_errors=True)


def create_user(username, **kwargs):
    """Пользователь с уникальными email и телефоном на основе username."""
    defaults = {
        'password': 'Testpass123',
        'email': f'{username}@test.com',
        'phone_number': f'+7900{abs(hash(username)) % 10**7:07d}',
    }
    defaults.update(kwargs)
    return User.objects.create_user(username=username, **defaults)


def create_realty(
    owner, realty_type_name='Квартира', realty_type=None, trade_type=None, **kwargs
):
    """Объявление со всеми обязательными связями.
    trade_type='sale' или 'rent' дополнительно заводит продажу или аренду."""
    if realty_type is None:
        realty_type, _ = RealtyType.objects.get_or_create(
            type=realty_type_name, defaults={'is_commercial': False}
        )

    owner_type, _ = TradeParticipant.objects.get_or_create(participant='Собственник')
    communication_method, _ = CommunicationMethod.objects.get_or_create(method='Звонок')
    realty_status = kwargs.pop('realty_status', None)
    if realty_status is None:
        realty_status, _ = RealtyAdvStatus.objects.get_or_create(status='Опубликовано')
    rooms_number, _ = RoomsNumber.objects.get_or_create(number_of_rooms='2')

    address = Address.objects.create(house_number='1', latitude=55.7, longitude=37.6)
    about_apartment = AboutApartment.objects.create(
        number_of_rooms=rooms_number, area=50.0, floor=2, floors_number=9
    )

    realty = Realty.objects.create(
        owner=owner,
        realty_type=realty_type,
        address=address,
        about_apartment=about_apartment,
        description='Тестовое объявление',
        price=1000000,
        owner_type=owner_type,
        communication_method=communication_method,
        realty_status=realty_status,
        **kwargs,
    )

    if trade_type == 'sale':
        housing_type, _ = HousingType.objects.get_or_create(type='Вторичное жилье')
        sale_type, _ = SaleType.objects.get_or_create(type='Свободная продажа')
        sales_parameters = SalesParameters.objects.create(
            housing_type=housing_type, sale_type=sale_type
        )
        Sale.objects.create(realty=realty, sales_parameters=sales_parameters)
    elif trade_type == 'rent':
        Rent.objects.create(realty=realty)

    return realty
