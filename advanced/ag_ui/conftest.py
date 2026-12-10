import sys
from pathlib import Path

# Lets the tests `import server`. No __init__.py here: a package named ag_ui would shadow the
# installed ag_ui SDK.
sys.path.insert(0, str(Path(__file__).resolve().parent))
