import unittest
from unittest.mock import patch
from party_android_recovery_storage import database_boundary,StorageBoundaryError

class StorageBoundaryTests(unittest.TestCase):
    def test_default_split_sqlite_files_requires_coordination(self):
        with patch.dict('os.environ',{},clear=True):
            status=database_boundary()
        self.assertTrue(status['cross_database_transfer_required'])
        self.assertFalse(status['atomic_single_connection_possible'])
        self.assertFalse(status['release_allowed'])
        self.assertFalse(any('password' in key for key in status))

    def test_exact_matching_database_connection_is_single_boundary(self):
        url='postgresql+psycopg2://alice:privatepassword@host/db'
        result=database_boundary(url,url)
        self.assertTrue(result['same_connection_url'])
        self.assertTrue(result['atomic_single_connection_possible'])
        self.assertFalse(result['release_allowed'])
        self.assertNotIn('privatepassword',str(result))

    def test_two_postgresql_databases_not_one_transaction(self):
        result=database_boundary(
            'postgresql://alice:secret@dbhost/party',
            'postgresql://alice:secret@dbhost/clicker')
        self.assertTrue(result['cross_database_transfer_required'])
        self.assertIn('saga',str(result['blockers']))
        self.assertNotIn('secret',str(result))

    def test_independent_sqlite_memory_urls_do_not_share_a_transaction(self):
        for url in ('sqlite://', 'sqlite:///:memory:', 'sqlite:///file::memory:?uri=true',
                    'sqlite:///file:shared?mode=memory&cache=shared&uri=true'):
            result=database_boundary(url,url)
            self.assertTrue(result['same_connection_url'])
            self.assertFalse(result['atomic_single_connection_possible'])
            self.assertTrue(result['cross_database_transfer_required'])
            self.assertFalse(result['release_allowed'])

    def test_invalid_configuration_fails_closed(self):
        with self.assertRaises(StorageBoundaryError):
            database_boundary('://not valid','sqlite:///clicker.db')

    def test_unsupported_backend_and_missing_database_fail_closed(self):
        for url, reason in (
            ('mysql://alice:secret@host/db', 'unsupported_database_backend'),
            ('postgresql://alice:secret@host', 'database_name_required'),
        ):
            for pair in ((url, 'sqlite:///clicker.db'), ('sqlite:///party.db', url)):
                with self.subTest(reason=reason):
                    with self.assertRaisesRegex(StorageBoundaryError, reason):
                        database_boundary(*pair)

    def test_parse_failure_suppresses_sensitive_exception_context(self):
        with patch('party_android_recovery_storage.make_url',
                   side_effect=ValueError('private-connection-value')):
            with self.assertRaises(StorageBoundaryError) as caught:
                database_boundary('invalid', 'sqlite:///clicker.db')
        self.assertTrue(caught.exception.__suppress_context__)
        self.assertNotIn('private-connection-value', str(caught.exception))
