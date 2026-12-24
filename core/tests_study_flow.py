import json
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import (
    Card, CardProgress, Set, StudyEvent, StudyPosition, register_study_event,
)


class StudyRecordProgressApiTests(TestCase):
    """Study rating API: strict booleans, bounds, ownership, 400 errors."""

    def setUp(self):
        self.user = User.objects.create_user('studyapi', password='pass12345')
        self.client.force_login(self.user)
        self.set_obj = Set.objects.create(user=self.user, title='Study API')
        self.card = Card.objects.create(set=self.set_obj, term='Term', definition='Def')

    def post_form(self, **overrides):
        payload = {'card_id': self.card.id, 'correct': '1', 'mode': 'study'}
        payload.update(overrides)
        return self.client.post(reverse('record_progress'), payload)

    def post_json(self, payload):
        return self.client.post(
            reverse('record_progress'),
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_form_string_false_is_recorded_as_wrong(self):
        response = self.post_form(correct='false')
        self.assertEqual(response.status_code, 200)
        event = StudyEvent.objects.get(user=self.user, card=self.card)
        self.assertFalse(event.is_correct)
        progress = CardProgress.objects.get(user=self.user, card=self.card)
        self.assertEqual(progress.wrong_count, 1)
        self.assertEqual(progress.correct_count, 0)
        self.assertEqual(progress.mastery, 0)

    def test_form_truthy_values_are_recorded_as_correct(self):
        for value in ('1', 'true', 'TRUE', 'yes', 'on'):
            event_count = StudyEvent.objects.filter(user=self.user).count()
            response = self.post_form(correct=value)
            self.assertEqual(response.status_code, 200)
            latest = StudyEvent.objects.filter(user=self.user).order_by('-id').first()
            self.assertEqual(StudyEvent.objects.filter(user=self.user).count(), event_count + 1)
            self.assertTrue(latest.is_correct, value)

    def test_json_boolean_false_is_recorded_as_wrong(self):
        response = self.post_json({'card_id': self.card.id, 'correct': False, 'mode': 'study'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StudyEvent.objects.get(user=self.user).is_correct)
        progress = CardProgress.objects.get(user=self.user, card=self.card)
        self.assertEqual(progress.wrong_count, 1)
        self.assertEqual(progress.correct_count, 0)

    def test_json_string_false_and_is_correct_alias_are_wrong(self):
        response = self.post_json({'card_id': self.card.id, 'correct': 'false'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StudyEvent.objects.get(user=self.user).is_correct)
        response = self.post_json({'card_id': self.card.id, 'is_correct': False})
        self.assertEqual(response.status_code, 200)
        latest = StudyEvent.objects.filter(user=self.user).order_by('-id').first()
        self.assertFalse(latest.is_correct)

    def test_json_zero_and_one_numbers(self):
        response = self.post_json({'card_id': self.card.id, 'correct': 0})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StudyEvent.objects.get(user=self.user).is_correct)
        response = self.post_json({'card_id': self.card.id, 'correct': 1})
        self.assertEqual(response.status_code, 200)
        latest = StudyEvent.objects.filter(user=self.user).order_by('-id').first()
        self.assertTrue(latest.is_correct)

    def test_missing_correct_defaults_to_true(self):
        response = self.client.post(reverse('record_progress'), {'card_id': self.card.id})
        self.assertEqual(response.status_code, 200)
        progress = CardProgress.objects.get(user=self.user, card=self.card)
        self.assertEqual(progress.correct_count, 1)

    def test_invalid_correct_value_returns_400(self):
        for value in ('maybe', '', 2):
            response = self.post_json({'card_id': self.card.id, 'correct': value})
            self.assertEqual(response.status_code, 400, value)
        response = self.post_form(correct='maybe')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(StudyEvent.objects.filter(user=self.user).count(), 0)

    def test_malformed_or_negative_card_id_returns_400(self):
        for value in ('abc', '', '-5', 0, -1, True):
            response = self.post_json({'card_id': value, 'correct': True})
            self.assertEqual(response.status_code, 400, value)
        response = self.client.post(reverse('record_progress'), {'card_id': 'abc', 'correct': '1'})
        self.assertEqual(response.status_code, 400)

    def test_invalid_json_body_returns_400(self):
        response = self.client.post(
            reverse('record_progress'), data='{bad', content_type='application/json'
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            reverse('record_progress'), data='[]', content_type='application/json'
        )
        self.assertEqual(response.status_code, 400)

    def test_other_users_card_returns_404(self):
        other = User.objects.create_user('studyother', password='pass12345')
        other_set = Set.objects.create(user=other, title='Other')
        other_card = Card.objects.create(set=other_set, term='X', definition='Y')
        response = self.post_json({'card_id': other_card.id, 'correct': True})
        self.assertEqual(response.status_code, 404)
        response = self.post_form(card_id=other_card.id)
        self.assertEqual(response.status_code, 404)
        self.assertFalse(StudyEvent.objects.filter(user=self.user).exists())
        self.assertFalse(CardProgress.objects.filter(user=other, card=other_card).exists())

    def test_get_is_not_allowed(self):
        response = self.client.get(reverse('record_progress'))
        self.assertEqual(response.status_code, 405)

    def test_response_contract_fields(self):
        response = self.post_form(correct='1')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        for key in (
            'ok', 'card_id', 'mastery', 'level', 'level_label', 'accuracy',
            'attempts', 'streak', 'today_cards', 'daily_goal', 'daily_pct',
        ):
            self.assertIn(key, data)
        self.assertEqual(data['card_id'], self.card.id)

    def test_mastery_and_counters_stay_bounded(self):
        for _ in range(15):
            register_study_event(self.user, self.card, mode='study', is_correct=True)
        progress = CardProgress.objects.get(user=self.user, card=self.card)
        self.assertEqual(progress.mastery, 100)
        self.assertEqual(progress.level, 5)
        self.assertEqual(progress.correct_count, 15)
        self.assertEqual(progress.wrong_count, 0)
        self.assertEqual(progress.attempts, 15)

        for _ in range(20):
            register_study_event(self.user, self.card, mode='study', is_correct=False)
        progress.refresh_from_db()
        self.assertEqual(progress.mastery, 0)
        self.assertEqual(progress.level, 0)
        self.assertEqual(progress.correct_count, 15)
        self.assertEqual(progress.wrong_count, 20)
        self.assertEqual(progress.attempts, 35)
        self.assertEqual(progress.correct_count + progress.wrong_count, progress.attempts)

    def test_register_study_event_normalizes_string_false(self):
        register_study_event(self.user, self.card, mode='study', is_correct='false')
        progress = CardProgress.objects.get(user=self.user, card=self.card)
        self.assertEqual(progress.wrong_count, 1)
        self.assertEqual(progress.correct_count, 0)
        self.assertFalse(StudyEvent.objects.get(user=self.user).is_correct)


class StudyTemplateFlowTests(TestCase):
    """Study flashcard round invariants and UI guards in the template/JS/CSS."""

    def setUp(self):
        self.user = User.objects.create_user('studyflow', password='pass12345')
        self.client.force_login(self.user)
        self.set_obj = Set.objects.create(user=self.user, title='Study flow')
        self.card_one = Card.objects.create(set=self.set_obj, term='One', definition='1')
        self.card_two = Card.objects.create(set=self.set_obj, term='Two', definition='2')
        self.study_template = (
            Path(settings.BASE_DIR) / 'core/templates/core/study.html'
        ).read_text(encoding='utf-8-sig')
        self.study_css = (
            Path(settings.BASE_DIR) / 'core/static/core/css/li-caards.css'
        ).read_text(encoding='utf-8-sig')

    def get_study_html(self, set_obj=None):
        response = self.client.get(reverse('study', args=[(set_obj or self.set_obj).id]))
        self.assertEqual(response.status_code, 200)
        return response.content.decode('utf-8')

    def test_round_state_uses_rating_map_and_unique_unknown_cards(self):
        html = self.get_study_html()
        self.assertContains(self.client.get(reverse('study', args=[self.set_obj.id])), 'id="study-rating"')
        self.assertIn('let roundCards = deck.slice();', html)
        self.assertIn('let sessionRatings = {};', html)
        self.assertIn('function syncUnknownCards() {', html)
        self.assertIn('sessionRatings[ratedCardId] = correct ? \'known\' : \'unknown\';', html)
        self.assertNotIn('unknownCards.push(', html)
        self.assertIn('return sessionRatings[card.id] === \'unknown\';', html)
        self.assertIn('return { known: known, unknown: unknown, total: total, pct: pct };', html)

    def test_re_rating_updates_state_and_completion_stats(self):
        html = self.get_study_html()
        self.assertIn('const hadPreviousRating = Object.prototype.hasOwnProperty.call(sessionRatings, ratedCardId);', html)
        self.assertIn('const previousRating = hadPreviousRating ? sessionRatings[ratedCardId] : null;', html)
        self.assertIn('updateRatingState(card);', html)
        self.assertIn('updateRoundProgress();', html)
        for element_id in (
            'completion-known', 'completion-unknown', 'completion-total', 'completion-percent',
        ):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn('const pct = total ? Math.round((known / total) * 100) : 0;', html)
        self.assertIn("repeatUnknownBtn.classList.toggle('d-none', stats.unknown === 0);", html)

    def test_rating_lock_busy_and_rollback_on_failure(self):
        html = self.get_study_html()
        self.assertIn('setRatingBusy(true);', html)
        self.assertIn('btn.disabled = busy;', html)
        self.assertIn("btn.setAttribute('aria-busy', busy ? 'true' : 'false');", html)
        self.assertIn('if (hadPreviousRating) sessionRatings[ratedCardId] = previousRating;', html)
        self.assertIn('else delete sessionRatings[ratedCardId];', html)
        self.assertIn("showStudySyncStatus('Yadda saxlanmadı. Yenidən cəhd edin.');", html)
        self.assertIn('progressLocked = false;', html)
        self.assertIn('if (e.repeat) return;', html)

    def test_m6_race_guard_is_preserved(self):
        html = self.get_study_html()
        self.assertIn('const ratedCardId = card.id;', html)
        self.assertIn('const ratedIndex = currentIndex;', html)
        self.assertIn('const ratedDeck = deck;', html)
        self.assertIn(
            'ratedDeck === deck && currentIndex === ratedIndex && currentCard() && currentCard().id === ratedCardId',
            html,
        )

    def test_retry_unknown_starts_fresh_round_and_preserves_context(self):
        html = self.get_study_html()
        self.assertIn('const unknownIds = {};', html)
        self.assertIn('const repeatDeck = deck.filter(function (card) { return unknownIds[card.id]; });', html)
        self.assertIn('deck = repeatDeck.slice();', html)
        self.assertIn('roundCards = deck.slice();', html)
        self.assertIn('sessionRatings = {};', html)
        self.assertIn('currentIndex = 0;', html)
        self.assertIn("new URL(TEST_SETUP_URL, window.location.origin)", html)
        self.assertIn("searchParams.set('starred', '1')", html)
        self.assertNotIn("TEST_SETUP_URL + '?starred=1'", html)

    def test_anti_spoiler_flip_reset_before_content_swap(self):
        html = self.get_study_html()
        self.assertIn('flashcard.classList.add(\'no-flip-transition\');', html)
        add_index = html.index("flashcard.classList.add('no-flip-transition');", html.index('function updateCard()'))
        term_index = html.index('frontText.innerHTML = card.term_html || card.term;', add_index)
        self.assertLess(add_index, term_index)
        self.assertIn('void flashcard.offsetWidth;', html)
        self.assertIn('flashcard.classList.remove(\'no-flip-transition\');', html)
        self.assertIn('.flashcard-inner.no-flip-transition { transition: none !important; }', self.study_css)
        self.assertIn('flashcard-inner.no-flip-transition', self.study_css)

    def test_filter_star_and_shuffle_keep_round_consistent(self):
        html = self.get_study_html()
        self.assertIn('roundCards = roundCards.filter(function (c) { return deckIds[c.id]; });', html)
        self.assertIn('delete sessionRatings[id];', html)
        self.assertIn('syncUnknownCards();', html)
        self.assertIn('const currentPosition = deck.indexOf(current);', html)
        self.assertIn('buildDeck({ keepCard: true });', html)
        self.assertIn('buildDeck({ resetRound: true });', html)

    def test_keyboard_guards_and_accessibility(self):
        html = self.get_study_html()
        self.assertIn('function isTypingTarget(target) {', html)
        self.assertIn('if (isTypingTarget(e.target)) return;', html)
        self.assertIn("document.querySelector('.modal.show, .dropdown-menu.show')", html)
        self.assertIn('aria-live="polite"', html)
        self.assertIn('aria-atomic="true"', html)
        self.assertIn('aria-label="Bilmirəm"', html)
        self.assertIn('aria-pressed="false"', html)
        self.assertIn('aria-busy="false"', html)
        self.assertIn('aria-label="Əvvəlki kart"', html)
        self.assertIn('aria-label="Növbəti kart"', html)
        self.assertIn("btn.setAttribute('aria-label', starred ? 'Ulduzdan çıxar' : 'Ulduzla');", html)

    def test_resume_card_id_is_clamped_in_active_deck(self):
        StudyPosition.objects.create(
            user=self.user, scope_key=f'set:{self.set_obj.id}', card=self.card_two
        )
        html = self.get_study_html()
        self.assertIn(f'const RESUME_CARD_ID = {self.card_two.id};', html)
        self.assertIn('Math.max(0, Math.min(resumeIndex, deck.length - 1))', html)

    def test_empty_set_has_empty_state_without_rating_controls(self):
        empty_set = Set.objects.create(user=self.user, title='Empty')
        response = self.client.get(reverse('study', args=[empty_set.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Bu dəstdə hələ kart yoxdur')
        self.assertNotContains(response, 'id="study-rating"')
        self.assertNotContains(response, 'const PROGRESS_URL')
        self.assertNotContains(response, 'id="card-controls"')

    def test_study_css_layout_stability_and_focus_rules(self):
        self.assertIn('grid-template-columns: repeat(2, minmax(0, 1fr));', self.study_css)
        self.assertIn('min-height: 48px;', self.study_css)
        self.assertIn('#study-sync-status {', self.study_css)
        self.assertIn('min-height: 1.35rem;', self.study_css)
        self.assertIn('font-variant-numeric: tabular-nums;', self.study_css)
        self.assertIn('.study-rating .btn:focus-visible {', self.study_css)
        self.assertIn('outline: 2px solid var(--li-accent);', self.study_css)
        self.assertIn('.study-shortcuts-hint { display: none !important; }', self.study_css)
        self.assertIn('.completion-stats {', self.study_css)
        self.assertNotIn(
            '.study-rating .btn:focus-visible,\n.study-rating .btn:focus {\n    box-shadow: none;',
            self.study_css,
        )
        self.assertIn('.study-rating .btn.rating-tap {', self.study_css)
