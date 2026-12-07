"""Small deterministic substitutions; no expression or template evaluation."""
import re

FIELDS={'name','full_name','course'}


def render(text, *, name='', course=''):
    keys=set(re.findall(r'\{([A-Za-z_]+)\}',text))
    if keys-FIELDS:
        raise ValueError('Неизвестная подстановка: '+', '.join(sorted(keys-FIELDS)))
    clean=lambda value: re.sub(r'[\x00-\x1f\x7f]', '', str(value or '')).strip()[:200]
    full=clean(name);values={'name':full.split()[0] if full else 'коллега','full_name':full or 'коллега','course':clean(course)}
    return re.sub(r'\{(name|full_name|course)\}',lambda match:values[match[1]],text)
