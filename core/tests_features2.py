import base64
import json
import os
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Set, Card, CardProgress, StudyEvent
from .templatetags.li_extras import render_rich
from .forms import CardForm

PNG_1X1 = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
)


@override_settings(MEDIA_ROOT=os.path.join(tempfile.gettempdir(), 'li_test_media'))
class RichTextAndCardContentTests(TestCase):
    def test_render_rich_formats_and_escapes(self):
        html = str(render_rich('**qalın** və *kursiv* <script>x</script>\n- bir\n- iki'))
        self.assertIn('<strong>qalın</strong>', html)
        self.assertIn('<em>kursiv</em>', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn('<ul>', html)
        self.assertIn('<li>bir</li>', html)

    def test_create_set_with_language_image_and_accepted_answers(self):
        user = User.objects.create_user(username='creator', password='pass12345')
        self.client.force_login(user)
        payload = {
            'title': 'Yeni dəst',
            'description': 'Təsvir',
            'language': 'es',
            'tags_input': 'ispan, səyahət',
            'cards-TOTAL_FORMS': '1',
            'cards-INITIAL_FORMS': '0',
            'cards-MIN_NUM_FORMS': '1',
            'cards-MAX_NUM_FORMS': '1000',
            'cards-0-term': 'perro',
            'cards-0-definition': '**it**',
            'cards-0-accepted_answers': 'dog\nhound',
            'cards-0-custom_options': '[]',
            'cards-0-position': '0',
            'cards-0-image': SimpleUploadedFile('pixel.png', PNG_1X1, content_type='image/png'),
        }
        resp = self.client.post(reverse('create_set'), payload)
        self.assertEqual(resp.status_code, 302)
        s = Set.objects.get(user=user, title='Yeni dəst')
        self.assertEqual(s.language, 'es')
        card = s.cards.get()
        self.assertEqual(card.position, 0)
        self.assertIn('hound', card.accepted_answers)
        self.assertTrue(card.image)

    def test_create_set_ignores_blank_extra_forms(self):
        user = User.objects.create_user(username='creator2', password='pass12345')
        self.client.force_login(user)
        payload = {
            'title': 'Blank extras',
            'description': '',
            'language': 'en',
            'tags_input': '',
            'cards-TOTAL_FORMS': '3',
            'cards-INITIAL_FORMS': '0',
            'cards-MIN_NUM_FORMS': '1',
            'cards-MAX_NUM_FORMS': '1000',
            'cards-0-term': 'one',
            'cards-0-definition': 'bir',
            'cards-0-accepted_answers': '',
            'cards-0-custom_options': '[]',
            'cards-0-position': '0',
            'cards-1-term': '',
            'cards-1-definition': '',
            'cards-1-accepted_answers': '',
            'cards-1-custom_options': '[]',
            'cards-1-position': '0',
            'cards-2-term': '',
            'cards-2-definition': '',
            'cards-2-accepted_answers': '',
            'cards-2-custom_options': '[]',
            'cards-2-position': '0',
        }
        resp = self.client.post(reverse('create_set'), payload)
        self.assertEqual(resp.status_code, 302)
        s = Set.objects.get(user=user, title='Blank extras')
        self.assertEqual(s.cards.count(), 1)

    def test_definition_line_breaks_are_preserved(self):
        user = User.objects.create_user(username='lines', password='pass12345')
        self.client.force_login(user)
        s = Set.objects.create(user=user, title='Lines')
        card = Card.objects.create(set=s, term='T', definition='first line')
        form = CardForm(data={
            'term': 'T',
            'definition': 'first line\nsecond line',
            'accepted_answers': '',
            'custom_options': '[]',
            'position': '0',
        }, instance=card)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        card.refresh_from_db()
        self.assertEqual(card.definition, 'first line\nsecond line')

    def test_custom_options_dedupe_and_exclude_correct(self):
        user = User.objects.create_user(username='opts', password='pass12345')
        s = Set.objects.create(user=user, title='Opts')
        card = Card.objects.create(set=s, term='dog', definition='Dog')
        form = CardForm(data={
            'term': 'dog',
            'definition': 'Dog',
            'accepted_answers': '',
            'custom_options': '["Cat", "cat", "DOG", "Bird"]',
            'position': '0',
        }, instance=card)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        card.refresh_from_db()
        self.assertEqual(card.custom_options, ['Cat', 'Bird'])

    def test_editing_options_does_not_affect_other_cards(self):
        user = User.objects.create_user(username='opts2', password='pass12345')
        s = Set.objects.create(user=user, title='Opts2')
        first = Card.objects.create(set=s, term='one', definition='1', custom_options=['wrong'])
        second = Card.objects.create(set=s, term='two', definition='2', custom_options=['other'])
        form = CardForm(data={
            'term': 'one', 'definition': '1', 'accepted_answers': '',
            'custom_options': '["changed wrong"]', 'position': '0',
        }, instance=first)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.custom_options, ['changed wrong'])
        self.assertEqual(second.custom_options, ['other'])

    def test_quiz_prioritizes_custom_wrong_options(self):
        user = User.objects.create_user(username='opts3', password='pass12345')
        self.client.force_login(user)
        s = Set.objects.create(user=user, title='Opts3')
        card = Card.objects.create(
            set=s, term='term', definition='correct',
            custom_options=['wrong one', 'wrong two', 'wrong three', 'wrong four']
        )
        resp = self.client.get(reverse('quiz_mode', args=[s.id]), {'mode': 'mc'})
        questions = json.loads(resp.context['questions_json'])
        q = questions[0]
        self.assertIn('correct', q['options'])
        used_custom = [opt for opt in q['options'] if opt.startswith('wrong ')]
        self.assertEqual(len(used_custom), 3)
        self.assertNotIn('correct', used_custom)

    def test_study_payload_contains_plain_text_and_progress(self):
        user = User.objects.create_user(username='studier', password='pass12345')
        self.client.force_login(user)
        s = Set.objects.create(user=user, title='Rich', language='en')
        card = Card.objects.create(set=s, term='hello', definition='**salam**')
        CardProgress.objects.create(user=user, card=card, mastery=55, level=3, attempts=2)
        resp = self.client.get(reverse('study', args=[s.id]))
        data = json.loads(resp.context['cards_json'])
        self.assertIn('salam', data[0]['definition_html'])
        self.assertNotIn('<strong>', data[0]['definition_html'])
        self.assertEqual(data[0]['mastery'], 55)
        self.assertEqual(data[0]['level'], 3)
        self.assertIn('en-US', resp.context['tts_lang'])


class CardOrderingTests(TestCase):
    def test_card_position_controls_order(self):
        user = User.objects.create_user(username='order', password='pass12345')
        self.client.force_login(user)
        s = Set.objects.create(user=user, title='Order')
        a = Card.objects.create(set=s, term='A', definition='1', position=2)
        b = Card.objects.create(set=s, term='B', definition='2', position=0)
        c = Card.objects.create(set=s, term='C', definition='3', position=1)
        resp = self.client.get(reverse('study', args=[s.id]))
        data = json.loads(resp.context['cards_json'])
        self.assertEqual([x['term'] for x in data], ['B', 'C', 'A'])

    def test_record_progress_updates_streak(self):
        user = User.objects.create_user(username='streak', password='pass12345')
        self.client.force_login(user)
        s = Set.objects.create(user=user, title='Streak')
        card = Card.objects.create(set=s, term='A', definition='1')
        resp = self.client.post(reverse('record_progress'), {'card_id': card.id, 'correct': '1', 'mode': 'study'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['streak'], 1)
        self.assertEqual(StudyEvent.objects.filter(user=user).count(), 1)
