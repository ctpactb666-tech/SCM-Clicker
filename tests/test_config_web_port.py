import unittest
from config import parse_web_port


class WebPortConfigTests(unittest.TestCase):
    def test_valid_ports(self):
        for value in ('1', '8080', '65535'):
            with self.subTest(value=value):
                self.assertEqual(parse_web_port(value), int(value))

    def test_invalid_ports(self):
        for value in ('0', '-1', '65536', '', 'not-a-port', None):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, 'PORT/WEB_PORT'):
                    parse_web_port(value)

    def test_diagnostics_do_not_echo_environment(self):
        with self.assertRaises(ValueError) as error:
            parse_web_port('sensitive-invalid-value')
        self.assertNotIn('sensitive-invalid-value', str(error.exception))
