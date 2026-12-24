"""python -m hyperfeed.app.manage migrate"""

import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "hyperfeed.app.settings")

if __name__ == "__main__":
    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)
