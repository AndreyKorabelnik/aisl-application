import copy
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit, parse_qs
import pytest
from aisl_s2t.builder import build_s2t, canonical
from aisl_s2t.revision_source import RestReader, RevisionSourceError, PROCESSING_IDS, BATCH_PROCESSING_IDS, LINEAGE_IDS, load_attribute, load_table
from aisl_s2t.cli import main


def processing():
    return {k: [] for k in PROCESSING_IDS}


def attr(aid='a', table='t'):
    proc=processing()
    proc['projections']=[{'sql_projection_id':'p','expression':'NULL AS a','expression_kind':'literal_or_constant','source_column_usage_ids':[],'resolution_status':'resolved'}]
    proc['unbound_placeholders']=[{'sql_semantic_placeholder_id':'placeholder','placeholder':'fragment'}]
    proc['gap_source_spans']=[{'span_id':'span','file':'a.sql','line_start':1,'line_end':1,'text':'raw code body','text_sha256':'test'}]
    origin={'origin_id':'o1','origin_ordinal':0,'seed_id':'s','root_projection_id':'p','origin':None,'source_relation_name':None,'source_column':None,'resolution_status':'unresolved','source_identity':{'gap_kind':'ultimate_source_unresolved'}}
    return {'attribute':{'attribute_id':aid,'table_id':table,'repo_id':'repo','name':aid}, 'origins':[origin],
            'direct_lineage':[],'physical_lineage':[],'continued_lineage':[],'local_lineage':[], 'gaps':[], 'scoped_gaps':[],
            'gap_code_links':[{'link_id':'link','span_id':'span','owner_id':'o1'}], 'materializations':[],
            'missing_projection_ids':[], 'missing_materialization_ids':[], 'evidence_refs':[], 'processing':proc}


def response(attrs, offset, limit):
    batch=copy.deepcopy([a['attribute'] for a in attrs[offset:offset+limit]])
    return {'schema_version':'knowledge_api/v1','system_id':'sys','revision_id':'rev','table':{'table_id':'t','repo_id':'repo','name':'T'},'workflow_context':{'links':[]},'attribute_count':len(attrs),'attributes':batch,'attribute_page':{'offset':offset,'limit':limit,'total':len(attrs),'returned':len(batch)}}



def attribute_response(a,offset,limit):
    a=copy.deepcopy(a)
    groups=[]
    for kind,id_field in LINEAGE_IDS.items():
        for row in a.pop(kind):
            observation={'id':row.pop(id_field),'ordinal':row.pop('origin_ordinal',None)}
            groups.append({'kind':kind,'observations':[observation],'facts':row,'detail_refs':{}})
    selected=groups[offset:offset+limit]; end=offset+len(selected)
    context=a.pop('processing'); spans=context.pop('gap_source_spans')
    links=a.pop('gap_code_links')
    page={**a,'schema_version':'knowledge_api/v1','system_id':'sys','revision_id':'rev','workflow_context':{'links':[]},
            'lineage':selected,'shared_details':{},'sql_context':context,'code':{'links':links,'spans':spans},'context_included':offset==0,
            'lineage_page':{'offset':offset,'limit':limit,'total':len(groups),'returned':len(selected),'has_more':end<len(groups),'next_offset':end if end<len(groups) else None}}
    if offset:
        for k in ('sql_context','code','materializations','scoped_gaps','gaps','missing_projection_ids','missing_materialization_ids','evidence_refs','workflow_context'):
            page[k]=None
    return page


@pytest.fixture
def api():
    attrs=[attr('a'),attr('b'),attr('c')];requests=[];mutate=[lambda r:r]
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path);u=urlsplit(self.path);q=parse_qs(u.query)
            assert q['revision_id']==['rev'] and q['system_id']==['sys']
            if u.path.endswith('/tables/t'):
                payload=response(attrs,int(q['attribute_offset'][0]),int(q['attribute_limit'][0]))
            else:
                assert 'view' not in q and '/attributes/' in u.path
                a=next(x for x in attrs if x['attribute']['attribute_id']==u.path.rsplit('/',1)[1])
                payload=attribute_response(a,int(q['lineage_offset'][0]),int(q['lineage_limit'][0]))
            payload=mutate[0](payload)
            raw=json.dumps(payload).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(raw)
        def do_POST(self):
            requests.append(self.path);u=urlsplit(self.path);q=parse_qs(u.query)
            assert q['revision_id']==['rev'] and q['system_id']==['sys'] and u.path.endswith('/attributes/query')
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            items=[mutate[0](attribute_response(next(x for x in attrs if x['attribute']['attribute_id']==aid),0,body['lineage_limit'])) for aid in body['attribute_ids']]
            raw=json.dumps({'schema_version':'knowledge_api/v1','system_id':'sys','revision_id':'rev','items':items}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f'http://127.0.0.1:{server.server_port}',requests,attrs,mutate
    finally:server.shutdown();server.server_close();thread.join()


def test_http_pagination_and_selection(api):
    url,requests,attrs,_=api;r=RestReader(url,'sys','rev');t,a=load_table(r,'t',['b'],page_size=1)
    assert a==[attrs[1]] and len(requests)==4 and r.requests==4 and r.response_bytes>0
    assert build_s2t(t,a)['selected_attribute_count']==1


@pytest.mark.parametrize('bad', ['revision','table','owner','duplicate_id','wrong_offset','bad_total','empty_page','changed_workflow','embedded_processing','embedded_workflow','attribute_pin','attribute_identity','duplicate_fact','missing_fact_identity','missing_collection'])
def test_fail_closed(api,bad):
    url,_,_,mutate=api
    def corrupt(x):
        if 'attribute_page' in x:
            p=x['attribute_page'];a=x['attributes'][0]
            if bad=='revision':x['revision_id']='wrong'
            elif bad=='table':x['table']['table_id']='wrong'
            elif bad=='owner':a['table_id']='wrong'
            elif bad=='duplicate_id':a['attribute_id']='a'
            elif bad=='wrong_offset':p['offset']+=1
            elif bad=='bad_total':p['total']+=1
            elif bad=='empty_page':x['attributes']=[];p['returned']=0
            elif bad=='changed_workflow' and p['offset']:x['workflow_context']['links']=['new']
            elif bad=='embedded_processing':x['processing']={}
            elif bad=='embedded_workflow':x['workflow_context']['workflows']=[]
        else:
            if bad=='attribute_pin':x['revision_id']='wrong'
            elif bad=='attribute_identity':x['attribute']['name']='wrong'
            elif bad=='duplicate_fact':x['sql_context']['projections']*=2
            elif bad=='missing_fact_identity':x['sql_context']['projections'][0].pop('sql_projection_id')
            elif bad=='missing_collection':x['sql_context'].pop('unbound_placeholders')
        return x
    mutate[0]=corrupt
    with pytest.raises(RevisionSourceError):load_table(RestReader(url,'sys','rev'),'t',page_size=1)


def test_missing_selection(api):
    with pytest.raises(RevisionSourceError,match='selected attribute'):load_table(RestReader(api[0],'sys','rev'),'t',['missing'])


def test_cli_atomic_and_repeatable(api,tmp_path):
    import csv, io
    from aisl_s2t.presentation import S2T_COLUMNS
    path=tmp_path/'s2t.csv';args=['build','--base-url',api[0],'--system-id','sys','--revision-id','rev','--table-id','t','--output',str(path),'--page-size','1']
    assert main(args)==0;first=path.read_bytes();assert main(args)==0 and path.read_bytes()==first
    rows=list(csv.reader(io.StringIO(first.decode())));assert tuple(rows[0])==S2T_COLUMNS and len(rows)==4
    assert all(len(r)==7 and r[3:6]==['','',''] and 'CONSTANT' in r[6] and 'NULL AS a' in r[6] for r in rows[1:])
    assert b'raw code body' not in first and b'text_sha256' not in first
    assert main(args+['--attribute-id','missing'])==2 and path.read_bytes()==first
    assert list(tmp_path.iterdir())==[path]


def test_role_branch_and_identity_grouping():
    a=attr();base=a['origins'][0];base.update({'source_relation_name':'${schema}.T','source_column':'x','resolution_status':'partial','source_identity':{'placeholder_status':'partial'},'origin':{'relation_id':'r','usage_id':'u'},'source_contribution_role':'projection_value','branch':{'source_branch_scope_id':'s1'}})
    duplicate={**base,'origin_id':'o2'};predicate={**base,'origin_id':'o3','source_contribution_role':'conditional_predicate'};branch={**base,'origin_id':'o4','branch':{'source_branch_scope_id':'s2'}}
    a['origins']=[base,duplicate,predicate,branch];r=build_s2t(response([a],0,1),[a])['attributes'][0];assert len(r['mappings'])==3;assert sorted(len(m['supports']) for m in r['mappings'])==[1,1,2];assert all(m['source']['relation_name']=='${schema}.T' and m['resolution_status']=='partial' for m in r['mappings'])
    a['origins'].reverse();assert canonical(build_s2t(response([a],0,1),[a])['attributes'][0]['mappings'])==canonical(r['mappings'])


def test_direct_terminal_physical_separation():
    a=attr();a['origins']=[];a['direct_lineage']=[{'sql_direct_column_lineage_id':'direct','source_relation_id':'r1','source_column_usage_id':'u1','source_column':'x','source_relation_name':'intermediate','direct_lineage_status':'confirmed'}];a['physical_lineage']=[{'sql_recursive_column_lineage_id':'physical','terminal_relation_id':'r2','terminal_column':'x','terminal_relation_name':'upstream','lineage_status':'partial'}];a['continued_lineage']=[{'sql_producer_continued_column_lineage_id':'continued','terminal_relation_id':'r3','terminal_column':'y','terminal_relation_name':'external','lineage_status':'confirmed'}];t=response([a],0,1)
    d=build_s2t(t,[a],depth='direct')['attributes'][0]['mappings'];assert len(d)==1 and d[0]['source']['relation_id']=='r1'
    terminal=build_s2t(t,[a])['attributes'][0]['mappings'];assert {m['basis'] for m in terminal}=={'physical_lineage','continued_lineage'};assert {m['source']['relation_id']:m['resolution_status'] for m in terminal}=={'r2':'partial','r3':'confirmed'}


def test_unobserved_is_not_absent():
    a=attr();a['origins']=[];r=build_s2t(response([a],0,1),[a])['attributes'][0];assert r['mappings']==[] and r['source_status']=='no_observation_at_requested_depth'


def external_origin(a, *, relation='replica.source', column='x', role='projection_value', status='resolved', placeholder='resolved', terminal='external_source', branch='branch_1'):
    a['processing']['projections'][0].update(expression='CAST(x AS BIGINT) AS a',expression_kind='expression',scope_id='scope')
    return {**a['origins'][0], 'source_relation_name':relation, 'source_column':column,
            'source_identity':{'terminal_field_identity_resolved':True,'placeholder_status':placeholder},
            'origin':{'relation_id':'r','usage_id':'u','terminal_semantic_role':terminal,'terminal_classification_status':'confirmed'},
            'resolution_status':status,'source_contribution_role':role,
            'branch':{'source_branch_scope_id':'scope','source_branch':branch}}


def test_seven_column_projection_preserves_value_and_conditions():
    from aisl_s2t.presentation import report_rows
    a=attr();a['origins']=[external_origin(a)]
    a['processing']['scopes']=[{'sql_select_scope_id':'scope','where_predicate':'active=1','group_by_clause':'x'}]
    a['processing']['joins']=[{'sql_join_edge_id':'j','scope_id':'scope','join_type':'left','right_relation_id':'r','right_relation_name':'ref','predicate':'x=ref.id'}]
    t=response([a],0,1);t['table']['name']='dm.target';r=list(report_rows(build_s2t(t,[a])))
    assert len(r)==1 and r[0][:6]==('dm','target','a','replica','source','x')
    for value in ('CAST(x AS BIGINT) AS a','BRANCH: branch_1','WHERE: active=1','GROUP BY: x','JOIN left ref x=ref.id'):
        assert value in r[0][6]


@pytest.mark.parametrize('changes', [dict(role='conditional_predicate'),dict(role=None),dict(terminal='internal_intermediate'),dict(status='ambiguous')])
def test_unconfirmed_sources_do_not_become_replica_fields(changes):
    from aisl_s2t.presentation import report_rows
    a=attr();a['origins']=[external_origin(a,**changes)]
    row,=report_rows(build_s2t(response([a],0,1),[a]))
    assert row[3:6]==('','','') and 'UNCONFIRMED SOURCE' in row[6] and 'source.x' in row[6]
    if changes.get('role')=='conditional_predicate': assert 'not a confirmed value dependency' in row[6]


def test_partial_schema_retains_known_table_and_field():
    from aisl_s2t.presentation import report_rows
    a=attr();a['origins']=[external_origin(a,placeholder='partial',relation='${schema}.source',status='partial')]
    row,=report_rows(build_s2t(response([a],0,1),[a]))
    assert row[3:6]==('','source','x') and 'SCHEMA UNRESOLVED: ${schema}.source.x' in row[6]


def test_exact_seed_usage_link_and_multiple_branches():
    from aisl_s2t.presentation import report_rows
    a=attr();origin=external_origin(a);a['origins']=[origin,{**origin,'origin_id':'o2','branch':{**origin['branch'],'source_branch':'branch_2'}}]
    a['local_lineage']=[{'seed_id':'s','terminal_column_usage_id':'u','terminal_relation_id':'r','terminal_relation_name':'${schema}.source','terminal_column':'x','lineage_status':'confirmed','transformation_path':[{'expression':'COALESCE(x,0)'}]},
                        {'seed_id':'different','terminal_column_usage_id':'other','terminal_relation_id':'r','terminal_relation_name':'intermediate','terminal_column':'x','lineage_status':'partial'}]
    rows=list(report_rows(build_s2t(response([a],0,1),[a])));assert len(rows)==2
    confirmed,=[r for r in rows if r[3]]
    assert confirmed[6].count('COALESCE(x,0)')==1
    assert 'branch_1' in confirmed[6] and 'branch_2' in confirmed[6]
    assert 'VARIANT 1:' in confirmed[6] and 'VARIANT 2:' in confirmed[6]
    assert any(not r[3] and 'intermediate.x' in r[6] for r in rows)


def test_parameter_and_expression_without_source():
    a=attr();a['origins']=[];a['direct_lineage']=[{'sql_direct_column_lineage_id':'a','source_kind':'semantic_parameter','source_column':'$parameter','direct_lineage_status':'inferred_target'}, {'sql_direct_column_lineage_id':'b','source_kind':'expression_without_column','expression':'CURRENT_TIMESTAMP()','direct_lineage_status':'inferred_target'}]
    report=build_s2t(response([a],0,1),[a],depth='direct');assert {x['kind'] for x in report['attributes'][0]['mappings']}=={'parameter','expression_without_column'}


def test_csv_formula_escape():
    from aisl_s2t.presentation import safe_csv_cell
    assert safe_csv_cell('=SUM(1,2)')=="'=SUM(1,2)" and safe_csv_cell('  @X')=="'  @X" and safe_csv_cell('normal')=='normal'



def test_branch_driver_scope():
    from aisl_s2t.builder import branch_drivers
    m={'basis':'published_origin','branch':{'source_branch_scope_id':'s','source_relation_role':'driver_path'},'identity':{'terminal_field_identity_resolved':True},'source':{'relation_id':'r','relation_name':'T'},'supports':[{'observation_id':'o'}],'resolution_status':'partial'}
    a={'mappings':[m]};result=branch_drivers([a],complete_table=False);assert result[0]['coverage']=='selected_attributes' and result[0]['status']=='unique_observed_candidate' and result[0]['candidates'][0]['statuses']==['partial']
    b={**m,'source':{'relation_id':'r2','relation_name':'T'},'supports':[{'observation_id':'o2'}]};assert branch_drivers([a,{'mappings':[b]}],complete_table=True)[0]['status']=='ambiguous'


def test_shared_gap_link_round_trip(api):
    t, attrs = load_table(RestReader(api[0], 'sys', 'rev'), 't', page_size=1)
    report=build_s2t(t,attrs)
    assert report['schema_version']=='aisl-s2t/v3'
    links=report['processing']['gap_code_links']
    assert len(links)==1
    assert all('gap_code_links' not in a['facts'] and a['facts']['processing_refs']['gap_code_links']==['link'] for a in report['attributes'])
    assert all(a['gap_code_links']==links for a in attrs)

def test_conflicting_gap_identity_across_pages(api):
    url,_,_,mutate=api
    def corrupt(x):
        if 'attribute' in x and x['attribute']['attribute_id']=='b':
            x['code']['links'][0]['owner_id']='other'
        return x
    mutate[0]=corrupt
    with pytest.raises(RevisionSourceError,match='conflicting processing identity'):
        load_table(RestReader(url,'sys','rev'),'t',page_size=1)


@pytest.mark.parametrize('matches', [True,False])
def test_terminal_usage_role_not_value_contribution(matches):
    a=attr();a['origins']=[]
    a['processing']['column_usages']=[{'sql_column_usage_id':'u','relation_id':'r','column_name':'x' if matches else 'other','usage_role':'projection'}]
    a['local_lineage']=[{'seed_id':'s','terminal_column_usage_id':'u','terminal_relation_id':'r','terminal_relation_name':'T','terminal_column':'x','lineage_status':'confirmed'}]
    report=build_s2t(response([a],0,1),[a]); m=report['attributes'][0]['mappings'][0]
    assert m['source_usage_role']==('projection' if matches else None)
    assert not m.get('contribution_role')
    assert m['resolution_status']=='confirmed'


def test_table_formation_and_workflow_references_are_not_pooled_as_attribute_facts():
    a=attr();p={'sql_placeholder_binding_resolution_id':'p1','resolved_value':'v'}
    a['processing']['parameters']=[p]
    t=response([a],0,1);t['formation']={'parameters':[{'sql_placeholder_binding_resolution_id':'p2','resolved_value':'other'}]}
    t['workflow_context']['links']=[{'candidate_workflow_ids':['wf']}]
    original=copy.deepcopy((t,a));r=build_s2t(t,[a]);assert (t,a)==original
    assert r['processing']['parameters']==[p]
    assert r['table_context']['formation']==t['formation'] and r['table_context']['workflow_context']==t['workflow_context']


def test_empty_table_presentation_exposes_gap_without_fake_attribute(tmp_path,api,capsys):
    import csv, io
    from aisl_s2t.presentation import S2T_COLUMNS
    url,_,_,mutate=api
    def empty(x):
        t=response([],0,20)
        t['gaps']=[{'gap_id':'g','gap_kind':'output_contract_incomplete','impact':'target_column_set_unresolved'}]
        return t
    mutate[0]=empty
    out=tmp_path/'out.csv'
    assert main(['build','--base-url',url,'--system-id','sys','--revision-id','rev','--table-id','t','--output',str(out)])==0
    assert list(csv.reader(io.StringIO(out.read_text())))==[list(S2T_COLUMNS)]
    assert 'No published attributes' in capsys.readouterr().err
    assert list(tmp_path.iterdir())==[out]


def test_propagated_terminal_without_usage_and_relevant_joins():
    from aisl_s2t.presentation import report_rows
    a=attr();o=external_origin(a,role='conditional_value');o['origin']['usage_id']=None
    o['origin']['value_path_relation_ids']=['r','stage'];o['source_contribution_basis']='observed_projection_chain'
    a['origins']=[o]
    a['processing']['joins']=[
        {'sql_join_edge_id':'j1','scope_id':'scope','join_type':'left','right_relation_id':'stage','right_relation_name':'citizenship','predicate':'x=stage.id'},
        {'sql_join_edge_id':'j2','scope_id':'scope','join_type':'left','right_relation_id':'unrelated','right_relation_name':'education','predicate':'x=edu.id'},
        {'sql_join_edge_id':'j3','scope_id':'scope','join_type':'inner','right_relation_id':'filter','right_relation_name':'active_filter','predicate':'x=f.id'},
    ]
    row,=report_rows(build_s2t(response([a],0,1),[a]))
    assert row[3:6]==('replica','source','x')
    assert 'JOIN left citizenship' in row[6] and 'JOIN inner active_filter' in row[6]
    assert 'education' not in row[6]
    o.pop('source_contribution_basis')
    row,=report_rows(build_s2t(response([a],0,1),[a]));assert row[3:6]==('','','')


def test_proven_projection_predicate_is_computed_value_dependency():
    from aisl_s2t.presentation import report_rows
    a=attr(); o=external_origin(a,role='conditional_predicate');o['source_contribution_basis']='observed_projection_chain'
    o['origin']['usage_id']=None
    a['origins']=[o]
    a['processing']['projections'][0].update(expression='CASE WHEN x = TRUE THEN 1 ELSE 0 END AS a',expression_kind='expression')
    row,=report_rows(build_s2t(response([a],0,1),[a]))
    assert row[3:6]==('replica','source','x')
    assert 'CONDITION (determines target value)' in row[6] and 'CASE WHEN x = TRUE THEN 1 ELSE 0 END' in row[6]
    o['source_contribution_basis']='unproven_predicate'
    row,=report_rows(build_s2t(response([a],0,1),[a]))
    assert row[3:6]==('','','')
    o['source_contribution_basis']='observed_projection_chain';o['origin']['terminal_classification_status']='ambiguous'
    row,=report_rows(build_s2t(response([a],0,1),[a]))
    assert row[3:6]==('','','')



def test_group_rows_retains_distinct_ordered_variants_and_unknowns():
    from aisl_s2t.presentation import group_rows, render_csv
    import csv, io
    key=('dm','t','a','replica','src','x')
    unknown=('dm','t','a','','','')
    partial=('dm','t','a','','src','x')
    p1='CAST(x AS INT)\nBRANCH: b1\nWHERE: flag=1\nGAP: unresolved'
    p2='CAST(x AS INT)\nBRANCH: b2\nWHERE: flag=2\nGAP: unresolved'
    p3='WHERE: flag=2\nCAST(x AS INT)\nBRANCH: b2\nGAP: unresolved'
    rows=[(*key,p1),(*key,p2),(*key,p3),(*key,p1),
          (*unknown,'UNCONFIRMED SOURCE: s.a'),(*unknown,'CONSTANT'),
          (*partial,'SCHEMA UNRESOLVED: s.x')]
    result=group_rows(rows)
    assert result==group_rows(reversed(rows)) and len(result)==3
    assert {r[:6] for r in result}=={key,unknown,partial}
    calc=next(r[6] for r in result if r[:6]==key)
    assert calc.count('CAST(x AS INT)')==1 and calc.count('GAP: unresolved')==1
    evidence, variants=calc.split('VARIANTS (ordered evidence references, not executable SQL):\n')
    fragments=dict(line.split(': ',1) for line in evidence.splitlines()[1:])
    recovered={'\n'.join(fragments[n] for n in line.split(': ',1)[1].split(', '))
               for line in variants.splitlines()}
    assert recovered=={p1,p2,p3}
    assert 'UNCONFIRMED SOURCE: s.a' in result[0][6] and 'CONSTANT' in result[0][6]
    assert result[1][6]=='SCHEMA UNRESOLVED: s.x'
    assert [tuple(r) for r in list(csv.reader(io.StringIO(render_csv(result))))[1:]]==result


def test_attribute_multi_page_and_shared_details(api):
    url,requests,attrs,mutate=api
    a=attrs[0]; a['origins'].append({**a['origins'][0],'origin_id':'o2','origin_ordinal':1})
    def share(x):
        if 'lineage' in x:
            for g in x['lineage']:
                x['shared_details']['1']=g['facts'].pop('source_identity')
                g['detail_refs']['source_identity']='1'
        return x
    mutate[0]=share
    assert load_attribute(RestReader(url,'sys','rev'),a['attribute'],lineage_limit=1)==a
    assert len(requests)==2
    for bad in ('missing_ref','wrong_total','duplicate','wrong_next'):
        def corrupt(x):
            x=share(x)
            if bad=='missing_ref':x['shared_details'].clear()
            elif bad=='wrong_total' and x['lineage_page']['offset']:x['lineage_page']['total']+=1
            elif bad=='duplicate' and x['lineage_page']['offset']:x['lineage'][0]['observations'][0]['id']='o1'
            elif bad=='wrong_next':x['lineage_page']['next_offset']=100
            return x
        mutate[0]=corrupt
        with pytest.raises(RevisionSourceError):load_attribute(RestReader(url,'sys','rev'),a['attribute'],lineage_limit=1)
