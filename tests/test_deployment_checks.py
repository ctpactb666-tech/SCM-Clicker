import tempfile
import unittest
from pathlib import Path
from sqlalchemy import create_engine, MetaData, Table, Column, Integer, String
from deployment_checks import MODULES, compile_project, readiness_payload, require_schema


class DeploymentChecksTests(unittest.TestCase):
    def test_incomplete_module_is_not_ready(self):
        states = dict.fromkeys(MODULES, True)
        self.assertTrue(readiness_payload(states)['ready'])
        states['bank'] = False
        self.assertFalse(readiness_payload(states)['ready'])
        del states['poker']
        self.assertFalse(readiness_payload(states)['modules']['poker'])

    def test_compile_checks_optional_modules_without_importing_them(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('bot.py', 'models.py', 'database.py', 'clicker_api.py', 'handlers.py'):
                (root / name).write_text('raise RuntimeError("not executed")\n')
            self.assertEqual(compile_project(root), 5)
            (root / 'bank.py').write_text('def incomplete(\n')
            with self.assertRaises(SyntaxError):
                compile_project(root)
            (root / 'bot.py').unlink()
            with self.assertRaises(FileNotFoundError):
                compile_project(root)

    def test_schema_check_does_not_change_existing_data(self):
        engine = create_engine('sqlite:///:memory:')
        try:
            current = MetaData()
            table = Table('wallet', current, Column('id', Integer, primary_key=True))
            current.create_all(engine)
            with engine.begin() as conn:
                conn.execute(table.insert().values(id=1))
            desired = MetaData()
            Table('wallet', desired, Column('id', Integer, primary_key=True), Column('note', String))
            with self.assertRaisesRegex(RuntimeError, 'wallet.note'):
                require_schema(engine, desired)
            require_schema(engine, current)
            with engine.connect() as conn:
                self.assertEqual(conn.execute(table.select()).all(), [(1,)])
        finally:
            engine.dispose()
