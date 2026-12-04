"""Compose already published observations; never infer or resolve SQL identities."""
from __future__ import annotations
import json
from .revision_source import require, BATCH_PROCESSING_IDS


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def without_code(value):
    # The span descriptor is evidence; the source body is not an S2T output.
    if isinstance(value, dict):
        return {k: without_code(v) for k, v in value.items() if not (k == 'text' and 'span_id' in value)}
    if isinstance(value, list):
        return [without_code(v) for v in value]
    return value


def _ordered(rows):
    return sorted(rows, key=canonical)


def _projection_map(a):
    return {p['sql_projection_id']: p for p in a['processing']['projections']}


def _origin(o, projections):
    trace = o.get('origin') or {}
    identity = o.get('source_identity') or {}
    projection = projections.get(o.get('root_projection_id'))
    constant = projection is not None and projection.get('expression_kind') == 'literal_or_constant'
    kind = ('constant' if constant and not o.get('source_relation_name') and not o.get('source_column') else
            'source_observation' if o.get('source_relation_name') else 'unresolved')
    return {'kind': kind, 'basis': 'published_origin', 'source': {
        'relation_id': trace.get('relation_id'), 'usage_id': trace.get('usage_id'),
        'relation_name': o.get('source_relation_name'), 'column': o.get('source_column')},
        'resolution_status': o.get('resolution_status'), 'identity': identity,
        'contribution_role': o.get('source_contribution_role'), 'contribution_basis': o.get('source_contribution_basis'),
        'branch': o.get('branch'), 'workflow_context_file': o.get('workflow_context_file'),
        'root_projection': projection, 'trace': trace,
        'observation_id': o['origin_id'], 'seed_id': o.get('seed_id')}


def _edge(row, kind, usages=None):
    direct = kind == 'direct_lineage'
    prefix = 'source' if direct else 'terminal'
    id_field = {'direct_lineage':'sql_direct_column_lineage_id','physical_lineage':'sql_recursive_column_lineage_id',
                'continued_lineage':'sql_producer_continued_column_lineage_id','local_lineage':'seed_id'}[kind]
    source_kind = row.get(prefix+'_kind') or row.get('terminal_source_kind')
    expr_kind = row.get('expression_kind') if direct else row.get('root_expression_kind')
    relation = row.get(prefix+'_relation_name'); column = row.get(prefix+'_column')
    relation_id = row.get(prefix+'_relation_id')
    usage_id = row.get(prefix+'_column_usage_id')
    usage_role = row.get('source_usage_role') if direct else None
    if not direct and usage_id and relation_id and column:
        usage = (usages or {}).get(usage_id)
        # Preserve the published lexical usage role, not a new value contribution.
        # Identity must match exactly; no matching by column/table spelling alone.
        if usage and usage.get('relation_id') == relation_id and usage.get('column_name') == column:
            usage_role = usage.get('usage_role')
    kind_value = ('constant' if expr_kind == 'literal_or_constant' and not relation and not column else
                  'parameter' if source_kind == 'semantic_parameter' else
                  'expression_without_column' if source_kind == 'expression_without_column' else
                  'source_observation' if relation else 'unresolved')
    return {'kind':kind_value,
            'basis':kind, 'source': {'relation_id':row.get(prefix+'_relation_id'), 'usage_id':row.get(prefix+'_column_usage_id'),
                                    'relation_name':relation,'column':column},
            'source_kind': source_kind,
            'resolution_status':row.get('direct_lineage_status') if direct else row.get('lineage_status'),
            'physical_origin_status': row.get('physical_origin_status'),
            'source_usage_role':usage_role,
            'branch':{'scope_id':row.get('source_scope_id'),'ordinal':row.get('branch_ordinal')} if direct else row.get('branch_path'),
            'expression':row.get('expression') if direct else row.get('root_expression'),
            'transformation_path':row.get('transformation_path'),
            'workflow_context_file':row.get('workflow_context_file'),
            'observation_id':row[id_field]}


def _projection_inputs(a, projections):
    """Explicit projection-to-usage links, not a reconstruction of runtime lineage."""
    usages = {u['sql_column_usage_id']:u for u in a['processing']['column_usages']}
    roots = {o['root_projection_id'] for o in a['origins'] if o.get('root_projection_id')}
    for pid in sorted(roots):
        p = projections.get(pid)
        if p is None:  # explicit missing_projection_ids retained below
            continue
        for uid in p.get('source_column_usage_ids', []):
            u = usages.get(uid)
            if u is None:
                yield {'kind':'unresolved','basis':'projection_input','observation_id':uid,'root_projection':p,
                       'source':{'usage_id':uid}, 'resolution_status':'missing_usage_evidence'}
            else:
                yield {'kind':('parameter' if u.get('resolution_status')=='semantic_parameter' else 'source_observation' if u.get('relation_name') else 'unresolved'),'basis':'projection_input','observation_id':uid,'root_projection':p,
                       'source':{'usage_id':uid,'relation_id':u.get('relation_id'),'relation_name':u.get('relation_name'), 'column':u.get('column_name')},
                       'resolution_status':u.get('resolution_status'),'source_usage_role':u.get('usage_role'),'branch':{'scope_id':u.get('scope_id')}}
        if p.get('expression_kind') == 'literal_or_constant' and not p.get('source_column_usage_ids'):
            yield {'kind':'constant','basis':'projection_input','observation_id':pid,'root_projection':p,
                   'source':{},'resolution_status':p.get('resolution_status')}


def _group(observations):
    # Exact semantic observation, including role/status/branch/trace. Keep every supporting ID.
    groups = {}
    for o in observations:
        body = {k:v for k,v in o.items() if k not in ('observation_id','seed_id')}
        key = canonical(body)
        group = groups.setdefault(key, {**body, 'supports':[]})
        support = {'observation_id':o['observation_id']}
        if o.get('seed_id') is not None:
            support['seed_id'] = o['seed_id']
        if support not in group['supports']:
            group['supports'].append(support)
    return [{**groups[k],'supports':_ordered(groups[k]['supports'])} for k in sorted(groups)]


def branch_key(mapping):
    branch = mapping.get('branch')
    if not isinstance(branch, dict) or not branch.get('source_branch_scope_id'):
        return None
    return {'workflow_context_file':mapping.get('workflow_context_file'),
            'scope_id':branch['source_branch_scope_id'], 'ordinal':branch.get('source_branch_ordinal'),
            'name':branch.get('source_branch'), 'branch_relation_id':branch.get('branch_relation_id'),
            'branch_relation_name':branch.get('branch_relation_name')}


def branch_drivers(attributes, *, complete_table):
    groups = {}
    for a in attributes:
        for mapping in a['mappings']:
            if mapping['basis'] != 'published_origin':
                continue
            branch = branch_key(mapping)
            if branch is None:
                continue
            row = groups.setdefault(canonical(branch), {'branch':branch,'candidates':{}})
            identity = mapping.get('identity') or {}
            source = mapping['source']
            if (mapping['branch'].get('source_relation_role') != 'driver_path' or
                not identity.get('terminal_field_identity_resolved') or not source.get('relation_id') or
                not source.get('relation_name') or (mapping.get('trace') or {}).get('terminal_semantic_role') in
                ('internal_intermediate','external_or_shared_intermediate')):
                continue
            endpoint = {k:source[k] for k in ('relation_id','relation_name')}
            candidate = row['candidates'].setdefault(canonical(endpoint), {**endpoint,'statuses':set(),'origin_ids':set()})
            candidate['statuses'].add(mapping.get('resolution_status') or 'not_observed')
            candidate['origin_ids'].update(s['observation_id'] for s in mapping['supports'])
    result = []
    for k in sorted(groups):
        g = groups[k]
        candidates = [{**c,'statuses':sorted(c['statuses']),'origin_ids':sorted(c['origin_ids'])} for c in sorted(g['candidates'].values(),key=lambda c:(c['relation_id'],c['relation_name']))]
        result.append({'branch':g['branch'],'coverage':'complete_table' if complete_table else 'selected_attributes',
                       'status':'unique_observed_candidate' if len(candidates)==1 else 'ambiguous' if candidates else 'not_observed',
                       'candidates':candidates})
    return result


def _pool_workflow_sql_context(table_context, shared):
    """Store exact file contexts and parameters once in the existing report pool.

    This is presentation only: retain ordered occurrences at each original owner.
    No name matching, parameter evaluation, or merging of distinct identities.
    """
    def pool(owner, collection):
        if collection not in owner:
            return owner
        ref_key = collection + '_refs'
        require(ref_key not in owner, 'duplicate context reference representation: ' + collection)
        rows = owner[collection]
        require(isinstance(rows, list), 'expected context list: ' + collection)
        refs = []
        for row in rows:
            key = row.get(BATCH_PROCESSING_IDS[collection])
            require(isinstance(key, str) and key, 'missing context identity: ' + collection)
            require(key not in shared[collection] or shared[collection][key] == row,
                    'conflicting processing fact: ' + collection)
            shared[collection][key] = row
            refs.append(key)
        return {**{k:v for k,v in owner.items() if k != collection}, ref_key:refs}

    def sql_context(context):
        return pool(pool(context, 'file_contexts'), 'parameters')

    result = dict(table_context)
    if 'processing' in result:
        result['processing'] = sql_context(result['processing'])
    workflow = result.get('workflow_context')
    if workflow is not None:
        result['workflow_context'] = {**workflow, 'workflows':[
            {**w, 'sql_context':sql_context(w['sql_context'])} if w.get('sql_context') is not None else w
            for w in workflow['workflows']]}
    # All full file-context identities have now been checked. Normalize their
    # nested parameters only once, without mutating input facts.
    for key, row in shared['file_contexts'].items():
        shared['file_contexts'][key] = pool(row, 'parameters')
    return result


def build_s2t(table, attributes, *, depth='terminal'):
    require(depth in ('direct','terminal'), 'unsupported depth')
    out = []
    shared = {k: {} for k in BATCH_PROCESSING_IDS}
    for a in sorted(attributes, key=lambda a:a['attribute']['attribute_id']):
        projections = _projection_map(a)
        if depth == 'terminal':
            observations = [_origin(o,projections) for o in a['origins']]
            # Keep source-local and physical/continued observations separate;
            # they are not asserted equivalent to an origin or to each other.
            usages = {u['sql_column_usage_id']:u for u in a['processing']['column_usages']}
            for k in ('local_lineage','physical_lineage','continued_lineage'):
                observations.extend(_edge(row,k,usages) for row in a[k])
        else:
            observations = [_edge(row,'direct_lineage') for row in a['direct_lineage']]
            observations.extend(_projection_inputs(a, projections))
        facts = {k:v for k,v in a.items() if k not in ('attribute','enrichment','workflow_context','processing','gap_code_links')}
        refs = {}
        for k, rows in {**a['processing'], 'gap_code_links':a['gap_code_links']}.items():
            refs[k] = []
            for row in rows:
                key = row[BATCH_PROCESSING_IDS[k]]
                require(key not in shared[k] or shared[k][key] == row, 'conflicting processing fact: ' + k)
                shared[k][key] = row
                refs[k].append(key)
        facts['processing_refs'] = refs
        out.append({'target':a['attribute'], 'mappings':_group(observations),
                    'source_status':'observations_available' if observations else 'no_observation_at_requested_depth',
                    'facts':facts})
    table_context = _pool_workflow_sql_context(
        {k:v for k,v in table.items() if k not in ('schema_version','system_id','revision_id','table','enrichment','attribute_page')}, shared)
    return without_code({'schema_version':'aisl-s2t/v3','system_id':table['system_id'], 'revision_id':table['revision_id'],
                         'depth':depth,'target_table':table['table'],
                         'table_context':table_context,
                         'processing':{k:[rows[i] for i in sorted(rows)] for k,rows in shared.items()},
                         'branch_drivers':branch_drivers(out,complete_table=len(out)==table['attribute_count']),
                         'selected_attribute_count':len(out),'attributes':out})
