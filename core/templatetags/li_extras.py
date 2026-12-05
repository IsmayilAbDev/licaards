import html
import re

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

_BOLD_RE = re.compile(r'\*\*(.+?)\*\*', re.S)
_UNDERLINE_RE = re.compile(r'__(.+?)__', re.S)
_STRIKE_RE = re.compile(r'~~(.+?)~~', re.S)
_ITALIC_RE = re.compile(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', re.S)
_CODE_RE = re.compile(r'`([^`]+)`')


def _inline(text):
    """Təhlükəsiz HTML daxilində sadə markdown formatlaması."""
    text = _CODE_RE.sub(lambda m: f'<code>{m.group(1)}</code>', text)
    text = _BOLD_RE.sub(lambda m: f'<strong>{m.group(1)}</strong>', text)
    text = _UNDERLINE_RE.sub(lambda m: f'<u>{m.group(1)}</u>', text)
    text = _STRIKE_RE.sub(lambda m: f'<s>{m.group(1)}</s>', text)
    text = _ITALIC_RE.sub(lambda m: f'<em>{m.group(1)}</em>', text)
    return text


def render_rich(text):
    """Kart mətnlərində təhlükəsiz, yüngül formatlama.

    Dəstəklənir: **qalın**, *kursiv*, __altxətt__, ~~üstündən xətt~~,
    `kod`, sətir sonu, "- " siyahısı və "1. " nömrəli siyahı.
    Bütün HTML əvvəlcə escape olunur, ona görə istifadəçi HTML-i icra olunmur.
    """
    if text is None:
        return ''
    raw = str(text).replace('\r\n', '\n').replace('\r', '\n').strip()
    if not raw:
        return ''

    escaped = html.escape(raw)
    inline = _inline(escaped)

    # Sadə, tək sətirli mətn — əlavə blok yaratmadan qaytar
    if '\n' not in raw:
        return mark_safe(inline)

    lines = inline.split('\n')
    out = []
    list_type = None

    def close_list():
        nonlocal list_type
        if list_type:
            out.append(f'</{list_type}>')
            list_type = None

    for line in lines:
        stripped = line.strip()
        ul = re.match(r'^[-•]\s+(.*)$', stripped)
        ol = re.match(r'^\d+[.)]\s+(.*)$', stripped)

        if ul:
            if list_type != 'ul':
                close_list()
                out.append('<ul>')
                list_type = 'ul'
            out.append(f'<li>{ul.group(1)}</li>')
        elif ol:
            if list_type != 'ol':
                close_list()
                out.append('<ol>')
                list_type = 'ol'
            out.append(f'<li>{ol.group(1)}</li>')
        elif not stripped:
            close_list()
        else:
            close_list()
            out.append(f'<p>{stripped}</p>')

    close_list()
    return mark_safe(''.join(out))


def strip_rich_markup(text):
    """Formatlama işarələrini cavab müqayisəsi üçün təmizləyir."""
    if text is None:
        return ''
    value = str(text)
    value = re.sub(r'^[-•]\s+', '', value, flags=re.M)
    value = re.sub(r'^\d+[.)]\s+', '', value, flags=re.M)
    value = value.replace('**', '').replace('__', '').replace('~~', '').replace('`', '')
    value = value.replace('*', '')
    return value


@register.filter(name='rich')
def rich_filter(value):
    return render_rich(value)


@register.filter(name='plain_rich')
def plain_rich_filter(value):
    return strip_rich_markup(value)
