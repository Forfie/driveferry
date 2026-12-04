"""Entry point: no arguments opens the window; arguments use the command line."""
import sys

if len(sys.argv) > 1:
    from driveferry.cli import main
    sys.exit(main())
from driveferry.gui import main
main()
