"""PATCH профиля: служебные поля не меняются молча, а дают 400."""

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from tests.factories import create_user

PROFILE_URL = '/api/users/profile/'


class ProfileServiceFieldsTest(TestCase):
    def setUp(self):
        self.user = create_user('serviceprofile')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_service_fields_are_rejected(self):
        """is_active, is_staff и прочие служебные поля — 400 по каждому"""
        for field, value in (
            ('is_active', False),
            ('is_staff', True),
            ('is_superuser', True),
            ('is_deleted', True),
            ('id', 999),
        ):
            with self.subTest(field=field):
                response = self.client.patch(PROFILE_URL, {field: value}, format='json')

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data)

        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertFalse(self.user.is_staff)

    def test_name_with_service_field_changes_nothing(self):
        """Вместе со служебным полем не сохраняется и остальное"""
        response = self.client.patch(
            PROFILE_URL, {'first_name': 'Анна', 'is_active': False}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.user.refresh_from_db()
        self.assertNotEqual(self.user.first_name, 'Анна')

    def test_regular_fields_still_work(self):
        """Имя меняется как раньше"""
        response = self.client.patch(PROFILE_URL, {'first_name': 'Анна'}, format='json')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
