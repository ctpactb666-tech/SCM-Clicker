"""Offline syntax checks and startup status; no production database access."""
from pathlib import Path

MODULES = ('clicker', 'roulette', 'slots', 'poker', 'bank', 'city', 'contributions')


def readiness_payload(modules):
    states = {name: modules.get(name) is True for name in MODULES}
    return {'ready': all(states.values()), 'modules': states}


def compile_project(root):
    root = Path(root)
    required = ('bot.py', 'models.py', 'database.py', 'clicker_api.py', 'handlers.py')
    for name in required:
        if not (root / name).is_file():
            raise FileNotFoundError(name)
    paths = sorted(set(root.glob('*.py')) | set((root / 'tests').rglob('*.py'))
                   | set((root / 'scripts').rglob('*.py')))
    for path in paths:
        compile(path.read_bytes(), str(path.relative_to(root)), 'exec')
    return len(paths)


def require_schema(engine, metadata):
    """Fail closed when an additive migration left missing tables or columns."""
    from sqlalchemy import inspect
    inspector = inspect(engine)
    missing = []
    if engine.dialect.name == 'postgresql':
        # SQLAlchemy 2 PostgreSQL reflection supports batched catalog queries.
        # Avoid two network round trips per table on every server restart.
        by_schema = {}
        for table in metadata.sorted_tables:
            by_schema.setdefault(table.schema, []).append(table)
        for schema, tables in by_schema.items():
            columns = inspector.get_multi_columns(schema=schema, filter_names=[t.name for t in tables])
            for table in tables:
                found = columns.get((schema, table.name))
                if found is None:
                    missing.append(table.fullname)
                    continue
                actual = {c['name'] for c in found}
                missing.extend(f'{table.fullname}.{c.name}' for c in table.columns if c.name not in actual)
    else:
        for table in metadata.sorted_tables:
            if not inspector.has_table(table.name, schema=table.schema):
                missing.append(table.fullname)
                continue
            actual = {c['name'] for c in inspector.get_columns(table.name, schema=table.schema)}
            missing.extend(f'{table.fullname}.{c.name}' for c in table.columns if c.name not in actual)
    if missing:
        raise RuntimeError('SCM schema incomplete: ' + ', '.join(missing))


if __name__ == '__main__':
    print(f'SCM source preflight: {compile_project(Path(__file__).resolve().parent)} Python files compiled')
