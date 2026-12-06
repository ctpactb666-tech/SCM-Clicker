"""Read-only migration evidence on an isolated pair of restored database copies.

No credentials, user IDs or row data are printed. Never uses the production
DATABASE_URL variables. PostgreSQL requires loopback and scm_rehearsal_ names.
SQLite requires existing absolute file paths; connections are mode=ro.
"""
import argparse
import json
import os
from pathlib import Path
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from party_android_recovery_inventory import inspect_identity_bindings

def open_copy(value):
    url = make_url(value)
    if url.get_backend_name() == 'sqlite':
        path = Path(url.database or '')
        if not path.is_absolute() or not path.is_file():
            raise ValueError('existing_absolute_sqlite_copy_required')
        # Use SQLite's native read-only URI, even if a caller supplies query options.
        return create_engine('sqlite:///' + path.resolve().as_uri() + '?mode=ro&uri=true')
    if (url.get_backend_name() == 'postgresql' and url.host in ('localhost','127.0.0.1','::1')
            and (url.database or '').startswith('scm_rehearsal_') and not url.query):
        return create_engine(url)
    raise ValueError('isolated_local_rehearsal_copy_required')

def inspect_copy(engine, source, target, profile):
    with engine.connect() as conn:
        if conn.dialect.name == 'postgresql':
            conn.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        else:
            conn.exec_driver_sql('PRAGMA query_only=ON')
            conn.exec_driver_sql('BEGIN')
        inspector=inspect(conn)
        schemas={}
        for table in sorted(inspector.get_table_names()):
            schemas[table]={'columns':{c['name']:str(c['type']) for c in inspector.get_columns(table)},
                'foreign_keys':[{'columns':f.get('constrained_columns',[]),'table':f.get('referred_table'),
                                 'references':f.get('referred_columns',[])} for f in inspector.get_foreign_keys(table)]}
        report=inspect_identity_bindings(conn,source,target,profile_table=profile)
        report.pop('source_uid',None)
        report.pop('target_uid',None)
        return {'dialect':conn.dialect.name,'schema':schemas,'inventory':report,
                'read_only':True,'release_allowed':False}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=int,required=True)
    parser.add_argument('--target',type=int,required=True)
    args=parser.parse_args()
    primary=os.environ.get('SCM_REHEARSAL_PRIMARY_URL','')
    clicker=os.environ.get('SCM_REHEARSAL_CLICKER_URL','')
    engines=[]
    try:
        if not primary or not clicker or make_url(primary)==make_url(clicker):
            raise ValueError('two_distinct_rehearsal_copies_required')
        for value in (primary,clicker):
            engines.append(open_copy(value))
        print(json.dumps({'primary':inspect_copy(engines[0],args.source,args.target,'participants'),
            'clicker':inspect_copy(engines[1],args.source,args.target,'clicker_accounts'),
            'release_allowed':False},ensure_ascii=False,indent=2))
    except Exception as exc:
        # No DB URI or exception text with private IDs in output.
        parser.exit(1,'Read-only rehearsal failed: '+type(exc).__name__+'\n')
    finally:
        for engine in engines:
            engine.dispose()

if __name__=='__main__':
    main()
