from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.forms import inlineformset_factory
import json
import re
from .models import Set, Card, Folder, Tag, UserProfile, LANGUAGE_CHOICES, THEME_CHOICES


def _option_key(value):
    text = str(value or '')
    text = text.replace('**', '').replace('__', '').replace('*', '').replace('`', '')
    text = re.sub(r'\s+', ' ', text).strip().casefold()
    return text.replace('ı', 'i').replace('\u0307', '')


class LiClearableFileInput(forms.ClearableFileInput):
    initial_text = 'Mövcud'
    input_text = 'Dəyiş'
    clear_checkbox_label = 'Şəkli sil'


class RegisterForm(UserCreationForm):
    email = forms.EmailField(
        required=True,
        label='E-poçt',
        widget=forms.EmailInput(attrs={
            'class': 'form-control',
            'placeholder': 'ad@example.com',
            'autocomplete': 'email',
        }),
    )

    class Meta(UserCreationForm.Meta):
        model = UserCreationForm.Meta.model
        fields = ('username', 'email')

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        if commit:
            user.save()
        return user


class SetForm(forms.ModelForm):
    tags_input = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Vergüllə ayrılan teqlər (məs: ingilis, a1, vocab)...'
        }),
        label='Teqlər'
    )

    class Meta:
        model = Set
        fields = ['title', 'description', 'language']
        widgets = {
            'title': forms.TextInput(attrs={
                'class': 'form-control form-control-lg fw-bold',
                'placeholder': 'Dəstin adını daxil edin (məs: İngilis dili - A1 Səviyyə)...'
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Dəst haqqında qısa məlumat (istəyə bağlı)...'
            }),
            'language': forms.Select(attrs={'class': 'form-select'}),
        }
        labels = {
            'title': 'Başlıq',
            'description': 'Təsvir',
            'language': 'Dəstin dili',
        }

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields['tags_input'].initial = self.instance.tags_as_string()

    def save(self, commit=True):
        set_obj = super().save(commit=False)
        if self.user is not None and not set_obj.user_id:
            set_obj.user = self.user
        if commit:
            set_obj.save()
            self._save_tags(set_obj)
        return set_obj

    def _save_tags(self, set_obj):
        tags_str = self.cleaned_data.get('tags_input', '')
        tag_names = [t.strip() for t in tags_str.split(',') if t.strip()]

        set_obj.tags.clear()
        for name in tag_names:
            tag = Tag.find_or_create(name)
            if tag:
                set_obj.tags.add(tag)


class FolderForm(forms.ModelForm):
    class Meta:
        model = Folder
        fields = ['title', 'description']
        widgets = {
            'title': forms.TextInput(attrs={
                'class': 'form-control form-control-lg fw-bold',
                'placeholder': 'Qovluğun adı (məs: Xarici Dillər, Kompüter Elmləri)...'
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Qovluq haqqında qısa təsvir...'
            })
        }
        labels = {
            'title': 'Qovluğun Adı',
            'description': 'Təsvir'
        }


class CardForm(forms.ModelForm):
    class Meta:
        model = Card
        fields = ['term', 'definition', 'accepted_answers', 'image', 'image_side', 'custom_options', 'position']
        widgets = {
            'term': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Söz və ya Sual...'
            }),
            'definition': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Məna və ya Cavab...'
            }),
            'accepted_answers': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 2,
                'placeholder': 'Alternativ cavablar — hər sətirdə bir variant'
            }),
            'image': LiClearableFileInput(attrs={
                'class': 'form-control form-control-sm',
                'accept': 'image/*'
            }),
            'image_side': forms.Select(attrs={
                'class': 'form-control form-control-sm'
            }),
            'custom_options': forms.HiddenInput(),
            'position': forms.HiddenInput(),
        }
        labels = {
            'term': 'Termin / Söz',
            'definition': 'Məna / Tərif',
            'accepted_answers': 'Əlavə qəbul edilən cavablar',
            'image': 'Şəkil',
            'image_side': 'Şəklin tərəfi',
            'custom_options': '',
            'position': '',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Köhnə formlarda/şablonlarda sahə göndərilməsə, mövcud tərəf saxlanılır.
        self.fields['image_side'].required = False
        # Boş əlavə formların position sahəsi "dəyişmiş" sayılmasın.
        if not getattr(self.instance, 'pk', None):
            self.fields['position'].required = False
            self.fields['position'].initial = 0
            self.initial.setdefault('position', 0)

    def has_changed(self):
        # Boş əlavə sətirlər (yalnız hidden position/custom_options dolu olsa belə)
        # formset tərəfindən "dolu" sayılmasın.
        if not getattr(self.instance, 'pk', None) and self.is_bound:
            term = self.data.get(self.add_prefix('term'), '')
            definition = self.data.get(self.add_prefix('definition'), '')
            if not str(term).strip() and not str(definition).strip():
                return False
        return super().has_changed()

    def clean_image_side(self):
        return self.cleaned_data.get('image_side') or 'front'

    def clean_custom_options(self):
        raw = self.cleaned_data.get('custom_options') or []
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                raw = []
        if not isinstance(raw, list):
            raw = []

        correct_key = _option_key(self.cleaned_data.get('definition', ''))
        result = []
        seen = set()
        for item in raw:
            if not isinstance(item, str):
                continue
            text = item.strip()
            key = _option_key(text)
            if not key or key == correct_key or key in seen:
                continue
            seen.add(key)
            result.append(text)
        return result

    def clean_image(self):
        image = self.cleaned_data.get('image')
        if image and hasattr(image, 'size'):
            if image.size > 5 * 1024 * 1024:
                raise forms.ValidationError('Şəkil 5 MB-dan böyük ola bilməz.')
            content_type = getattr(image, 'content_type', '') or ''
            if content_type and not content_type.startswith('image/'):
                raise forms.ValidationError('Yalnız şəkil faylı yükləmək olar.')
        return image


CardFormSet = inlineformset_factory(
    Set,
    Card,
    form=CardForm,
    fields=['term', 'definition', 'accepted_answers', 'image', 'image_side', 'custom_options', 'position'],
    extra=2,
    can_delete=True,
    min_num=1,
    validate_min=True
)


class UserProfileForm(forms.ModelForm):
    email = forms.EmailField(
        required=False,
        label='E-poçt',
        widget=forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'ad@example.com'}),
        help_text='Parol bərpası üçün istifadə olunur.',
    )

    class Meta:
        model = UserProfile
        fields = ['avatar', 'bio', 'daily_goal', 'theme', 'language']
        widgets = {
            'avatar': LiClearableFileInput(attrs={'class': 'form-control form-control-sm', 'accept': 'image/*'}),
            'bio': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Qısa bio (istəyə bağlı)'}),
            'daily_goal': forms.NumberInput(attrs={'class': 'form-control', 'min': 5, 'max': 200}),
            'theme': forms.Select(attrs={'class': 'form-select'}),
            'language': forms.Select(attrs={'class': 'form-select'}),
        }
        labels = {
            'avatar': 'Profil şəkli',
            'bio': 'Bio',
            'email': 'E-poçt',
            'daily_goal': 'Gündəlik kart hədəfi',
            'theme': 'Tema',
            'language': 'Öyrənmə və tələffüz dili',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.user_id:
            self.fields['email'].initial = self.instance.user.email

    def save(self, commit=True):
        profile = super().save(commit=commit)
        if commit:
            user = profile.user
            user.email = self.cleaned_data.get('email', '') or ''
            user.save(update_fields=['email'])
        return profile

    def clean_avatar(self):
        avatar = self.cleaned_data.get('avatar')
        if avatar and hasattr(avatar, 'size'):
            if avatar.size > 5 * 1024 * 1024:
                raise forms.ValidationError('Avatar 5 MB-dan böyük ola bilməz.')
            content_type = getattr(avatar, 'content_type', '') or ''
            if content_type and not content_type.startswith('image/'):
                raise forms.ValidationError('Yalnız şəkil faylı yükləmək olar.')
        return avatar

    def clean_daily_goal(self):
        goal = self.cleaned_data.get('daily_goal')
        if goal is None:
            return 20
        if goal < 5 or goal > 200:
            raise forms.ValidationError('Gündəlik hədəf 5 ilə 200 arasında olmalıdır.')
        return goal
