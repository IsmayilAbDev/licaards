from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Set, Folder, Tag, Card, StudyPosition


class FolderTagManagementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='folderuser', password='pass12345')
        self.client.force_login(self.user)
        self.folder = Folder.objects.create(user=self.user, title='A1 Qovluğu')
        self.set_a1 = Set.objects.create(user=self.user, title='A1', language='en')
        self.set_a2 = Set.objects.create(user=self.user, title='A1-2', language='en')
        self.folder.sets.add(self.set_a1, self.set_a2)
        self.card_a1 = Card.objects.create(
            set=self.set_a1, term='apple', definition='alma', position=0
        )
        self.card_a2 = Card.objects.create(
            set=self.set_a2, term='book', definition='kitab', position=0
        )

    def test_create_tag_assigns_it_to_selected_modules(self):
        response = self.client.post(
            reverse('create_folder_tag', args=[self.folder.id]),
            {'name': 'A1 Sözlər', 'set_ids': [self.set_a1.id, self.set_a2.id]},
        )
        self.assertEqual(response.status_code, 302)

        tag = Tag.objects.get(name__iexact='A1 Sözlər')
        self.assertIn(tag, self.folder.tags.all())
        self.assertIn(tag, self.set_a1.tags.all())
        self.assertIn(tag, self.set_a2.tags.all())

    def test_tag_filter_and_search_work_together(self):
        tag = Tag.objects.create(name='A1 Sözlər')
        self.folder.tags.add(tag)
        self.set_a1.tags.add(tag)

        response = self.client.get(
            reverse('folder_detail', args=[self.folder.id]),
            {'tag': tag.id, 'q': 'A1'},
        )
        self.assertEqual(response.status_code, 200)
        filtered_sets = list(response.context['folder_sets'])
        self.assertEqual([set_obj.title for set_obj in filtered_sets], ['A1'])

    def test_empty_state_for_tag_without_modules(self):
        tag = Tag.objects.create(name='Boş Teq')
        self.folder.tags.add(tag)

        response = self.client.get(
            reverse('folder_detail', args=[self.folder.id]),
            {'tag': tag.id},
        )
        self.assertContains(response, 'Bu teqlə modul tapılmadı')

    def test_removing_tag_from_module_keeps_module(self):
        tag = Tag.objects.create(name='A2 Sözlər')
        self.folder.tags.add(tag)
        self.set_a2.tags.add(tag)

        self.client.post(
            reverse('remove_set_tag', args=[self.folder.id, self.set_a2.id, tag.id])
        )

        self.assertTrue(Set.objects.filter(id=self.set_a2.id).exists())
        self.assertNotIn(tag, self.set_a2.tags.all())

    def test_rename_tag_updates_shared_tag(self):
        tag = Tag.objects.create(name='Köhnə ad')
        self.folder.tags.add(tag)
        self.set_a1.tags.add(tag)
        old_id = tag.id

        self.client.post(
            reverse('rename_folder_tag', args=[self.folder.id, tag.id]),
            {'name': 'Yeni ad'},
        )

        self.assertFalse(Tag.objects.filter(id=old_id).exists())
        new_tag = Tag.objects.get(name='Yeni ad')
        self.assertIn(new_tag, self.set_a1.tags.all())
        self.assertIn(new_tag, self.folder.tags.all())

    def test_deleting_tag_does_not_delete_modules(self):
        tag = Tag.objects.create(name='Silinəcək')
        self.folder.tags.add(tag)
        self.set_a1.tags.add(tag)

        self.client.post(
            reverse('delete_folder_tag', args=[self.folder.id, tag.id])
        )

        self.assertTrue(Set.objects.filter(id=self.set_a1.id).exists())
        self.assertTrue(Set.objects.filter(id=self.set_a2.id).exists())
        self.assertFalse(Tag.objects.filter(id=tag.id).exists())

    def test_adding_existing_module_brings_its_tags_into_folder(self):
        other = Set.objects.create(user=self.user, title='B1', language='en')
        tag = Tag.objects.create(name='B1 Sözlər')
        other.tags.add(tag)

        self.client.post(
            reverse('folder_detail', args=[self.folder.id]),
            {'add_set_id': other.id},
        )

        self.assertIn(other, self.folder.sets.all())
        self.assertIn(tag, self.folder.tags.all())

    def test_create_module_page_keeps_folder_context(self):
        response = self.client.get(
            reverse('create_set') + f'?folder={self.folder.id}'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['folder'], self.folder)
        self.assertContains(response, 'qovluğuna qayıt')

    def test_reorder_folder_modules_saves_custom_order(self):
        response = self.client.post(
            reverse('reorder_folder_sets', args=[self.folder.id]),
            data='{"order": [%d, %d]}' % (self.set_a2.id, self.set_a1.id),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.folder.refresh_from_db()
        self.assertEqual(self.folder.set_order, [self.set_a2.id, self.set_a1.id])

        page = self.client.get(reverse('folder_detail', args=[self.folder.id]))
        ordered_titles = [set_obj.title for set_obj in page.context['folder_sets']]
        self.assertEqual(ordered_titles, ['A1-2', 'A1'])

    def test_folder_study_uses_module_order_and_combines_cards(self):
        self.folder.set_order = [self.set_a2.id, self.set_a1.id]
        self.folder.save(update_fields=['set_order'])

        response = self.client.get(reverse('folder_study', args=[self.folder.id]))
        self.assertEqual(response.status_code, 200)
        terms = [card.term for card in response.context['cards']]
        self.assertEqual(terms, ['book', 'apple'])

    def test_folder_study_can_be_filtered_by_tag(self):
        tag = Tag.objects.create(name='A1 Sözlər')
        self.folder.tags.add(tag)
        self.set_a1.tags.add(tag)

        response = self.client.get(
            reverse('folder_study', args=[self.folder.id]),
            {'tag': tag.id},
        )
        self.assertEqual(response.status_code, 200)
        terms = [card.term for card in response.context['cards']]
        self.assertEqual(terms, ['apple'])

    def test_folder_study_modes_render_aggregated_cards(self):
        urls = [
            reverse('folder_test_setup', args=[self.folder.id]),
            reverse('folder_quiz', args=[self.folder.id]),
            reverse('folder_written', args=[self.folder.id]),
            reverse('folder_match', args=[self.folder.id]),
        ]
        for url in urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)

    def test_study_position_is_saved_and_resumed(self):
        response = self.client.post(
            reverse('save_study_position'),
            {'scope': f'set:{self.set_a1.id}', 'card_id': self.card_a1.id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(StudyPosition.objects.filter(
            user=self.user,
            scope_key=f'set:{self.set_a1.id}',
            card=self.card_a1,
        ).exists())

        page = self.client.get(reverse('study', args=[self.set_a1.id]))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['resume_card_id'], self.card_a1.id)

    def test_study_position_clears_when_empty_card_is_sent(self):
        StudyPosition.objects.create(
            user=self.user,
            scope_key=f'set:{self.set_a1.id}',
            card=self.card_a1,
        )
        response = self.client.post(
            reverse('save_study_position'),
            {'scope': f'set:{self.set_a1.id}'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StudyPosition.objects.filter(
            user=self.user, scope_key=f'set:{self.set_a1.id}'
        ).exists())

    def test_folder_study_position_is_resumed(self):
        self.client.post(
            reverse('save_study_position'),
            {'scope': f'folder:{self.folder.id}', 'card_id': self.card_a2.id},
        )
        page = self.client.get(reverse('folder_study', args=[self.folder.id]))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['resume_card_id'], self.card_a2.id)
