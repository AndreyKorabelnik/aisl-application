"""Single user-facing S2T table, projected from published terminal observations."""
import csv
import io
from .revision_source import require, BATCH_PROCESSING_IDS

S2T_COLUMNS = ('datamart_schema', 'datamart_table', 'datamart_column',
               'replica_schema', 'replica_table', 'replica_column', 'calculation')


def _text(value):
    return '' if value is None else str(value)


def _relation_parts(relation):
    """Split a lexical qualified name; never resolve a placeholder or alias."""
    text = _text(relation)
    if '.' not in text or any(c in text for c in ('"', '`', '[')):
        return '', text
    schema, name = text.rsplit('.', 1)
    return ('', text) if schema.count('{') != schema.count('}') else (schema, name)


def _unique(values):
    return list(dict.fromkeys(v for v in values if v))


def _endpoint(mapping):
    """Proven terminal external inputs to the target value, including CASE/IF predicates."""
    identity = mapping.get('identity') or {}
    trace = mapping.get('trace') or {}
    source = mapping['source']
    schema, table = _relation_parts(source.get('relation_name'))
    if (mapping['basis'] == 'published_origin' and mapping['kind'] == 'source_observation'
            and (mapping.get('contribution_role') in ('projection_value', 'conditional_value')
                 or (mapping.get('contribution_role') == 'conditional_predicate'
                     and mapping.get('contribution_basis') in ('observed_projection_chain',
                         'parser_projection_expression_path_conditional_predicate')))
            and trace.get('terminal_semantic_role') == 'external_source'
            and trace.get('terminal_classification_status') == 'confirmed'
            and identity.get('terminal_field_identity_resolved') is True
            and mapping.get('resolution_status') in ('resolved', 'partial')
            and source.get('relation_id') and source.get('column')
            and (source.get('usage_id') or mapping.get('contribution_basis') == 'observed_projection_chain')
            and table and not any(c in table for c in '${}')):
        # An observed table and field can be exact even when its schema is not.
        # Never populate an unconfirmed physical schema.
        if identity.get('placeholder_status') != 'resolved' or any(c in schema for c in '${}'):
            schema = ''
        return schema, table, source['column']
    return '', '', ''


def _source_label(mapping):
    source = mapping['source']
    return '.'.join(x for x in (source.get('relation_name'), source.get('column')) if x)


def _related(mapping, other):
    """Match exact published seed and field identity, including propagated fields."""
    if mapping['basis'] != 'published_origin' or other['basis'] != 'local_lineage':
        return False
    u = mapping['source'].get('usage_id')
    if (u != other['source'].get('usage_id')
            or not mapping['source'].get('relation_id')
            or mapping['source'].get('relation_id') != other['source'].get('relation_id')
            or mapping['source'].get('column') != other['source'].get('column')):
        return False
    seeds = {s.get('seed_id') for s in mapping['supports'] if s.get('seed_id')}
    return bool(seeds & {s['observation_id'] for s in other['supports']})


def _scope_ids(mapping, projections):
    root = mapping.get('root_projection') or {}
    branch = mapping.get('branch') or {}
    trace = mapping.get('trace') or {}
    ids = {root.get('scope_id')}
    if isinstance(branch, dict):
        ids.update((branch.get('scope_id'), branch.get('source_branch_scope_id')))
        ids.update(r.get('scope_id') for r in branch.get('relation_path', []))
    elif isinstance(branch, list):
        ids.update(r.get('scope_id') for r in branch)
    ids.update(r.get('scope_id') for r in trace.get('relation_path', []))
    for step in mapping.get('transformation_path') or []:
        ids.add(step.get('scope_id'))
        ids.add(projections.get(step.get('projection_id'), {}).get('scope_id'))
    return ids - {None}



def _value_relation_ids(mapping, indices):
    trace = mapping.get('trace') or {}
    branch = mapping.get('branch') or {}
    ids = set(trace.get('value_path_relation_ids') or ())
    ids.update(r.get('relation_id') for r in trace.get('relation_path', []))
    if isinstance(branch, dict):
        ids.update(r.get('relation_id') for r in branch.get('relation_path', []))
    ids.add(mapping['source'].get('relation_id'))
    projection = mapping.get('root_projection') or {}
    ids.update((indices.get('column_usages', {}).get(u) or {}).get('relation_id')
               for u in projection.get('source_column_usage_ids', []))
    return ids - {None, ''}


def _relevant_joins(joins, path_ids):
    """Keep joins on the value path and joins that constrain the result row set.

    Close over explicit left-side dependencies of a selected join. Unrelated outer
    enrichments are not repeated for every projected attribute. This is a value
    calculation description, not a reconstruction of join multiplicity.
    """
    relevant = set(path_ids)
    selected = set()
    for i, join in enumerate(joins):
        kind = str(join.get('join_type') or '').lower()
        if kind in {'inner', 'cross', 'semi', 'anti', 'left semi', 'left anti', 'right', 'full', 'right outer', 'full outer'}:
            selected.add(i)
            if join.get('right_relation_id'):
                relevant.add(join['right_relation_id'])
    for _ in range(len(joins) + 1):
        old = len(selected), len(relevant)
        for i, join in enumerate(joins):
            if join.get('right_relation_id') in relevant or i in selected:
                selected.add(i)
                relevant.update(join.get('left_relation_ids') or ())
                if join.get('left_relation_id'):
                    relevant.add(join['left_relation_id'])
        if old == (len(selected), len(relevant)):
            break
    return [join for i, join in enumerate(joins) if i in selected]


def _effective_join_relation(join):
    projected = (join.get('effective_identifiers') or {}).get('right_relation_name') or {}
    if projected.get('status') in ('resolved', 'literal') and projected.get('effective_value'):
        return projected['effective_value']
    return join.get('right_relation_name')

def _calculation(mapping, related, facts, indices):
    root = mapping.get('root_projection') or {}
    parts = []
    if mapping['kind'] == 'constant':
        parts.append('CONSTANT')
    elif not any(_endpoint(mapping)):
        label = _source_label(mapping)
        role = mapping.get('contribution_role') or mapping.get('source_usage_role')
        if label:
            parts.append(f'UNCONFIRMED SOURCE ({role or "value role unknown"}): {label}')
        else:
            parts.append('SOURCE UNRESOLVED')
    else:
        if not _endpoint(mapping)[0]:
            parts.append('SCHEMA UNRESOLVED: ' + _source_label(mapping))
        steps = [s for m in related for s in m.get('transformation_path') or []]
        if root.get('expression_kind') == 'direct_column' and all(
                s.get('expression_kind') == 'direct_column' or s.get('transformation_kind') == 'identity' for s in steps):
            parts.append('DIRECT')
    for m in (mapping, *related):
        r = m.get('root_projection') or {}
        parts.extend(_unique([m.get('expression'), r.get('expression'),
                              *(s.get('expression') for s in m.get('transformation_path') or []
                                if s.get('output_name') != '*')]))
        branch = m.get('branch')
        if isinstance(branch, dict) and branch.get('source_branch'):
            parts.append('BRANCH: ' + branch['source_branch'])
        for step in m.get('transformation_path') or []:
            if step.get('transformation_kind') and not step.get('expression'):
                parts.append('TRANSFORM: ' + step['transformation_kind'])
        status = m.get('resolution_status')
        if status not in ('resolved', 'confirmed'):
            parts.append('STATUS: ' + (status or 'unknown'))
        identity = m.get('identity') or {}
        if identity.get('gap_kind'):
            parts.append('GAP: ' + identity['gap_kind'])
        for p in identity.get('placeholder_evidence') or []:
            if p.get('candidate_values') and identity.get('placeholder_status') != 'resolved':
                parts.append('SCHEMA CANDIDATES (not confirmed): ' + ', '.join(map(str,p['candidate_values'])))
    scope_ids = set().union(*(_scope_ids(m, indices['projections']) for m in (mapping,*related)))
    refs = facts['processing_refs']
    value_ids = set().union(*(_value_relation_ids(m, indices) for m in (mapping, *related)))
    scope_ids.update((indices.get('relations', {}).get(r) or {}).get('scope_id') for r in value_ids)
    scope_ids.discard(None)
    joins = [indices['joins'][i] for i in refs['joins'] if indices['joins'][i].get('scope_id') in scope_ids]
    for j in _relevant_joins(joins, value_ids):
        parts.append('JOIN ' + ' '.join(filter(None, (j.get('join_type'), _effective_join_relation(j), j.get('predicate')))))
    for i in refs['scopes']:
        s = indices['scopes'][i]
        if i not in scope_ids:
            continue
        for k, label in (('where_predicate','WHERE'), ('having_predicate','HAVING'),
                         ('qualify_predicate','QUALIFY'), ('group_by_clause','GROUP BY'),
                         ('order_by_clause','ORDER BY'), ('distinct_clause','DISTINCT'),
                         ('limit_clause','LIMIT'), ('offset_clause','OFFSET')):
            if s.get(k):
                parts.append(label + ': ' + _text(s[k]))
        for window in s.get('window_definitions') or []:
            parts.append('WINDOW: ' + _text(window))
    return _unique(parts)


def _gap_notes(facts):
    notes = []
    for g in [*(facts.get('gaps') or []), *(facts.get('scoped_gaps') or [])]:
        notes.append('GAP: ' + ' / '.join(filter(None, (g.get('gap_kind'), g.get('impact')))))
    for k in ('missing_projection_ids', 'missing_materialization_ids'):
        if facts.get(k):
            notes.append('GAP: ' + k)
    return sorted(set(notes))


def _observation_rows(report):
    """Collect evidenced endpoint/calculation observations; no intermediate endpoints.

    Proven projection predicates are inputs to computed values, not row-set filters.
    Other observations remain explicitly qualified in calculation.
    """
    require(report.get('schema_version') == 'aisl-s2t/v3', 'unexpected internal S2T composition')
    require(report['depth'] == 'terminal', 'S2T requires terminal sources')
    indices = {k:{r[BATCH_PROCESSING_IDS[k]]:r for r in rows} for k,rows in report['processing'].items()}
    schema, table = _relation_parts(report['target_table']['name'])
    for a in report['attributes']:
        facts = a['facts']; mappings = a['mappings']; target = (schema, table, a['target']['name'])
        origins = [m for m in mappings if m['basis'] == 'published_origin']
        others = [m for m in mappings if m['basis'] != 'published_origin']
        related = [[m for m in others if _related(o,m)] for o in origins]
        consumed = {id(m) for ms in related for m in ms}
        observations = [(o,ms) for o,ms in zip(origins,related)] + [(m,[]) for m in others if id(m) not in consumed]
        gaps = _gap_notes(facts)
        if not schema:
            gaps.append('GAP: target schema not resolved')
        rows = set()
        for m, ms in observations:
            parts = _calculation(m,ms,facts,indices)
            # A parser-proven CASE/IF projection predicate determines the
            # computed value. Keep its distinct role explicit, not a row filter.
            if m.get('contribution_role') == 'conditional_predicate':
                parts.insert(0, 'CONDITION (determines target value)' if any(_endpoint(m))
                             else 'CONDITION (not a confirmed value dependency)')
            rows.add((*target,*_endpoint(m),'\n'.join(_unique(parts+gaps))))
        if not rows:
            rows.add((*target,'','','','\n'.join(['SOURCE UNRESOLVED: '+a['source_status'],*gaps])))
        yield from sorted(rows)


def _merge_calculations(calculations):
    """Factor repeated evidence text without merging alternative paths or qualifiers."""
    variants = sorted(set(calculations))
    if len(variants) == 1:
        return variants[0]
    # Work on rendered text fragments, not SQL syntax. Each alternative retains
    # its original sequence, including branch, status, conditions and gaps.
    sequences = [v.split('\n') for v in variants]
    fragments = dict.fromkeys(part for seq in sequences for part in seq)
    numbers = {part: i for i, part in enumerate(fragments, 1)}
    lines = ['CALCULATION EVIDENCE (numbered fragments):']
    lines.extend(f'{number}: {part}' for part, number in numbers.items())
    lines.append('VARIANTS (ordered evidence references, not executable SQL):')
    lines.extend(f'VARIANT {i}: ' + ', '.join(str(numbers[part]) for part in seq)
                 for i, seq in enumerate(sequences, 1))
    return '\n'.join(lines)


def group_rows(rows):
    """Exactly one row per visible target/source key; unknown keys stay unknown.

    This is the final presentation grouping, also usable on concatenated raw
    observations. Distinct calculations are retained as separate alternatives.
    """
    groups = {}
    for row in rows:
        require(len(row) == len(S2T_COLUMNS), 'invalid S2T row width')
        key = tuple(_text(v) for v in row[:6])
        groups.setdefault(key, set()).add(_text(row[6]))
    return [(*key, _merge_calculations(calculations))
            for key, calculations in sorted(groups.items())]


def report_rows(report):
    """One row per target/replica identity, with separate calculation variants."""
    yield from group_rows(_observation_rows(report))


def safe_csv_cell(value):
    text = _text(value)
    return "'"+text if text.lstrip().startswith(('=','+','-','@')) or text.startswith(('\t','\r','\n')) else text


def render_csv(rows):
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer, lineterminator='\n')
    writer.writerow(S2T_COLUMNS)
    for row in rows:
        require(len(row) == len(S2T_COLUMNS), 'invalid S2T row width')
        writer.writerow([safe_csv_cell(v) for v in row])
    return buffer.getvalue()
