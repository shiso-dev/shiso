import os
from importlib import import_module

from django.conf import settings
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shiso.settings")
application = get_asgi_application()
# Now, not with the first request: a wrong declaration in a module's `shell.py` or `controllers/`
# stops the process and names the module.
import_module(settings.ROOT_URLCONF)
