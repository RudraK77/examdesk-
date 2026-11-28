"""Environment-only PostgreSQL configuration; never include secrets in errors."""
import certifi
from django.core.exceptions import ImproperlyConfigured
from psycopg.conninfo import conninfo_to_dict


def postgres_config(environ, production):
    url = environ.get('DATABASE_URL', '')
    if url:
        if not url.startswith(('postgresql://', 'postgres://')):
            raise ImproperlyConfigured('DATABASE_URL must be a PostgreSQL connection URL.')
        try:
            parsed = conninfo_to_dict(url)
        except Exception:
            raise ImproperlyConfigured('DATABASE_URL is not a valid PostgreSQL connection URL.') from None
        if not all(parsed.get(key) for key in ('host', 'user', 'dbname')):
            raise ImproperlyConfigured('DATABASE_URL must include a host, user and database.')
        port = parsed.get('port', '5432')
        if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ImproperlyConfigured('DATABASE_URL must include a valid PostgreSQL port.')
        sslmode = environ.get('PGSSLMODE', parsed.get('sslmode', 'verify-full' if production else 'prefer'))
        if production:
            if sslmode in ('require', 'prefer', 'allow'):
                sslmode = 'verify-full'
            if sslmode != 'verify-full':
                raise ImproperlyConfigured('Hosted DATABASE_URL connections require verified TLS.')
        options = {key: parsed[key] for key in ('channel_binding', 'connect_timeout', 'application_name') if key in parsed}
        options['sslmode'] = sslmode
        rootcert = environ.get('PGSSLROOTCERT') or parsed.get('sslrootcert')
        values = {'NAME': parsed['dbname'], 'USER': parsed['user'], 'PASSWORD': parsed.get('password', ''), 'HOST': parsed['host'], 'PORT': parsed.get('port', '5432')}
    elif environ.get('PGHOST'):
        values = {'NAME': environ.get('PGDATABASE', 'examdesk'), 'USER': environ.get('PGUSER', 'examdesk'),
                  'PASSWORD': environ.get('PGPASSWORD', ''), 'HOST': environ['PGHOST'], 'PORT': environ.get('PGPORT', '5432')}
        options = {'sslmode': environ.get('PGSSLMODE', 'verify-full' if production else 'prefer')}
        rootcert = environ.get('PGSSLROOTCERT')
    else:
        return None
    if production and values['PASSWORD'].startswith('replace-'):
        raise ImproperlyConfigured('Replace the example PostgreSQL password before deployment.')
    if options['sslmode'] == 'verify-full':
        options['sslrootcert'] = rootcert or certifi.where()
    options.setdefault('connect_timeout', 8)
    return {'ENGINE': 'django.db.backends.postgresql', **values, 'OPTIONS': options,
            'CONN_MAX_AGE': 60 if production else 0, 'CONN_HEALTH_CHECKS': production,
            'DISABLE_SERVER_SIDE_CURSORS': bool(url)}
