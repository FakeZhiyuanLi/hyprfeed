"""python -m hyperfeed.app.serve [address ...]: the reader, on loopback unless told."""

import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "hyperfeed.app.settings")

if __name__ == "__main__":
    import waitress
    from django.core.wsgi import get_wsgi_application

    from hyperfeed import config
    where = sys.argv[1:] or ["127.0.0.1"]
    waitress.serve(get_wsgi_application(), threads=4, ident=None,
                   listen=" ".join(f"{a}:{config.READER_PORT}" for a in where))
