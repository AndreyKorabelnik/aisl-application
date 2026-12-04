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
    'projections': 'sql_projection_id', 'file_contexts': 'file_context_id',
    'gap_source_spans': 'span_id',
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
        self.url = base_url.rstrip('/') + '/api/knowledge/v1/systems/' + quote(system_id, safe='') + '/datamart-processing'
        self.headers = {'Accept': 'application/json'}
        if token:
            self.headers['Authorization'] = 'Bearer ' + token
        self.timeout = timeout
        self.opener = build_opener(NoRedirect())
        self.requests = 0
        self.response_bytes = 0

    def get(self, path, **params):
        req = Request(self.url + path + '?' + urlencode({'revision_id': self.revision_id, **params}), headers=self.headers)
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


def expand_processing(items, processing):
    require(set(processing) == set(BATCH_PROCESSING_IDS), 'unexpected processing collections')
    indices = {k: _index(processing[k], field) for k, field in BATCH_PROCESSING_IDS.items()}
    for item in items:
        refs = item['processing_refs']
        require(set(refs) == set(indices), 'unexpected processing references')
        expanded = {}
        for k, index in indices.items():
            keys = refs[k]
            require(isinstance(keys, list) and all(isinstance(x, str) for x in keys), 'invalid reference list: ' + k)
            require(len(keys) == len(set(keys)) and set(keys) <= index.keys(), 'duplicate or missing processing reference: ' + k)
            expanded[k] = [index[key] for key in keys]
        require('gap_code_links' not in item, 'duplicate gap-code link representation')
        links = expanded.pop('gap_code_links')
        yield {**{k: v for k, v in item.items() if k != 'processing_refs'}, 'processing': expanded, 'gap_code_links': links}


def load_table(reader, table_id, attribute_ids=(), *, page_size=20):
    require(isinstance(table_id, str) and table_id.strip(), 'explicit table ID required')
    require(type(page_size) is int and 1 <= page_size <= 100, 'page size must be 1..100')
    chosen = set(attribute_ids)
    require(len(chosen) == len(attribute_ids), 'duplicate selected attribute ID')
    attributes = {}
    shared_facts = {k: {} for k in BATCH_PROCESSING_IDS}
    first = None
    total = None
    path = '/tables/' + quote(table_id, safe='')
    while True:
        x = reader.get(path, attribute_offset=len(attributes), attribute_limit=page_size)
        require(x['table']['table_id'] == table_id, 'table identity mismatch')
        # Enrichment is mutable and deliberately not used by deterministic S2T.
        common = {k: v for k, v in x.items() if k not in ('attribute_page', 'enrichment')}
        require(first is None or common == first, 'table/workflow evidence changed between pages')
        first = common
        batch = x['attribute_page']
        p = batch['page']
        items = batch['items']
        require(all(type(p[k]) is int and p[k] >= 0 for k in ('offset','limit','returned','total')), 'invalid page metadata')
        require(p['offset'] == len(attributes) and p['limit'] == page_size and p['returned'] == len(items) <= page_size, 'page offset/count mismatch')
        require(p['total'] == x['attribute_count'] and (total is None or total == p['total']), 'page total changed')
        total = p['total']
        for a in expand_processing(items, batch['processing']):
            for k, rows in {**a['processing'], 'gap_code_links':a['gap_code_links']}.items():
                for row in rows:
                    key = row[BATCH_PROCESSING_IDS[k]]
                    require(key not in shared_facts[k] or shared_facts[k][key] == row, 'conflicting processing identity across pages: ' + k)
                    shared_facts[k][key] = row
            target = a['attribute']
            aid = target['attribute_id']
            require(target['table_id'] == table_id and target['repo_id'] == x['table']['repo_id'], 'attribute owner mismatch')
            require(isinstance(aid, str) and aid and aid not in attributes, 'duplicate or missing attribute identity')
            attributes[aid] = {k:v for k,v in a.items() if k != 'enrichment'}
        require(len(attributes) <= total, 'page overflow')
        if len(attributes) == total:
            break
        require(bool(items), 'pagination stopped before total')
    require(chosen <= attributes.keys(), 'selected attribute not in table: ' + ', '.join(sorted(chosen - attributes.keys())))
    return first, [attributes[k] for k in sorted(attributes) if not chosen or k in chosen]
