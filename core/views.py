import random
import json
import re
import unicodedata
from datetime import timedelta
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Avg, Sum
from django.db.models.functions import TruncDate
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.http import urlencode, url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST, require_http_methods
from .models import (Set, Card, Folder, Tag, UserProfile, CardProgress,
                     StudyPosition, StudyEvent, register_study_event, LANGUAGE_CHOICES, THEME_CHOICES)
from .forms import SetForm, CardForm, CardFormSet, FolderForm, UserProfileForm, RegisterForm
from .translation import TranslationError, translate_batch
from .templatetags.li_extras import strip_rich_markup


def _plain_html(value):
    """Kart mətnini təhlükəsiz, formatlamasız HTML kimi qaytarır (sətirlər qorunur)."""
    text = strip_rich_markup(value or '').replace('\r\n', '\n').replace('\r', '\n')
    return mark_safe('<br>'.join(escape(line) for line in text.split('\n')))


def _card_payload(card, progress=None):
    """Kartı həm flashcard səhifəsi, həm də sürətli redaktə üçün eyni formada qaytarır."""
    return {
        'id': card.id,
        'term': card.term,
        'definition': card.definition,
        'term_plain': strip_rich_markup(card.term),
        'definition_plain': strip_rich_markup(card.definition),
        'term_html': _plain_html(card.term),
        'definition_html': _plain_html(card.definition),
        'accepted_answers': card.accepted_answers or '',
        'custom_options': list(card.custom_options or []),
        'position': card.position,
        'image_url': card.image.url if card.image else '',
        'image_side': card.image_side or 'front',
        'starred': bool(card.is_starred),
        'mastery': progress.mastery if progress else 0,
        'level': progress.level if progress else 0,
        'level_label': progress.level_label if progress else 'Yeni',
        'attempts': progress.attempts if progress else 0,
        'accuracy': progress.accuracy if progress else 0,
    }


def _json_for_script(data):
    r"""JSON-u <script> blokunun içinə təhlükəsiz yerləşdirmək üçün hazırlayır.

    `</` ardıcıllığı `<\/` ilə əvəz olunur ki, kart mətnində təsadüfən
    `</script>` yazıldıqda brauzer script blokunu vaxtından əvvəl bağlamasın.
    JSON/JS üçün `\/` etibarlı escape-dir, məlumatın mənası dəyişmir.
    """
    return json.dumps(data).replace('</', '<\\/')


LANG_BCP47 = {
    'en': 'en-US', 'az': 'az-AZ', 'tr': 'tr-TR', 'ru': 'ru-RU',
    'es': 'es-ES', 'de': 'de-DE', 'fr': 'fr-FR', 'it': 'it-IT',
    'pt': 'pt-PT', 'ar': 'ar-SA', 'zh': 'zh-CN', 'ja': 'ja-JP', 'ko': 'ko-KR',
}


def _profile(user):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    return profile


def _positive_int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _get_owned_set(request, set_id):
    """Yalnız cari istifadəçiyə məxsus dəsti qaytarır; başqasınınkı 404 olur."""
    return get_object_or_404(Set, id=set_id, user=request.user)


def _tts_lang(set_obj=None, profile=None):
    code = (set_obj.language if set_obj and set_obj.language else None) or \
           (profile.language if profile and profile.language else 'en')
    return LANG_BCP47.get(code, 'en-US')


def _today_stats(user, profile=None):
    profile = profile or _profile(user)
    today = timezone.localdate()
    events = StudyEvent.objects.filter(user=user, created_at__date=today)
    cards_today = events.values('card_id').distinct().count()
    correct_today = events.filter(is_correct=True).count()
    goal = profile.daily_goal_safe
    streak = profile.streak_count
    if profile.last_study_date and (today - profile.last_study_date).days > 1:
        streak = 0
    return {
        'today_cards': cards_today,
        'today_correct': correct_today,
        'today_total': events.count(),
        'daily_goal': goal,
        'daily_pct': min(100, round(cards_today * 100 / goal)) if goal else 0,
        'streak': streak,
        'longest_streak': profile.longest_streak,
        'goal_met': cards_today >= goal,
    }


def _user_stats(user, days=30):
    profile = _profile(user)
    now = timezone.now()
    today = timezone.localdate()
    start = today - timedelta(days=days - 1)

    events = StudyEvent.objects.filter(user=user)
    period = events.filter(created_at__date__gte=start)
    period_total = period.count()
    period_correct = period.filter(is_correct=True).count()

    total_cards = Card.objects.filter(set__user=user).count()
    progress_qs = CardProgress.objects.filter(user=user)
    studied = progress_qs.filter(attempts__gt=0).count()
    mastered = progress_qs.filter(level__gte=4).count()
    mastery_total = progress_qs.aggregate(total=Sum('mastery'))['total'] or 0
    avg_mastery = round(mastery_total / total_cards) if total_cards else 0
    due_count = progress_qs.filter(next_review__lte=now).exclude(attempts=0).count()

    level_counts = {i: 0 for i in range(6)}
    for row in progress_qs.values('level').annotate(total=Count('id')):
        level_counts[row['level']] = row['total']
    new_cards = max(0, total_cards - studied)
    # Mastery 0 + cəhd edilmiş kartlar "Öyrənilir" kimi göstərilir.
    level_counts[1] += level_counts[0]
    level_counts[0] = new_cards

    level_rows = [
        {'label': 'Yeni', 'count': level_counts[0], 'class': 'l0'},
        {'label': 'Öyrənilir', 'count': level_counts[1], 'class': 'l1'},
        {'label': 'Təkrarda', 'count': level_counts[2], 'class': 'l2'},
        {'label': 'Yaxşı', 'count': level_counts[3], 'class': 'l3'},
        {'label': 'Güclü', 'count': level_counts[4], 'class': 'l4'},
        {'label': 'Mənimsənilib', 'count': level_counts[5], 'class': 'l5'},
    ]

    activity = {}
    rows = (events.filter(created_at__date__gte=today - timedelta(days=13))
            .annotate(day=TruncDate('created_at'))
            .values('day')
            .annotate(total=Count('card_id', distinct=True), correct=Count('id', filter=Q(is_correct=True)))
            .order_by('day'))
    for row in rows:
        activity[row['day']] = {'total': row['total'], 'correct': row['correct']}

    activity_days = []
    for offset in range(13, -1, -1):
        day = today - timedelta(days=offset)
        data = activity.get(day, {'total': 0, 'correct': 0})
        activity_days.append({
            'date': day,
            'label': day.strftime('%d.%m'),
            'total': data['total'],
            'correct': data['correct'],
            'pct': min(100, round(data['total'] * 100 / max(1, profile.daily_goal_safe))),
        })

    set_progress = {}
    for row in progress_qs.values('card__set').annotate(
        avg=Avg('mastery'),
        studied=Count('id', filter=Q(attempts__gt=0)),
        mastered=Count('id', filter=Q(level__gte=4)),
    ):
        set_progress[row['card__set']] = row

    sets = []
    for s in Set.objects.filter(user=user).annotate(card_count=Count('cards')).order_by('-created_at'):
        p = set_progress.get(s.id, {})
        s.studied_count = p.get('studied', 0)
        s.mastery_avg = round(p.get('avg') or 0)
        s.mastered_count = p.get('mastered', 0)
        s.set_pct = round(s.studied_count * 100 / s.card_count) if s.card_count else 0
        sets.append(s)

    recent = list(events.select_related('card', 'set')[:8])
    accuracy = round(period_correct * 100 / period_total) if period_total else 0
    daily = _today_stats(user, profile)

    return {
        'profile': profile,
        'total_cards': total_cards,
        'studied_cards': studied,
        'mastered_cards': mastered,
        'new_cards': new_cards,
        'avg_mastery': round(avg_mastery),
        'due_count': due_count,
        'accuracy': accuracy,
        'period_total': period_total,
        'period_correct': period_correct,
        'level_counts': level_counts,
        'level_rows': level_rows,
        'activity_days': activity_days,
        'sets': sets,
        'recent_events': recent,
        'daily': daily,
        'has_activity': events.exists(),
    }



def _translation_request_data(request):
    if request.method == 'POST':
        try:
            payload = json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            raise TranslationError('Sorğu formatı düzgün deyil.')
        if not isinstance(payload, dict):
            raise TranslationError('Sorğu formatı düzgün deyil.')
        return payload
    return {
        'text': request.GET.get('q', ''),
        'from': request.GET.get('from', 'en'),
        'to': request.GET.get('to', 'az'),
    }


@login_required
@require_http_methods(['GET', 'POST'])
def translate_text(request):
    """Server-side tərcümə endpoint-i. API açarları frontend-ə verilmir."""
    try:
        payload = _translation_request_data(request)
        text = str(payload.get('text') or payload.get('q') or '').strip()
        if not text:
            return JsonResponse({'error': 'Mətn daxil edilməyib.'}, status=400)
        results = translate_batch(
            [text],
            source=str(payload.get('from') or 'en'),
            target=str(payload.get('to') or 'az'),
            user=request.user,
        )
        item = results[0]
        if not item.get('translated_text'):
            return JsonResponse(
                {'error': item.get('error') or 'Tərcümə alınmadı.'},
                status=502,
            )
        return JsonResponse({
            'translated_text': item['translated_text'],
            'provider': item.get('provider', ''),
            'cached': bool(item.get('cached')),
        })
    except TranslationError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except Exception:
        return JsonResponse({'error': 'Tərcümə zamanı gözlənilməz xəta baş verdi.'}, status=500)


@login_required
@require_POST
def translate_batch_view(request):
    """Bir neçə kart terminini tək sorğuda tərcümə edir."""
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
        if not isinstance(payload, dict):
            raise TranslationError('Sorğu formatı düzgün deyil.')
        texts = payload.get('texts') or []
        if not isinstance(texts, list):
            raise TranslationError('Mətn siyahısı düzgün deyil.')
        results = translate_batch(
            texts,
            source=str(payload.get('from') or 'en'),
            target=str(payload.get('to') or 'az'),
            user=request.user,
        )
        return JsonResponse({'translations': results, 'count': len(results)})
    except TranslationError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'Sorğu formatı düzgün deyil.'}, status=400)
    except Exception:
        return JsonResponse({'error': 'Tərcümə zamanı gözlənilməz xəta baş verdi.'}, status=500)


@login_required
def home(request):
    """Ana səhifə - istifadəçinin bütün dəstləri, teq və axtarış filtri"""
    folder_form = FolderForm()
    if request.method == 'POST':
        folder_form = FolderForm(request.POST)
        if folder_form.is_valid():
            folder = folder_form.save(commit=False)
            folder.user = request.user
            folder.save()
            return redirect('folder_detail', folder_id=folder.id)
    selected_tag = request.GET.get('tag', '').strip().lstrip('#').lower()
    search_query = request.GET.get('q', '').strip()

    user_sets = Set.objects.filter(user=request.user).annotate(card_count=Count('cards', distinct=True)).prefetch_related('tags')

    if selected_tag:
        user_sets = user_sets.filter(tags__name__iexact=selected_tag)

    if search_query:
        user_sets = user_sets.filter(
            Q(title__icontains=search_query) |
            Q(description__icontains=search_query) |
            Q(tags__name__icontains=search_query)
        )

    user_sets = user_sets.distinct().order_by('-created_at')
    all_tags = Tag.objects.filter(sets__user=request.user).distinct()
    page_obj = Paginator(user_sets, 12).get_page(request.GET.get('page'))

    profile = _profile(request.user)
    daily = _today_stats(request.user, profile)
    progress_qs = CardProgress.objects.filter(user=request.user)
    total_cards = Card.objects.filter(set__user=request.user).count()
    mastery_total = progress_qs.aggregate(total=Sum('mastery'))['total'] or 0

    return render(request, 'core/home.html', {
        'sets': page_obj,
        'page_obj': page_obj,
        'form': folder_form,
        'all_tags': all_tags,
        'selected_tag': selected_tag,
        'search_query': search_query,
        'daily': daily,
        'total_cards': total_cards,
        'avg_mastery': round(mastery_total / total_cards) if total_cards else 0,
        'studied_cards': progress_qs.filter(attempts__gt=0).count(),
    })

@login_required
def create_set(request):
    """Yeni kart dəsti və kartlar yaratmaq"""
    folder = None
    folder_id = request.GET.get('folder') or request.POST.get('folder')
    if folder_id:
        folder_pk = _positive_int(folder_id)
        if folder_pk:
            folder = Folder.objects.filter(id=folder_pk, user=request.user).first()

    if request.method == 'POST':
        form = SetForm(request.POST, user=request.user)
        formset = CardFormSet(request.POST, request.FILES)
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                set_obj = form.save()
                formset.instance = set_obj
                formset.save()
                if folder:
                    _folder_add_set(folder, set_obj)
            if folder:
                return redirect('folder_detail', folder_id=folder.id)
            return redirect('study', set_id=set_obj.id)
    else:
        form = SetForm(initial={'language': _profile(request.user).language})
        formset = CardFormSet()

    return render(request, 'core/set_form.html', {
        'form': form,
        'formset': formset,
        'folder': folder,
        'title': 'Yeni dəst yarat' + (f' — {folder.title}' if folder else '')
    })


@login_required
def edit_set(request, set_id):
    """Mövcud kart dəstini və kartları redaktə etmək"""
    set_obj = _get_owned_set(request, set_id)

    if request.method == 'POST':
        form = SetForm(request.POST, instance=set_obj)
        formset = CardFormSet(request.POST, request.FILES, instance=set_obj)
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                form.save()
                formset.save()
                set_tags = list(set_obj.tags.all())
                if set_tags:
                    for folder in set_obj.folders.all():
                        folder.tags.add(*set_tags)
            return redirect('study', set_id=set_obj.id)
    else:
        form = SetForm(instance=set_obj)
        formset = CardFormSet(instance=set_obj)

    return render(request, 'core/set_form.html', {
        'form': form,
        'formset': formset,
        'set': set_obj,
        'title': f'Redaktə et: {set_obj.title}'
    })


@login_required
@require_POST
def quick_edit_card(request, set_id, card_id):
    """Flashcard ekranından kartı səhifəni yeniləmədən redaktə etmək."""
    card = get_object_or_404(
        Card, id=card_id, set_id=set_id, set__user=request.user
    )
    form = CardForm(request.POST, request.FILES, instance=card)
    if not form.is_valid():
        errors = {
            field: [item['message'] for item in items]
            for field, items in form.errors.get_json_data().items()
        }
        return JsonResponse({'ok': False, 'errors': errors}, status=400)

    card = form.save()
    progress = CardProgress.objects.filter(user=request.user, card=card).first()
    return JsonResponse({'ok': True, 'card': _card_payload(card, progress)})


@login_required
def delete_set(request, set_id):
    """Kart dəstini silmək"""
    set_obj = _get_owned_set(request, set_id)
    if request.method == 'POST':
        set_obj.delete()
        return redirect('home')
    return render(request, 'core/set_confirm_delete.html', {'set': set_obj})

@login_required
@require_POST
def duplicate_set(request, set_id):
    """Kart dəstinin tam kopyasını (dublikatını) çıxarmaq"""
    original_set = _get_owned_set(request, set_id)
    suffix = ' (Kopya)'
    title = original_set.title
    if len(title) + len(suffix) > 200:
        title = title[:200 - len(suffix)].rstrip()

    with transaction.atomic():
        new_set = Set.objects.create(
            user=request.user,
            title=f"{title}{suffix}",
            description=original_set.description,
            language=original_set.language,
        )
        new_set.tags.set(original_set.tags.all())

        for c in original_set.cards.order_by('position', 'id'):
            Card.objects.create(
                set=new_set,
                term=c.term,
                definition=c.definition,
                accepted_answers=c.accepted_answers,
                custom_options=list(c.custom_options or []),
                is_starred=c.is_starred,
                position=c.position,
                image=c.image,
                image_side=c.image_side,
            )

    return redirect('edit_set', set_id=new_set.id)

@login_required
def manage_set_folders(request, set_id):
    """Dəstin hansı qovluqlarda olmasını idarə etmək"""
    set_obj = _get_owned_set(request, set_id)
    user_folders = Folder.objects.filter(user=request.user).annotate(set_count=Count('sets'))
    
    if request.method == 'POST':
        selected_folder_ids = request.POST.getlist('folder_ids')
        with transaction.atomic():
            for folder in user_folders:
                if str(folder.id) in selected_folder_ids:
                    _folder_add_set(folder, set_obj)
                else:
                    _folder_remove_set(folder, set_obj)
        
        next_url = request.POST.get('next') or ''
        if not next_url or not url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            next_url = reverse('study', args=[set_obj.id])
        return redirect(next_url)

    set_folder_ids = set_obj.folders.values_list('id', flat=True)

    return render(request, 'core/manage_set_folders.html', {
        'set': set_obj,
        'user_folders': user_folders,
        'set_folder_ids': set_folder_ids,
        'next_url': request.META.get('HTTP_REFERER', '')
    })


# --- QOVLUQ (FOLDER) VIEWS ---

def _folder_order_ids(folder):
    """Qovluqdakı modulların yadda saxlanmış sırasını qaytarır."""
    return [
        int(value) for value in (folder.set_order or [])
        if str(value).isdigit()
    ]


def _folder_add_set(folder, set_obj):
    """Modulu qovluğa əlavə edir və sıranın sonuna yazır."""
    folder.sets.add(set_obj)
    order = _folder_order_ids(folder)
    if set_obj.id not in order:
        order.append(set_obj.id)
        folder.set_order = order
        folder.save(update_fields=['set_order'])
    set_tags = list(set_obj.tags.all())
    if set_tags:
        folder.tags.add(*set_tags)


def _folder_remove_set(folder, set_obj):
    """Modulu qovluqdan çıxarır və sıradan silir."""
    folder.sets.remove(set_obj)
    order = [set_id for set_id in _folder_order_ids(folder) if set_id != set_obj.id]
    folder.set_order = order
    folder.save(update_fields=['set_order'])


def _ordered_folder_sets(folder, tag=None):
    """Qovluqdakı modulları istifadəçinin sürüşdürdüyü sıra ilə qaytarır."""
    sets_qs = folder.sets.all()
    if tag is not None:
        sets_qs = sets_qs.filter(tags=tag)
    sets = list(sets_qs.prefetch_related('tags', 'cards'))
    by_id = {set_obj.id: set_obj for set_obj in sets}
    ordered = []
    seen = set()
    for set_id in _folder_order_ids(folder):
        set_obj = by_id.get(set_id)
        if set_obj is not None and set_id not in seen:
            ordered.append(set_obj)
            seen.add(set_id)
    for set_obj in sorted(
        (item for item in sets if item.id not in seen),
        key=lambda item: (item.created_at, item.id),
    ):
        ordered.append(set_obj)
    return ordered


def _folder_scope(request, folder):
    """Folder study üçün aktiv teq, modullar və bütün kartları hazırlayır."""
    tag = None
    tag_param = (request.GET.get('tag') or '').strip()
    if tag_param.isdigit():
        tag = folder.tags.filter(id=tag_param).first()

    sets = _ordered_folder_sets(folder, tag)
    cards = []
    for set_obj in sets:
        cards.extend(set_obj.cards.all())

    title = folder.title
    if tag:
        title = f'{title} · #{tag.name}'
    return tag, sets, cards, title


def _folder_scope_url(name, folder, tag=None, **params):
    query = {key: value for key, value in params.items() if value not in (None, '')}
    if tag:
        query['tag'] = tag.id
    url = reverse(name, args=[folder.id])
    if query:
        url = f"{url}?{urlencode(query)}"
    return url


@login_required
def folder_list(request):
    """Qovluqların siyahısı və yeni qovluq yaratmaq"""
    folders = Folder.objects.filter(user=request.user).annotate(set_count=Count('sets')).order_by('-created_at')
    
    if request.method == 'POST':
        form = FolderForm(request.POST)
        if form.is_valid():
            folder = form.save(commit=False)
            folder.user = request.user
            folder.save()
            return redirect('folder_detail', folder_id=folder.id)
    else:
        form = FolderForm()

    return render(request, 'core/folder_list.html', {
        'folders': folders,
        'form': form
    })

@login_required
def folder_detail(request, folder_id):
    """Qovluğun daxilinə baxmaq, dəst əlavə etmək/çıxarmaq"""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    
    if request.method == 'POST':
        add_set_id = request.POST.get('add_set_id')
        remove_set_id = request.POST.get('remove_set_id')
        
        if add_set_id:
            add_pk = _positive_int(add_set_id)
            if add_pk:
                set_to_add = get_object_or_404(Set, id=add_pk, user=request.user)
                _folder_add_set(folder, set_to_add)
        elif remove_set_id:
            remove_pk = _positive_int(remove_set_id)
            if remove_pk:
                set_to_remove = get_object_or_404(Set, id=remove_pk, user=request.user)
                _folder_remove_set(folder, set_to_remove)
            
        return redirect('folder_detail', folder_id=folder.id)

    # Mövcud dəstlərin teqlərini qovluğun teq kolleksiyasına daxil et.
    folder_tags = list(folder.tags.order_by('name'))
    linked_tag_ids = {
        tag_id for tag_id in folder.sets.values_list('tags__id', flat=True) if tag_id
    }
    missing_tag_ids = linked_tag_ids - {tag.id for tag in folder_tags}
    if missing_tag_ids:
        folder.tags.add(*missing_tag_ids)
        folder_tags = list(folder.tags.order_by('name'))

    active_tag = None
    tag_param = (request.GET.get('tag') or '').strip()
    if tag_param.isdigit():
        active_tag = folder.tags.filter(id=tag_param).first()

    query = (request.GET.get('q') or '').strip()
    sort = (request.GET.get('sort') or 'custom').strip()

    folder_sets_qs = folder.sets.annotate(card_count=Count('cards', distinct=True))
    if active_tag:
        folder_sets_qs = folder_sets_qs.filter(tags=active_tag)
    if query:
        folder_sets_qs = folder_sets_qs.filter(
            Q(title__icontains=query) | Q(description__icontains=query)
        )

    sort_map = {
        'title_asc': ('title', 'id'),
        'title_desc': ('-title', '-id'),
        'newest': ('-created_at', '-id'),
        'oldest': ('created_at', 'id'),
        'cards_desc': ('-card_count', 'title'),
        'cards_asc': ('card_count', 'title'),
    }
    if sort == 'custom' or sort not in sort_map:
        sort = 'custom'
        by_id = {set_obj.id: set_obj for set_obj in folder_sets_qs.prefetch_related('tags')}
        folder_sets = []
        for set_id in _folder_order_ids(folder):
            set_obj = by_id.pop(set_id, None)
            if set_obj is not None:
                folder_sets.append(set_obj)
        folder_sets.extend(sorted(
            by_id.values(), key=lambda item: (item.created_at, item.id)
        ))
    else:
        folder_sets = list(
            folder_sets_qs.order_by(*sort_map[sort]).prefetch_related('tags')
        )

    available_sets = Set.objects.filter(user=request.user).exclude(
        id__in=folder.sets.values_list('id', flat=True)
    ).annotate(card_count=Count('cards', distinct=True))
    scope_set_count = (
        folder.sets.filter(tags=active_tag).count()
        if active_tag else folder.sets.count()
    )

    return render(request, 'core/folder_detail.html', {
        'folder': folder,
        'folder_sets': folder_sets,
        'all_folder_sets': _ordered_folder_sets(folder),
        'available_sets': available_sets,
        'folder_tags': folder_tags,
        'active_tag': active_tag,
        'query': query,
        'sort': sort,
        'custom_order_active': sort == 'custom',
        'total_set_count': folder.sets.count(),
        'scope_set_count': scope_set_count,
    })

@login_required
@require_POST
def create_folder_tag(request, folder_id):
    """Qovluqda yeni teq yarat və istəyə bağlı dəstlərə təyin et."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    tag = Tag.find_or_create(request.POST.get('name'))
    if tag:
        folder.tags.add(tag)
        for set_obj in folder.sets.filter(id__in=request.POST.getlist('set_ids')):
            set_obj.tags.add(tag)
        return redirect(f"{reverse('folder_detail', args=[folder.id])}?tag={tag.id}")
    return redirect('folder_detail', folder_id=folder.id)


@login_required
@require_POST
def rename_folder_tag(request, folder_id, tag_id):
    """Qovluqdakı teqi adlandır; eyni ad varsa teqləri birləşdir."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    tag = get_object_or_404(Tag, id=tag_id, folders=folder)

    name = ' '.join((request.POST.get('name') or '').strip().lstrip('#').split())[:50]
    if name and name != tag.name:
        with transaction.atomic():
            target = Tag.objects.filter(name__iexact=name).exclude(id=tag.id).first()
            if target is None:
                target = Tag.objects.create(name=name)
            folder.tags.add(target)
            for set_obj in Set.objects.filter(user=request.user, tags=tag):
                set_obj.tags.add(target)
                set_obj.tags.remove(tag)
            folder.tags.remove(tag)
            if not tag.folders.exists() and not tag.sets.exists():
                tag.delete()

    return redirect('folder_detail', folder_id=folder.id)


@login_required
@require_POST
def delete_folder_tag(request, folder_id, tag_id):
    """Teqi qovluqdan və qovluqdakı dəstlərdən çıxar; dəstlər silinmir."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    tag = get_object_or_404(Tag, id=tag_id, folders=folder)

    for set_obj in folder.sets.filter(tags=tag):
        set_obj.tags.remove(tag)
    folder.tags.remove(tag)
    if not tag.folders.exists() and not tag.sets.exists():
        tag.delete()

    return redirect('folder_detail', folder_id=folder.id)


@login_required
@require_POST
def update_set_tags(request, folder_id, set_id):
    """Dəstin qovluq daxilindəki teqlərini seçilmiş siyahı ilə əvəz et."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    set_obj = get_object_or_404(Set, id=set_id, user=request.user, folders=folder)
    selected_ids = [int(value) for value in request.POST.getlist('tag_ids') if value.isdigit()]

    with transaction.atomic():
        set_tags = list(set_obj.tags.all())
        if set_tags:
            folder.tags.add(*set_tags)
        set_obj.tags.remove(*folder.tags.exclude(id__in=selected_ids))
        set_obj.tags.add(*folder.tags.filter(id__in=selected_ids))

    return redirect('folder_detail', folder_id=folder.id)


@login_required
@require_POST
def remove_set_tag(request, folder_id, set_id, tag_id):
    """Bir teqi dəstdən çıxar (teq və dəst qalır)."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    set_obj = get_object_or_404(Set, id=set_id, user=request.user, folders=folder)
    tag = get_object_or_404(Tag, id=tag_id, folders=folder)
    set_obj.tags.remove(tag)
    return redirect('folder_detail', folder_id=folder.id)


@login_required
@require_POST
def reorder_folder_sets(request, folder_id):
    """Qovluqdakı modulların sırasını yadda saxlayır (drag & drop)."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    try:
        payload = json.loads(request.body or '{}')
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'Yanlış məlumat'}, status=400)
    if not isinstance(payload, dict) or not isinstance(payload.get('order', []), list):
        return JsonResponse({'ok': False, 'error': 'Yanlış məlumat'}, status=400)

    valid_ids = list(folder.sets.values_list('id', flat=True))
    order = []
    for value in payload.get('order', []):
        try:
            set_id = int(value)
        except (TypeError, ValueError):
            continue
        if set_id in valid_ids and set_id not in order:
            order.append(set_id)
    for set_id in _folder_order_ids(folder):
        if set_id in valid_ids and set_id not in order:
            order.append(set_id)
    for set_id in valid_ids:
        if set_id not in order:
            order.append(set_id)

    folder.set_order = order
    folder.save(update_fields=['set_order'])
    return JsonResponse({'ok': True, 'order': order})


def _folder_mode_urls(folder, tag):
    return {
        'study_url': _folder_scope_url('folder_study', folder, tag),
        'test_url': _folder_scope_url('folder_test_setup', folder, tag),
        'match_url': _folder_scope_url('folder_match', folder, tag),
        'written_url': _folder_scope_url('folder_written', folder, tag),
        'back_url': _folder_scope_url('folder_detail', folder, tag),
        'back_label': 'Qovluğa qayıt',
        'edit_url': reverse('folder_detail', args=[folder.id]),
    }


@login_required
def folder_study(request, folder_id):
    """Qovluqdakı bütün modulları vahid flashcard sessiyasında öyrənmək."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    tag, sets, cards, scope_title = _folder_scope(request, folder)

    progress_map = {
        progress.card_id: progress
        for progress in CardProgress.objects.filter(user=request.user, card__in=cards)
    }
    cards_data = [
        _card_payload(card, progress_map.get(card.id)) for card in cards
    ]

    profile = _profile(request.user)
    daily = _today_stats(request.user, profile)
    avg_mastery = round(
        sum(item['mastery'] for item in cards_data) / len(cards_data)
    ) if cards_data else 0
    scope_key = f'folder:{folder.id}' + (f':tag:{tag.id}' if tag else '')
    position = StudyPosition.objects.filter(
        user=request.user, scope_key=scope_key
    ).first()
    resume_card_id = (
        position.card_id
        if position and any(card.id == position.card_id for card in cards)
        else None
    )

    context = {
        'folder': folder,
        'scope_tag': tag,
        'scope_title': scope_title,
        'set': sets[0] if sets else None,
        'cards': cards,
        'cards_json': _json_for_script(cards_data),
        'starred_count': sum(1 for card in cards if card.is_starred),
        'daily': daily,
        'avg_mastery': avg_mastery,
        'tts_lang': _tts_lang(sets[0] if sets else None, profile),
        'study_scope': scope_key,
        'resume_card_id': resume_card_id,
    }
    context.update(_folder_mode_urls(folder, tag))
    return render(request, 'core/study.html', context)


@login_required
def folder_test_setup(request, folder_id):
    """Qovluq üzrə test ayarları."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    tag, sets, cards, scope_title = _folder_scope(request, folder)

    card_count = len(cards)
    starred_count = sum(1 for card in cards if card.is_starred)

    order = request.GET.get('order', 'random')
    if order not in ('sequential', 'random'):
        order = 'random'

    mode = request.GET.get('mode', 'mc')
    if mode not in ('mc', 'written', 'tf', 'mixed'):
        mode = 'mc'

    direction = request.GET.get('direction', 'term_to_def')
    if direction not in ('term_to_def', 'def_to_term'):
        direction = 'term_to_def'

    starred_only = _is_starred_only(request)
    scope_count = starred_count if starred_only else card_count

    ranges_raw = (request.GET.get('ranges') or '').strip()
    if starred_only and scope_count == 0:
        selected_indices, range_error = [], 'no_starred'
    else:
        selected_indices, range_error = _parse_question_ranges(ranges_raw, scope_count)

    if range_error:
        range_message = _range_error_message(range_error, scope_count)
        selected_count = 0
    else:
        range_message = (
            _range_error_message(request.GET.get('error', ''), scope_count)
            if request.GET.get('error') else ''
        )
        selected_count = len(selected_indices)

    progress_qs = CardProgress.objects.filter(user=request.user, card__in=cards)
    context = {
        'folder': folder,
        'scope_tag': tag,
        'scope_title': scope_title,
        'set': sets[0] if sets else None,
        'card_count': card_count,
        'starred_count': starred_count,
        'scope_count': scope_count,
        'starred_only': starred_only,
        'order': order,
        'mode': mode,
        'direction': direction,
        'ranges': ranges_raw,
        'selected_count': selected_count,
        'range_error': range_message,
        'avg_mastery': round(progress_qs.aggregate(avg=Avg('mastery'))['avg'] or 0),
        'quiz_url': reverse('folder_quiz', args=[folder.id]),
        'written_url': reverse('folder_written', args=[folder.id]),
    }
    context.update(_folder_mode_urls(folder, tag))
    return render(request, 'core/test_setup.html', context)


@login_required
def folder_quiz(request, folder_id):
    """Qovluqdakı bütün modullar üzrə test rejimi."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    tag, sets, all_cards, scope_title = _folder_scope(request, folder)

    order = request.GET.get('order', 'random')
    if order not in ('sequential', 'random'):
        order = 'random'

    mode = request.GET.get('mode', 'mc')
    if mode not in ('mc', 'tf', 'mixed', 'written'):
        mode = 'mc'
    if mode == 'written':
        params = {
            'order': order,
            'ranges': (request.GET.get('ranges') or '').strip(),
            'direction': request.GET.get('direction', 'term_to_def'),
            'starred': '1' if _is_starred_only(request) else '',
        }
        if tag:
            params['tag'] = tag.id
        return redirect('{}?{}'.format(
            reverse('folder_written', args=[folder.id]),
            urlencode({key: value for key, value in params.items() if value}),
        ))

    direction = request.GET.get('direction', 'term_to_def')
    if direction not in ('term_to_def', 'def_to_term'):
        direction = 'term_to_def'

    starred_only = _is_starred_only(request)
    ranges_raw = (request.GET.get('ranges') or '').strip()
    cards, range_error = _select_cards(
        None, order, ranges_raw, starred_only, base_cards=all_cards
    )
    if range_error:
        params = {
            'ranges': ranges_raw,
            'order': order,
            'mode': mode,
            'direction': direction,
            'error': range_error,
        }
        if starred_only:
            params['starred'] = '1'
        if tag:
            params['tag'] = tag.id
        return redirect('{}?{}'.format(
            reverse('folder_test_setup', args=[folder.id]), urlencode(params)
        ))

    questions = _build_questions(cards, mode, direction, request.user)
    setup_query = urlencode({
        key: value for key, value in (
            ('order', order), ('ranges', ranges_raw), ('mode', mode),
            ('direction', direction), ('starred', '1' if starred_only else ''),
            ('tag', tag.id if tag else ''),
        ) if value
    })
    return render(request, 'core/quiz.html', {
        'folder': folder,
        'scope_tag': tag,
        'scope_title': scope_title,
        'set': sets[0] if sets else None,
        'questions_json': _json_for_script(questions),
        'total_questions': len(questions),
        'order': order,
        'mode': mode,
        'direction': direction,
        'ranges': ranges_raw,
        'starred_only': starred_only,
        'selected_count': len(cards),
        'setup_url': reverse('folder_test_setup', args=[folder.id]),
        'setup_query': setup_query,
    })


@login_required
def folder_written(request, folder_id):
    """Qovluqdakı bütün modullar üzrə yazılı test rejimi."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    tag, sets, all_cards, scope_title = _folder_scope(request, folder)

    order = request.GET.get('order', 'random')
    if order not in ('sequential', 'random'):
        order = 'random'

    direction = request.GET.get('direction', 'term_to_def')
    if direction not in ('term_to_def', 'def_to_term'):
        direction = 'term_to_def'

    starred_only = _is_starred_only(request)
    ranges_raw = (request.GET.get('ranges') or '').strip()
    cards, range_error = _select_cards(
        None, order, ranges_raw, starred_only, base_cards=all_cards
    )
    if range_error:
        params = {
            'ranges': ranges_raw,
            'order': order,
            'mode': 'written',
            'direction': direction,
            'error': range_error,
        }
        if starred_only:
            params['starred'] = '1'
        if tag:
            params['tag'] = tag.id
        return redirect('{}?{}'.format(
            reverse('folder_test_setup', args=[folder.id]), urlencode(params)
        ))

    questions = []
    for card in cards:
        prompt, _answer = _question_side(card, direction)
        questions.append({
            'card_id': card.id,
            'term': card.term if direction == 'term_to_def' else '',
            'prompt': prompt,
            'prompt_html': _plain_html(prompt),
            'image_url': card.image.url if card.image else '',
            'direction': direction,
            'prompt_label': 'Termin' if direction == 'term_to_def' else 'Tərif',
        })

    setup_query = urlencode({
        key: value for key, value in (
            ('order', order), ('ranges', ranges_raw), ('mode', 'written'),
            ('direction', direction), ('starred', '1' if starred_only else ''),
            ('tag', tag.id if tag else ''),
        ) if value
    })
    return render(request, 'core/written.html', {
        'folder': folder,
        'scope_tag': tag,
        'scope_title': scope_title,
        'set': sets[0] if sets else None,
        'questions_json': _json_for_script(questions),
        'total_questions': len(questions),
        'order': order,
        'direction': direction,
        'ranges': ranges_raw,
        'starred_only': starred_only,
        'selected_count': len(cards),
        'setup_url': reverse('folder_test_setup', args=[folder.id]),
        'setup_query': setup_query,
    })


@login_required
def folder_match(request, folder_id):
    """Qovluqdakı bütün modullardan uyğunlaşdırma oyunu."""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    tag, sets, cards, scope_title = _folder_scope(request, folder)

    selected_cards = random.sample(cards, min(len(cards), 6))
    tiles = []
    for card in selected_cards:
        tiles.append({
            'id': f"term_{card.id}", 'match_id': card.id,
            'text': strip_rich_markup(card.term), 'type': 'term',
        })
        tiles.append({
            'id': f"def_{card.id}", 'match_id': card.id,
            'text': strip_rich_markup(card.definition), 'type': 'definition',
        })
    random.shuffle(tiles)

    context = {
        'folder': folder,
        'scope_tag': tag,
        'scope_title': scope_title,
        'set': sets[0] if sets else None,
        'tiles_json': _json_for_script(tiles),
        'pair_count': len(selected_cards),
        'card_count': len(selected_cards),
        'study_url': _folder_scope_url('folder_study', folder, tag),
    }
    return render(request, 'core/match.html', context)


@login_required
def edit_folder(request, folder_id):
    """Qovluğun adını və təsvirini redaktə etmək"""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    
    if request.method == 'POST':
        form = FolderForm(request.POST, instance=folder)
        if form.is_valid():
            form.save()
            return redirect('folder_detail', folder_id=folder.id)
    else:
        form = FolderForm(instance=folder)

    return render(request, 'core/edit_folder.html', {
        'folder': folder,
        'form': form
    })

@login_required
def delete_folder(request, folder_id):
    """Qovluq silmək (daxilindəki dəstlər silinmir)"""
    folder = get_object_or_404(Folder, id=folder_id, user=request.user)
    if request.method == 'POST':
        folder.delete()
        return redirect('folder_list')
    return render(request, 'core/folder_confirm_delete.html', {'folder': folder})


# --- STUDY MODES ---

@login_required
def study(request, set_id):
    """Öyrənmə səhifəsi - 3D Flashcard rejimi"""
    set_obj = _get_owned_set(request, set_id)
    cards = list(set_obj.cards.order_by('position', 'id'))
    progress_map = {
        p.card_id: p for p in CardProgress.objects.filter(user=request.user, card__in=cards)
    }
    cards_data = [
        _card_payload(c, progress_map.get(c.id)) for c in cards
    ]

    profile = _profile(request.user)
    daily = _today_stats(request.user, profile)
    avg_mastery = round(sum(item['mastery'] for item in cards_data) / len(cards_data)) if cards_data else 0
    position = StudyPosition.objects.filter(
        user=request.user, scope_key=f'set:{set_obj.id}'
    ).first()
    resume_card_id = (
        position.card_id
        if position and any(card.id == position.card_id for card in cards)
        else None
    )

    return render(request, 'core/study.html', {
        'set': set_obj,
        'scope_title': set_obj.title,
        'cards': cards,
        'cards_json': _json_for_script(cards_data),
        'starred_count': sum(1 for c in cards if c.is_starred),
        'daily': daily,
        'avg_mastery': avg_mastery,
        'tts_lang': _tts_lang(set_obj, profile),
        'study_scope': f'set:{set_obj.id}',
        'resume_card_id': resume_card_id,
        'study_url': reverse('study', args=[set_obj.id]),
        'test_url': reverse('test_setup', args=[set_obj.id]),
        'match_url': reverse('match_mode', args=[set_obj.id]),
        'edit_url': reverse('edit_set', args=[set_obj.id]),
        'back_url': reverse('home'),
        'back_label': 'Bütün dəstlər',
    })


@login_required
@require_POST
def save_study_position(request):
    """İstifadəçinin kartda qaldığı yeri yadda saxlayır və ya təmizləyir."""
    scope_key = (request.POST.get('scope') or '').strip()[:120]
    if not scope_key.startswith(('set:', 'folder:')):
        return JsonResponse({'ok': False, 'error': 'Yanlış scope'}, status=400)

    card_id_raw = (request.POST.get('card_id') or '').strip()
    if not card_id_raw:
        StudyPosition.objects.filter(user=request.user, scope_key=scope_key).delete()
        return JsonResponse({'ok': True})

    card_id = _positive_int(card_id_raw)
    if not card_id:
        return JsonResponse({'ok': False, 'error': 'Yanlış kart ID-si'}, status=400)

    card = Card.objects.filter(id=card_id, set__user=request.user).first()
    if card is None:
        return JsonResponse({'ok': False, 'error': 'Kart tapılmadı'}, status=404)

    StudyPosition.objects.update_or_create(
        user=request.user,
        scope_key=scope_key,
        defaults={'card': card},
    )
    return JsonResponse({'ok': True})


@login_required
def toggle_star(request):
    """Kartın ulduz (favori) vəziyyətini dəyişir — AJAX endpoint.

    Ulduz statusu verilənlər bazasında (Card.is_starred) saxlanılır, yəni
    səhifə yenilənsə və ya tətbiq yenidən açılsa da qalır.
    Yalnız istifadəçinin öz dəstinə aid kartlara icazə verilir.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Yalnız POST icazəlidir'}, status=405)

    try:
        card_id = int(request.POST.get('card_id', ''))
    except (TypeError, ValueError):
        return JsonResponse({'error': 'Yanlış kart ID-si'}, status=400)

    card = Card.objects.filter(id=card_id, set__user=request.user).first()
    if not card:
        return JsonResponse({'error': 'Kart tapılmadı'}, status=404)

    card.is_starred = not card.is_starred
    card.save(update_fields=['is_starred'])

    starred_count = Card.objects.filter(set=card.set, is_starred=True).count()

    return JsonResponse({
        'card_id': card.id,
        'is_starred': card.is_starred,
        'starred_count': starred_count,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Written Mode üçün ağıllı cavab yoxlama köməkçiləri
# ─────────────────────────────────────────────────────────────────────────────

# Tərifdəki alternativ cavabları ayıran separatorlar:
#   "big / large", "salam; hello", "cat | pishik"
# Qeyd: tək "/" (məs: km/h) ayrılmır, yalnız boşluqlu " / " ayrılır.
_ANSWER_SEPARATORS = re.compile(r'\s*\|\s*|\s*;\s*|\s+/\s+')


def _parse_bool_value(value, default=True):
    """Form/JSON boolean dəyərini ciddi şəkildə bool-a çevirir."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in (0, 1):
            return bool(value)
        raise ValueError('invalid boolean')
    if isinstance(value, float):
        if value in (0.0, 1.0):
            return bool(value)
        raise ValueError('invalid boolean')
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ('1', 'true', 'yes', 'on'):
            return True
        if normalized in ('0', 'false', 'no', 'off'):
            return False
    raise ValueError('invalid boolean')


@login_required
@require_POST
def record_progress(request):
    """Flashcard/test cavabını qeyd edir, mastery və streak-i yeniləyir."""
    if request.content_type and 'application/json' in request.content_type.lower():
        try:
            payload = json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({'error': 'Yanlış JSON'}, status=400)
        if not isinstance(payload, dict):
            return JsonResponse({'error': 'Yanlış JSON'}, status=400)
    else:
        payload = request.POST

    card_id_raw = payload.get('card_id', '')
    if isinstance(card_id_raw, bool):
        return JsonResponse({'error': 'Yanlış kart ID-si'}, status=400)
    try:
        card_id = int(card_id_raw)
    except (TypeError, ValueError):
        return JsonResponse({'error': 'Yanlış kart ID-si'}, status=400)
    if card_id <= 0:
        return JsonResponse({'error': 'Yanlış kart ID-si'}, status=400)

    card = Card.objects.filter(id=card_id, set__user=request.user).select_related('set').first()
    if not card:
        return JsonResponse({'error': 'Kart tapılmadı'}, status=404)

    correct_raw = payload.get('correct', payload.get('is_correct', '1'))
    try:
        correct = _parse_bool_value(correct_raw)
    except ValueError:
        return JsonResponse({'error': 'Yanlış correct dəyəri'}, status=400)

    mode = payload.get('mode', 'study')
    if not isinstance(mode, str) or mode not in dict(StudyEvent.MODE_CHOICES):
        mode = 'study'
    try:
        response_ms = int(payload.get('response_ms', 0) or 0)
    except (TypeError, ValueError):
        response_ms = 0
    response_ms = max(0, response_ms)

    progress = register_study_event(
        request.user, card, mode=mode, is_correct=correct, response_ms=response_ms
    )
    daily = _today_stats(request.user)
    return JsonResponse({
        'ok': True,
        'card_id': card.id,
        'mastery': progress.mastery,
        'level': progress.level,
        'level_label': progress.level_label,
        'accuracy': progress.accuracy,
        'attempts': progress.attempts,
        'streak': daily['streak'],
        'today_cards': daily['today_cards'],
        'daily_goal': daily['daily_goal'],
        'daily_pct': daily['daily_pct'],
    })


@login_required
def statistics(request):
    """İstifadəçinin öyrənmə statistikası və mastery paneli."""
    stats = _user_stats(request.user)
    return render(request, 'core/statistics.html', {
        'stats': stats,
        'daily': stats['daily'],
    })


@login_required
@require_POST
def update_theme(request):
    """Naviqasiyadakı tema düyməsi üçün seçimi profilə də yazır."""
    theme = request.POST.get('theme', '')
    if theme not in dict(THEME_CHOICES):
        return JsonResponse({'error': 'Yanlış tema'}, status=400)
    profile = _profile(request.user)
    profile.theme = theme
    profile.save(update_fields=['theme', 'updated_at'])
    return JsonResponse({'ok': True, 'theme': theme})


@login_required
def profile_view(request):
    """Profil, avatar, gündəlik hədəf, tema və dil parametrləri."""
    profile = _profile(request.user)
    if request.method == 'POST':
        form = UserProfileForm(request.POST, request.FILES, instance=profile)
        if form.is_valid():
            form.save()
            return redirect(reverse('profile') + '?saved=1')
    else:
        form = UserProfileForm(instance=profile)

    stats = _user_stats(request.user)
    return render(request, 'core/profile.html', {
        'form': form,
        'profile': profile,
        'stats': stats,
        'daily': stats['daily'],
        'saved': request.GET.get('saved') == '1',
    })


def _normalize_answer(text):
    """Cavabı müqayisə üçün normallaşdırır.

    - Formatlama işarələrini (**qalın**, *kursiv* və s.) silir
    - Unicode NFKC (fərqli əlifba/simvol formalarını bərabərləşdirir)
    - Baş/son boşluqları silir, daxili çoxlu boşluqları tək boşluğa endirir
    - Registrdən asılı olmayan müqayisə (casefold)
    - Azərbaycan/Türk "İ", "I", "ı" fərqini aradan qaldırır
    """
    if text is None:
        return ''
    text = strip_rich_markup(str(text))
    text = unicodedata.normalize('NFKC', text)
    # Qırılmaz (non-breaking) və sıfır enli boşluqları təmizlə
    text = text.replace('\u00a0', ' ').replace('\u200b', '')
    # Bütün boşluq ardıcıllığını tək boşluğa endir və kənarları kəs
    text = re.sub(r'\s+', ' ', text).strip()
    # Registrdən asılı olmayan müqayisə
    text = text.casefold()
    # "İ".casefold() -> "i" + U+0307 (kombinəedici nöqtə); onu sil
    text = text.replace('\u0307', '')
    # Dotless "ı" hərfini "i" ilə bərabər say (fərqli əlifba dəstəyi)
    text = text.replace('ı', 'i')
    return text


def _split_accepted_answers(definition):
    """Tərifdən qəbul edilən cavab variantlarını çıxarır (orijinal cavab daxil)."""
    parts = _ANSWER_SEPARATORS.split(str(definition or ''))
    answers = [p.strip() for p in parts if p and p.strip()]
    if not answers:
        answers = [str(definition or '').strip()]
    return answers


def _accepted_answers(card, direction='term_to_def'):
    """Kart üçün qəbul edilən bütün cavablar (orijinal + alternativlər).

    direction='def_to_term' olduqda terminin alternativləri yoxlanılır.
    """
    primary = card.term if direction == 'def_to_term' else card.definition
    answers = _split_accepted_answers(strip_rich_markup(primary))

    if direction != 'def_to_term' and card.accepted_answers:
        for line in card.accepted_answers.splitlines():
            line = strip_rich_markup(line).strip()
            if not line:
                continue
            answers.extend(_split_accepted_answers(line))

    seen = set()
    unique = []
    for answer in answers:
        key = _normalize_answer(answer)
        if key and key not in seen:
            seen.add(key)
            unique.append(answer)
    return unique


def _check_answer(card, user_answer, direction='term_to_def'):
    """İstifadəçinin cavabını kartın qəbul edilən cavabları ilə müqayisə edir."""
    normalized = _normalize_answer(user_answer)
    if not normalized:
        return False
    for accepted in _accepted_answers(card, direction):
        if _normalize_answer(accepted) == normalized:
            return True
    return False


# ----------------------------------------------------------------------------
# Sual aralığı (Custom Question Range)
#   "80-100"  |  "10-20, 90-100"  |  "5"  |  "1-3; 9"
# Nömrələmə dəstin ORİJİNAL sırası ilə 1-dən başlayır.
# ----------------------------------------------------------------------------

RANGE_MAX_SEGMENTS = 50          # bir dəfəyə daxil edilə bilən maksimum aralıq sayı
_RANGE_SPLIT_RE = re.compile(r'[,;\n]+')
_RANGE_SINGLE_RE = re.compile(r'^(\d+)$')
_RANGE_SPAN_RE = re.compile(r'^(\d+)\s*[-\u2013\u2014]\s*(\d+)$')

RANGE_ERROR_MESSAGES = {
    'format': 'Format yanlışdır. Nümunə: 10-20, 90-100',
    'bounds': 'Aralıq 1-{total} diapazonundan kənara çıxır.',
    'reversed': 'Başlanğıc rəqəm sondan böyük ola bilməz (məs: 20-10).',
    'empty': 'Heç bir sual seçilmədi. Aralığı yoxlayın.',
    'too_many': 'Çox sayda aralıq daxil edildi (maksimum {limit}).',
    'no_starred': 'Bu dəstdə ulduzlu söz yoxdur. Əvvəlcə Flashcard bölməsində '
                  'ən azı bir sözü ulduzlayın.',
}


def _parse_question_ranges(raw, total):
    """İstifadəçinin yazdığı aralıqları 1-əsaslı sual nömrələrinə çevirir.

    Qaytarır: (indices, error_code)
      indices    - artan sırada, təkrarsız 1-əsaslı nömrələr
      error_code - RANGE_ERROR_MESSAGES açarı və ya None

    Boş giriş → bütün suallar (1..total).
    Dəstəklənir: "80-100", "10-20, 90-100", "5", "1-3; 9", "1 - 3".
    Hər aralığın həm başlanğıcı, həm də sonu daxildir.
    """
    raw = (raw or '').strip()
    if total <= 0:
        return [], ('bounds' if raw else None)
    if not raw:
        return list(range(1, total + 1)), None

    tokens = [t.strip() for t in _RANGE_SPLIT_RE.split(raw) if t.strip()]
    if not tokens:
        return list(range(1, total + 1)), None
    if len(tokens) > RANGE_MAX_SEGMENTS:
        return [], 'too_many'

    selected = set()
    for token in tokens:
        single = _RANGE_SINGLE_RE.match(token)
        span = _RANGE_SPAN_RE.match(token)
        if single:
            start = end = int(single.group(1))
        elif span:
            start, end = int(span.group(1)), int(span.group(2))
            if start > end:
                return [], 'reversed'
        else:
            return [], 'format'
        if start < 1 or end > total:
            return [], 'bounds'
        selected.update(range(start, end + 1))

    if not selected:
        return [], 'empty'
    return sorted(selected), None


def _range_error_message(code, total):
    """Xəta kodunu istifadəçiyə göstəriləcək mətnə çevirir."""
    template = RANGE_ERROR_MESSAGES.get(code)
    if not template:
        return ''
    return template.format(total=total, limit=RANGE_MAX_SEGMENTS)


def _is_starred_only(request):
    """Sorğudan "yalnız ulduzlu sözlər" filtrimin aktiv olub-olmadığını oxuyur."""
    return str(request.GET.get('starred', '')).lower() in ('1', 'true', 'on', 'yes')


def _scope_cards(set_obj, starred_only=False):
    """Filtr tətbiq olunacaq kart bazasını orijinal dəst sırası ilə qaytarır.

    - starred_only=False → bütün kartlar
    - starred_only=True  → yalnız ulduzlanmış kartlar
    Orijinal dəst sırası (id) heç vaxt dəyişdirilmir — yalnız surət süzülür.
    """
    cards = set_obj.cards.order_by('position', 'id')
    if starred_only:
        cards = cards.filter(is_starred=True)
    return list(cards)


def _select_cards(set_obj, order, ranges_raw=None, starred_only=False, base_cards=None):
    """Əvvəl ulduz filtrini, SONRA sual aralığını, ən sonda sıranı tətbiq edir.

    - Nömrələmə filtr tətbiq olunmuş kart bazasının orijinal sırası ilə 1-dən başlayır.
    - Orijinal dəst sırası və kartlar dəyişdirilmir - yalnız surət süzülür.
    Qaytarır: (cards, error_code)
    """
    if base_cards is None:
        all_cards = _scope_cards(set_obj, starred_only)
    else:
        all_cards = [
            card for card in base_cards if not starred_only or card.is_starred
        ]
    if starred_only and not all_cards:
        return [], 'no_starred'

    indices, error = _parse_question_ranges(ranges_raw, len(all_cards))
    if error:
        return [], error

    cards = [all_cards[i - 1] for i in indices]
    if order == 'random':
        random.shuffle(cards)
    return cards, None


def _get_ordered_cards(set_obj, order):
    """Dəstin kartlarını seçilmiş sıra ilə qaytarır.

    - sequential: orijinal dəst sırası (kartların əlavə olunma ardıcıllığı = id)
    - random: hər kart bir dəfə olmaqla qarışdırılır
    Orijinal dəst sırası heç vaxt dəyişdirilmir (yalnız surət qarışdırılır).
    """
    cards = list(set_obj.cards.order_by('position', 'id'))
    if order == 'random':
        random.shuffle(cards)
    return cards


def _question_side(card, direction):
    """Sual və cavab tərəflərini istiqamətə görə qaytarır."""
    if direction == 'def_to_term':
        return card.definition, card.term
    return card.term, card.definition


def _distractor_pool(card, cards, direction, user, fallback_pool=None):
    """Yanlış variantlar: əvvəl istifadəçinin öz variantları, sonra real kartlar."""
    field = 'definition' if direction == 'term_to_def' else 'term'
    _, correct = _question_side(card, direction)
    used = {_normalize_answer(correct)}
    custom = []
    auto = []

    def add(value, bucket):
        value = str(value or '').strip()
        key = _normalize_answer(value)
        if not value or key in used:
            return
        used.add(key)
        bucket.append(value)

    if direction == 'term_to_def':
        for opt in (card.custom_options or []):
            add(opt, custom)

    for other in cards:
        if other.id == card.id:
            continue
        add(getattr(other, field), auto)

    if len(custom) + len(auto) < 3:
        # Dəstdə kifayət qədər kart yoxdursa, istifadəçinin digər dəstlərindən
        # real variantlar götürülür. Süni "Səhv Cavab A" yaradılmır.
        if fallback_pool is not None:
            extras = fallback_pool()
        else:
            extras = (Card.objects.filter(set__user=user)
                      .exclude(id=card.id).order_by('?')[:40])
        for other in extras:
            add(getattr(other, field), auto)
            if len(custom) + len(auto) >= 3:
                break

    return custom, auto


def _build_mc_question(card, cards, direction, user, fallback_pool=None):
    prompt, answer = _question_side(card, direction)
    custom, auto = _distractor_pool(card, cards, direction, user, fallback_pool)
    random.shuffle(custom)
    random.shuffle(auto)
    distractors = custom[:3]
    if len(distractors) < 3:
        distractors += auto[:3 - len(distractors)]
    options = distractors + [answer]

    seen = set()
    final = []
    for option in options:
        key = _normalize_answer(option)
        if key and key not in seen:
            seen.add(key)
            final.append(option)
    random.shuffle(final)

    return {
        'card_id': card.id,
        'type': 'mc',
        'direction': direction,
        'prompt_label': 'Termin' if direction == 'term_to_def' else 'Tərif',
        'prompt': prompt,
        'prompt_html': _plain_html(prompt),
        'image_url': card.image.url if card.image else '',
        'correct': answer,
        'correct_html': _plain_html(answer),
        'options': final,
        'option_html': [_plain_html(o) for o in final],
        'term': card.term,
        'has_custom': bool(card.custom_options),
    }


def _build_tf_question(card, cards, direction, user, fallback_pool=None):
    prompt, answer = _question_side(card, direction)
    candidates = []
    used = {_normalize_answer(answer)}
    for other in cards:
        if other.id == card.id:
            continue
        candidate = other.definition if direction == 'term_to_def' else other.term
        key = _normalize_answer(candidate)
        if key and key not in used:
            used.add(key)
            candidates.append(candidate)

    if not candidates:
        if fallback_pool is not None:
            extras = fallback_pool()
        else:
            extras = (Card.objects.filter(set__user=user)
                      .exclude(id=card.id).order_by('?')[:20])
        for other in extras:
            candidate = other.definition if direction == 'term_to_def' else other.term
            key = _normalize_answer(candidate)
            if key and key not in used:
                used.add(key)
                candidates.append(candidate)

    candidate = random.choice(candidates) if candidates and random.random() < 0.5 else answer
    is_true = _normalize_answer(candidate) == _normalize_answer(answer)

    left_html = _plain_html(prompt)
    right_html = _plain_html(candidate)
    statement_html = (
        f'<span class="tf-pair">{left_html}</span>'
        f'<span class="tf-divider"><i class="fa-solid fa-equals"></i></span>'
        f'<span class="tf-pair">{right_html}</span>'
    )

    return {
        'card_id': card.id,
        'type': 'tf',
        'direction': direction,
        'prompt_label': 'Bu uyğunluq düzgündür?',
        'prompt': f'{prompt} = {candidate}',
        'prompt_html': statement_html,
        'image_url': card.image.url if card.image else '',
        'correct': 'Düzgün' if is_true else 'Səhv',
        'correct_html': _plain_html(answer),
        'correct_answer': answer,
        'options': ['Düzgün', 'Səhv'],
        'option_html': ['Düzgün', 'Səhv'],
        'term': card.term,
    }


def _build_written_question(card, cards, direction, user, fallback_pool=None):
    prompt, _answer = _question_side(card, direction)
    return {
        'card_id': card.id,
        'type': 'written',
        'direction': direction,
        'prompt_label': 'Termin' if direction == 'term_to_def' else 'Tərif',
        'prompt': prompt,
        'prompt_html': _plain_html(prompt),
        'image_url': card.image.url if card.image else '',
        'options': [],
        'option_html': [],
        'term': card.term if direction == 'term_to_def' else '',
    }


def _build_questions(cards, mode, direction, user):
    fallback_cache = []
    fallback_loaded = {'done': False}

    def fallback_pool():
        if not fallback_loaded['done']:
            fallback_cache.extend(
                Card.objects.filter(set__user=user).order_by('?')[:40]
            )
            fallback_loaded['done'] = True
        return fallback_cache

    if mode == 'mc':
        return [_build_mc_question(c, cards, direction, user, fallback_pool) for c in cards]
    if mode == 'tf':
        return [_build_tf_question(c, cards, direction, user, fallback_pool) for c in cards]
    if mode == 'written':
        return [_build_written_question(c, cards, direction, user, fallback_pool) for c in cards]

    # mixed: hər üç tip növbəli şəkildə qarışdırılır
    types = ['mc', 'written', 'tf']
    while len(types) < len(cards):
        types.extend(['mc', 'written', 'tf'])
    types = types[:len(cards)]
    random.shuffle(types)

    builders = {
        'mc': _build_mc_question,
        'tf': _build_tf_question,
        'written': _build_written_question,
    }
    return [builders[t](card, cards, direction, user, fallback_pool) for card, t in zip(cards, types)]


@login_required
def test_setup(request, set_id):
    """Test başlamazdan əvvəl rejim, istiqamət və sual sırası seçim ekranı."""
    set_obj = _get_owned_set(request, set_id)
    card_count = set_obj.cards.count()
    starred_count = set_obj.cards.filter(is_starred=True).count()

    order = request.GET.get('order', 'random')
    if order not in ('sequential', 'random'):
        order = 'random'

    mode = request.GET.get('mode', 'mc')
    if mode not in ('mc', 'written', 'tf', 'mixed'):
        mode = 'mc'

    direction = request.GET.get('direction', 'term_to_def')
    if direction not in ('term_to_def', 'def_to_term'):
        direction = 'term_to_def'

    starred_only = _is_starred_only(request)
    scope_count = starred_count if starred_only else card_count

    ranges_raw = (request.GET.get('ranges') or '').strip()
    if starred_only and scope_count == 0:
        selected_indices, range_error = [], 'no_starred'
    else:
        selected_indices, range_error = _parse_question_ranges(ranges_raw, scope_count)

    if range_error:
        range_message = _range_error_message(range_error, scope_count)
        selected_count = 0
    else:
        range_message = _range_error_message(request.GET.get('error', ''), scope_count) if request.GET.get('error') else ''
        selected_count = len(selected_indices)

    progress_qs = CardProgress.objects.filter(user=request.user, card__set=set_obj)
    return render(request, 'core/test_setup.html', {
        'set': set_obj,
        'scope_title': set_obj.title,
        'card_count': card_count,
        'starred_count': starred_count,
        'scope_count': scope_count,
        'starred_only': starred_only,
        'order': order,
        'mode': mode,
        'direction': direction,
        'ranges': ranges_raw,
        'selected_count': selected_count,
        'range_error': range_message,
        'avg_mastery': round(progress_qs.aggregate(avg=Avg('mastery'))['avg'] or 0),
        'study_url': reverse('study', args=[set_obj.id]),
        'match_url': reverse('match_mode', args=[set_obj.id]),
        'edit_url': reverse('edit_set', args=[set_obj.id]),
        'quiz_url': reverse('quiz_mode', args=[set_obj.id]),
        'written_url': reverse('written_mode', args=[set_obj.id]),
    })


@login_required
def written_mode(request, set_id):
    """Yazılı Test Rejimi — cavabı istifadəçi özü yazır."""
    set_obj = _get_owned_set(request, set_id)

    order = request.GET.get('order', 'random')
    if order not in ('sequential', 'random'):
        order = 'random'

    direction = request.GET.get('direction', 'term_to_def')
    if direction not in ('term_to_def', 'def_to_term'):
        direction = 'term_to_def'

    starred_only = _is_starred_only(request)
    ranges_raw = (request.GET.get('ranges') or '').strip()
    cards, range_error = _select_cards(set_obj, order, ranges_raw, starred_only)
    if range_error:
        params = {'ranges': ranges_raw, 'order': order, 'mode': 'written',
                  'direction': direction, 'error': range_error}
        if starred_only:
            params['starred'] = '1'
        return redirect('{}?{}'.format(reverse('test_setup', args=[set_obj.id]),
                                       urlencode(params)))

    questions = []
    for c in cards:
        prompt, _answer = _question_side(c, direction)
        questions.append({
            'card_id': c.id,
            'term': c.term if direction == 'term_to_def' else '',
            'prompt': prompt,
            'prompt_html': _plain_html(prompt),
            'image_url': c.image.url if c.image else '',
            'direction': direction,
            'prompt_label': 'Termin' if direction == 'term_to_def' else 'Tərif',
        })

    return render(request, 'core/written.html', {
        'set': set_obj,
        'scope_title': set_obj.title,
        'questions_json': _json_for_script(questions),
        'total_questions': len(questions),
        'order': order,
        'direction': direction,
        'ranges': ranges_raw,
        'starred_only': starred_only,
        'selected_count': len(cards),
        'setup_url': reverse('test_setup', args=[set_obj.id]),
        'setup_query': urlencode({k: v for k, v in (
            ('order', order), ('ranges', ranges_raw), ('mode', 'written'),
            ('direction', direction), ('starred', '1' if starred_only else ''),
        ) if v}),
    })


@login_required
@require_POST
def check_answer(request):
    """Yazılı cavabı serverdə yoxlayır və nəticəni qeyd edir."""
    card_id = _positive_int((request.POST.get('card_id') or '').strip())
    if not card_id:
        return JsonResponse({'error': 'Yanlış kart ID-si'}, status=400)
    user_answer = request.POST.get('answer', '')
    direction = request.POST.get('direction', 'term_to_def')
    if direction not in ('term_to_def', 'def_to_term'):
        direction = 'term_to_def'
    mode = request.POST.get('mode', 'written')
    if mode not in dict(StudyEvent.MODE_CHOICES):
        mode = 'written'

    card = Card.objects.filter(id=card_id, set__user=request.user).select_related('set').first()
    if not card:
        return JsonResponse({'error': 'Kart tapılmadı'}, status=404)

    correct = _check_answer(card, user_answer, direction)
    accepted = _accepted_answers(card, direction)
    correct_answer = card.term if direction == 'def_to_term' else card.definition

    progress = None
    if str(request.POST.get('record', '1')).lower() not in ('0', 'false', 'no'):
        progress = register_study_event(request.user, card, mode=mode, is_correct=correct)
    daily = _today_stats(request.user)

    return JsonResponse({
        'correct': correct,
        'correct_answer': correct_answer,
        'correct_answer_html': _plain_html(correct_answer),
        'accepted_answers': accepted,
        'submitted': user_answer.strip(),
        'direction': direction,
        'mastery': progress.mastery if progress else None,
        'level': progress.level if progress else None,
        'level_label': progress.level_label if progress else None,
        'streak': daily['streak'],
        'today_cards': daily['today_cards'],
        'daily_goal': daily['daily_goal'],
        'daily_pct': daily['daily_pct'],
    })


@login_required
def quiz_mode(request, set_id):
    """Test / İmtahan Rejimi — çoxseçimli, true/false və qarışıq."""
    set_obj = _get_owned_set(request, set_id)

    order = request.GET.get('order', 'random')
    if order not in ('sequential', 'random'):
        order = 'random'

    mode = request.GET.get('mode', 'mc')
    if mode not in ('mc', 'tf', 'mixed', 'written'):
        mode = 'mc'
    if mode == 'written':
        return redirect('{}?{}'.format(
            reverse('written_mode', args=[set_obj.id]),
            urlencode({k: v for k, v in (
                ('order', order), ('ranges', (request.GET.get('ranges') or '').strip()),
                ('direction', request.GET.get('direction', 'term_to_def')),
                ('starred', '1' if _is_starred_only(request) else ''),
            ) if v})
        ))

    direction = request.GET.get('direction', 'term_to_def')
    if direction not in ('term_to_def', 'def_to_term'):
        direction = 'term_to_def'

    starred_only = _is_starred_only(request)
    ranges_raw = (request.GET.get('ranges') or '').strip()
    cards, range_error = _select_cards(set_obj, order, ranges_raw, starred_only)
    if range_error:
        params = {'ranges': ranges_raw, 'order': order, 'mode': mode,
                  'direction': direction, 'error': range_error}
        if starred_only:
            params['starred'] = '1'
        return redirect('{}?{}'.format(reverse('test_setup', args=[set_obj.id]),
                                       urlencode(params)))

    questions = _build_questions(cards, mode, direction, request.user)

    return render(request, 'core/quiz.html', {
        'set': set_obj,
        'scope_title': set_obj.title,
        'questions_json': _json_for_script(questions),
        'total_questions': len(questions),
        'order': order,
        'mode': mode,
        'direction': direction,
        'ranges': ranges_raw,
        'starred_only': starred_only,
        'selected_count': len(cards),
        'setup_url': reverse('test_setup', args=[set_obj.id]),
        'setup_query': urlencode({k: v for k, v in (
            ('order', order), ('ranges', ranges_raw), ('mode', mode),
            ('direction', direction), ('starred', '1' if starred_only else ''),
        ) if v}),
    })


@login_required
def match_mode(request, set_id):
    """Söz-Tərif Uyğunlaşdırma Oyunu (Match Game)"""
    set_obj = _get_owned_set(request, set_id)
    cards = list(set_obj.cards.all())
    
    selected_cards = random.sample(cards, min(len(cards), 6))
    
    tiles = []
    for c in selected_cards:
        tiles.append({'id': f"term_{c.id}", 'match_id': c.id, 'text': strip_rich_markup(c.term), 'type': 'term'})
        tiles.append({'id': f"def_{c.id}", 'match_id': c.id, 'text': strip_rich_markup(c.definition), 'type': 'definition'})
        
    random.shuffle(tiles)
    
    return render(request, 'core/match.html', {
        'set': set_obj,
        'scope_title': set_obj.title,
        'tiles_json': _json_for_script(tiles),
        'pair_count': len(selected_cards),
        'study_url': reverse('study', args=[set_obj.id]),
    })

def register(request):
    if request.method == 'POST':
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            return redirect('home')
    else:
        form = RegisterForm()
    return render(request, 'core/register.html', {'form': form})

def login_view(request):
    if request.method == 'POST':
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            username = form.cleaned_data.get('username')
            password = form.cleaned_data.get('password')
            user = authenticate(username=username, password=password)
            if user is not None:
                login(request, user)
                return redirect('home')
    else:
        form = AuthenticationForm()
    return render(request, 'core/login.html', {'form': form})

@require_POST
def logout_view(request):
    logout(request)
    return redirect('login')