"""Staff-only export of a single current collection's confirmed roster."""
import io
import json
from datetime import datetime
from party_android_chat import ChatError


def _excel_text(value):
    value=str(value or '')
    # Spreadsheet applications must never execute user-supplied names or tags.
    return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) else value


def export(db, slot, expected_round, file_format):
    from models import Participant
    from party_android_shortlists import selected
    if type(slot) is not int or slot not in (1,2): raise ChatError('invalid_slot',400)
    if not isinstance(expected_round,str) or not 1<=len(expected_round)<=128: raise ChatError('invalid_request',400)
    if file_format not in ('json','xlsx'): raise ChatError('invalid_format',400)
    if not db.is_collection_roster_open(slot) or db.android_round_token(slot)!=expected_round:
        raise ChatError('stale_selection',409)
    current, roster, status, _ = selected(db,slot,expected_round)
    if status!='active' or current!=expected_round: raise ChatError('stale_selection',409)
    ids=[row['uid'] for row in roster]
    people={}
    for i in range(0,len(ids),400):
        people.update({p.user_id:p for p in db.db.query(Participant).filter(Participant.user_id.in_(ids[i:i+400])).all()})
    live={entry.user_id:entry for entry in db.get_current_collection_roster(slot)}
    rows=[]
    for row in roster:
        profile=people.get(row['uid'])
        entry=live.get(row['uid'])
        rows.append({'role':row['role'],'telegram_id':abs(row['uid']),
            'name':(getattr(entry,'display_name','') if slot==2 else '') or (profile.name if profile else ''),
            'username':(getattr(entry,'username','') if slot==2 else '') or (profile.username or '' if profile else ''),
            'phone':profile.phone or '' if profile else '', 'nickname':row['nick'], 'tag':row['tag'],
            'tickets':row.get('tickets',0), 'diamonds':row.get('diamonds',0),
            'amount_rub':int(getattr(entry,'total_price',0) or 0) if row['role']=='donat' else 0,
            'unregistered':-1000000<row['uid']<0})
    document={'event':{'name':'SCM Party','slot':slot,'exported_at':datetime.now().astimezone().isoformat()},
              'participants':rows,'summary':{'total_participants':len(rows),
              'dealers':sum(r['role']=='donat' for r in rows),
              'sponsors':sum(r['role']=='ruby' for r in rows),'guests':sum(r['role']=='guest' for r in rows),
              'total_revenue':sum(r['amount_rub'] for r in rows)}}
    if file_format=='json':
        return json.dumps(document,ensure_ascii=False,indent=2).encode('utf-8'),'application/json',f'SCM-slot-{slot}-roster.json'
    try: from openpyxl import Workbook
    except ImportError as exc: raise ChatError('export_unavailable',503) from exc
    workbook=Workbook();sheet=workbook.active;sheet.title='Участники'
    sheet.append(['Роль','Telegram ID','Имя','Username','Телефон','Ник','Тег','Билеты','Алмазы','Сумма (₽)','Без регистрации'])
    from openpyxl.styles import Font
    for cell in sheet[1]:cell.font=Font(bold=True)
    labels={'donat':'Дилер','ruby':'Спонсор','guest':'Гость'}
    for row in rows:
        sheet.append([labels.get(row['role'],_excel_text(row['role'])),row['telegram_id'],
                      *[_excel_text(row[k]) for k in ('name','username','phone','nickname','tag')],
                      row['tickets'],row['diamonds'],row['amount_rub'],'Да' if row['unregistered'] else 'Нет'])
    sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
    for column in sheet.columns:
        width=max(len(str(cell.value or '')) for cell in column)
        sheet.column_dimensions[column[0].column_letter].width=min(max(width+2,12),40)
    out=io.BytesIO();workbook.save(out)
    return out.getvalue(),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',f'SCM-slot-{slot}-roster.xlsx'
