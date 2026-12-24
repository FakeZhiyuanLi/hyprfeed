"""No test may touch the owner's briefings or read their keys: the data
directory is a new one and the env file empty, set before anything imports
hyperfeed.config."""

import os
import tempfile

import pytest

os.environ["HYPERFEED_DATA_DIR"] = tempfile.mkdtemp(prefix="hyperfeed-test-")
os.environ["HYPERFEED_ENV_FILE"] = os.devnull
os.environ["DJANGO_SETTINGS_MODULE"] = "hyperfeed.app.settings"


@pytest.fixture
def db():
    import django
    django.setup()
    from django.core.management import call_command
    call_command("migrate", verbosity=0)
    call_command("flush", verbosity=0, interactive=False)
