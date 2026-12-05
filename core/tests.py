import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Set, Card
from .views import _normalize_answer, _check_answer, _parse_question_ranges


class AnswerNormalizationTests(TestCase):
    """Ağıllı cavab yoxlama (registr, boşluq, əlifba, alternativlər)."""

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='pass12345')
        self.set = Set.objects.create(user=self.user, title='Test Set')
        self.card = Card.objects.create(set=self.set, term='Apple', definition='apple')

    def test_trim_and_case_insensitive(self):
        self.assertTrue(_check_answer(self.card, '  APPLE  '))
        self.assertTrue(_check_answer(self.card, 'ApPlE'))
        self.assertTrue(_check_answer(self.card, 'apple '))
        self.assertTrue(_check_answer(self.card, ' APPLE'))

    def test_internal_whitespace_collapse(self):
        card = Card.objects.create(set=self.set, term='Ice cream', definition='ice   cream')
        self.assertTrue(_check_answer(card, 'Ice Cream'))
        self.assertTrue(_check_answer(card, '  ice    cream '))

    def test_wrong_answer_rejected(self):
        self.assertFalse(_check_answer(self.card, 'banana'))
        self.assertFalse(_check_answer(self.card, 'app'))
        self.assertFalse(_check_answer(self.card, ''))
        self.assertFalse(_check_answer(self.card, '   '))

    def test_multiple_accepted_answers_in_definition(self):
        card = Card.objects.create(set=self.set, term='Big', definition='big / large')
        self.assertTrue(_check_answer(card, 'big'))
        self.assertTrue(_check_answer(card, 'large'))
        self.assertTrue(_check_answer(card, '  LARGE '))
        self.assertFalse(_check_answer(card, 'small'))

        card2 = Card.objects.create(set=self.set, term='Cat', definition='cat | pishik; kitty')
        self.assertTrue(_check_answer(card2, 'pishik'))
        self.assertTrue(_check_answer(card2, 'kitty'))
        self.assertTrue(_check_answer(card2, 'CAT'))
        self.assertFalse(_check_answer(card2, 'dog'))

    def test_unicode_azerbaijani_case(self):
        card = Card.objects.create(set=self.set, term='İstanbul', definition='İstanbul')
        self.assertTrue(_check_answer(card, 'istanbul'))
        self.assertTrue(_check_answer(card, 'ISTANBUL'))
        self.assertTrue(_check_answer(card, 'İSTANBUL'))

    def test_normalize_does_not_merge_different_words(self):
        self.assertNotEqual(_normalize_answer('apple'), _normalize_answer('apples'))


class CheckAnswerEndpointTests(TestCase):
    """Written Mode üçün server-side cavab yoxlama endpoint-i."""

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Set')
        self.card = Card.objects.create(set=self.set, term='Dog', definition='dog / it')

    def test_endpoint_accepts_correct_case_insensitive(self):
        resp = self.client.post(reverse('check_answer'), {'card_id': self.card.id, 'answer': '  DOG  '})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['correct'])
        self.assertEqual(data['correct_answer'], 'dog / it')

    def test_endpoint_accepts_alternative(self):
        resp = self.client.post(reverse('check_answer'), {'card_id': self.card.id, 'answer': 'it'})
        self.assertTrue(resp.json()['correct'])

    def test_endpoint_rejects_wrong(self):
        resp = self.client.post(reverse('check_answer'), {'card_id': self.card.id, 'answer': 'cat'})
        self.assertFalse(resp.json()['correct'])

    def test_endpoint_get_not_allowed(self):
        resp = self.client.get(reverse('check_answer'))
        self.assertEqual(resp.status_code, 405)

    def test_endpoint_unknown_card_404(self):
        resp = self.client.post(reverse('check_answer'), {'card_id': 999999, 'answer': 'dog'})
        self.assertEqual(resp.status_code, 404)

    def test_endpoint_requires_login(self):
        self.client.logout()
        resp = self.client.post(reverse('check_answer'), {'card_id': self.card.id, 'answer': 'dog'})
        self.assertEqual(resp.status_code, 302)


class QuestionOrderTests(TestCase):
    """Sual sırası (sequential/random) və mövcud rejimlərin işləməsi."""

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Order Set')
        self.cards = [
            Card.objects.create(set=self.set, term=f'Term {i}', definition=f'Definition {i}')
            for i in range(6)
        ]

    def test_quiz_sequential_order_preserved(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]), {'order': 'sequential'})
        questions = json.loads(resp.context['questions_json'])
        self.assertEqual([q['card_id'] for q in questions], [c.id for c in self.cards])
        self.assertEqual(resp.context['order'], 'sequential')

    def test_written_sequential_order_preserved(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]), {'order': 'sequential'})
        questions = json.loads(resp.context['questions_json'])
        self.assertEqual([q['card_id'] for q in questions], [c.id for c in self.cards])

    def test_quiz_random_order_contains_each_once(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]), {'order': 'random'})
        questions = json.loads(resp.context['questions_json'])
        ids = [q['card_id'] for q in questions]
        self.assertEqual(len(ids), len(self.cards))
        self.assertEqual(sorted(ids), sorted([c.id for c in self.cards]))

    def test_written_random_order_contains_each_once(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]), {'order': 'random'})
        questions = json.loads(resp.context['questions_json'])
        ids = [q['card_id'] for q in questions]
        self.assertEqual(len(ids), len(self.cards))
        self.assertEqual(sorted(ids), sorted([c.id for c in self.cards]))

    def test_invalid_order_falls_back_to_random(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]), {'order': 'nonsense'})
        questions = json.loads(resp.context['questions_json'])
        self.assertEqual(len(questions), len(self.cards))

    def test_quiz_options_contain_correct_answer(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]), {'order': 'sequential'})
        questions = json.loads(resp.context['questions_json'])
        for q in questions:
            self.assertIn(q['correct'], q['options'])
            self.assertLessEqual(len(q['options']), 4)

    def test_written_payload_does_not_leak_answers(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]), {'order': 'sequential'})
        questions = json.loads(resp.context['questions_json'])
        for q in questions:
            self.assertIn('card_id', q)
            self.assertIn('term', q)
            self.assertNotIn('correct', q)
            self.assertNotIn('correct_answer', q)

    def test_test_setup_view_renders(self):
        resp = self.client.get(reverse('test_setup', args=[self.set.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, 'core/test_setup.html')

    def test_written_view_renders(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]), {'order': 'sequential'})
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, 'core/written.html')

    def test_quiz_view_renders(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]), {'order': 'sequential'})
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, 'core/quiz.html')

    def test_study_page_still_works(self):
        resp = self.client.get(reverse('study', args=[self.set.id]))
        self.assertEqual(resp.status_code, 200)

    def test_match_mode_still_works(self):
        resp = self.client.get(reverse('match_mode', args=[self.set.id]))
        self.assertEqual(resp.status_code, 200)

    def test_empty_set_setup_is_safe(self):
        empty = Set.objects.create(user=self.user, title='Empty')
        resp = self.client.get(reverse('test_setup', args=[empty.id]))
        self.assertEqual(resp.status_code, 200)


class ScriptEmbeddingTests(TestCase):
    """JSON-un <script> içinə təhlükəsiz yerləşdirilməsi (XSS qorunması)."""

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='XSS Set')
        self.card = Card.objects.create(
            set=self.set,
            term='</script><img src=x onerror=alert(1)>',
            definition='təhlükəsiz',
        )

    def test_json_for_script_escapes_closing_tag(self):
        from .views import _json_for_script

        payload = _json_for_script({'a': '</script>'})
        self.assertNotIn('</script>', payload)
        self.assertIn('<\\/script>', payload)
        # Escape-dən sonra da etibarlı JSON olaraq qalır
        self.assertEqual(json.loads(payload), {'a': '</script>'})

    def test_written_page_escapes_script_tag_in_term(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]), {'order': 'sequential'})
        content = resp.content.decode()
        self.assertIn('<\\/script>', content)
        self.assertNotIn('</script><img', content)

    def test_study_page_escapes_script_tag_in_term(self):
        resp = self.client.get(reverse('study', args=[self.set.id]))
        content = resp.content.decode()
        self.assertIn('<\\/script>', content)
        self.assertNotIn('</script><img', content)




class QuestionRangeParsingTests(TestCase):
    """Custom Question Range: aralıq parse etmə və validasiya."""

    def test_empty_input_means_all_questions(self):
        self.assertEqual(_parse_question_ranges('', 10), (list(range(1, 11)), None))
        self.assertEqual(_parse_question_ranges(None, 3), ([1, 2, 3], None))
        self.assertEqual(_parse_question_ranges('   ', 2), ([1, 2], None))

    def test_single_range_includes_both_ends(self):
        indices, error = _parse_question_ranges('80-100', 120)
        self.assertIsNone(error)
        self.assertEqual(len(indices), 21)
        self.assertEqual(indices[0], 80)
        self.assertEqual(indices[-1], 100)

    def test_multiple_ranges_are_combined(self):
        indices, error = _parse_question_ranges('10-20, 90-100', 100)
        self.assertIsNone(error)
        self.assertEqual(indices, list(range(10, 21)) + list(range(90, 101)))

    def test_single_number_semicolon_and_spaces(self):
        indices, error = _parse_question_ranges(' 1 - 3 ; 9 ', 12)
        self.assertIsNone(error)
        self.assertEqual(indices, [1, 2, 3, 9])

    def test_overlapping_ranges_are_deduplicated(self):
        indices, error = _parse_question_ranges('1-5, 3-7', 10)
        self.assertIsNone(error)
        self.assertEqual(indices, [1, 2, 3, 4, 5, 6, 7])

    def test_trailing_comma_is_allowed(self):
        indices, error = _parse_question_ranges('4-5,', 10)
        self.assertIsNone(error)
        self.assertEqual(indices, [4, 5])

    def test_out_of_bounds_rejected(self):
        self.assertEqual(_parse_question_ranges('0-5', 10), ([], 'bounds'))
        self.assertEqual(_parse_question_ranges('5-11', 10), ([], 'bounds'))
        self.assertEqual(_parse_question_ranges('3', 2), ([], 'bounds'))

    def test_reversed_range_rejected(self):
        self.assertEqual(_parse_question_ranges('20-10', 30), ([], 'reversed'))

    def test_invalid_format_rejected(self):
        for raw in ('abc', '10-', '-5', '1-2-3', '1..5', '10 - 20 - 30'):
            self.assertEqual(_parse_question_ranges(raw, 30), ([], 'format'), raw)

    def test_too_many_segments_rejected(self):
        raw = ', '.join(str(i) for i in range(1, 52))
        self.assertEqual(_parse_question_ranges(raw, 100), ([], 'too_many'))

    def test_empty_deck_selects_nothing(self):
        self.assertEqual(_parse_question_ranges('', 0), ([], None))
        self.assertEqual(_parse_question_ranges('1-2', 0), ([], 'bounds'))


class QuestionRangeViewTests(TestCase):
    """Aralıq seçimi bütün test rejimlərinə tətbiq olunur."""

    CARD_COUNT = 30

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Range Set')
        for i in range(1, self.CARD_COUNT + 1):
            Card.objects.create(set=self.set, term='Term %d' % i, definition='Definition %d' % i)

    def _terms(self, response):
        return [q['term'] for q in json.loads(response.context['questions_json'])]

    def test_quiz_uses_only_selected_range(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'sequential', 'ranges': '5-8'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._terms(resp), ['Term 5', 'Term 6', 'Term 7', 'Term 8'])
        self.assertEqual(resp.context['selected_count'], 4)

    def test_written_uses_only_selected_ranges(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]),
                               {'order': 'sequential', 'ranges': '1-2, 10-11'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._terms(resp), ['Term 1', 'Term 2', 'Term 10', 'Term 11'])
        self.assertEqual(resp.context['selected_count'], 4)

    def test_random_order_keeps_same_selected_cards(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'random', 'ranges': '3-7'})
        self.assertEqual(sorted(self._terms(resp)),
                         ['Term %d' % i for i in range(3, 8)])

    def test_without_ranges_all_cards_are_used(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]), {'order': 'sequential'})
        self.assertEqual(len(self._terms(resp)), self.CARD_COUNT)

    def test_quiz_invalid_range_redirects_to_setup(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'sequential', 'ranges': '999-1000'})
        self.assertEqual(resp.status_code, 302)
        location = resp['Location']
        self.assertIn(reverse('test_setup', args=[self.set.id]), location)
        self.assertIn('error=bounds', location)
        self.assertIn('mode=mc', location)

    def test_written_invalid_range_redirects_to_setup(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]),
                               {'order': 'sequential', 'ranges': '20-10'})
        self.assertEqual(resp.status_code, 302)
        location = resp['Location']
        self.assertIn('error=reversed', location)
        self.assertIn('mode=written', location)

    def test_setup_shows_selected_count(self):
        resp = self.client.get(reverse('test_setup', args=[self.set.id]), {'ranges': '5-8'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['selected_count'], 4)
        self.assertEqual(resp.context['ranges'], '5-8')
        self.assertEqual(resp.context['range_error'], '')

    def test_setup_shows_validation_message(self):
        resp = self.client.get(reverse('test_setup', args=[self.set.id]),
                               {'ranges': '999', 'error': 'bounds'})
        self.assertIn('diapazonundan', resp.context['range_error'])
        self.assertEqual(resp.context['selected_count'], 0)

    def test_setup_prefills_mode_and_order(self):
        resp = self.client.get(reverse('test_setup', args=[self.set.id]),
                               {'mode': 'written', 'order': 'sequential', 'ranges': '2-4'})
        self.assertEqual(resp.context['mode'], 'written')
        self.assertEqual(resp.context['order'], 'sequential')
        self.assertContains(resp, 'name="mode" value="written" class="choice-input" checked')

    def test_filters_do_not_modify_deck(self):
        before = list(Card.objects.filter(set=self.set).order_by('id').values_list('id', 'term'))
        self.client.get(reverse('quiz_mode', args=[self.set.id]),
                        {'order': 'random', 'ranges': '5-8'})
        self.client.get(reverse('written_mode', args=[self.set.id]),
                        {'order': 'random', 'ranges': '1-2'})
        after = list(Card.objects.filter(set=self.set).order_by('id').values_list('id', 'term'))
        self.assertEqual(before, after)
        self.assertEqual(Card.objects.filter(set=self.set).count(), self.CARD_COUNT)

    def test_selection_bounds_retry_scope(self):
        # "Səhv cavabları təkrar et" yalnız cari turun səhvlərindən qurulur,
        # yəni seçilmiş aralıqdan kənara çıxa bilməz.
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'sequential', 'ranges': '5-8'})
        terms = self._terms(resp)
        self.assertEqual(len(terms), 4)
        self.assertNotIn('Term 4', terms)
        self.assertNotIn('Term 9', terms)


class StarToggleEndpointTests(TestCase):
    """Kart ulduzlama — DB-də saxlanılır (Card.is_starred), yalnız öz dəsti."""

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Star Set')
        self.card = Card.objects.create(set=self.set, term='Dog', definition='it')

    def test_toggle_stars_then_unstars(self):
        resp = self.client.post(reverse('toggle_star'), {'card_id': self.card.id})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['is_starred'])
        self.card.refresh_from_db()
        self.assertTrue(self.card.is_starred)

        resp = self.client.post(reverse('toggle_star'), {'card_id': self.card.id})
        self.assertFalse(resp.json()['is_starred'])
        self.card.refresh_from_db()
        self.assertFalse(self.card.is_starred)

    def test_star_status_persists_in_study_view(self):
        self.client.post(reverse('toggle_star'), {'card_id': self.card.id})
        resp = self.client.get(reverse('study', args=[self.set.id]))
        cards = json.loads(resp.context['cards_json'])
        self.assertTrue(cards[0]['starred'])
        self.assertEqual(resp.context['starred_count'], 1)

    def test_response_contains_deck_starred_count(self):
        card2 = Card.objects.create(set=self.set, term='Cat', definition='pisik')
        self.client.post(reverse('toggle_star'), {'card_id': self.card.id})
        resp = self.client.post(reverse('toggle_star'), {'card_id': card2.id})
        self.assertEqual(resp.json()['starred_count'], 2)

    def test_toggle_requires_login(self):
        self.client.logout()
        resp = self.client.post(reverse('toggle_star'), {'card_id': self.card.id})
        self.assertEqual(resp.status_code, 302)
        self.card.refresh_from_db()
        self.assertFalse(self.card.is_starred)

    def test_toggle_get_not_allowed(self):
        resp = self.client.get(reverse('toggle_star'))
        self.assertEqual(resp.status_code, 405)

    def test_toggle_unknown_card_404(self):
        resp = self.client.post(reverse('toggle_star'), {'card_id': 999999})
        self.assertEqual(resp.status_code, 404)

    def test_toggle_invalid_id_400(self):
        resp = self.client.post(reverse('toggle_star'), {'card_id': 'abc'})
        self.assertEqual(resp.status_code, 400)

    def test_cannot_star_other_users_card(self):
        other = User.objects.create_user(username='other', password='pass12345')
        other_set = Set.objects.create(user=other, title='Other Set')
        other_card = Card.objects.create(set=other_set, term='X', definition='Y')
        resp = self.client.post(reverse('toggle_star'), {'card_id': other_card.id})
        self.assertEqual(resp.status_code, 404)
        other_card.refresh_from_db()
        self.assertFalse(other_card.is_starred)


class StarredStudyViewTests(TestCase):
    """Flashcard səhifəsi ulduz məlumatını və sayını ötürür."""

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Study Set')
        self.cards = [
            Card.objects.create(set=self.set, term='T%d' % i, definition='D%d' % i)
            for i in range(1, 4)
        ]
        self.cards[1].is_starred = True
        self.cards[1].save(update_fields=['is_starred'])

    def test_study_exposes_starred_flags(self):
        resp = self.client.get(reverse('study', args=[self.set.id]))
        data = json.loads(resp.context['cards_json'])
        self.assertEqual([c['starred'] for c in data], [False, True, False])
        self.assertEqual(resp.context['starred_count'], 1)

    def test_study_keeps_deck_order(self):
        resp = self.client.get(reverse('study', args=[self.set.id]))
        data = json.loads(resp.context['cards_json'])
        self.assertEqual([c['id'] for c in data], [c.id for c in self.cards])

    def test_study_renders_star_controls(self):
        resp = self.client.get(reverse('study', args=[self.set.id]))
        self.assertContains(resp, 'filter-starred-btn')
        self.assertContains(resp, 'filter-all-btn')
        self.assertContains(resp, 'star-front-btn')
        self.assertContains(resp, 'star-back-btn')
        self.assertContains(resp, reverse('toggle_star'))


class StarredTestFilterTests(TestCase):
    """Test rejimləri yalnız ulduzlu sözlərlə işləyə bilir."""

    STAR_TERMS = ('Term 2', 'Term 4', 'Term 5', 'Term 9')

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='pass12345')
        self.client.force_login(self.user)
        self.set = Set.objects.create(user=self.user, title='Starred Test Set')
        self.cards = []
        for i in range(1, 11):
            card = Card.objects.create(set=self.set, term='Term %d' % i,
                                       definition='Definition %d' % i)
            if card.term in self.STAR_TERMS:
                card.is_starred = True
                card.save(update_fields=['is_starred'])
            self.cards.append(card)

    def _terms(self, response):
        return [q['term'] for q in json.loads(response.context['questions_json'])]

    def test_quiz_uses_only_starred_cards(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'sequential', 'starred': '1'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._terms(resp), list(self.STAR_TERMS))
        self.assertTrue(resp.context['starred_only'])
        self.assertEqual(resp.context['selected_count'], 4)

    def test_written_uses_only_starred_cards(self):
        resp = self.client.get(reverse('written_mode', args=[self.set.id]),
                               {'order': 'sequential', 'starred': '1'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._terms(resp), list(self.STAR_TERMS))
        self.assertTrue(resp.context['starred_only'])

    def test_random_starred_test_contains_no_unstarred_terms(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'random', 'starred': '1'})
        terms = self._terms(resp)
        self.assertEqual(sorted(terms), sorted(self.STAR_TERMS))
        self.assertEqual(len(terms), len(self.STAR_TERMS))

    def test_without_starred_param_all_cards_are_used(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'sequential'})
        self.assertEqual(len(self._terms(resp)), 10)
        self.assertFalse(resp.context['starred_only'])

    def test_ranges_apply_within_starred_base(self):
        # Ulduzlu sözlər içində 1-2 → Term 2, Term 4 (orijinal sıra qorunur)
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'sequential', 'starred': '1', 'ranges': '1-2'})
        self.assertEqual(self._terms(resp), ['Term 2', 'Term 4'])

    def test_starred_range_out_of_bounds_redirects(self):
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]),
                               {'order': 'sequential', 'starred': '1', 'ranges': '1-6'})
        self.assertEqual(resp.status_code, 302)
        location = resp['Location']
        self.assertIn(reverse('test_setup', args=[self.set.id]), location)
        self.assertIn('error=bounds', location)
        self.assertIn('starred=1', location)

    def test_setup_counts_starred_and_scope(self):
        resp = self.client.get(reverse('test_setup', args=[self.set.id]), {'starred': '1'})
        self.assertEqual(resp.context['starred_count'], 4)
        self.assertEqual(resp.context['card_count'], 10)
        self.assertEqual(resp.context['scope_count'], 4)
        self.assertTrue(resp.context['starred_only'])
        self.assertEqual(resp.context['selected_count'], 4)

    def test_setup_without_starred_cards_shows_message(self):
        Card.objects.filter(set=self.set).update(is_starred=False)
        resp = self.client.get(reverse('test_setup', args=[self.set.id]), {'starred': '1'})
        self.assertEqual(resp.context['starred_count'], 0)
        self.assertEqual(resp.context['scope_count'], 0)
        self.assertIn('ulduzlu söz yoxdur', resp.context['range_error'].lower())

    def test_quiz_without_starred_cards_redirects(self):
        Card.objects.filter(set=self.set).update(is_starred=False)
        resp = self.client.get(reverse('quiz_mode', args=[self.set.id]), {'starred': '1'})
        self.assertEqual(resp.status_code, 302)
        self.assertIn('error=no_starred', resp['Location'])

    def test_written_without_starred_cards_redirects(self):
        Card.objects.filter(set=self.set).update(is_starred=False)
        resp = self.client.get(reverse('written_mode', args=[self.set.id]), {'starred': '1'})
        self.assertEqual(resp.status_code, 302)
        self.assertIn('error=no_starred', resp['Location'])

    def test_starred_filter_does_not_modify_deck(self):
        before = list(Card.objects.filter(set=self.set).order_by('id')
                      .values_list('id', 'term', 'is_starred'))
        self.client.get(reverse('quiz_mode', args=[self.set.id]),
                        {'order': 'random', 'starred': '1'})
        self.client.get(reverse('written_mode', args=[self.set.id]),
                        {'order': 'sequential', 'starred': '1', 'ranges': '1-2'})
        after = list(Card.objects.filter(set=self.set).order_by('id')
                     .values_list('id', 'term', 'is_starred'))
        self.assertEqual(before, after)
        self.assertEqual(Card.objects.filter(set=self.set, is_starred=True).count(), 4)

