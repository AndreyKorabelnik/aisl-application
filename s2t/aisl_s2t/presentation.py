"""Historical 26-column presentation; not the canonical report."""
import csv
import io
from typing import Iterable, Sequence

S2T_COLUMNS = (
    "T-trg-platform",
    "T-trg-instance",
    "T-trg-schema",
    "T-trg",
    "UserName",
    "T-trg-f",
    "target_data_relevance",
    "target_data_hist",
    "target_data_freq",
    "T-src-platform",
    "T-src-instance",
    "T-src-schema",
    "T-src",
    "T-src-main",
    "T-src-f-name",
    "T-src-f",
    "T-src-join",
    "T-src-join-on",
    "T-src-where",
    "T-src-group",
    "T-k",
    "T-hist-type",
    "T-hist-role",
    "codeDatamart",
    "Datamart.description_source",
    "Table.description_source",
)

S2T_DESCRIPTIONS = (
    "Наименование платформы где лежит целевая таблица",
    "Наименование инстанса, где лежит таблица-приемник",
    "Наименование схемы приемника",
    "Наименование таблицы приемника",
    "Ответственный за конкретную таблицу (почта в домене Альфа)",
    "Наименование поля приемника\n*рекомендовано к заполнению, обязательно для заполнения в случае связи 1:1",
    "Актуальность данных(T-N, актуальность данных в таблице)  ",
    "Историчность(дата начала расчета данных в таблице)  ",
    "Частота расчёта таблицы  ",
    "Наименование платформы где лежит таблица-источник",
    "Наименование инстанса, где лежит таблица-источник",
    "Наименование схемы источника",
    "Наименование таблицы источника",
    "Наименование главной таблицы",
    "Наименование поля источника\n*рекомендовано к заполнению, обязательно для заполнения в случае связи 1:1",
    "Трансформация поля источника",
    "Дополнительная таблица-источник",
    "Условия соединения с дополнительной таблицей",
    "Условия фильтрации исходного набора",
    "Группировка",
    "K-таблица",
    "СОД",
    "Роль в истории",
    "ID Витрины",
    "Источник расчёта(Бизнес-описание источников расчета на уровне витрин)  ",
    "Источник расчёта(Бизнес-описание источников расчета на уровне таблиц)  ",
)


def _text(value):
    return "" if value is None else str(value)

def render_s2t_csv(rows: Iterable[Sequence[str]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(S2T_COLUMNS)
    writer.writerow(S2T_DESCRIPTIONS)
    for row in rows:
        values = tuple(_text(value) for value in row)
        if len(values) != len(S2T_COLUMNS):
            raise ValueError(f"S2T row has {len(values)} fields; expected {len(S2T_COLUMNS)}")
        writer.writerow(values)
    return buffer.getvalue()


def _relation_parts(relation):
    """Historical lexical presentation only, never resolve a relation name."""
    text = _text(relation)
    if '.' not in text or any(c in text for c in ('"', '`', '[')):
        return '', text
    schema, name = text.rsplit('.', 1)
    # A dot inside an unqualified template is not a schema separator.
    if schema.count('{') != schema.count('}'):
        return '', text
    return schema, name


def _unique_text(values):
    return '\n'.join(sorted({str(x) for x in values if x is not None and x != ''}))


def _scope_ids(mapping):
    scopes = set()
    root = mapping.get('root_projection') or {}
    if root.get('scope_id'):
        scopes.add(root['scope_id'])
    branch = mapping.get('branch') or {}
    if isinstance(branch, dict):
        for k in ('scope_id', 'source_branch_scope_id'):
            if branch.get(k):
                scopes.add(branch[k])
        for r in branch.get('relation_path', []):
            if r.get('scope_id'):
                scopes.add(r['scope_id'])
    elif isinstance(branch,list):
        for step in branch:
            if step.get('scope_id'):
                scopes.add(step['scope_id'])
    for step in mapping.get('transformation_path') or []:
        if step.get('scope_id'):
            scopes.add(step['scope_id'])
    return scopes


def report_rows(report):
    """Projection only. Preserve distinct observations even if CSV cells coincide."""
    from .builder import branch_key, canonical
    from .revision_source import require, BATCH_PROCESSING_IDS
    require(report.get('schema_version') == 'aisl-s2t/v3', 'unsupported S2T report schema')
    indices = {k:{r[BATCH_PROCESSING_IDS[k]]:r for r in rows} for k,rows in report['processing'].items()}
    target = report['target_table']
    target_schema,target_name = _relation_parts(target['name'])
    driver_by_branch = {canonical(x['branch']): x for x in report['branch_drivers']}
    for a in report['attributes']:
        facts = a['facts'];refs=facts['processing_refs'];target_col=a['target']['name']
        # Do not drop target-only attributes, including direct-depth gaps.
        for index,m in enumerate(a['mappings'] or [None]):
            row=['']*len(S2T_COLUMNS); row[2:4]=[target_schema,target_name];row[5]=target_col
            scope_ids=set();join_ids=[];main_driver=None
            if m is not None:
                source=m['source'];row[11:13]=list(_relation_parts(source.get('relation_name')))
                # Parameters and unresolved column usages are not confirmed table fields.
                if source.get('relation_name') and m['kind']=='source_observation':
                    row[14]=_text(source.get('column'))
                branch=branch_key(m);main_driver=driver_by_branch.get(canonical(branch)) if branch is not None else None
                if main_driver and main_driver['coverage']=='complete_table' and main_driver['status']=='unique_observed_candidate':
                    candidate=main_driver['candidates'][0]
                    if candidate['statuses']==['resolved']:
                        row[13]=candidate['relation_name']
                root=m.get('root_projection') or {};path=m.get('transformation_path') or []
                # Preserve published path ordering and exact expressions. No SQL parsing.
                expressions=[]
                for expr in [m.get('expression'),root.get('expression'),*[s.get('expression') for s in path]]:
                    if expr and expr not in expressions:
                        expressions.append(expr)
                row[15]='\n'.join(expressions)
                scope_ids=_scope_ids(m)
                scopes=[indices['scopes'][i] for i in refs['scopes'] if i in scope_ids]
                joins=[indices['joins'][i] for i in refs['joins'] if indices['joins'][i].get('scope_id') in scope_ids]
                join_ids=[j['sql_join_edge_id'] for j in joins]
                row[16]=_unique_text(j.get('right_relation_name') for j in joins)
                row[17]=_unique_text(j.get('predicate') for j in joins)
                row[18]=_unique_text(s.get(k) for s in scopes for k in ('where_predicate','having_predicate','qualify_predicate'))
                row[19]=_unique_text(s.get('group_by_clause') for s in scopes)
            audit={'attribute_id':a['target']['attribute_id'],'mapping_index':index if m is not None else None,
                   'basis':m['basis'] if m is not None else 'target_only','kind':m['kind'] if m is not None else a['source_status'],
                   'status':m.get('resolution_status') if m is not None else None,
                   'role':m.get('contribution_role') if m is not None else None,
                   'source_usage_role':m.get('source_usage_role') if m is not None else None,
                   'supports':m['supports'] if m is not None else [], 'scope_ids':sorted(scope_ids),'join_ids':sorted(join_ids),
                   'gap_ids':sorted({g['gap_id'] for g in facts['gaps']}|{g['sql_scoped_lineage_gap_id'] for g in facts['scoped_gaps']}),
                   'gap_kinds':sorted({g['gap_kind'] for g in [*facts['gaps'],*facts['scoped_gaps']] if g.get('gap_kind')} |
                                      ({m['identity']['gap_kind']} if m and m.get('identity',{}).get('gap_kind') else set())),
                   'missing_projection_ids':facts['missing_projection_ids'],'missing_materialization_ids':facts['missing_materialization_ids'],
                   'source':m['source'] if m is not None else None,
                   'branch':branch_key(m) if m is not None else None,
                   'driver_status':main_driver['status'] if main_driver else None}
            yield row,audit


def safe_csv_cell(value):
    text=_text(value)
    # Preserve exact literal values in canonical JSON; prevent spreadsheet formula injection in CSV.
    return "'"+text if text.lstrip().startswith(('=','+','-','@')) or text.startswith(('\t','\r','\n')) else text


def table_summary(report):
    """Expose table-level limitations even when there are no mapping rows."""
    context = report['table_context']
    gaps = [{'gap_id': g['gap_id'], 'gap_kind': g.get('gap_kind'), 'impact': g.get('impact')}
            for g in context.get('gaps', [])]
    gaps += [{'gap_id': g['sql_scoped_lineage_gap_id'], 'gap_kind': g.get('gap_kind'), 'impact': g.get('impact')}
             for g in context.get('scoped_gaps', [])]
    return {'table_id': report['target_table']['table_id'], 'table_name': report['target_table']['name'],
            'published_attribute_count': context['attribute_count'],
            'selected_attribute_count': report['selected_attribute_count'],
            'gaps': gaps}


def render_projection(report, fmt):
    """Return presentation text and exact row-to-canonical-report reference records."""
    from html import escape
    pairs=list(report_rows(report));rows=[r for r,_ in pairs]
    audit=[{'row_number':i+3,**a} for i,(_,a) in enumerate(pairs)]
    if fmt=='csv':
        return render_s2t_csv([[safe_csv_cell(v) for v in row] for row in rows]),audit
    if fmt=='xlsx':
        return render_xlsx(report,rows,audit),audit
    if fmt!='markdown':
        raise ValueError('unsupported presentation format')
    def cell(x):
        return escape(_text(x)).replace('|','&#124;').replace('\r','').replace('\n','<br>')
    summary=table_summary(report)
    lines=['# Source-to-Target', '',f"System: `{cell(report['system_id'])}`; revision: `{cell(report['revision_id'])}`; depth: `{report['depth']}`.",
           '', 'Each row refers to the canonical JSON and row audit. Source cells are observations, not necessarily value contributions; see role, status and basis. Unknown sources and branches are not resolved by the presentation.', '',
           f"Table: {cell(summary['table_name'])}; published attributes: {summary['published_attribute_count']}; selected: {summary['selected_attribute_count']}.", '']
    if summary['published_attribute_count']==0:
        lines.extend(['No published attributes. This does not establish that the physical table has no columns.', ''])
    for gap in summary['gaps']:
        lines.append(f"Table gap: {cell(gap['gap_kind'])} ({cell(gap['gap_id'])}); {cell(gap['impact'])}.")
    lines.extend(['', '| Target | Source | Expression | Contribution / usage | Status | Basis | Branch | Gap kind / ID |',
                  '|---|---|---|---|---|---|---|---|'])
    for row,a in pairs:
        source='.'.join(x for x in (row[11],row[12],row[14]) if x)
        lines.append('| '+' | '.join(cell(v) for v in (row[5],source,row[15],a['role'] or a['source_usage_role'],a['status'] or a['kind'],a['basis'],(a['branch'] or {}).get('name'),', '.join(a['gap_kinds']+a['gap_ids'])))+' |')
    return '\n'.join(lines)+'\n',[{'row_number':i+1,**a} for i,(_,a) in enumerate(pairs)]


def render_xlsx(report,rows,audit):
    """Optional Excel renderer for the external application; no AISL dependency."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise ValueError('Excel support requires installing aisl-s2t[excel]') from exc
    import json
    if len(rows)+2>1_048_576:
        raise ValueError('Excel row limit exceeded; use JSON or CSV')
    wb=Workbook(); ws=wb.active; ws.title='S2T'
    # Use explicit indices (sheet.max_row is not an append cursor for blank cells).
    def write_rows(sheet,values):
        for ri,row in enumerate(values,1):
            for ci,v in enumerate(row,1):
                value=_text(v)
                if len(value.encode('utf-16-le'))//2>32767:
                    raise ValueError('Excel cell limit exceeded; use JSON or CSV, no truncation performed')
                c=sheet.cell(ri,ci,value);c.data_type='s'
    def style(sheet,header_rows=1,widths=None):
        for c in sheet[1]:
            c.fill=PatternFill('solid',fgColor='24435C');c.font=Font(color='FFFFFF',bold=True);c.alignment=Alignment(wrap_text=True,vertical='top')
        if header_rows==2:
            for c in sheet[2]: c.alignment=Alignment(wrap_text=True,vertical='top');c.font=Font(italic=True,color='52606D')
            sheet.row_dimensions[2].height=64
        sheet.freeze_panes=f'A{header_rows+1}'
        if header_rows==1:
            sheet.auto_filter.ref=f'A1:{get_column_letter(sheet.max_column)}{sheet.max_row}'
        for i in range(1,sheet.max_column+1):
            sheet.column_dimensions[get_column_letter(i)].width=(widths or {}).get(i,20)
    write_rows(ws,[S2T_COLUMNS,S2T_DESCRIPTIONS,*rows]);style(ws,2,{3:28,4:32,6:28,12:28,13:38,14:38,15:28,16:60,17:35,18:55,19:55,20:40})
    a=wb.create_sheet('Row audit');keys=['row_number','attribute_id','mapping_index','basis','kind','status','role','source_usage_role','source','branch','supports','scope_ids','join_ids','gap_kinds','gap_ids','missing_projection_ids','missing_materialization_ids','driver_status']
    write_rows(a,[keys,*[[json.dumps(x.get(k),ensure_ascii=False,sort_keys=True) if isinstance(x.get(k),(list,dict)) else x.get(k) for k in keys] for x in audit]]);style(a,1,{2:44,9:42,10:42,11:45,14:40,15:40})
    summary=table_summary(report)
    info_rows=[('Field','Value'),('System',report['system_id']),('Revision',report['revision_id']),('Depth',report['depth']),('Table ID',summary['table_id']),('Table',summary['table_name']),('Published attributes',summary['published_attribute_count']),('Selected attributes',summary['selected_attribute_count']),('Note','Source cells are observations; see Row audit for roles, gaps and status. Canonical JSON retains the full evidence.')]
    if summary['published_attribute_count']==0:
        info_rows.append(('Limitation','No published attributes. This does not establish that the physical table has no columns.'))
    for gap in summary['gaps']:
        info_rows.append(('Table gap',f"{_text(gap['gap_kind'])} ({gap['gap_id']}); {_text(gap['impact'])}"))
    info=wb.create_sheet('Info');write_rows(info,info_rows);style(info,1,{1:24,2:90})
    if summary['published_attribute_count']==0:
        wb.active=wb.index(info)
    b=io.BytesIO();wb.save(b);return b.getvalue()
