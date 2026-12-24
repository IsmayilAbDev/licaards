from django.db import models, transaction
from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from datetime import timedelta


LANGUAGE_CHOICES = [
    ('en', 'İngilis dili'),
    ('az', 'Azərbaycan dili'),
    ('tr', 'Türk dili'),
    ('ru', 'Rus dili'),
    ('es', 'İspan dili'),
    ('de', 'Alman dili'),
    ('fr', 'Fransız dili'),
    ('it', 'İtalyan dili'),
    ('pt', 'Portuqal dili'),
    ('ar', 'Ərəb dili'),
    ('zh', 'Çin dili'),
    ('ja', 'Yapon dili'),
    ('ko', 'Koreya dili'),
]

THEME_CHOICES = [
    ('dark', 'Tünd'),
    ('light', 'İşıqlı'),
    ('system', 'Sistem'),
]

MASTERY_LABELS = {
    0: 'Yeni',
    1: 'Öyrənilir',
    2: 'Təkrarda',
    3: 'Yaxşı',
    4: 'Güclü',
    5: 'Mənimsənilib',
}


class UserProfile(models.Model):
    """İstifadəçi profili: gündəlik hədəf, streak, tema, dil və avatar."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    avatar = models.ImageField(upload_to='avatars/%Y/%m/', blank=True, null=True)
    bio = models.CharField(max_length=160, blank=True)
    daily_goal = models.PositiveIntegerField(default=20)
    theme = models.CharField(max_length=10, choices=THEME_CHOICES, default='dark')
    language = models.CharField(max_length=10, choices=LANGUAGE_CHOICES, default='en')

    streak_count = models.PositiveIntegerField(default=0)
    longest_streak = models.PositiveIntegerField(default=0)
    last_study_date = models.DateField(null=True, blank=True)
    total_study_days = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} profili"

    @property
    def initials(self):
        name = (self.user.get_full_name() or self.user.username or '?').strip()
        parts = [p for p in name.split() if p]
        if len(parts) >= 2:
            return (parts[0][0] + parts[1][0]).upper()
        return name[:2].upper()

    @property
    def daily_goal_safe(self):
        return max(5, min(200, self.daily_goal or 20))


class Tag(models.Model):
    """Kart dəstləri üçün teqlər (məs: #ingilis, #a1)"""
    name = models.CharField(max_length=50, unique=True)

    def __str__(self):
        return f"#{self.name}"

    @classmethod
    def find_or_create(cls, raw_name):
        """Teqi böyük/kiçik hərf fərqinə dözümlü şəkildə tapır və ya yaradır."""
        name = ' '.join((raw_name or '').strip().lstrip('#').split())
        if not name:
            return None
        name = name[:50]
        tag = cls.objects.filter(name__iexact=name).first()
        if tag:
            return tag
        return cls.objects.create(name=name)


class Set(models.Model):
    """Kart dəsti"""
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    language = models.CharField(max_length=10, choices=LANGUAGE_CHOICES, default='en')
    tags = models.ManyToManyField(Tag, blank=True, related_name='sets')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    def tags_as_string(self):
        return ", ".join([t.name for t in self.tags.all()])


class Card(models.Model):
    """Kart (söz - tərif)"""
    set = models.ForeignKey(Set, on_delete=models.CASCADE, related_name='cards')
    term = models.CharField(max_length=1000)
    definition = models.TextField()
    accepted_answers = models.TextField(
        blank=True,
        help_text="Hər sətirdə bir alternativ cavab. Yazılı rejimdə qəbul edilir."
    )
    image = models.ImageField(upload_to='cards/%Y/%m/', blank=True, null=True)
    image_side = models.CharField(
        max_length=5,
        choices=[('front', 'Ön tərəf (termin)'), ('back', 'Arxa tərəf (tərif)')],
        default='front',
        help_text="Şəklin kartın hansı tərəfində göstəriləcəyi",
    )
    custom_options = models.JSONField(default=list, blank=True,
        help_text="İstifadəçinin təyin etdiyi yanlış variantlar (test rejimi üçün)")
    is_starred = models.BooleanField(default=False, db_index=True,
        help_text="Kart ulduzlanıb (yalnız ulduzlu sözlərlə işləmək üçün)")
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return self.term


class TranslationCache(models.Model):
    """Server-side tərcümə cache-i — eyni mətn təkrar API-yə göndərilmir."""
    source_lang = models.CharField(max_length=10)
    target_lang = models.CharField(max_length=10)
    source_hash = models.CharField(max_length=64, db_index=True)
    source_text = models.TextField()
    translated_text = models.TextField()
    provider = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        constraints = [
            models.UniqueConstraint(
                fields=['source_lang', 'target_lang', 'source_hash'],
                name='uniq_translation_cache',
            )
        ]
        indexes = [
            models.Index(fields=['source_lang', 'target_lang']),
        ]

    def __str__(self):
        return f"{self.source_lang}->{self.target_lang}: {self.source_text[:40]}"


class Folder(models.Model):
    """Qovluq - bir neçə kart dəstini qruplaşdırmaq üçün"""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='folders')
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    sets = models.ManyToManyField(Set, blank=True, related_name='folders')
    tags = models.ManyToManyField(Tag, blank=True, related_name='folders')
    set_order = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title


class CardProgress(models.Model):
    """İstifadəçinin kart üzrə mənimsəmə səviyyəsi və təkrar planı."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='card_progress')
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name='progress')
    mastery = models.PositiveSmallIntegerField(default=0)  # 0-100
    level = models.PositiveSmallIntegerField(default=0)    # 0-5
    attempts = models.PositiveIntegerField(default=0)
    correct_count = models.PositiveIntegerField(default=0)
    wrong_count = models.PositiveIntegerField(default=0)
    consecutive_correct = models.PositiveIntegerField(default=0)
    last_mode = models.CharField(max_length=20, blank=True)
    last_reviewed = models.DateTimeField(null=True, blank=True)
    next_review = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('user', 'card')]
        indexes = [
            models.Index(fields=['user', 'next_review']),
            models.Index(fields=['user', 'mastery']),
        ]

    def __str__(self):
        return f"{self.user.username} · {self.card.term} · {self.mastery}%"

    @property
    def level_label(self):
        if self.level == 0 and self.attempts > 0:
            return 'Öyrənilir'
        return MASTERY_LABELS.get(self.level, 'Yeni')

    @property
    def accuracy(self):
        if not self.attempts:
            return 0
        return round((self.correct_count / self.attempts) * 100)


class StudyPosition(models.Model):
    """İstifadəçinin hansı modul/qovluqda hansı kartda qaldığını saxlayır."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='study_positions')
    scope_key = models.CharField(max_length=120)
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name='study_positions')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('user', 'scope_key')]
        indexes = [
            models.Index(fields=['user', 'scope_key']),
        ]

    def __str__(self):
        return f"{self.user.username} · {self.scope_key} · {self.card_id}"


class StudyEvent(models.Model):
    """Hər cavab/öyrənmə hadisəsi — gündəlik hədəf, streak və statistika üçün."""
    MODE_CHOICES = [
        ('study', 'Flashcard'),
        ('quiz', 'Çoxseçimli'),
        ('written', 'Yazılı'),
        ('tf', 'Düzgün/Səhv'),
        ('mixed', 'Qarışıq'),
        ('match', 'Uyğunlaşdırma'),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='study_events')
    set = models.ForeignKey(Set, on_delete=models.CASCADE, related_name='study_events')
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name='study_events')
    mode = models.CharField(max_length=20, choices=MODE_CHOICES, default='study')
    is_correct = models.BooleanField(default=True)
    response_ms = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'created_at']),
            models.Index(fields=['user', 'set']),
        ]

    def __str__(self):
        return f"{self.user.username} · {self.card.term} · {'✓' if self.is_correct else '✗'}"


def mastery_level(mastery):
    if mastery >= 100:
        return 5
    if mastery >= 80:
        return 4
    if mastery >= 55:
        return 3
    if mastery >= 30:
        return 2
    if mastery > 0:
        return 1
    return 0


def _coerce_bool(value, default=True):
    """Form/JSON boolean dəyərini ciddi şəkildə bool-a çevirir."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ('1', 'true', 'yes', 'on'):
            return True
        if normalized in ('0', 'false', 'no', 'off'):
            return False
    return bool(value)


def register_study_event(user, card, mode='study', is_correct=True, response_ms=0):
    """Cavabı qeyd edir, mastery və streak göstəricilərini yeniləyir."""
    now = timezone.now()
    today = timezone.localdate()
    is_correct = _coerce_bool(is_correct)
    try:
        response_ms = max(0, int(response_ms or 0))
    except (TypeError, ValueError):
        response_ms = 0

    with transaction.atomic():
        progress, _ = CardProgress.objects.get_or_create(user=user, card=card)
        progress = CardProgress.objects.select_for_update().get(pk=progress.pk)
        if is_correct:
            progress.mastery = min(100, (progress.mastery or 0) + (10 if progress.attempts == 0 else 12))
            progress.correct_count = (progress.correct_count or 0) + 1
            progress.consecutive_correct = (progress.consecutive_correct or 0) + 1
        else:
            progress.mastery = max(0, (progress.mastery or 0) - 18)
            progress.wrong_count = (progress.wrong_count or 0) + 1
            progress.consecutive_correct = 0
        progress.attempts = (progress.attempts or 0) + 1
        progress.level = mastery_level(progress.mastery)
        progress.last_mode = mode
        progress.last_reviewed = now
        interval_days = {0: 0, 1: 1, 2: 2, 3: 4, 4: 7, 5: 14}.get(progress.level, 1)
        progress.next_review = now + timedelta(days=interval_days)
        progress.save()

        StudyEvent.objects.create(
            user=user, set=card.set, card=card, mode=mode,
            is_correct=is_correct, response_ms=response_ms
        )

        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile = UserProfile.objects.select_for_update().get(pk=profile.pk)
        if profile.last_study_date != today:
            if profile.last_study_date and (today - profile.last_study_date).days == 1:
                profile.streak_count += 1
            else:
                profile.streak_count = 1
            profile.longest_streak = max(profile.longest_streak, profile.streak_count)
            profile.last_study_date = today
            profile.total_study_days += 1
            profile.save(update_fields=['streak_count', 'longest_streak', 'last_study_date', 'total_study_days', 'updated_at'])

    return progress


@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, raw=False, **kwargs):
    # Fixture/loaddata imports must not auto-create profiles: the fixture
    # already contains the original profiles and their primary keys.
    if created and not raw:
        UserProfile.objects.get_or_create(user=instance)
