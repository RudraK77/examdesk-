from pathlib import Path
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase
from .dbconfig import postgres_config


class DatabaseConfigTests(SimpleTestCase):
    def test_neon_url_is_decoded_and_verified(self):
        config = postgres_config({'DATABASE_URL': 'postgresql://student:p%40ss%3Aword@ep-example-pooler.neon.tech/neondb?sslmode=require&channel_binding=require'}, True)
        self.assertEqual(config['PASSWORD'], 'p@ss:word')
        self.assertEqual(config['OPTIONS']['sslmode'], 'verify-full')
        self.assertEqual(config['OPTIONS']['channel_binding'], 'require')
        self.assertTrue(Path(config['OPTIONS']['sslrootcert']).is_file())
        self.assertTrue(config['DISABLE_SERVER_SIDE_CURSORS'])

    def test_public_url_cannot_disable_tls(self):
        with self.assertRaises(ImproperlyConfigured):
            postgres_config({'DATABASE_URL': 'postgresql://user:password@db.example/db?sslmode=disable'}, True)

    def test_legacy_private_compose_configuration_is_preserved(self):
        config = postgres_config({'PGHOST': 'db', 'PGDATABASE': 'examdesk', 'PGSSLMODE': 'disable'}, True)
        self.assertEqual(config['HOST'], 'db')
        self.assertEqual(config['OPTIONS']['sslmode'], 'disable')

    def test_invalid_url_error_does_not_expose_secrets(self):
        for value in ('https://user:private-secret@host/db', 'postgresql://user:private-secret@host:not-a-port/db'):
            try:
                postgres_config({'DATABASE_URL': value}, True)
            except ImproperlyConfigured as error:
                self.assertNotIn('private-secret', str(error))
            else:
                self.fail('Invalid database URL was accepted')

    def test_unconfigured_remains_unconfigured(self):
        self.assertIsNone(postgres_config({}, False))
