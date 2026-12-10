from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Set, Folder, Tag


class FolderTagManagementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='folderuser', password='pass12345')
        self.client.force_login(self.user)
        self.folder = Folder.objects.create(user=self.user, title='A1 Qovluğu')
        self.set_a1 = Set.objects.create(user=self.user, title='A1', language='en')
        self.set_a2 = Set.objects.create(user=self.user, title='A1-2', language='en')
        self.folder.sets.add(self.set_a1, self.set_a2)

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

        self.client.post(
            reverse('rename_folder_tag', args=[self.folder.id, tag.id]),
            {'name': 'Yeni ad'},
        )

        tag.refresh_from_db()
        self.assertEqual(tag.name, 'Yeni ad')
        self.assertIn(tag, self.set_a1.tags.all())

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
