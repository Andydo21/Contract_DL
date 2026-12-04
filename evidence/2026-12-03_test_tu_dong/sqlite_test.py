from config.settings import *  # noqa
DATABASES = {name: {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'} for name in DATABASES}
class _NoMigrations(dict):
    def __contains__(self, item): return True
    def __getitem__(self, item): return None
MIGRATION_MODULES = _NoMigrations()
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
