import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import TranslationCache
from .translation import TranslationError, translate_batch


class TranslationServiceTests(TestCase):
    def setUp(self):
        TranslationCache.objects.all().delete()

    def test_cache_and_batch_deduplicate(self):
        calls = []

        def fake_provider(texts, source, target):
            calls.append(list(texts))
            return [text.upper() for text in texts]

        with patch("core.translation._provider_order", return_value=["mymemory"]), \
                patch.dict("core.translation._PROVIDERS", {"mymemory": fake_provider}):
            first = translate_batch(["dog", "dog", "cat"], "en", "az")
            second = translate_batch(["dog", "cat"], "en", "az")

        self.assertEqual([item["translated_text"] for item in first], ["DOG", "DOG", "CAT"])
        self.assertEqual([item["translated_text"] for item in second], ["DOG", "CAT"])
        self.assertEqual(calls, [["dog", "cat"]])
        self.assertFalse(first[0]["cached"])
        self.assertTrue(second[0]["cached"])
        self.assertEqual(TranslationCache.objects.count(), 2)

    def test_same_language_returns_source_without_provider(self):
        with patch("core.translation._provider_order", return_value=[]):
            result = translate_batch(["hello"], "en", "en")
        self.assertEqual(result[0]["translated_text"], "hello")
        self.assertEqual(result[0]["provider"], "same")

    def test_validation_limits(self):
        with self.assertRaises(TranslationError):
            translate_batch(["x" * 2001], "en", "az")
        with self.assertRaises(TranslationError):
            translate_batch(["x"] * 101, "en", "az")


class TranslationEndpointTests(TestCase):
    def setUp(self):
        TranslationCache.objects.all().delete()
        self.user = User.objects.create_user("translator", password="pass12345")
        self.client.login(username="translator", password="pass12345")

        def fake_provider(texts, source, target):
            return [f"AZ:{text}" for text in texts]

        self.patches = [
            patch("core.translation._provider_order", return_value=["mymemory"]),
            patch.dict("core.translation._PROVIDERS", {"mymemory": fake_provider}),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()

    def test_single_translation_post(self):
        response = self.client.post(
            reverse("translate_text"),
            data=json.dumps({"text": "hello", "from": "en", "to": "az"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["translated_text"], "AZ:hello")

    def test_single_translation_get_compatibility(self):
        response = self.client.get(
            reverse("translate_text"),
            {"q": "world", "from": "en", "to": "az"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["translated_text"], "AZ:world")

    def test_batch_translation(self):
        response = self.client.post(
            reverse("translate_batch"),
            data=json.dumps({"texts": ["one", "two"], "from": "en", "to": "az"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["translated_text"] for item in response.json()["translations"]],
            ["AZ:one", "AZ:two"],
        )

    def test_translation_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("translate_text"), {"q": "hello"})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)
