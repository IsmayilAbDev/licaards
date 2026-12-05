import json
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Set, Card, UserProfile, CardProgress, StudyEvent
from .views import _check_answer


class ProgressAndMasteryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='progresser', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Progress Set', language='en')
        self.cards = [
            Card.objects.create(set=self.set, term=f'Term {i}', definition=f'Definition {i}')
            for i in range(6)
        ]

    def test_profile_is_created_for_new_user(self):
        self.assertTrue(UserProfile.objects.filter(user=self.user).exists())

    def test_record_progress_creates_event_and_mastery(self):
        card = self.cards[0]
        resp = self.client.post(reverse('record_progress'), {
            'card_id': card.id, 'correct': '1', 'mode': 'study'
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['ok'])
        self.assertGreater(data['mastery'], 0)
        self.assertEqual(StudyEvent.objects.filter(user=self.user, card=card).count(), 1)
        progress = CardProgress.objects.get(user=self.user, card=card)
        self.assertGreater(progress.mastery, 0)
        self.assertEqual(progress.correct_count, 1)

    def test_wrong_answer_reduces_mastery(self):
        card = self.cards[0]
        self.client.post(reverse('record_progress'), {'card_id': card.id, 'correct': '1', 'mode': 'study'})
        before = CardProgress.objects.get(user=self.user, card=card).mastery
        self.client.post(reverse('record_progress'), {'card_id': card.id, 'correct': '0', 'mode': 'study'})
        after = CardProgress.objects.get(user=self.user, card=card).mastery
        self.assertLess(after, before)

    def test_record_progress_rejects_other_users_card(self):
        other = User.objects.create_user(username='other', password='pass12345')
        other_set = Set.objects.create(user=other, title='Other')
        other_card = Card.objects.create(set=other_set, term='X', definition='Y')
        resp = self.client.post(reverse('record_progress'), {'card_id': other_card.id, 'correct': '1'})
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(StudyEvent.objects.filter(user=self.user, card=other_card).exists())

    def test_statistics_page_renders(self):
        self.client.post(reverse('record_progress'), {'card_id': self.cards[0].id, 'correct': '1'})
        resp = self.client.get(reverse('statistics'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Mənimsəmə bölgüsü')
        self.assertContains(resp, 'Gündəlik hədəf')

    def test_statistics_page_with_no_cards(self):
        empty_user = User.objects.create_user(username='empty', password='pass12345')
        self.client.force_login(empty_user)
        resp = self.client.get(reverse('statistics'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Statistika')

    def test_profile_update(self):
        resp = self.client.get(reverse('profile'))
        self.assertEqual(resp.status_code, 200)
        resp = self.client.post(reverse('profile'), {
            'bio': 'Salam',
            'email': 'demo@example.com',
            'daily_goal': '30',
            'theme': 'light',
            'language': 'es',
        })
        self.assertEqual(resp.status_code, 302)
        self.assertIn('saved=1', resp['Location'])
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.daily_goal, 30)
        self.assertEqual(profile.theme, 'light')
        self.assertEqual(profile.language, 'es')
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'demo@example.com')

    def test_password_reset_page_renders(self):
        resp = self.client.get(reverse('password_reset'))
        self.assertEqual(resp.status_code, 200)

    @override_settings(MAILERS={
        'default': {'BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}
    })
    def test_password_reset_sends_email(self):
        self.user.email = 'reset@example.com'
        self.user.save(update_fields=['email'])
        resp = self.client.post(reverse('password_reset'), {'email': 'reset@example.com'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('reset', mail.outbox[0].body.lower())

    def test_registration_collects_email(self):
        self.client.logout()
        resp = self.client.post(reverse('register'), {
            'username': 'newuser',
            'email': 'new@example.com',
            'password1': 'ComplexPass123!',
            'password2': 'ComplexPass123!',
        })
        self.assertEqual(resp.status_code, 302)
        user = User.objects.get(username='newuser')
        self.assertEqual(user.email, 'new@example.com')

    def test_password_change_view(self):
        resp = self.client.post(reverse('password_change'), {
            'old_password': 'pass12345',
            'new_password1': 'NewComplexPass123!',
            'new_password2': 'NewComplexPass123!',
        })
        self.assertEqual(resp.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('NewComplexPass123!'))

    def test_theme_toggle_endpoint_persists(self):
        resp = self.client.post(reverse('update_theme'), {'theme': 'light'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(UserProfile.objects.get(user=self.user).theme, 'light')
        resp = self.client.post(reverse('update_theme'), {'theme': 'invalid'})
        self.assertEqual(resp.status_code, 400)

    def test_avg_mastery_includes_unstudied_cards(self):
        extra = Card.objects.create(set=self.set, term='Extra', definition='Extra def')
        CardProgress.objects.create(user=self.user, card=self.cards[0], mastery=100, level=5, attempts=2)
        resp = self.client.get(reverse('statistics'))
        self.assertEqual(resp.context['stats']['avg_mastery'], round(100 / 7))
        self.assertEqual(resp.context['stats']['level_rows'][0]['count'], 6)

    def test_broken_streak_displays_zero(self):
        profile = UserProfile.objects.get(user=self.user)
        profile.streak_count = 5
        profile.last_study_date = timezone.localdate() - timedelta(days=2)
        profile.save(update_fields=['streak_count', 'last_study_date'])
        resp = self.client.get(reverse('statistics'))
        self.assertEqual(resp.context['daily']['streak'], 0)

    def test_home_pagination(self):
        for i in range(13):
            Set.objects.create(user=self.user, title=f'Extra {i}')
        resp = self.client.get(reverse('home'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context['sets']), 12)
        self.assertEqual(resp.context['page_obj'].paginator.num_pages, 2)
        resp2 = self.client.get(reverse('home'), {'page': 2})
        self.assertGreaterEqual(len(resp2.context['sets']), 1)


class AnswerDirectionAndCardContentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='answers', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Answers', language='es')
        self.card = Card.objects.create(
            set=self.set, term='el perro', definition='the dog',
            accepted_answers='the hound\na canine'
        )

    def test_accepted_answers_field_is_used(self):
        self.assertTrue(_check_answer(self.card, 'the hound'))
        self.assertTrue(_check_answer(self.card, 'a canine'))

    def test_reverse_direction_checks_term(self):
        self.assertTrue(_check_answer(self.card, 'el perro', 'def_to_term'))
        self.assertFalse(_check_answer(self.card, 'the dog', 'def_to_term'))

    def test_check_answer_endpoint_direction_and_event(self):
        resp = self.client.post(reverse('check_answer'), {
            'card_id': self.card.id,
            'answer': 'EL PERRO',
            'direction': 'def_to_term',
            'mode': 'written',
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['correct'])
        self.assertEqual(data['correct_answer'], 'el perro')
        self.assertEqual(StudyEvent.objects.filter(user=self.user, card=self.card).count(), 1)


class NewTestModeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='modes', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Modes')
        self.cards = [
            Card.objects.create(set=self.set, term=f'Term {i}', definition=f'Definition {i}')
            for i in range(6)
        ]

    def _questions(self, **params):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]), params)
        self.assertEqual(resp.status_code, 200)
        return json.loads(resp.context['questions_json'])

    def test_true_false_mode(self):
        questions = self._questions(mode='tf', order='sequential')
        self.assertEqual(len(questions), 6)
        for q in questions:
            self.assertEqual(q['type'], 'tf')
            self.assertEqual(q['options'], ['Düzgün', 'Səhv'])
            self.assertIn(q['correct'], ('Düzgün', 'Səhv'))

    def test_mixed_mode_contains_multiple_types(self):
        questions = self._questions(mode='mixed', order='sequential')
        types = {q['type'] for q in questions}
        self.assertGreaterEqual(len(types), 2)
        self.assertTrue(types.issubset({'mc', 'written', 'tf'}))

    def test_reverse_direction(self):
        questions = self._questions(mode='mc', direction='def_to_term', order='sequential')
        card = self.cards[0]
        q = next(item for item in questions if item['card_id'] == card.id)
        self.assertEqual(q['prompt'], card.definition)
        self.assertEqual(q['correct'], card.term)

    def test_no_fabricated_distractors(self):
        small = Set.objects.create(user=self.user, title='Small')
        Card.objects.create(set=small, term='one', definition='first')
        Card.objects.create(set=small, term='two', definition='second')
        resp = self.client.get(reverse('quiz_mode', args=[small.id]), {'mode': 'mc'})
        questions = json.loads(resp.context['questions_json'])
        for q in questions:
            self.assertNotIn('Səhv Cavab A', q['options'])
            self.assertIn(q['correct'], q['options'])
            self.assertLessEqual(len(q['options']), 4)

    def test_test_setup_shows_new_modes_and_direction(self):
        resp = self.client.get(reverse('test_setup', args=[self.set.id]))
        self.assertContains(resp, 'Düzgün / Səhv')
        self.assertContains(resp, 'Qarışıq Test')
        self.assertContains(resp, 'Termindən tərifə')
        self.assertContains(resp, 'Tərifdən terminə')

    def test_written_reverse_direction_payload(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]), {
            'order': 'sequential', 'direction': 'def_to_term'
        })
        questions = json.loads(resp.context['questions_json'])
        card = self.cards[0]
        q = next(item for item in questions if item['card_id'] == card.id)
        self.assertEqual(q['prompt'], card.definition)
        self.assertNotIn('correct', q)
        self.assertNotIn('correct_answer', q)
