from django.urls import path, reverse_lazy
from django.contrib.auth import views as auth_views
from . import views

urlpatterns = [
    path('', views.home, name='home'),
    path('api/translate/', views.translate_text, name='translate_text'),
    path('api/translate/batch/', views.translate_batch_view, name='translate_batch'),
    path('api/progress/record/', views.record_progress, name='record_progress'),
    path('sets/create/', views.create_set, name='create_set'),
    path('sets/<int:set_id>/', views.study, name='study'),
    path('sets/<int:set_id>/edit/', views.edit_set, name='edit_set'),
    path('sets/<int:set_id>/cards/<int:card_id>/edit/', views.quick_edit_card, name='quick_edit_card'),
    path('sets/<int:set_id>/delete/', views.delete_set, name='delete_set'),
    path('sets/<int:set_id>/duplicate/', views.duplicate_set, name='duplicate_set'),
    path('sets/<int:set_id>/folders/', views.manage_set_folders, name='manage_set_folders'),
    path('sets/<int:set_id>/quiz/', views.quiz_mode, name='quiz_mode'),
    path('sets/<int:set_id>/test/', views.test_setup, name='test_setup'),
    path('sets/<int:set_id>/written/', views.written_mode, name='written_mode'),
    path('sets/<int:set_id>/match/', views.match_mode, name='match_mode'),
    path('api/check-answer/', views.check_answer, name='check_answer'),
    path('api/cards/star/', views.toggle_star, name='toggle_star'),
    path('api/study/position/', views.save_study_position, name='save_study_position'),

    # Statistika və profil
    path('stats/', views.statistics, name='statistics'),
    path('profile/', views.profile_view, name='profile'),
    path('profile/theme/', views.update_theme, name='update_theme'),
    path('profile/password/', auth_views.PasswordChangeView.as_view(
        template_name='core/password_change.html',
        success_url=reverse_lazy('password_change_done'),
    ), name='password_change'),
    path('profile/password/done/', auth_views.PasswordChangeDoneView.as_view(
        template_name='core/password_change_done.html',
    ), name='password_change_done'),

    # Parol bərpası
    path('password-reset/', auth_views.PasswordResetView.as_view(
        template_name='core/password_reset.html',
        email_template_name='core/password_reset_email.html',
        subject_template_name='core/password_reset_subject.txt',
        success_url=reverse_lazy('password_reset_done'),
    ), name='password_reset'),
    path('password-reset/done/', auth_views.PasswordResetDoneView.as_view(
        template_name='core/password_reset_done.html',
    ), name='password_reset_done'),
    path('reset/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(
        template_name='core/password_reset_confirm.html',
        success_url=reverse_lazy('password_reset_complete'),
    ), name='password_reset_confirm'),
    path('reset/done/', auth_views.PasswordResetCompleteView.as_view(
        template_name='core/password_reset_complete.html',
    ), name='password_reset_complete'),

    # Qovluqlar (Folders)
    path('folders/', views.folder_list, name='folder_list'),
    path('folders/<int:folder_id>/', views.folder_detail, name='folder_detail'),
    path('folders/<int:folder_id>/reorder/', views.reorder_folder_sets, name='reorder_folder_sets'),
    path('folders/<int:folder_id>/study/', views.folder_study, name='folder_study'),
    path('folders/<int:folder_id>/test/', views.folder_test_setup, name='folder_test_setup'),
    path('folders/<int:folder_id>/quiz/', views.folder_quiz, name='folder_quiz'),
    path('folders/<int:folder_id>/written/', views.folder_written, name='folder_written'),
    path('folders/<int:folder_id>/match/', views.folder_match, name='folder_match'),
    path('folders/<int:folder_id>/tags/create/', views.create_folder_tag, name='create_folder_tag'),
    path('folders/<int:folder_id>/tags/<int:tag_id>/rename/', views.rename_folder_tag, name='rename_folder_tag'),
    path('folders/<int:folder_id>/tags/<int:tag_id>/delete/', views.delete_folder_tag, name='delete_folder_tag'),
    path('folders/<int:folder_id>/sets/<int:set_id>/tags/', views.update_set_tags, name='update_set_tags'),
    path('folders/<int:folder_id>/sets/<int:set_id>/tags/<int:tag_id>/remove/', views.remove_set_tag, name='remove_set_tag'),
    path('folders/<int:folder_id>/edit/', views.edit_folder, name='edit_folder'),
    path('folders/<int:folder_id>/delete/', views.delete_folder, name='delete_folder'),

    path('register/', views.register, name='register'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
]
