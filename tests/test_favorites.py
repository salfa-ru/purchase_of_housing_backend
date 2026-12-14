from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from config import constants
from favorites.models import Favorite
from realty.models import Realty
from realty_values.models import RealtyAdvStatus, RealtyType
from tests.factories import create_realty, create_user

User = get_user_model()


class FavoriteCreateViewTest(TestCase):
    def setUp(self):
        self.client = APIClient()

        self.user = User.objects.create_user(
            username='testuser',
            password='testpass123',
            email='test@test.com',
            phone_number='1234567890',
        )
        self.client.force_authenticate(user=self.user)

        self.realty_id = 1
        self.realty_exists = Realty.objects.filter(id=self.realty_id).exists()

    def test_duplicate_favorite_returns_400(self):
        """Дубликат → 400"""
        if not self.realty_exists:
            self.skipTest("Realty with id=1 doesn't exist")

        response1 = self.client.post(
            '/api/favorites/create/', {'realty_id': self.realty_id}
        )
        self.assertEqual(response1.status_code, status.HTTP_201_CREATED)

        response2 = self.client.post(
            '/api/favorites/create/', {'realty_id': self.realty_id}
        )
        self.assertEqual(response2.status_code, status.HTTP_400_BAD_REQUEST)

    def test_nonexistent_realty_returns_404(self):
        """Несуществующий realty_id → 404"""
        response = self.client.post('/api/favorites/create/', {'realty_id': 99999})
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_missing_realty_id_returns_400(self):
        """realty_id не передан → 400"""
        response = self.client.post('/api/favorites/create/', {})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('realty_id', response.data)


class FavoritePaginationTest(TestCase):
    """Пагинация списка избранного."""

    PAGE_SIZE = constants.FAVORITES_PAGESIZE_DEFAULT
    TOTAL = 2 * PAGE_SIZE + 1  # три страницы, на последней одна запись

    def setUp(self):
        self.client = APIClient()

        self.user = User.objects.create_user(
            username='pageuser',
            password='testpass123',
            email='page@test.com',
            phone_number='+79000000003',
        )
        self.client.force_authenticate(user=self.user)

        for _ in range(self.TOTAL):
            Favorite.objects.create(
                user=self.user, realty=create_realty(owner=self.user)
            )

    def test_first_page(self):
        """Первая страница — PAGE_SIZE записей и данные для навигации"""
        response = self.client.get('/api/favorites/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['results']), self.PAGE_SIZE)
        self.assertEqual(response.data['count'], self.TOTAL)
        self.assertEqual(response.data['page_size'], self.PAGE_SIZE)
        self.assertEqual(response.data['pages_total'], 3)
        self.assertEqual(response.data['current_page'], 1)
        self.assertIsNotNone(response.data['next'])
        self.assertIsNone(response.data['previous'])

    def test_last_page(self):
        """Последняя страница — остаток записей, next пустой"""
        response = self.client.get('/api/favorites/?page=3')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['results']), self.TOTAL % self.PAGE_SIZE)
        self.assertEqual(response.data['current_page'], 3)
        self.assertIsNone(response.data['next'])
        self.assertIsNotNone(response.data['previous'])

    def test_unviewed_count_counts_all_favorites(self):
        """unviewed_count считается по всему избранному, а не по странице"""
        viewed = Favorite.objects.filter(user=self.user)[:2]
        Favorite.objects.filter(id__in=[f.id for f in viewed]).update(is_viewed=True)

        response = self.client.get('/api/favorites/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['unviewed_count'], self.TOTAL - 2)
        self.assertEqual(len(response.data['results']), self.PAGE_SIZE)

    def test_nonexistent_page_returns_404(self):
        """Несуществующая страница → 404"""
        response = self.client.get('/api/favorites/?page=99')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_pagination_works_with_filters(self):
        """Фильтр и пагинация работают вместе"""
        response = self.client.get('/api/favorites/?is_commercial=false')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], self.TOTAL)
        self.assertEqual(len(response.data['results']), self.PAGE_SIZE)


class FavoriteRealtyTypeFilterTest(TestCase):
    """Фильтр избранного по типу недвижимости."""

    def setUp(self):
        self.client = APIClient()

        self.user = User.objects.create_user(
            username='typeuser',
            password='testpass123',
            email='type@test.com',
            phone_number='+79000000004',
        )
        self.client.force_authenticate(user=self.user)

        for _ in range(2):
            Favorite.objects.create(
                user=self.user, realty=create_realty(owner=self.user)
            )
        Favorite.objects.create(
            user=self.user,
            realty=create_realty(owner=self.user, realty_type_name='Апартаменты'),
        )

    def test_filter_by_russian_name(self):
        """Фильтр по названию из справочника"""
        response = self.client.get('/api/favorites/?realty_type=Квартира')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 2)

    def test_filter_is_case_insensitive(self):
        """Регистр значения не важен"""
        response = self.client.get('/api/favorites/?realty_type=квартира')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 2)

    def test_filter_by_english_alias(self):
        """Английский алиас типа"""
        response = self.client.get('/api/favorites/?realty_type=apartment')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 2)

    def test_filter_by_several_types(self):
        """Несколько типов через запятую"""
        response = self.client.get('/api/favorites/?realty_type=Квартира,Апартаменты')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 3)

    def test_spaces_after_comma_are_allowed(self):
        """Пробелы после запятой не мешают"""
        response = self.client.get('/api/favorites/?realty_type=Квартира, Апартаменты')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 3)

    def test_unknown_type_returns_400(self):
        """Неизвестный тип → 400"""
        response = self.client.get('/api/favorites/?realty_type=invalid')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('realty_type', response.data)

    def test_unknown_type_in_list_returns_400(self):
        """Невалидный элемент перечисления отклоняет весь запрос"""
        response = self.client.get('/api/favorites/?realty_type=Квартира,invalid')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('realty_type', response.data)

    def test_empty_value_returns_400(self):
        """Пустое значение → 400"""
        response = self.client.get('/api/favorites/?realty_type=')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('realty_type', response.data)

    def test_without_param_returns_all(self):
        """Без параметра отдаётся всё избранное"""
        response = self.client.get('/api/favorites/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 3)


class FavoriteCommercialAliasTest(TestCase):
    """Алиас commercial разворачивается во все коммерческие типы справочника."""

    def setUp(self):
        self.client = APIClient()
        self.user = create_user('aliasowner')
        self.client.force_authenticate(user=self.user)

        self.office = RealtyType.objects.get(type='Офис')
        self.warehouse = RealtyType.objects.get(type='Склад')

        self.commercial = create_realty(self.user, realty_type=self.office)
        self.warehouse_realty = create_realty(self.user, realty_type=self.warehouse)
        self.residential = create_realty(self.user, realty_type_name='Квартира')

        for realty in (self.commercial, self.warehouse_realty, self.residential):
            Favorite.objects.create(user=self.user, realty=realty)

    def test_alias_returns_all_commercial(self):
        """?realty_type=commercial отдаёт объекты всех коммерческих типов"""
        response = self.client.get('/api/favorites/?realty_type=commercial')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        ids = {item['realty']['id'] for item in response.data['results']}
        self.assertEqual(ids, {self.commercial.id, self.warehouse_realty.id})

    def test_alias_is_case_insensitive(self):
        """Регистр в алиасе не важен"""
        response = self.client.get('/api/favorites/?realty_type=COMMERCIAL')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['results']), 2)

    def test_alias_combines_with_plain_type(self):
        """Алиас перечисляется вместе с обычным типом через запятую"""
        response = self.client.get('/api/favorites/?realty_type=commercial,Квартира')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data['results']), 3)


class FavoriteUnavailableLastTest(TestCase):
    """Снятые, архивные и удалённые объявления — в конце избранного."""

    def setUp(self):
        self.client = APIClient()
        self.user = create_user('unavailablelast')
        self.client.force_authenticate(user=self.user)

        published, _ = RealtyAdvStatus.objects.get_or_create(
            id=constants.STATUS_ACTIVE_ID, defaults={'status': 'Опубликовано'}
        )
        archived_status, _ = RealtyAdvStatus.objects.get_or_create(
            id=constants.STATUS_ARCHIVED_ID, defaults={'status': 'В архиве'}
        )
        # Порядок добавления: недоступные добавлены позже активных, поэтому
        # без группировки они оказались бы наверху при -added_at
        self.active_old = create_realty(self.user, realty_status=published)
        self.active_new = create_realty(self.user, realty_status=published)
        self.archived = create_realty(self.user, realty_status=archived_status)
        self.deleted = create_realty(self.user, realty_status=published)
        Realty.objects.filter(id=self.deleted.id).update(is_deleted=True)
        for realty in (self.active_old, self.active_new, self.archived, self.deleted):
            Favorite.objects.create(user=self.user, realty=realty)

    def ids(self, query=''):
        response = self.client.get(f'/api/favorites/{query}')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        return [item['realty']['id'] for item in response.data['results']]

    def test_newest_first_keeps_unavailable_last(self):
        """По умолчанию: сначала новые среди активных, потом новые среди снятых"""
        self.assertEqual(
            self.ids(),
            [self.active_new.id, self.active_old.id, self.deleted.id, self.archived.id],
        )

    def test_oldest_first_keeps_unavailable_last(self):
        """ordering=added_at тоже не поднимает снятые наверх"""
        self.assertEqual(
            self.ids('?ordering=added_at'),
            [self.active_old.id, self.active_new.id, self.archived.id, self.deleted.id],
        )
