import base64
import json
import os
import tempfile
import time
import urllib.error
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .forms import CardForm, UserProfileForm
from .models import (
    Card, CardProgress, Folder, Set, Tag, UserProfile, register_study_event,
)
from .translation import TranslationError, _mymemory_translate
from .views import _build_questions

PNG_1X1 = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
)


def _formset_payload(term='dog', definition='it'):
    return {
        'cards-TOTAL_FORMS': '1',
        'cards-INITIAL_FORMS': '0',
        'cards-MIN_NUM_FORMS': '1',
        'cards-MAX_NUM_FORMS': '1000',
        'cards-0-term': term,
        'cards-0-definition': definition,
        'cards-0-accepted_answers': '',
        'cards-0-custom_options': '[]',
        'cards-0-position': '0',
    }


class OwnedSetAccessTests(TestCase):
    """H1: başqa istifadəçinin dəsti bütün rejimlərdə 404 qaytarır."""

    def setUp(self):
        self.owner = User.objects.create_user('owner', password='pass12345')
        self.other = User.objects.create_user('other', password='pass12345')
        self.set_obj = Set.objects.create(user=self.owner, title='Sahibin dəsti')
        self.card = Card.objects.create(set=self.set_obj, term='dog', definition='it')
        self.client.force_login(self.other)

    def test_cross_user_routes_return_404(self):
        get_urls = [
            reverse('study', args=[self.set_obj.id]),
            reverse('test_setup', args=[self.set_obj.id]),
            reverse('written_mode', args=[self.set_obj.id]),
            reverse('quiz_mode', args=[self.set_obj.id]),
            reverse('match_mode', args=[self.set_obj.id]),
        ]
        for url in get_urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 404, url)

    def test_cross_user_duplicate_returns_404(self):
        response = self.client.post(reverse('duplicate_set', args=[self.set_obj.id]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Set.objects.filter(user=self.other).count(), 0)


class TagRenameIsolationTests(TestCase):
    """H2: teq adının dəyişdirilməsi digər istifadəçinin teqinə təsir etmir."""

    def setUp(self):
        self.user_a = User.objects.create_user('user_a', password='pass12345')
        self.user_b = User.objects.create_user('user_b', password='pass12345')
        self.tag = Tag.objects.create(name='Köhnə ad')
        self.folder_a = Folder.objects.create(user=self.user_a, title='A qovluğu')
        self.folder_b = Folder.objects.create(user=self.user_b, title='B qovluğu')
        self.set_a = Set.objects.create(user=self.user_a, title='A dəsti')
        self.set_b = Set.objects.create(user=self.user_b, title='B dəsti')
        for folder, set_obj in ((self.folder_a, self.set_a), (self.folder_b, self.set_b)):
            folder.tags.add(self.tag)
            set_obj.tags.add(self.tag)
            folder.sets.add(set_obj)

    def test_rename_does_not_change_shared_tag_for_other_user(self):
        self.client.force_login(self.user_a)
        response = self.client.post(
            reverse('rename_folder_tag', args=[self.folder_a.id, self.tag.id]),
            {'name': 'Yeni ad'},
        )
        self.assertEqual(response.status_code, 302)

        self.tag.refresh_from_db()
        self.assertEqual(self.tag.name, 'Köhnə ad')
        self.assertNotIn(self.tag, self.set_a.tags.all())
        self.assertNotIn(self.tag, self.folder_a.tags.all())

        new_tag = Tag.objects.get(name='Yeni ad')
        self.assertIn(new_tag, self.set_a.tags.all())
        self.assertIn(new_tag, self.folder_a.tags.all())

        # Digər istifadəçinin istinadları dəyişməz qalır.
        self.assertIn(self.tag, self.set_b.tags.all())
        self.assertIn(self.tag, self.folder_b.tags.all())
        self.assertNotIn(new_tag, self.set_b.tags.all())


class CreateSetTagTests(TestCase):
    """H3: create_set-də yazılan teqlər bir dəfə saxlanılır və qovluğa ötürülür."""

    def setUp(self):
        self.user = User.objects.create_user('tagmaker', password='pass12345')
        self.client.force_login(self.user)
        self.folder = Folder.objects.create(user=self.user, title='Qovluq')

    def test_tags_saved_on_standalone_create(self):
        payload = {
            'title': 'Teqlı dəst',
            'description': '',
            'language': 'en',
            'tags_input': 'ingilis, a1',
        }
        payload.update(_formset_payload())
        response = self.client.post(reverse('create_set'), payload)
        self.assertEqual(response.status_code, 302)
        set_obj = Set.objects.get(user=self.user, title='Teqlı dəst')
        self.assertEqual(
            set(t.name for t in set_obj.tags.all()),
            {'ingilis', 'a1'},
        )

    def test_tags_saved_and_propagated_inside_folder(self):
        payload = {
            'title': 'Qovluq dəsti',
            'description': '',
            'language': 'en',
            'tags_input': 'səyahət, A2',
        }
        payload.update(_formset_payload())
        url = reverse('create_set') + f'?folder={self.folder.id}'
        response = self.client.post(url, payload)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('folder_detail', args=[self.folder.id]))

        set_obj = Set.objects.get(user=self.user, title='Qovluq dəsti')
        self.assertIn(set_obj, self.folder.sets.all())
        self.assertEqual(set(t.name for t in set_obj.tags.all()), {'səyahət', 'A2'})
        self.assertEqual(set(t.name for t in self.folder.tags.all()), {'səyahət', 'A2'})

    def test_edit_replaces_tags_without_duplicates(self):
        set_obj = Set.objects.create(user=self.user, title='Redaktə')
        card = Card.objects.create(set=set_obj, term='dog', definition='it')
        for name in ('one', 'two'):
            set_obj.tags.add(Tag.find_or_create(name))

        payload = {
            'title': 'Redaktə',
            'description': '',
            'language': 'en',
            'tags_input': 'two, three',
            'cards-TOTAL_FORMS': '1',
            'cards-INITIAL_FORMS': '1',
            'cards-MIN_NUM_FORMS': '1',
            'cards-MAX_NUM_FORMS': '1000',
            'cards-0-id': str(card.id),
            'cards-0-term': 'dog',
            'cards-0-definition': 'it',
            'cards-0-accepted_answers': '',
            'cards-0-custom_options': '[]',
            'cards-0-position': '0',
        }
        response = self.client.post(reverse('edit_set', args=[set_obj.id]), payload)
        self.assertEqual(response.status_code, 302)
        set_obj.refresh_from_db()
        self.assertEqual(set(t.name for t in set_obj.tags.all()), {'two', 'three'})
        self.assertEqual(set_obj.tags.count(), 2)


class HomeTagAndSearchTests(TestCase):
    """M2 + M3: teq filtri registr/simvol və URL kodlaşdırması, kart sayı düzgünlüyü."""

    def setUp(self):
        self.user = User.objects.create_user('searcher', password='pass12345')
        self.client.force_login(self.user)
        self.set_obj = Set.objects.create(user=self.user, title='Qarışıq dəst')
        self.tag_a = Tag.objects.create(name='A&B Upper')
        self.tag_b = Tag.objects.create(name='alpha beta')
        self.set_obj.tags.add(self.tag_a, self.tag_b)
        for index in range(3):
            Card.objects.create(
                set=self.set_obj, term=f'term{index}', definition=f'def{index}'
            )

    def test_tag_filter_handles_uppercase_hash_and_ampersand(self):
        for value in ('A&B Upper', 'a&b upper', '#A&B Upper'):
            response = self.client.get(reverse('home'), {'tag': value})
            self.assertEqual(response.status_code, 200, value)
            found = list(response.context['sets'])
            self.assertEqual([s.id for s in found], [self.set_obj.id], value)

    def test_tag_links_are_url_encoded(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, '?tag=A%26B%20Upper')

    def test_multi_tag_search_card_count_is_not_inflated(self):
        response = self.client.get(reverse('home'), {'q': 'alpha'})
        found = list(response.context['sets'])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].card_count, 3)

        response = self.client.get(reverse('home'), {'tag': 'a&b upper', 'q': 'alpha'})
        found = list(response.context['sets'])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].card_count, 3)


class DailyGoalValidationTests(TestCase):
    """M4: gündəlik hədəf üçün sərhəd yoxlaması."""

    def setUp(self):
        self.user = User.objects.create_user('goaluser', password='pass12345')
        self.profile = UserProfile.objects.get(user=self.user)

    def _form(self, goal):
        return UserProfileForm(
            data={
                'bio': '',
                'email': '',
                'daily_goal': str(goal),
                'theme': 'dark',
                'language': 'en',
            },
            instance=self.profile,
        )

    def test_out_of_range_and_zero_are_rejected(self):
        for goal in (0, 4, 201):
            form = self._form(goal)
            self.assertFalse(form.is_valid(), goal)
            self.assertIn('daily_goal', form.errors)

    def test_boundary_values_are_accepted(self):
        for goal in (5, 200):
            form = self._form(goal)
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.cleaned_data['daily_goal'], goal)


class DuplicateSetTests(TestCase):
    """M8 + L1: uzun başlıq kəsilmir, GET rədd olunur."""

    def setUp(self):
        self.user = User.objects.create_user('duper', password='pass12345')
        self.client.force_login(self.user)

    def test_long_title_is_truncated_to_model_limit(self):
        set_obj = Set.objects.create(user=self.user, title='x' * 200)
        Card.objects.create(set=set_obj, term='t', definition='d')
        response = self.client.post(reverse('duplicate_set', args=[set_obj.id]))
        self.assertEqual(response.status_code, 302)
        copy = Set.objects.exclude(id=set_obj.id).get(user=self.user)
        self.assertLessEqual(len(copy.title), 200)
        self.assertTrue(copy.title.endswith(' (Kopya)'))

    def test_get_is_rejected(self):
        set_obj = Set.objects.create(user=self.user, title='Dəst')
        response = self.client.get(reverse('duplicate_set', args=[set_obj.id]))
        self.assertEqual(response.status_code, 405)


class LogoutAndPostOnlyTests(TestCase):
    """L1: logout yalnız POST ilə işləyir, linklər POST formuna çevrilib."""

    def setUp(self):
        self.user = User.objects.create_user('exiter', password='pass12345')
        self.client.force_login(self.user)

    def test_logout_get_is_rejected(self):
        response = self.client.get(reverse('logout'))
        self.assertEqual(response.status_code, 405)
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    def test_logout_post_logs_out(self):
        response = self.client.post(reverse('logout'))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_nav_uses_post_forms_for_duplicate_and_logout(self):
        set_obj = Set.objects.create(user=self.user, title='Dəst')
        study_page = self.client.get(reverse('study', args=[set_obj.id]))
        self.assertContains(study_page, f'action="{reverse("duplicate_set", args=[set_obj.id])}"')
        self.assertNotContains(study_page, f'href="{reverse("duplicate_set", args=[set_obj.id])}"')
        home_page = self.client.get(reverse('home'))
        self.assertContains(home_page, f'action="{reverse("logout")}"')
        self.assertNotContains(home_page, f'href="{reverse("logout")}"')


class MalformedInputTests(TestCase):
    """L5: yanlış card_id və ya qeyri-dict JSON 500 yox, 400 qaytarır."""

    def setUp(self):
        self.user = User.objects.create_user('badinput', password='pass12345')
        self.client.force_login(self.user)
        self.set_obj = Set.objects.create(user=self.user, title='Dəst')
        self.folder = Folder.objects.create(user=self.user, title='Qovluq')
        self.folder.sets.add(self.set_obj)

    def test_malformed_card_id_returns_400(self):
        endpoints = [
            (reverse('check_answer'), {'card_id': 'abc', 'answer': 'x'}),
            (reverse('record_progress'), {'card_id': 'abc', 'correct': '1'}),
            (reverse('save_study_position'), {'scope': 'set:1', 'card_id': 'abc'}),
        ]
        for url, payload in endpoints:
            response = self.client.post(url, payload)
            self.assertEqual(response.status_code, 400, (url, response.content))

    def test_non_dict_reorder_payload_returns_400(self):
        url = reverse('reorder_folder_sets', args=[self.folder.id])
        for body in ('[1, 2]', '{"order": 5}', 'not-json'):
            response = self.client.post(url, data=body, content_type='application/json')
            self.assertEqual(response.status_code, 400, body)

    def test_malformed_folder_param_does_not_crash(self):
        response = self.client.get(reverse('create_set') + '?folder=abc')
        self.assertEqual(response.status_code, 200)


class MatchEmptyStateTests(TestCase):
    """M10: 0 kartlı dəst/qovluq üçün match səhifəsi təmiz empty-state göstərir."""

    def setUp(self):
        self.user = User.objects.create_user('matcher', password='pass12345')
        self.client.force_login(self.user)
        self.empty_set = Set.objects.create(user=self.user, title='Boş dəst')
        self.folder = Folder.objects.create(user=self.user, title='Boş qovluq')

    def test_empty_set_match_renders_empty_state(self):
        response = self.client.get(reverse('match_mode', args=[self.empty_set.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Uyğunlaşdırmaq üçün kart yoxdur')
        self.assertNotContains(response, 'id="match-grid"')

    def test_empty_folder_match_renders_empty_state(self):
        response = self.client.get(reverse('folder_match', args=[self.folder.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Uyğunlaşdırmaq üçün kart yoxdur')


class TimeZoneAndTranslationTests(TestCase):
    """M1 + H4: Bakı saat qurşağı və MyMemory deadline."""

    def test_time_zone_is_baku_with_tz_enabled(self):
        self.assertEqual(settings.TIME_ZONE, 'Asia/Baku')
        self.assertTrue(settings.USE_TZ)

    def test_mymemory_batch_is_bounded_by_deadline(self):
        def slow_request(request):
            time.sleep(1.0)
            raise urllib.error.URLError('timeout')

        with patch('core.translation._read_json', side_effect=slow_request), \
                patch('core.translation.TRANSLATION_DEADLINE', 0.2):
            started = time.monotonic()
            with self.assertRaises(TranslationError):
                _mymemory_translate(['one', 'two'], 'en', 'az')
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.9)


@override_settings(MEDIA_ROOT=os.path.join(tempfile.gettempdir(), 'li_test_media'))
class ImagePickerTests(TestCase):
    """L3: fayl seçimi və 'mövcud şəkli sil' bir-birini istisna edir."""

    def setUp(self):
        self.user = User.objects.create_user('picker', password='pass12345')
        self.client.force_login(self.user)
        self.set_obj = Set.objects.create(user=self.user, title='Şəkilli dəst')
        self.card = Card.objects.create(
            set=self.set_obj, term='dog', definition='it',
            image=SimpleUploadedFile('old.png', PNG_1X1, content_type='image/png'),
        )

    def test_picker_markup_and_mutual_exclusion_js_are_present(self):
        response = self.client.get(reverse('edit_set', args=[self.set_obj.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Şəkil seç')
        self.assertContains(response, 'name="cards-0-image-clear"')
        self.assertContains(response, 'clearBox.checked = false')
        profile_page = self.client.get(reverse('profile'))
        self.assertContains(profile_page, 'Şəkil seç')
        self.assertContains(profile_page, 'clearBox.checked = false')

    def test_both_upload_and_clear_is_invalid(self):
        # JS bu iki seçimi bir vaxtda göndərmir; server də ziddiyyəti rədd edir.
        form = CardForm(
            data={
                'term': 'dog',
                'definition': 'it',
                'accepted_answers': '',
                'custom_options': '[]',
                'position': '0',
                'image-clear': 'on',
            },
            files={'image': SimpleUploadedFile('new.png', PNG_1X1, content_type='image/png')},
            instance=self.card,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('image', form.errors)

    def test_clear_only_removes_image(self):
        form = CardForm(
            data={
                'term': 'dog',
                'definition': 'it',
                'accepted_answers': '',
                'custom_options': '[]',
                'position': '0',
                'image-clear': 'on',
            },
            instance=self.card,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.card.refresh_from_db()
        self.assertFalse(self.card.image)


class FetchFailureUiTests(TestCase):
    """M15 + L4: səhifələrdə gizli status elementləri ve ardıcıl reorder var."""

    def setUp(self):
        self.user = User.objects.create_user('ui', password='pass12345')
        self.client.force_login(self.user)
        self.set_obj = Set.objects.create(user=self.user, title='UI dəsti')
        self.card = Card.objects.create(set=self.set_obj, term='a', definition='1')
        self.folder = Folder.objects.create(user=self.user, title='UI qovluğu')
        self.folder.sets.add(self.set_obj)

    def test_status_regions_exist(self):
        study_page = self.client.get(reverse('study', args=[self.set_obj.id]))
        self.assertContains(study_page, 'id="study-sync-status"')
        quiz_page = self.client.get(reverse('quiz_mode', args=[self.set_obj.id]))
        self.assertContains(quiz_page, 'id="quiz-sync-status"')
        match_page = self.client.get(reverse('match_mode', args=[self.set_obj.id]))
        self.assertContains(match_page, 'id="match-sync-status"')
        folder_page = self.client.get(reverse('folder_detail', args=[self.folder.id]))
        self.assertContains(folder_page, 'id="folder-order-status"')
        self.assertNotContains(folder_page, 'window.location.reload')
        home_page = self.client.get(reverse('home'))
        self.assertContains(home_page, 'id="li-network-status"')

    def test_reorder_serializes_requests_in_js(self):
        folder_page = self.client.get(reverse('folder_detail', args=[self.folder.id]))
        self.assertContains(folder_page, 'pendingOrder')
        self.assertContains(folder_page, 'orderSaving')


class TransactionAtomicityTests(TestCase):
    """M5: çoxaddımlı yazmalar atomikdir və sətirlər kilidlənir."""

    def setUp(self):
        self.user = User.objects.create_user('atomic', password='pass12345')
        self.client.force_login(self.user)

    def test_create_set_rolls_back_when_card_save_fails(self):
        payload = {
            'title': 'Geri qaytarılmalı',
            'description': '',
            'language': 'en',
            'tags_input': 'x',
        }
        payload.update(_formset_payload())
        with patch('core.views.CardFormSet.save', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse('create_set'), payload)
        self.assertFalse(
            Set.objects.filter(user=self.user, title='Geri qaytarılmalı').exists()
        )

    def test_study_event_rolls_back_progress_on_failure(self):
        set_obj = Set.objects.create(user=self.user, title='Atomic')
        card = Card.objects.create(set=set_obj, term='a', definition='b')
        with patch('core.models.StudyEvent.objects.create', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                register_study_event(self.user, card, mode='study', is_correct=True)
        self.assertFalse(CardProgress.objects.filter(user=self.user, card=card).exists())

    def test_study_event_locks_progress_and_profile(self):
        set_obj = Set.objects.create(user=self.user, title='Lock')
        card = Card.objects.create(set=set_obj, term='a', definition='b')
        with patch.object(
            CardProgress.objects, 'select_for_update',
            wraps=CardProgress.objects.select_for_update,
        ) as progress_lock, patch.object(
            UserProfile.objects, 'select_for_update',
            wraps=UserProfile.objects.select_for_update,
        ) as profile_lock:
            register_study_event(self.user, card, mode='study', is_correct=True)
        self.assertTrue(progress_lock.called)
        self.assertTrue(profile_lock.called)


class TemplateLogicTests(TestCase):
    """M6, M7, L4, L6, L7: JS düzəlişləri şablonlarda mövcuddur."""

    def setUp(self):
        self.user = User.objects.create_user('templateuser', password='pass12345')
        self.client.force_login(self.user)
        self.set_obj = Set.objects.create(user=self.user, title='Şablon dəsti')
        Card.objects.create(set=self.set_obj, term='a', definition='1')
        self.folder = Folder.objects.create(user=self.user, title='Şablon qovluğu')
        self.folder.sets.add(self.set_obj)

    def test_study_rating_race_guard_and_completion_link(self):
        page = self.client.get(reverse('study', args=[self.set_obj.id]))
        self.assertContains(page, 'const ratedCardId = card.id;')
        self.assertContains(page, 'const ratedIndex = currentIndex;')
        self.assertContains(page, 'ratedDeck === deck')
        self.assertContains(page, 'new URL(TEST_SETUP_URL, window.location.origin)')
        self.assertContains(page, "searchParams.set('starred', '1')")
        self.assertNotContains(page, "TEST_SETUP_URL + '?starred=1'")

    def test_written_error_hides_next_actions(self):
        template = (
            Path(settings.BASE_DIR) / 'core/templates/core/written.html'
        ).read_text(encoding='utf-8-sig')
        catch_start = template.index('} catch (err) {', template.index('answerForm.addEventListener'))
        catch_block = template[catch_start:template.index('    });', catch_start)]
        self.assertIn("postActions.classList.add('d-none');", catch_block)
        self.assertNotIn("postActions.classList.remove('d-none');", catch_block)

    def test_folder_dragend_persists_without_drop(self):
        page = self.client.get(reverse('folder_detail', args=[self.folder.id]))
        self.assertContains(page, 'let dropHandled = false;')
        self.assertContains(page, 'if (!dropHandled)')

    def test_test_setup_starred_change_updates_range(self):
        page = self.client.get(reverse('test_setup', args=[self.set_obj.id]))
        self.assertContains(page, "if (input.name === 'starred')")
        self.assertContains(page, 'updateRangeState();')
        self.assertNotContains(page, "input.addEventListener('change', refreshActive);")


class FolderAndSetFormErrorTests(TestCase):
    """M9: validasiya xətaları modalda/formda görünür."""

    def setUp(self):
        self.user = User.objects.create_user('errorsuser', password='pass12345')
        self.client.force_login(self.user)

    def test_folder_list_invalid_reopens_modal_with_errors(self):
        response = self.client.post(reverse('folder_list'), {'title': '', 'description': ''})
        self.assertEqual(response.status_code, 200)
        self.assertIn('title', response.context['form'].errors)
        message = response.context['form'].errors['title'][0]
        self.assertContains(response, message)
        self.assertContains(response, 'createFolderModal')
        self.assertContains(response, 'new bootstrap.Modal(modalEl).show();')

    def test_home_folder_modal_invalid_reopens_with_errors(self):
        response = self.client.post(reverse('home'), {'title': '', 'description': ''})
        self.assertEqual(response.status_code, 200)
        self.assertIn('title', response.context['form'].errors)
        message = response.context['form'].errors['title'][0]
        self.assertContains(response, message)
        self.assertContains(response, 'homeFolderModal')
        self.assertContains(response, 'new bootstrap.Modal(modalEl).show();')

    def test_home_folder_modal_creates_folder(self):
        response = self.client.post(reverse('home'), {'title': 'Yeni qovluq', 'description': ''})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Folder.objects.filter(user=self.user, title='Yeni qovluq').exists())

    def test_set_form_shows_formset_non_form_errors(self):
        set_obj = Set.objects.create(user=self.user, title='Silinən dəst')
        card = Card.objects.create(set=set_obj, term='a', definition='1')
        payload = {
            'title': 'Silinən dəst',
            'description': '',
            'language': 'en',
            'tags_input': '',
            'cards-TOTAL_FORMS': '1',
            'cards-INITIAL_FORMS': '1',
            'cards-MIN_NUM_FORMS': '1',
            'cards-MAX_NUM_FORMS': '1000',
            'cards-0-id': str(card.id),
            'cards-0-term': 'a',
            'cards-0-definition': '1',
            'cards-0-accepted_answers': '',
            'cards-0-custom_options': '[]',
            'cards-0-position': '0',
            'cards-0-DELETE': 'on',
        }
        response = self.client.post(reverse('edit_set', args=[set_obj.id]), payload)
        self.assertEqual(response.status_code, 200)
        errors = response.context['formset'].non_form_errors()
        self.assertTrue(errors)
        self.assertContains(response, errors[0])
        template = (
            Path(settings.BASE_DIR) / 'core/templates/core/set_form.html'
        ).read_text(encoding='utf-8-sig')
        self.assertIn('formset.non_form_errors', template)
        self.assertIn('form.non_field_errors', template)


class QueryOptimisationTests(TestCase):
    """M14: N+1 sorğuları azaldılıb."""

    def setUp(self):
        self.user = User.objects.create_user('queryuser', password='pass12345')
        self.client.force_login(self.user)
        self.folder = Folder.objects.create(user=self.user, title='Sorğu qovluğu')
        for index in range(3):
            set_obj = Set.objects.create(user=self.user, title=f'Dəst {index}')
            Card.objects.create(set=set_obj, term=f't{index}a', definition=f'd{index}a')
            Card.objects.create(set=set_obj, term=f't{index}b', definition=f'd{index}b')
            self.folder.sets.add(set_obj)

    def test_folder_scope_prefetches_cards_in_one_query(self):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(reverse('folder_study', args=[self.folder.id]))
        self.assertEqual(response.status_code, 200)
        card_queries = [
            query['sql'] for query in ctx.captured_queries
            if 'FROM "core_card"' in query['sql']
        ]
        self.assertEqual(len(card_queries), 1)
        self.assertEqual(len(response.context['cards']), 6)

    def test_available_sets_have_card_count_annotation(self):
        outside = Set.objects.create(user=self.user, title='Kənar dəst')
        Card.objects.create(set=outside, term='x', definition='y')
        Card.objects.create(set=outside, term='z', definition='w')
        response = self.client.get(reverse('folder_detail', args=[self.folder.id]))
        available = list(response.context['available_sets'])
        self.assertEqual([(s.id, s.card_count) for s in available], [(outside.id, 2)])
        self.assertContains(response, 'Kənar dəst (2 kart)')

    def test_manage_set_folders_uses_set_count_annotation(self):
        set_obj = self.folder.sets.first()
        response = self.client.get(reverse('manage_set_folders', args=[set_obj.id]))
        counts = {folder.id: folder.set_count for folder in response.context['user_folders']}
        self.assertEqual(counts[self.folder.id], 3)
        self.assertContains(response, '3 dəst')

    def test_fallback_card_pool_loaded_once_per_build(self):
        small = Set.objects.create(user=self.user, title='Kiçik')
        first = Card.objects.create(set=small, term='one', definition='first')
        second = Card.objects.create(set=small, term='two', definition='second')
        with CaptureQueriesContext(connection) as ctx:
            questions = _build_questions([first, second], 'mc', 'term_to_def', self.user)
        card_queries = [
            query['sql'] for query in ctx.captured_queries
            if 'FROM "core_card"' in query['sql']
        ]
        self.assertEqual(len(card_queries), 1)
        for question in questions:
            self.assertEqual(len(question['options']), 4)
