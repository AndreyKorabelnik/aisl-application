"""Bounded, exact revision-pinned REST transport. No SDK or storage access."""
from __future__ import annotations

import json
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import URLError


class RevisionSourceError(ValueError):
    pass


PROCESSING_IDS = {
    'scopes': 'sql_select_scope_id', 'joins': 'sql_join_edge_id',
    'statements': 'sql_statement_id', 'parameters': 'sql_placeholder_binding_resolution_id',
    'relations': 'sql_relation_id', 'column_usages': 'sql_column_usage_id',
    'projections': 'sql_projection_id',
    'gap_source_spans': 'span_id', 'unbound_placeholders': 'sql_semantic_placeholder_id',
}
BATCH_PROCESSING_IDS = {**PROCESSING_IDS, 'gap_code_links': 'link_id'}


def require(condition, message):
    if not condition:
        raise RevisionSourceError(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RestReader:
    def __init__(self, base_url, system_id, revision_id, *, token=None, timeout=90):
        u = urlsplit(base_url)
        require(u.scheme in ('http', 'https') and u.hostname and not (u.username or u.password or u.query or u.fragment), 'invalid server URL')
        require(all(isinstance(x, str) and x.strip() for x in (system_id, revision_id)), 'explicit system and revision required')
        require(timeout > 0, 'timeout must be positive')
        self.system_id, self.revision_id = system_id, revision_id
        self.url = base_url.rstrip('/') + '/api/knowledge/v1/datamart-processing'
        self.headers = {'Accept': 'application/json'}
        if token:
            self.headers['Authorization'] = 'Bearer ' + token
        self.timeout = timeout
        self.opener = build_opener(NoRedirect())
        self.requests = 0
        self.response_bytes = 0

    def get(self, path, **params):
        return self._request(path, None, params)

    def post(self, path, body):
        return self._request(path, body, {})

    def _request(self, path, body, params):
        headers = self.headers if body is None else {**self.headers, 'Content-Type': 'application/json'}
        req = Request(self.url + path + '?' + urlencode({**params, 'system_id': self.system_id, 'revision_id': self.revision_id}),
                      headers=headers, data=None if body is None else json.dumps(body).encode())
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                raw = response.read()
        except URLError as exc:
            raise RevisionSourceError('Knowledge API request failed: ' + str(exc)) from exc
        self.requests += 1
        self.response_bytes += len(raw)
        result = json.loads(raw)
        require(isinstance(result, dict) and result.get('schema_version') == 'knowledge_api/v1', 'unexpected API schema')
        require(result.get('system_id') == self.system_id and result.get('revision_id') == self.revision_id, 'response pin mismatch')
        return result


def _index(rows, id_field):
    require(isinstance(rows, list), 'expected list: ' + id_field)
    out = {}
    for row in rows:
        key = row.get(id_field)
        require(isinstance(key, str) and key and key not in out, 'missing or duplicate identity: ' + id_field)
        out[key] = row
    return out


LINEAGE_IDS = {
    'origins': 'origin_id', 'local_lineage': 'seed_id',
    'physical_lineage': 'sql_recursive_column_lineage_id',
    'continued_lineage': 'sql_producer_continued_column_lineage_id',
    'direct_lineage': 'sql_direct_column_lineage_id',
}


def _merge_rows(destination, rows, key_field):
    for key, row in _index(rows, key_field).items():
        require(key not in destination or destination[key] == row, 'conflicting processing identity: ' + key_field)
        destination[key] = row


def _lineage_rows(page):
    """Expand exact page-local repeated details, without interpreting facts."""
    from copy import deepcopy
    shared = page['shared_details']
    used = set()
    for group in page['lineage']:
        kind = group['kind']
        require(kind in LINEAGE_IDS and bool(group['observations']), 'invalid lineage group')
        body = deepcopy(group['facts'])
        refs = group['detail_refs']
        for path, ref in sorted(refs.items(), key=lambda item: ('.' in item[0], item[0])):
            require(ref in shared, 'unknown lineage detail reference')
            used.add(ref)
            if path in ('origin.relation_path', 'branch.relation_path'):
                parent = body.get(path.split('.')[0])
                require(isinstance(parent, dict) and 'relation_path' not in parent, 'invalid lineage path reference')
                parent['relation_path'] = deepcopy(shared[ref])
            else:
                require(path in ('origin','branch','source_identity','evidence','branch_path','transformation_path') and path not in body, 'invalid lineage detail field')
                body[path] = deepcopy(shared[ref])
        id_field = LINEAGE_IDS[kind]
        require(id_field not in body and (kind != 'origins' or 'origin_ordinal' not in body), 'duplicate lineage identity field')
        for obs in group['observations']:
            row = {**body, id_field: obs['id']}
            if kind == 'origins':
                require(type(obs['ordinal']) is int and obs['ordinal'] >= 0, 'invalid origin ordinal')
                row['origin_ordinal'] = obs['ordinal']
            yield kind, row
    require(used == set(shared), 'unreferenced lineage detail')


def load_attribute(reader, attribute, *, lineage_limit=500, initial_page=None, initial_limit=50):
    """Read the single public contract and compose complete internal facts."""
    path = '/attributes/' + quote(attribute['attribute_id'], safe='')
    rows = {k: {} for k in LINEAGE_IDS}
    context = {k: {} for k in BATCH_PROCESSING_IDS}
    materializations, missing_projection_ids, missing_materialization_ids = {}, set(), set()
    common = None
    offset, total = 0, None
    while True:
        limit = initial_limit if offset == 0 and initial_page is not None else lineage_limit
        page = initial_page if offset == 0 and initial_page is not None else reader.get(path, lineage_offset=offset, lineage_limit=limit)
        require(page.get('schema_version') == 'knowledge_api/v1' and page.get('system_id') == reader.system_id and page.get('revision_id') == reader.revision_id, 'attribute response pin mismatch')
        require(page['attribute'] == attribute, 'attribute identity mismatch')
        require(not ({'context_selection', 'processing', 'origins', 'local_lineage'} & page.keys()) and 'workflows' not in (page['workflow_context'] or {}), 'unexpected legacy embedded context')
        meta = page['lineage_page']; groups = page['lineage']
        require(all(type(meta[k]) is int and meta[k] >= 0 for k in ('offset','limit','returned','total')), 'invalid lineage page metadata')
        require(meta['offset'] == offset and meta['limit'] == limit and meta['returned'] == len(groups) <= limit, 'lineage page offset/count mismatch')
        require(total is None or total == meta['total'], 'lineage total changed')
        total = meta['total']
        context_fields = ('sql_context','code','materializations','scoped_gaps','gaps','missing_projection_ids',
                          'missing_materialization_ids','evidence_refs','workflow_context')
        require(page.get('context_included') is (offset == 0), 'invalid attribute context placement')
        require(all((page[k] is not None) == (offset == 0) for k in context_fields), 'missing or repeated attribute context')
        if offset == 0:
            common = {k:page[k] for k in ('attribute','workflow_context','gaps','scoped_gaps','evidence_refs')}
        for kind, row in _lineage_rows(page):
            key = row[LINEAGE_IDS[kind]]
            require(isinstance(key, str) and key and key not in rows[kind], 'missing or duplicate lineage observation')
            rows[kind][key] = row
        if offset == 0:
            processing = page['sql_context']
            require(set(processing) == set(PROCESSING_IDS)-{'gap_source_spans'}, 'unexpected SQL context collections')
            spans, links = page['code']['spans'], page['code']['links']
            require({l['span_id'] for l in links if l['span_id']} == {s['span_id'] for s in spans}, 'invalid gap code references')
            for k, values in {**processing, 'gap_source_spans':spans, 'gap_code_links':links}.items():
                _merge_rows(context[k], values, BATCH_PROCESSING_IDS[k])
            _merge_rows(materializations, page['materializations'], 'materialization_id')
            missing_projection_ids.update(page['missing_projection_ids'])
            missing_materialization_ids.update(page['missing_materialization_ids'])
        offset += len(groups)
        require(offset <= total, 'lineage page overflow')
        more = offset < total
        require(meta['has_more'] is more and meta['next_offset'] == (offset if more else None), 'invalid lineage continuation')
        if not more:
            break
        require(bool(groups), 'lineage pagination stopped before total')
    # This is the application's internal composition, not a legacy REST reader.
    return {k:v for k,v in common.items() if k != 'workflow_context'} | {
        k:list(values.values()) for k,values in rows.items()} | {
        'processing':{k:list(context[k].values()) for k in PROCESSING_IDS},
        'gap_code_links':list(context['gap_code_links'].values()),
        'materializations':list(materializations.values()),
        'missing_projection_ids':sorted(missing_projection_ids),
        'missing_materialization_ids':sorted(missing_materialization_ids),
    }


def load_table(reader, table_id, attribute_ids=(), *, page_size=20):
    require(isinstance(table_id, str) and table_id.strip(), 'explicit table ID required')
    require(type(page_size) is int and 1 <= page_size <= 100, 'page size must be 1..100')
    chosen = set(attribute_ids)
    require(len(chosen) == len(attribute_ids), 'duplicate selected attribute ID')
    catalogue = {}
    first = None
    total = None
    path = '/tables/' + quote(table_id, safe='')
    while True:
        x = reader.get(path, attribute_offset=len(catalogue), attribute_limit=page_size)
        require(x['table']['table_id'] == table_id, 'table identity mismatch')
        require('processing' not in x and 'workflows' not in x['workflow_context'], 'unexpected embedded context')
        common = {k: v for k, v in x.items() if k not in ('attributes','attribute_page')}
        require(first is None or common == first, 'table/workflow evidence changed between pages')
        first = common
        p, items = x['attribute_page'], x['attributes']
        require(all(type(p[k]) is int and p[k] >= 0 for k in ('offset','limit','returned','total')), 'invalid page metadata')
        require(p['offset'] == len(catalogue) and p['limit'] == page_size and p['returned'] == len(items) <= page_size, 'page offset/count mismatch')
        require(p['total'] == x['attribute_count'] and (total is None or total == p['total']), 'page total changed')
        total = p['total']
        for target in items:
            aid = target['attribute_id']
            require(target['table_id'] == table_id and target['repo_id'] == x['table']['repo_id'], 'attribute owner mismatch')
            require(isinstance(aid, str) and aid and aid not in catalogue, 'duplicate or missing attribute identity')
            catalogue[aid] = target
        require(len(catalogue) <= total, 'page overflow')
        if len(catalogue) == total:
            break
        require(bool(items), 'pagination stopped before total')
    require(chosen <= catalogue.keys(), 'selected attribute not in table: ' + ', '.join(sorted(chosen - catalogue.keys())))
    attributes = []
    shared_facts = {k: {} for k in BATCH_PROCESSING_IDS}
    ids = sorted(chosen or catalogue.keys())
    for start in range(0, len(ids), 20):
        chunk = ids[start:start+20]
        batch = reader.post('/attributes/query', {'attribute_ids':chunk, 'lineage_limit':50})
        pages = batch.get('items')
        require(isinstance(pages,list) and len(pages)==len(chunk), 'attribute batch count mismatch')
        for aid, page in zip(chunk,pages):
            item = load_attribute(reader,catalogue[aid],initial_page=page,initial_limit=50)
            for k, values in {**item['processing'], 'gap_code_links':item['gap_code_links']}.items():
                _merge_rows(shared_facts[k], values, BATCH_PROCESSING_IDS[k])
            attributes.append(item)
    return first, attributes
