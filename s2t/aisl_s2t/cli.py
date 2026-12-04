from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from .builder import build_s2t
from .revision_source import RestReader, load_table
from .presentation import render_projection, table_summary


def main(argv=None):
    parser = argparse.ArgumentParser(prog='aisl-s2t', description='Build S2T from exact published REST knowledge')
    sub = parser.add_subparsers(dest='command', required=True)
    build = sub.add_parser('build')
    build.add_argument('--base-url', default=os.environ.get('AISL_BASE_URL'), required=not bool(os.environ.get('AISL_BASE_URL')))
    build.add_argument('--system-id', required=True)
    build.add_argument('--revision-id', required=True)
    build.add_argument('--table-id', required=True)
    build.add_argument('--attribute-id', action='append', default=[])
    build.add_argument('--depth', choices=('direct','terminal'), default='terminal')
    build.add_argument('--page-size', type=int, default=20)
    build.add_argument('--timeout', type=float, default=90)
    build.add_argument('--output', required=True, help='Canonical JSON path')
    render = sub.add_parser('render',help='Project a canonical S2T JSON report without API reads')
    render.add_argument('--input',required=True)
    render.add_argument('--format',choices=('csv','markdown','xlsx'),required=True)
    render.add_argument('--output',required=True)
    args = parser.parse_args(argv)
    temp = None
    try:
        if args.command=='render':
            source=Path(args.input);target=Path(args.output);audit_path=target.with_suffix(target.suffix+'.audit.json')
            if source.resolve() in (target.resolve(),audit_path.resolve()):
                raise ValueError('presentation must not overwrite canonical JSON')
            raw=source.read_bytes();report=json.loads(raw);presentation,audit=render_projection(report,args.format)
            presentation_bytes=presentation.encode('utf-8') if isinstance(presentation,str) else presentation
            target.parent.mkdir(parents=True,exist_ok=True)
            # Both outputs are derived from the exact canonical input; never reread the API.
            audit_path.write_text(json.dumps({'schema_version':'aisl-s2t-presentation/v1','canonical_report_sha256':hashlib.sha256(raw).hexdigest(),
                'presentation_sha256':hashlib.sha256(presentation_bytes).hexdigest(),'format':args.format,'table':table_summary(report),'rows':audit},ensure_ascii=False,sort_keys=True,indent=2)+'\n',encoding='utf-8')
            target.write_bytes(presentation_bytes)
            print(f'S2T presentation: {target}; {len(audit)} rows; audit: {audit_path}')
            return 0
        reader = RestReader(args.base_url,args.system_id,args.revision_id,token=os.environ.get('AISL_API_TOKEN'),timeout=args.timeout)
        table, attributes = load_table(reader,args.table_id,args.attribute_id,page_size=args.page_size)
        result = build_s2t(table,attributes,depth=args.depth)
        target = Path(args.output)
        target.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=target.parent,delete=False) as handle:
            temp = Path(handle.name)
            json.dump(result,handle,ensure_ascii=False,sort_keys=True,separators=(',', ':'),allow_nan=False)
            handle.write('\n')
        temp.replace(target)
        print(f'S2T: {target}; {len(attributes)} attributes, {reader.requests} GET requests, {reader.response_bytes} response bytes')
        return 0
    except (OSError,ValueError,TypeError,KeyError,AttributeError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr)
        return 2
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


if __name__ == '__main__':
    raise SystemExit(main())
