from .models import UserProfile, LANGUAGE_CHOICES, THEME_CHOICES


def li_context(request):
    """Bütün template-lər üçün profil, tema və dil məlumatı."""
    profile = None
    if request.user.is_authenticated:
        profile = getattr(request, '_li_profile', None)
        if profile is None:
            profile, _ = UserProfile.objects.get_or_create(user=request.user)
            request._li_profile = profile
    theme = profile.theme if profile else 'dark'
    return {
        'li_profile': profile,
        'li_theme': theme,
        'li_languages': LANGUAGE_CHOICES,
        'li_themes': THEME_CHOICES,
    }
