"""Загрузка и удаление аватарки: форматы, размер, разрешение, тексты ошибок."""

import io
import os

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from PIL import Image
from rest_framework import status
from rest_framework.test import APIClient

from config.constants import MAX_AVATAR_SIZE
from tests.factories import TemporaryMediaMixin, create_user
from users.serializers import AVATAR_TOO_MANY_PIXELS
from users.validators import (
    AVATAR_SINGLE_FILE,
    AVATAR_TOO_LARGE,
    AVATAR_WRONG_FORMAT,
)

AVATAR_URL = '/api/users/me/avatar/'
PROFILE_URL = '/api/users/profile/'


def make_heavy_image(name='big.png'):
    """Картинка заведомо больше допустимого размера."""
    side = 1500
    image = Image.frombytes('RGB', (side, side), os.urandom(side * side * 3))
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    buffer.seek(0)
    return SimpleUploadedFile(name, buffer.read(), content_type='image/png')


def make_image(name='avatar.jpg', size=(200, 200), image_format='JPEG'):
    """Картинка заданного размера в виде загружаемого файла."""
    buffer = io.BytesIO()
    Image.new('RGB', size, color='green').save(buffer, format=image_format)
    buffer.seek(0)
    content_type = f'image/{image_format.lower()}'
    return SimpleUploadedFile(name, buffer.read(), content_type=content_type)


class AvatarUploadTest(TestCase):
    """Загрузка аватарки."""

    def setUp(self):
        self.client = APIClient()
        self.user = create_user('avatarowner')
        self.client.force_authenticate(self.user)

    def upload(self, avatar):
        return self.client.patch(AVATAR_URL, {'avatar': avatar}, format='multipart')

    def test_jpg_is_accepted(self):
        """Обычная картинка загружается"""
        response = self.upload(make_image())

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.avatar)

    def test_webp_is_accepted(self):
        """Формат webp разрешен для аватарки"""
        response = self.upload(make_image('avatar.webp', image_format='WEBP'))

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_text_file_is_rejected(self):
        """Текстовый файл отклоняется с перечнем форматов"""
        wrong = SimpleUploadedFile('notes.txt', b'just text', content_type='text/plain')

        response = self.upload(wrong)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(AVATAR_WRONG_FORMAT, response.data['avatar'])

    def test_too_large_file_is_rejected(self):
        """Файл больше пяти мегабайт отклоняется с понятным текстом"""
        heavy = make_heavy_image()
        self.assertGreater(heavy.size, MAX_AVATAR_SIZE)

        response = self.upload(heavy)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(AVATAR_TOO_LARGE, response.data['avatar'])

    def test_two_files_are_rejected(self):
        """Два файла в одном запросе отклоняются"""
        response = self.client.patch(
            AVATAR_URL,
            {'avatar': [make_image('one.jpg'), make_image('two.jpg')]},
            format='multipart',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(AVATAR_SINGLE_FILE, response.data['avatar'])

    def test_small_image_is_rejected(self):
        """Картинка меньше ста пикселей отклоняется"""
        response = self.upload(make_image('small.jpg', size=(50, 50)))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('avatar', response.data)

    def test_anonymous_cannot_upload(self):
        """Без авторизации аватарку не загрузить"""
        self.client.force_authenticate(None)

        response = self.upload(make_image())

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class AvatarDeleteTest(TestCase):
    """Удаление аватарки."""

    def setUp(self):
        self.client = APIClient()
        self.user = create_user('avatardeleter')
        self.client.force_authenticate(self.user)

    def test_avatar_is_deleted(self):
        """Загруженная аватарка удаляется"""
        self.client.patch(AVATAR_URL, {'avatar': make_image()}, format='multipart')

        response = self.client.delete(AVATAR_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar)

    def test_delete_without_avatar_gives_404(self):
        """Удаление несуществующей аватарки дает 404"""
        response = self.client.delete(AVATAR_URL)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class AvatarWebpTest(TemporaryMediaMixin, TestCase):
    """Аватар хранится квадратом 256×256 в WebP, откуда бы ни пришёл."""

    def setUp(self):
        self.client = APIClient()
        self.user = create_user('avatarwebp')
        self.client.force_authenticate(self.user)

    def stored_avatar(self):
        self.user.refresh_from_db()
        self.assertTrue(self.user.avatar.name.endswith('.webp'), self.user.avatar.name)
        self.user.avatar.open('rb')
        try:
            with Image.open(self.user.avatar) as picture:
                picture.load()
                return picture
        finally:
            self.user.avatar.close()

    def test_wide_jpg_becomes_webp_square(self):
        """Широкий JPG обрезается по центру до квадрата 256×256 в WebP"""
        buffer = io.BytesIO()
        wide = Image.new('RGB', (600, 200), color='red')
        wide.paste(Image.new('RGB', (200, 200), color='blue'), (200, 0))
        wide.save(buffer, 'JPEG')
        upload = SimpleUploadedFile('wide.jpg', buffer.getvalue(), 'image/jpeg')

        response = self.client.patch(AVATAR_URL, {'avatar': upload}, format='multipart')

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        picture = self.stored_avatar()
        self.assertEqual(picture.format, 'WEBP')
        self.assertEqual(picture.size, (256, 256))
        red, green, blue = picture.convert('RGB').getpixel((128, 128))
        self.assertGreater(blue, red)  # в квадрат попал центр, а не левый край

    def test_small_avatar_is_scaled_up(self):
        """Минимальные 100×100 растягиваются до 256×256"""
        response = self.client.patch(
            AVATAR_URL, {'avatar': make_image(size=(100, 100))}, format='multipart'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.stored_avatar().size, (256, 256))

    def test_transparent_png_keeps_transparency(self):
        """Прозрачный фон PNG не превращается в чёрный"""
        buffer = io.BytesIO()
        Image.new('RGBA', (300, 300), (0, 0, 0, 0)).save(buffer, 'PNG')
        upload = SimpleUploadedFile('clear.png', buffer.getvalue(), 'image/png')

        response = self.client.patch(AVATAR_URL, {'avatar': upload}, format='multipart')

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.stored_avatar().convert('RGBA').getpixel((10, 10))[3], 0)

    def test_rotated_phone_photo_is_upright(self):
        """Поворот из EXIF применяется: фото с телефона не ложится набок"""
        buffer = io.BytesIO()
        tall = Image.new('RGB', (200, 400), color='red')
        tall.paste(Image.new('RGB', (200, 200), color='blue'), (0, 0))
        exif = Image.Exif()
        exif[0x0112] = 6  # снято повёрнутым на 90°, показывать по часовой
        tall.save(buffer, 'JPEG', exif=exif)
        upload = SimpleUploadedFile('phone.jpg', buffer.getvalue(), 'image/jpeg')

        response = self.client.patch(AVATAR_URL, {'avatar': upload}, format='multipart')

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        picture = self.stored_avatar().convert('RGB')
        # после поворота синяя половина справа, красная слева
        self.assertGreater(picture.getpixel((240, 128))[2], 200)
        self.assertGreater(picture.getpixel((15, 128))[0], 200)

    def test_profile_upload_is_converted_too(self):
        """Аватар через профиль тоже сохраняется в WebP 256×256"""
        response = self.client.patch(
            PROFILE_URL, {'avatar': make_image(size=(300, 400))}, format='multipart'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.stored_avatar().size, (256, 256))

    def test_huge_resolution_in_small_file_is_rejected(self):
        """Маленький файл с огромной картинкой не раскодируется — 400"""
        buffer = io.BytesIO()
        Image.new('RGB', (6000, 6000), color='green').save(buffer, 'PNG')
        upload = SimpleUploadedFile('huge.png', buffer.getvalue(), 'image/png')
        self.assertLess(upload.size, MAX_AVATAR_SIZE)

        response = self.client.patch(AVATAR_URL, {'avatar': upload}, format='multipart')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data['avatar'], [AVATAR_TOO_MANY_PIXELS])
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar)

    def test_big_phone_jpeg_is_accepted(self):
        """Большое JPEG-фото проходит: оно раскодируется в уменьшенном виде"""
        buffer = io.BytesIO()
        Image.new('RGB', (8000, 6000), color='green').save(buffer, 'JPEG')
        upload = SimpleUploadedFile('phone.jpg', buffer.getvalue(), 'image/jpeg')
        self.assertLess(upload.size, MAX_AVATAR_SIZE)

        response = self.client.patch(AVATAR_URL, {'avatar': upload}, format='multipart')

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.stored_avatar().size, (256, 256))
