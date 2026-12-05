from datetime import datetime, timezone


def normalize(raw):
    m = raw.get('message') or {}
    origin = m.get('forward_origin') or {}
    # Compatibility with older exported fixtures, never use message.from as customer.
    if not origin and m.get('forward_from'):
        origin = {'type':'user', 'sender_user':m['forward_from'], 'date':m.get('forward_date')}
    if not origin and m.get('forward_sender_name'):
        origin = {'type':'hidden_user', 'sender_user_name':m['forward_sender_name'], 'date':m.get('forward_date')}
    user = origin.get('sender_user') or {}
    contact = m.get('contact') or {}
    name = ' '.join(str(user.get(k) or '') for k in ('first_name','last_name')).strip()
    name = name or str(origin.get('sender_user_name') or '').strip()
    if contact:
        name = ' '.join(str(contact.get(k) or '') for k in ('first_name','last_name')).strip()
    author_id = user.get('id') if origin.get('type') == 'user' else contact.get('user_id') if contact else None
    attachments = []
    for kind in ('photo','document','voice','video','video_note','audio','animation'):
        media = m.get(kind)
        if not media: continue
        v = media[-1] if isinstance(media,list) else media
        attachments.append({'kind':kind,'file_id':v.get('file_id'),'size':v.get('file_size'),
                            'name':str(v.get('file_name') or kind)[:180], 'state':'pending'})
    stamp = origin.get('date') or m.get('forward_date') or m.get('date')
    try: sent_at = datetime.fromtimestamp(float(stamp), timezone.utc).isoformat() if stamp else None
    except (ValueError,TypeError,OverflowError,OSError): sent_at = None
    return {'schema_version':1,'origin':origin,'author_id':str(author_id) if author_id else '',
            'author_name':name[:200],'username':str(user.get('username') or '')[:100],
            'body':str(m.get('text') or m.get('caption') or ('Контакт: '+name if contact else 'Вложение'))[:200000],
            'entities':m.get('entities') or m.get('caption_entities') or [],'original_sent_at':sent_at,
            'phone':str(contact.get('phone_number') or '')[:80], 'contact_shared':bool(contact),
            'attachments':attachments,'media_group_id':str(m.get('media_group_id') or '')}
