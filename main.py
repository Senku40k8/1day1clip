"""Point d'entrée : python main.py [--login | --dry-run | --force | --no-publish | --status]"""

import sys

from clipbot.app import main

if __name__ == "__main__":
    sys.exit(main())
