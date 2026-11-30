"""Private, read-only roster snapshot and archive reports for the two SCM slots.
Snapshots and archive events are not a bank ledger; never aggregate them as revenue.
"""
import io
import json
from datetime import date, datetime, time, timedelta
from xml.sax.saxutils import escape
from party_android_chat import ChatError, number

MAX_ROWS = 2000
MAX_SCAN = 200


def period(data):
    try:
        a, b = (date.fromisoformat(data[k]) for k in ('from', 'to'))
        if not 0 <= (b-a).days <= 1096: raise ValueError()
        return datetime.combine(a,time.min), datetime.combine(b+timedelta(days=1),time.min)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ChatError('invalid_period') from exc


def snapshot(row):
    try:
        raw=json.loads(row.data_json)
        if isinstance(raw,list) and all(isinstance(x,dict) for x in raw):
            return 1,raw,[]
        if isinstance(raw,dict) and raw.get('format')=='scm_collection_2_v1' and raw.get('slot_number')==2:
            entries,topups=raw.get('entries'),raw.get('topups',[])
            if isinstance(entries,list) and isinstance(topups,list) and all(isinstance(x,dict) for x in entries+topups):
                return 2,entries,topups
    except (ValueError,TypeError): pass
    return None


def printable(value):
    return ''.join(c if c.isprintable() else ' ' for c in str(value if value is not None else '—'))[:300]


def pdf(title, note, rows, topups=()):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, LongTable, TableStyle, Spacer
    from game_contributions import pdf_font
    font=pdf_font()
    style=ParagraphStyle('SCMReport',fontName=font,fontSize=8,leading=11,splitLongWords=True)
    heading=ParagraphStyle('SCMHeading',parent=style,fontSize=15,leading=20,spaceAfter=8)
    def cell(v): return Paragraph(escape(printable(v)),style)
    def table(header, values, widths):
        t=LongTable([[cell(x) for x in header]]+[[cell(x) for x in row] for row in values],colWidths=widths,repeatRows=1)
        t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#DCE9E2')),('GRID',(0,0),(-1,-1),0.25,colors.HexColor('#B7C5BD')),('VALIGN',(0,0),(-1,-1),'TOP')]))
        return t
    story=[Paragraph(escape(printable(title)),heading),cell(note),cell('Внутренний реестр. Суммы отражают записи, а не фактическое поступление средств. Файлы чеков не приложены.'),Spacer(1,12)]
    story.append(table(('ID / игровой профиль','Роль','Билеты','Алмазы','Сумма в записи','Чек / статус','Событие / дата'),rows,[170,75,55,55,80,100,175]) if rows else cell('Нет записей за выбранный период.'))
    if topups:
        story.extend([Spacer(1,12),Paragraph('Дополнительные заявки (сбор №2)',heading),cell('Подтверждённые докупки могут уже входить в итоговые количества участников. Не складывать таблицы.'),table(('ID / заявка','Роль','Количество','Сумма','Статус','Чек / дата'),topups,[180,90,80,90,110,160])])
    output=io.BytesIO()
    def footer(canvas,doc):
        canvas.setFont(font,8); canvas.drawRightString(landscape(A4)[0]-30,18,f'SCM Party | {doc.page}')
    SimpleDocTemplate(output,pagesize=landscape(A4),leftMargin=30,rightMargin=30,topMargin=30,bottomMargin=30).build(story,onFirstPage=footer,onLaterPages=footer)
    return output.getvalue()


def call(db,action,data):
    from models import Backup, CollectionEntryArchive
    slot=number(data.get('slot'),1,2)
    if action=='round_snapshots':
        start,end=period(data)
        before=number(data.get('before',2**63-1))
        scanned=db.query(Backup).filter(Backup.created_at>=start,Backup.created_at<end,Backup.id<before).order_by(Backup.id.desc()).limit(MAX_SCAN+1).all()
        rows=[]; last=None
        for r in scanned[:MAX_SCAN]:
            last=r.id; parsed=snapshot(r)
            if parsed and parsed[0]==slot:
                rows.append(dict(id=r.id,label=r.label,created_at=r.created_at.isoformat()))
                if len(rows)==50: break
        more=last is not None and (len(rows)==50 or len(scanned)>MAX_SCAN)
        return {'rows':rows,'next_before':last if more else None,'slot':slot}
    if action=='round_snapshot_pdf':
        bid=number(data.get('backup_id'),1,2**31-1)
        r=db.get(Backup,bid); parsed=snapshot(r) if r else None
        if not parsed or parsed[0]!=slot: raise ChatError('not_found',404)
        _,entries,topups=parsed
        if len(entries)+len(topups)>MAX_ROWS: raise ChatError('report_too_large',413)
        rows=[]
        for x in entries:
            role=x.get('role'); pending=x.get('pending_role')
            if role in (None,'pending') and not pending and not x.get('is_guest') and not x.get('receipt_file_id'): continue
            # Keep confirmed amount distinct from pending additions on primary.
            pending_only=role in (None,'pending') and bool(pending)
            values=[x.get(('pending_' if pending_only else '')+k,0) for k in ('tickets','ruby_amount','total_price')]
            event='Ожидает обработки' if pending_only else 'Снимок состава'
            if pending and not pending_only: event+='; есть доп. заявка'
            rows.append((f"{x.get('user_id','—')} / {x.get('game_nickname') or x.get('display_name') or x.get('name') or '—'} / {x.get('game_tag') or '—'}",pending if pending_only else role,*values,f"{'Есть' if x.get('receipt_file_id') else 'Нет'} / {x.get('receipt_status') or '—'}",event))
        extra=[(f"{x.get('user_id','—')} / {x.get('request_key','—')}",x.get('role'),x.get('quantity'),x.get('total_price'),x.get('status'),f"{'Есть' if x.get('receipt_file_id') else 'Нет'} / {x.get('reviewed_at') or x.get('created_at') or '—'}") for x in topups]
        raw=pdf(f'SCM Party — сбор №{slot} · снимок №{bid}',f'Дата снимка: {r.created_at.isoformat(sep=" ")} | {r.label or "Без названия"}',rows,extra)
        return raw,'application/pdf',f'SCM-slot-{slot}-snapshot-{bid}.pdf'
    if action=='round_archive_pdf':
        start,end=period(data)
        q=db.query(CollectionEntryArchive).filter(CollectionEntryArchive.archived_at>=start,CollectionEntryArchive.archived_at<end)
        q=q.filter(CollectionEntryArchive.collection_id==0 if slot==1 else CollectionEntryArchive.collection_id>0)
        records=q.order_by(CollectionEntryArchive.archived_at,CollectionEntryArchive.id).limit(MAX_ROWS+1).all()
        if len(records)>MAX_ROWS: raise ChatError('report_too_large',413)
        rows=[(f'{r.user_id} / {r.game_nickname or r.display_name} / {r.game_tag}',r.role,r.tickets,r.ruby_amount,r.total_price,f"{'Есть' if r.receipt_file_id else 'Нет'} / {r.receipt_status}",f'#{r.id} / {r.outcome} / {r.archived_at.isoformat(sep=" ")}') for r in records]
        raw=pdf(f'SCM Party — сбор №{slot} · архив событий',f'Период по дате архивирования: {start.date()} — {(end-timedelta(days=1)).date()}. Один участник может встречаться несколько раз. Архив не гарантирует полноту всех раундов.',rows)
        return raw,'application/pdf',f'SCM-slot-{slot}-archive.pdf'
    raise ChatError('unknown_action',404)
