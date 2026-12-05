import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Card, CardProgress, Set


class QuickEditTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('owner', password='pass12345')
        self.other = User.objects.create_user('other', password='pass12345')
        self.set_obj = Set.objects.create(user=self.user, title='Test dəsti')
        self.card = Card.objects.create(
            set=self.set_obj,
            term='old term',
            definition='old definition',
            accepted_answers='old accepted',
            custom_options=['old wrong'],
            image_side='front',
            is_starred=True,
            position=1,
        )
        self.progress = CardProgress.objects.create(
            user=self.user, card=self.card, mastery=72, level=3,
            attempts=9, correct_count=7, wrong_count=2,
        )
        self.client.login(username='owner', password='pass12345')

    def test_study_payload_contains_quick_edit_data(self):
        resp = self.client.get(reverse('study', args=[self.set_obj.id]))
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.context['cards_json'])[0]
        self.assertEqual(data['accepted_answers'], 'old accepted')
        self.assertEqual(data['custom_options'], ['old wrong'])
        self.assertEqual(data['image_side'], 'front')
        self.assertEqual(data['position'], 1)

    def test_quick_edit_updates_card_and_preserves_progress(self):
        resp = self.client.post(
            reverse('quick_edit_card', args=[self.set_obj.id, self.card.id]),
            {
                'term': 'new term',
                'definition': 'new definition',
                'accepted_answers': 'new accepted',
                'custom_options': json.dumps(['wrong one', 'wrong two']),
                'image_side': 'back',
                'position': '1',
            },
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['card']['term'], 'new term')
        self.assertEqual(body['card']['image_side'], 'back')
        self.assertEqual(body['card']['starred'], True)
        self.assertEqual(body['card']['mastery'], 72)

        self.card.refresh_from_db()
        self.progress.refresh_from_db()
        self.assertEqual(self.card.term, 'new term')
        self.assertEqual(self.card.accepted_answers, 'new accepted')
        self.assertEqual(self.card.custom_options, ['wrong one', 'wrong two'])
        self.assertEqual(self.card.image_side, 'back')
        self.assertTrue(self.card.is_starred)
        self.assertEqual(self.progress.mastery, 72)
        self.assertEqual(self.progress.attempts, 9)

    def test_quick_edit_rejects_another_users_card(self):
        self.client.logout()
        self.client.login(username='other', password='pass12345')
        resp = self.client.post(
            reverse('quick_edit_card', args=[self.set_obj.id, self.card.id]),
            {'term': 'hack', 'definition': 'hack', 'position': '1'},
        )
        self.assertEqual(resp.status_code, 404)
