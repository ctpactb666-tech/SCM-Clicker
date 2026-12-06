"""Recovery must require explicit activation and a valid Telegram bot name."""
import os
import unittest
from unittest.mock import patch

from party_android_recovery_api import requests_enabled


class RecoveryFeatureGateTests(unittest.TestCase):
    def test_activation_matrix(self):
        for android in (False, True):
            for flag in (None, '0', '1', 'true'):
                for username in ('', 'bad name', 'SCMPartyBot'):
                    with self.subTest(android=android, flag=flag, username=username):
                        env = {'BOT_USERNAME': username}
                        if flag is not None:
                            env['SCM_ANDROID_RECOVERY_REQUESTS_ENABLED'] = flag
                        with patch.dict(os.environ, env, clear=True), patch(
                            'party_android_auth.enabled', return_value=android
                        ):
                            self.assertEqual(
                                requests_enabled(),
                                android and flag == '1' and username == 'SCMPartyBot',
                            )


if __name__ == '__main__':
    unittest.main()
