from __future__ import annotations
import argparse
import os
from pathlib import Path
import sys
import tempfile
from .builder import build_s2t
from .revision_source import RestReader, load_table
from .presentation import render_csv, report_rows, _gap_notes


def main(argv=None):
    parser = argparse.ArgumentParser(prog='aisl-s2t', description='Build a seven-column S2T CSV from exact published REST knowledge')
    sub = parser.add_subparsers(dest='command', required=True)
    build = sub.add_parser('build')
    build.add_argument('--base-url', default=os.environ.get('AISL_BASE_URL'), required=not bool(os.environ.get('AISL_BASE_URL')))
    build.add_argument('--system-id', required=True)
    build.add_argument('--revision-id', required=True)
    build.add_argument('--table-id', required=True)
    build.add_argument('--attribute-id', action='append', default=[])
    build.add_argument('--page-size', type=int, default=20)
    build.add_argument('--timeout', type=float, default=90)
    build.add_argument('--output', required=True, help='CSV output path')
    args = parser.parse_args(argv)
    temp = None
    try:
        target = Path(args.output)
        if target.suffix.lower() != '.csv':
            raise ValueError('S2T output must be a .csv file')
        reader = RestReader(args.base_url,args.system_id,args.revision_id,token=os.environ.get('AISL_API_TOKEN'),timeout=args.timeout)
        table, attributes = load_table(reader,args.table_id,args.attribute_id,page_size=args.page_size)
        report = build_s2t(table,attributes,depth='terminal')
        rows = list(report_rows(report))
        target.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',newline='',dir=target.parent,delete=False) as handle:
            temp = Path(handle.name)
            handle.write(render_csv(rows))
        temp.replace(target)
        # Never fabricate an attribute to display a table-level diagnostic.
        if not attributes:
            print('WARNING: No published attributes; this does not establish an empty physical table.',file=sys.stderr)
        for note in _gap_notes(report['table_context']):
            print('WARNING: '+note,file=sys.stderr)
        print(f'S2T: {target}; {len(attributes)} attributes, {len(rows)} rows; revision {args.revision_id}',file=sys.stderr)
        return 0
    except (OSError,ValueError,TypeError,KeyError,AttributeError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr)
        return 2
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


if __name__ == '__main__':
    raise SystemExit(main())
