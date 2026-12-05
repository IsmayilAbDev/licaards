from django.contrib import admin
from .models import Set, Card, Tag, Folder, UserProfile, CardProgress, StudyEvent


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ('name',)
    search_fields = ('name',)


@admin.register(Set)
class SetAdmin(admin.ModelAdmin):
    list_display = ('title', 'user', 'language', 'created_at')
    list_filter = ('language',)
    search_fields = ('title',)


@admin.register(Card)
class CardAdmin(admin.ModelAdmin):
    list_display = ('term', 'set', 'position', 'is_starred')
    list_filter = ('is_starred',)
    search_fields = ('term', 'definition')


@admin.register(Folder)
class FolderAdmin(admin.ModelAdmin):
    list_display = ('title', 'user', 'created_at')
    search_fields = ('title',)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'daily_goal', 'theme', 'language', 'streak_count')
    search_fields = ('user__username',)


@admin.register(CardProgress)
class CardProgressAdmin(admin.ModelAdmin):
    list_display = ('user', 'card', 'mastery', 'level', 'attempts', 'correct_count', 'wrong_count')
    list_filter = ('level',)
    search_fields = ('user__username', 'card__term')


@admin.register(StudyEvent)
class StudyEventAdmin(admin.ModelAdmin):
    list_display = ('user', 'card', 'mode', 'is_correct', 'created_at')
    list_filter = ('mode', 'is_correct')
    search_fields = ('user__username', 'card__term')
