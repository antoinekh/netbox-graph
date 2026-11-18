# Local development settings for NetBox, symlinked into netbox/netbox/netbox/configuration.py.
# Test credentials only: never use this file outside a local machine.

import sys

ALLOWED_HOSTS = ["*"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "netbox",
        "USER": "netbox",
        "PASSWORD": "netbox",
        "HOST": "localhost",
        "PORT": "5434",
        "CONN_MAX_AGE": 300,
    }
}

REDIS = {
    "tasks": {"HOST": "localhost", "PORT": 6381, "DATABASE": 0, "SSL": False},
    "caching": {"HOST": "localhost", "PORT": 6381, "DATABASE": 1, "SSL": False},
}

SECRET_KEY = "dev-only-secret-key-for-netbox-blast-radius-0123456789abcdef"
API_TOKEN_PEPPERS = {1: "dev-only-api-token-pepper-for-netbox-blast-radius-0123456789"}

# The debug toolbar refuses to load under `manage.py test`, so DEBUG is off for test runs only.
DEBUG = "test" not in sys.argv
INTERNAL_IPS = ("127.0.0.1", "::1")

PLUGINS = ["netbox_custom_objects", "netbox_graph_explorer"]
PLUGINS_CONFIG = {}
